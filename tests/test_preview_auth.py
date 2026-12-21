"""Main-host preview handoff (`/web/api/preview-auth`) and Caddy's on-demand TLS ask."""
import json
import time
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from slcloud import accounts, members, repos, runs
from slcloud.auth import Principal
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.preview import callback_app
from slcloud.previews import bare_host, preview_key, session_ref, verify
from slcloud.store import Store
from slcloud.webapi import preview_auth

PUBLIC = "http://main.localhost:8787"
N = "nonce-0123456789abcdefghij"  # the preview host's state nonce


class Env:
    pass


def make(tmp_path, public=PUBLIC):
    e = Env()
    e.store = st = Store(str(tmp_path / "s.db"))
    e.settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                          master_key="master", sandbox="process", public_url=public,
                          preview_domain="preview.localhost" if public == PUBLIC else "preview.main.test")
    eng = Engine(st)
    e.ids = {h: members.create_member(st, "w_ab12", h, f"{h}@example.com", "member") for h in ("chris", "pat", "sam")}
    repos.add_repo(st, "w_ab12", "https://github.com/acme/app", e.ids["chris"])
    e.task = eng.submit("w_ab12", "https://github.com/acme/app", "Fix it", "claude", "main", owner=e.ids["chris"])
    runs.share(st, Principal("w_ab12", "member", e.ids["chris"], "chris"), e.task.id, "pat", "view")
    for h, m in e.ids.items():
        st.exec("INSERT INTO web_sessions(sid_hash, member, expires) VALUES(?,?,?)",
                (accounts._sha("sid-" + h), m, time.time() + 3600))
    e.host = f"{e.task.id.removeprefix('t_')}-3000.preview.localhost:8787"
    e.app = Starlette(routes=preview_auth.routes(st, e.settings))
    return e


def client(e, who=None):
    c = TestClient(e.app, base_url=PUBLIC, follow_redirects=False)
    if who:
        c.cookies.set("sid", "sid-" + who, domain="main.localhost")
    return c


def announce(e, port=3000):
    e.store.exec("INSERT INTO events(task, kind, data, at) VALUES(?,?,?,?)",
                 (e.task.id, "preview", json.dumps({"port": port}), "now"))


@pytest.fixture
def env(tmp_path):
    return make(tmp_path)


def test_redirects_with_bound_token(env):
    r = client(env, "chris").get("/web/api/preview-auth", params={"n": N, "host": env.host, "to": "/x?a=1"})
    assert r.status_code == 302
    u = urlsplit(r.headers["location"])
    assert f"{u.scheme}://{u.netloc}{u.path}" == f"http://{env.host}/__slcloud/auth"
    q = parse_qs(u.query)
    assert q["to"] == ["/x?a=1"]
    d = verify(preview_key("master"), q["t"][0], time.time())
    ref = session_ref(preview_key("master"), accounts._sha("sid-chris"))
    assert d == {"p": "handoff", "h": bare_host(env.host), "m": env.ids["chris"], "t": env.task.id, "s": ref, "n": N}
    assert verify(preview_key("master"), q["t"][0], time.time() + 61) is None


def test_handoff_never_carries_the_raw_sid_or_its_hash(env):
    r = client(env, "chris").get("/web/api/preview-auth", params={"n": N, "host": env.host})
    t = parse_qs(urlsplit(r.headers["location"]).query)["t"][0]
    d = verify(preview_key("master"), t, time.time())
    import base64
    raw = base64.urlsafe_b64decode(t.split(".")[0] + "==").decode()
    for secret in ("sid-chris", accounts._sha("sid-chris")):
        assert secret not in raw and secret not in r.headers["location"]
    assert d["s"] and d["s"] != accounts._sha("sid-chris")


def test_token_accepted_by_callback(env):
    r = client(env, "pat").get("/web/api/preview-auth", params={"n": N, "host": env.host})
    t = parse_qs(urlsplit(r.headers["location"]).query)["t"][0]
    cb = TestClient(callback_app("preview.localhost", preview_key("master"), PUBLIC),
                    base_url=f"http://{env.host}", follow_redirects=False,
                    headers={"cookie": f"slc_preview_state={N}"})
    r = cb.get("/__slcloud/auth", params={"t": t, "to": "/"})
    assert r.status_code == 302 and "slc_preview=" in r.headers["set-cookie"]
    other = TestClient(callback_app("preview.localhost", preview_key("master"), PUBLIC),
                       base_url=f"http://{env.host.replace('-3000', '-4000')}", follow_redirects=False)
    assert other.get("/__slcloud/auth", params={"t": t}).status_code == 400


def test_signed_out_to_signin(env):
    r = client(env).get("/web/api/preview-auth", params={"n": N, "host": env.host, "to": "/x"})
    assert r.status_code == 302
    nxt = f"/web/api/preview-auth?n={N}&host=" + quote(env.host, safe="") + "&to=%2Fx"
    loc = r.headers["location"]
    assert loc.startswith(PUBLIC + "/signin?next=")
    assert parse_qs(urlsplit(loc).query)["next"] == [nxt]


def test_bad_session_is_signed_out(env):
    c = client(env)
    c.cookies.set("sid", "nope", domain="main.localhost")
    assert c.get("/web/api/preview-auth", params={"n": N, "host": env.host}).headers["location"].startswith(PUBLIC + "/signin")


def test_no_view_404(env):
    r = client(env, "sam").get("/web/api/preview-auth", params={"n": N, "host": env.host})
    assert r.status_code == 404 and "location" not in r.headers


def test_unknown_run_404(env):
    r = client(env, "chris").get("/web/api/preview-auth", params={"n": N, "host": "ffffffffffff-3000.preview.localhost"})
    assert r.status_code == 404


@pytest.mark.parametrize("bad", ["evil.com", "0123456789ab-3000.preview.localhost.evil.com",
                                 "evil.com/0123456789ab-3000.preview.localhost", "", "0123456789ab-0.preview.localhost"])
def test_bad_host_400(env, bad):
    for who in (None, "chris"):
        r = client(env, who).get("/web/api/preview-auth", params={"n": N, "host": bad})
        assert r.status_code == 400 and "location" not in r.headers


@pytest.mark.parametrize("to", ["//evil.com", "https://evil.com", "\\\\evil", "/\\evil", "x", ""])
def test_to_must_be_path(env, to):
    r = client(env, "chris").get("/web/api/preview-auth", params={"n": N, "host": env.host, "to": to})
    assert parse_qs(urlsplit(r.headers["location"]).query)["to"] == ["/"]


def test_https_public_url_redirects_https(tmp_path):
    e = make(tmp_path, "https://main.test")
    c = TestClient(e.app, base_url="https://main.test", follow_redirects=False)
    c.cookies.set("__Host-sid", "sid-chris", domain="main.test")
    host = e.host.replace("preview.localhost:8787", "preview.main.test")
    r = c.get("/web/api/preview-auth", params={"n": N, "host": host})
    assert r.headers["location"].startswith(f"https://{host}/__slcloud/auth?")


def test_post_not_allowed(env):
    assert client(env, "chris").post("/web/api/preview-auth", params={"n": N, "host": env.host}).status_code == 405


def test_ask_allow_deny(env):
    c = client(env)
    assert c.get("/internal/preview-ask", params={"domain": env.host.split(":")[0]}).status_code == 404
    announce(env)
    assert c.get("/internal/preview-ask", params={"domain": env.host.split(":")[0]}).status_code == 200
    assert c.get("/internal/preview-ask", params={"domain": env.host.upper()}).status_code == 200
    d = env.host.replace("-3000", "-4000").split(":")[0]
    assert c.get("/internal/preview-ask", params={"domain": d}).status_code == 404
    for bad in ["evil.com", "", env.host.split(":")[0] + ".evil.com", "ffffffffffff-3000.preview.localhost"]:
        assert c.get("/internal/preview-ask", params={"domain": bad}).status_code == 404
    assert c.get("/internal/preview-ask").status_code == 404


def test_ask_refuses_proxied(env):
    announce(env)
    r = client(env).get("/internal/preview-ask", params={"domain": env.host.split(":")[0]},
                        headers={"x-forwarded-for": "1.2.3.4"})
    assert r.status_code == 403


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_outside_link_without_cookie_bounces_once_instead_of_signin(env, site):
    """A Strict session cookie is withheld on a redirect chain that began on another site (Slack, email):
    a same-origin re-navigation from a tiny page lets the browser send it."""
    r = client(env).get("/web/api/preview-auth", params={"n": N, "host": env.host}, headers={"sec-fetch-site": site})
    assert r.status_code == 200
    assert "signin" not in r.headers.get("location", "")
    assert 'http-equiv="refresh"' in r.text and "/web/api/preview-auth?" in r.text
    assert r.headers["cache-control"] == "no-store"


def test_same_origin_without_cookie_goes_to_signin(env):
    r = client(env).get("/web/api/preview-auth", params={"n": N, "host": env.host}, headers={"sec-fetch-site": "same-origin"})
    assert r.status_code == 302 and "/signin?next=" in r.headers["location"]


def test_bounce_page_escapes_the_url(env):
    r = client(env).get("/web/api/preview-auth", params={"n": N, "host": env.host, "to": '/"><script>x</script>'},
                        headers={"sec-fetch-site": "cross-site"})
    assert "<script>x" not in r.text


# --- operators open previews of any run they can view (preview access = run view access) ---

def _operator(e, handle="opal", ws="w_op"):
    m = members.create_member(e.store, ws, handle, f"{handle}@example.com", "member")
    e.store.exec("INSERT INTO web_sessions(sid_hash, member, expires) VALUES(?,?,?)",
                 (accounts._sha("sid-" + handle), m, time.time() + 3600))
    e.store.exec("INSERT INTO operators(member,granted_by,at) VALUES(?,?,?)", (m, m, "now"))
    return m


def test_operator_of_other_workspace_gets_handoff(env):
    m = _operator(env)
    r = client(env, "opal").get("/web/api/preview-auth", params={"n": N, "host": env.host})
    assert r.status_code == 302
    u = urlsplit(r.headers["location"])
    assert f"{u.scheme}://{u.netloc}{u.path}" == f"http://{env.host}/__slcloud/auth"
    assert verify(preview_key("master"), parse_qs(u.query)["t"][0], time.time())["m"] == m


def test_non_operator_of_other_workspace_404(env):
    members.create_member(env.store, "w_op", "olly", "olly@example.com", "member")
    mid = env.store.query("SELECT id FROM members WHERE handle='olly'")[0]["id"]
    env.store.exec("INSERT INTO web_sessions(sid_hash, member, expires) VALUES(?,?,?)",
                   (accounts._sha("sid-olly"), mid, time.time() + 3600))
    assert client(env, "olly").get("/web/api/preview-auth", params={"n": N, "host": env.host}).status_code == 404


def test_operator_role_removed_loses_access_next_request(env):
    m = _operator(env)
    c = client(env, "opal")
    assert c.get("/web/api/preview-auth", params={"n": N, "host": env.host}).status_code == 302
    env.store.exec("DELETE FROM operators WHERE member=?", (m,))
    assert c.get("/web/api/preview-auth", params={"n": N, "host": env.host}).status_code == 404


# --- state nonce: the handoff is bound to the browser that started it ---

@pytest.mark.parametrize("bad", [None, "", "short", "x" * 65, "bad nonce with spaces!!", "a/b" * 10])
def test_missing_or_bad_nonce_sends_back_to_the_preview_host_for_state(env, bad):
    params = {"host": env.host, "to": "/x?a=1"}
    if bad is not None:
        params["n"] = bad
    for who in (None, "chris"):
        r = client(env, who).get("/web/api/preview-auth", params=params)
        assert r.status_code == 302 and r.headers["cache-control"] == "no-store"
        u = urlsplit(r.headers["location"])
        assert f"{u.scheme}://{u.netloc}{u.path}" == f"http://{env.host}/__slcloud/start"
        assert parse_qs(u.query) == {"to": ["/x?a=1"]}


def test_retry_flag_is_signed_into_the_handoff(env):
    r = client(env, "chris").get("/web/api/preview-auth", params={"n": N, "r": "1", "host": env.host})
    d = verify(preview_key("master"), parse_qs(urlsplit(r.headers["location"]).query)["t"][0], time.time())
    assert d["n"] == N and d["r"] == 1


def test_bounce_page_carries_the_nonce(env):
    r = client(env).get("/web/api/preview-auth", params={"n": N, "host": env.host},
                        headers={"sec-fetch-site": "cross-site"})
    assert f"n={N}" in r.text
