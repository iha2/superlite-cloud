"""The cookie git-host routes and the GitHub OAuth connect/callback."""
import json
import sys
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, auth, members, webapi
from slcloud.config import Settings
from slcloud.errors import Rejected
from slcloud.store import Store

ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"
BASE = "/web/api/git-hosts"
DONE = "/settings?tab=git-hosts&connected=github"


class FakeCreds:
    def __init__(self):
        self.rows, self.saved = {}, []

    def save(self, member, host, token, email=None, source="pat"):
        if token.startswith("bad"):
            raise Rejected(f"github rejected the token {token} (HTTP 401)")
        self.saved.append((member, host, token, email, source))
        r = {"host": host, "login": "octo", "last4": token[-4:], "source": source, "expires_at": None}
        self.rows[(member, host)] = r
        return r

    def list(self, member):
        return [r for (m, _), r in self.rows.items() if m == member]

    def delete(self, member, host):
        return self.rows.pop((member, host), None) is not None


class FakeOauth(types.ModuleType):
    def __init__(self):
        super().__init__("slcloud.oauth")
        self.checked, self.fail_state, self.fail_exchange = [], False, False

    def sign_state(self, secret, sid, host, now):
        return f"S.{sid}.{host}"

    def check_state(self, secret, state, sid, host, now):
        self.checked.append((secret, state, sid, host))
        if self.fail_state or state != f"S.{sid}.{host}":
            raise Rejected("bad state")

    def authorize_url(self, client_id, public_url, state, challenge):
        return f"https://github.com/login/oauth/authorize?client_id={client_id}&state={state}&c={challenge}"

    def exchange(self, code, verifier, client_id, client_secret, public_url, http):
        self.exchanged = (code, verifier, client_id, client_secret)
        if self.fail_exchange:
            raise Rejected("exchange failed")
        return "gho_oauthtoken9999"


def build(tmp_path, configured=True):
    store = Store(str(tmp_path / "s.db"))
    s = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                 master_key="k", sandbox="process", public_url="http://testserver")
    if configured:
        object.__setattr__(s, "github_client_id", "cid")
        object.__setattr__(s, "github_client_secret", "csec")
    return store, s


@pytest.fixture
def env(tmp_path, monkeypatch):
    fake = FakeOauth()
    monkeypatch.setitem(sys.modules, "slcloud.oauth", fake)
    store, s = build(tmp_path)
    creds = FakeCreds()
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": s, "gitcreds": creds, "http": object()}))
    ws = auth.create_workspace(store, "acme")
    ada = members.create_member(store, ws, "ada", "ada@example.com", "admin")
    bob = members.create_member(store, ws, "bob", "bob@example.com", "member")
    for m in (ada, bob):
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    with TestClient(app, base_url="http://testserver", follow_redirects=False) as c:
        yield types.SimpleNamespace(c=c, store=store, creds=creds, oauth=fake, ada=ada, bob=bob, app=app, settings=s)


def login(c, handle="ada"):
    assert c.post("/web/api/signin", json={"handle": handle, "password": PW}, headers=ORIGIN).status_code == 200


def test_list_has_oauth_flag(env):
    login(env.c)
    assert env.c.get(BASE).json() == [{"host": "github", "connected": False, "oauth": True},
                                      {"host": "bitbucket", "connected": False, "oauth": False}]


def test_list_without_oauth_config(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "slcloud.oauth", FakeOauth())
    store, s = build(tmp_path, configured=False)
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": s, "gitcreds": FakeCreds()}))
    ws = auth.create_workspace(store, "acme")
    m = members.create_member(store, ws, "ada", "a@example.com", "admin")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    with TestClient(app, base_url="http://testserver", follow_redirects=False) as c:
        login(c)
        assert c.get(BASE).json() == [{"host": "github", "connected": False, "oauth": False},
                                      {"host": "bitbucket", "connected": False, "oauth": False}]
        assert c.get(BASE + "/github/connect").status_code == 404


def test_put_delete_own_only(env):
    login(env.c, "ada")
    r = env.c.put(BASE + "/github", json={"token": "ghp_good1234"}, headers=ORIGIN)
    assert r.status_code == 200
    assert r.json() == {"host": "github", "login": "octo", "last4": "1234", "works": True,
                        "message": "connected as octo"}
    assert "ghp_good1234" not in r.text
    assert env.creds.saved == [(env.ada, "github", "ghp_good1234", "ada@example.com", "pat")]
    assert env.c.get(BASE).json() == [{"host": "github", "connected": True, "login": "octo",
                                       "last4": "1234", "source": "pat", "oauth": True},
                                       {"host": "bitbucket", "connected": False, "oauth": False}]
    login(env.c, "bob")
    assert env.c.get(BASE).json()[0]["connected"] is False
    assert env.c.delete(BASE + "/github", headers=ORIGIN).status_code == 404
    assert (env.ada, "github") in env.creds.rows
    login(env.c, "ada")
    assert env.c.delete(BASE + "/github", headers=ORIGIN).status_code == 200
    assert env.c.delete(BASE + "/github", headers=ORIGIN).status_code == 404


def test_put_rejected_masks_token(env):
    login(env.c)
    r = env.c.put(BASE + "/github", json={"token": "bad_secret_tok"}, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["works"] is False
    assert "bad_secret_tok" not in r.text and r.json()["last4"] is None


def test_put_unknown_host_and_missing_token(env):
    login(env.c)
    assert env.c.put(BASE + "/gitlab", json={"token": "x"}, headers=ORIGIN).status_code == 404
    assert env.c.put(BASE + "/github", json={}, headers=ORIGIN).status_code == 422
    assert env.c.put(BASE + "/github", json={"token": "x"}).status_code == 403  # origin check


def test_session_required(env):
    assert env.c.get(BASE).status_code == 401
    assert env.c.put(BASE + "/github", json={"token": "x"}, headers=ORIGIN).status_code == 401


def test_connect_404_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "slcloud.oauth", FakeOauth())
    store, s = build(tmp_path, configured=False)
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": s, "gitcreds": FakeCreds()}))
    ws = auth.create_workspace(store, "acme")
    m = members.create_member(store, ws, "ada", "a@example.com", "admin")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    with TestClient(app, base_url="http://testserver", follow_redirects=False) as c:
        login(c)
        assert c.get(BASE + "/github/connect").status_code == 404


def test_connect_sets_verifier_cookie(env):
    login(env.c)
    sid = env.c.cookies.get("sid")
    r = env.c.get(BASE + "/github/connect")
    assert r.status_code == 302
    loc = r.headers["location"]
    assert loc.startswith("https://github.com/login/oauth/authorize?client_id=cid&state=S." + sid)
    ck = r.headers["set-cookie"]
    low = ck.lower()
    assert ck.startswith("slc_oauth=") and "httponly" in low and "samesite=lax" in low
    assert "max-age=600" in low and "path=/web/api/git-hosts" in low
    verifier = ck.split(";")[0].split("=", 1)[1]
    assert len(verifier) >= 43 and verifier not in loc  # the challenge, not the verifier, is sent


@pytest.mark.parametrize("public_url,secure", [("https://cloud.example.com", True), ("http://localhost", False)])
def test_connect_cookie_secure_follows_public_url(env, public_url, secure):
    login(env.c)  # signed in over http first; only the connect cookie is under test
    object.__setattr__(env.settings, "public_url", public_url)
    r = env.c.get(BASE + "/github/connect")
    assert r.status_code == 302
    ck = next(h for h in r.headers.get_list("set-cookie") if h.startswith("slc_oauth="))
    attrs = [a.strip().lower() for a in ck.split(";")]
    assert "httponly" in attrs and "samesite=lax" in attrs
    assert ("secure" in attrs) is secure


def test_connect_needs_session(env):
    assert env.c.get(BASE + "/github/connect").status_code == 401


def _connect(env):
    r = env.c.get(BASE + "/github/connect")
    state = r.headers["location"].split("state=")[1].split("&")[0]
    return state, env.c.cookies.get("slc_oauth")


def _finish(c, **params):
    return c.get(BASE + "/github/callback", params={"finish": "1", **params})


def test_callback_saves_oauth_redirects(env):
    login(env.c)
    state, verifier = _connect(env)
    r = _finish(env.c, **{"code": "abc", "state": state})
    assert r.status_code == 302 and r.headers["location"] == DONE
    assert env.creds.saved == [(env.ada, "github", "gho_oauthtoken9999", "ada@example.com", "oauth")]
    assert env.oauth.exchanged == ("abc", verifier, "cid", "csec")
    assert env.oauth.checked[0][0] == "k"
    assert "slc_oauth=" in r.headers["set-cookie"] and "max-age=0" in r.headers["set-cookie"].lower()
    assert "gho_oauthtoken9999" not in r.text + r.headers["location"]


def test_callback_error_param(env):
    login(env.c)
    state, _ = _connect(env)
    r = env.c.get(BASE + "/github/callback", params={"error": "access_denied", "state": state})
    assert r.status_code == 302
    assert r.headers["location"] == "/settings?tab=git-hosts&error=access_denied"
    assert env.creds.saved == []


def test_callback_error_param_sanitised(env):
    login(env.c)
    r = env.c.get(BASE + "/github/callback", params={"error": "//evil.test/<x>"})
    assert r.status_code == 302 and r.headers["location"].startswith("/settings?tab=git-hosts&error=")
    assert "evil.test" not in r.headers["location"] and "<" not in r.headers["location"]


def test_callback_bad_state_400(env):
    login(env.c)
    _connect(env)
    r = _finish(env.c, **{"code": "abc", "state": "forged"})
    assert r.status_code == 400 and env.creds.saved == []
    # state minted for another session is refused
    other = FakeOauth().sign_state("k", "someone-else", "github", 0)
    assert _finish(env.c, **{"code": "abc", "state": other}).status_code == 400
    assert env.creds.saved == []


def test_callback_missing_verifier_cookie_400(env):
    login(env.c)
    state, _ = _connect(env)
    env.c.cookies.delete("slc_oauth")
    r = _finish(env.c, **{"code": "abc", "state": state})
    assert r.status_code == 400 and env.creds.saved == []


def test_callback_missing_code_400(env):
    login(env.c)
    state, _ = _connect(env)
    assert _finish(env.c, **{"state": state}).status_code == 400


def test_callback_exchange_failure_redirects_without_saving(env):
    login(env.c)
    state, _ = _connect(env)
    env.oauth.fail_exchange = True
    r = _finish(env.c, **{"code": "abc", "state": state})
    assert r.status_code == 302 and r.headers["location"] == "/settings?tab=git-hosts&error=exchange_failed"
    assert env.creds.saved == []


def test_callback_finish_needs_session(env):
    r = _finish(env.c, code="abc", state="S")
    assert r.status_code == 401 and env.creds.saved == []
    assert "slc_oauth=" in r.headers["set-cookie"] and "max-age=0" in r.headers["set-cookie"].lower()


def test_callback_landing_needs_no_session(env):
    """The cross-site return from github.com carries no Strict session cookie: leg one is a 200 landing."""
    nasty = '"><script>alert(1)</script>'
    r = env.c.get(BASE + "/github/callback", params={"code": "c&d" + nasty, "state": "s" + nasty})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "no-referrer"
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert "<script>" not in r.text and nasty not in r.text
    assert 'http-equiv="refresh"' in r.text
    from html import unescape
    from urllib.parse import parse_qs, urlparse
    target = unescape(r.text.split('url=', 1)[1].split('"', 1)[0])
    u = urlparse(target)
    assert not u.scheme and not u.netloc and u.path == BASE + "/github/callback"
    assert parse_qs(u.query) == {"finish": ["1"], "code": ["c&d" + nasty], "state": ["s" + nasty]}
    assert env.creds.saved == [] and not env.oauth.checked


def test_callback_landing_missing_params_400(env):
    assert env.c.get(BASE + "/github/callback", params={"state": "s"}).status_code == 400
    assert env.c.get(BASE + "/github/callback", params={"code": "c"}).status_code == 400


def test_callback_finish_under_other_session_400(env):
    """A flow started by ada and finished after switching to bob is refused; nothing is saved."""
    login(env.c)
    state, _ = _connect(env)
    login(env.c, "bob")
    r = _finish(env.c, code="abc", state=state)
    assert r.status_code == 400 and env.creds.saved == []
    assert "max-age=0" in r.headers["set-cookie"].lower()


def test_empty_sid_rejected(env, monkeypatch):
    from slcloud import webauth
    login(env.c)
    state, _ = _connect(env)
    monkeypatch.setattr(webauth, "request_sid", lambda *a, **k: (None, False))
    assert env.c.get(BASE + "/github/connect").status_code == 401
    assert _finish(env.c, code="abc", state=state).status_code == 400
    assert env.creds.saved == []


@pytest.fixture
def https_env(tmp_path, monkeypatch):
    fake = FakeOauth()
    monkeypatch.setitem(sys.modules, "slcloud.oauth", fake)
    store, s = build(tmp_path)
    object.__setattr__(s, "public_url", "https://testserver")
    creds = FakeCreds()
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": s, "gitcreds": creds, "http": object()}))
    ws = auth.create_workspace(store, "acme")
    ada = members.create_member(store, ws, "ada", "ada@example.com", "admin")
    bob = members.create_member(store, ws, "bob", "bob@example.com", "member")
    for m in (ada, bob):
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as c:
        yield types.SimpleNamespace(c=c, creds=creds, oauth=fake, ada=ada, bob=bob)


def _login_https(c, handle="ada"):
    r = c.post("/web/api/signin", json={"handle": handle, "password": PW}, headers={"Origin": "https://testserver"})
    assert r.status_code == 200


def test_https_state_binds_host_sid(https_env):
    e = https_env
    _login_https(e.c)
    sid = e.c.cookies.get("__Host-sid")
    assert sid and e.c.cookies.get("sid") is None
    state, verifier = _connect(e)
    assert state == f"S.{sid}.github"  # bound to the real session, not ""
    r = _finish(e.c, code="abc", state=state)
    assert r.status_code == 302 and r.headers["location"] == DONE
    assert e.creds.saved == [(e.ada, "github", "gho_oauthtoken9999", "ada@example.com", "oauth")]


def test_https_finish_under_other_session_400(https_env):
    e = https_env
    _login_https(e.c)
    state, _ = _connect(e)
    _login_https(e.c, "bob")
    assert _finish(e.c, code="abc", state=state).status_code == 400
    assert e.creds.saved == []


def test_real_oauth_seam(tmp_path, monkeypatch):
    """The real slcloud.oauth, not the fake: connect signs, callback verifies and exchanges."""
    from urllib.parse import parse_qs, urlparse
    from slcloud import oauth

    store, s = build(tmp_path)
    creds, calls = FakeCreds(), []

    def http(method, url, headers, body):
        calls.append(body)
        return 200, {"access_token": "gho_realseam9999"}

    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": s, "gitcreds": creds, "http": http}))
    ws = auth.create_workspace(store, "acme")
    m = members.create_member(store, ws, "ada", "a@example.com", "admin")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    with TestClient(app, base_url="http://testserver", follow_redirects=False) as c:
        login(c)
        r = c.get(BASE + "/github/connect")
        q = parse_qs(urlparse(r.headers["location"]).query)
        assert q["code_challenge_method"] == ["S256"]
        state = q["state"][0]
        verifier = c.cookies.get("slc_oauth")
        sid = c.cookies.get("sid")
        c.cookies.delete("sid")
        land = c.get(BASE + "/github/callback", params={"state": state, "code": "c"})
        assert land.status_code == 200 and not calls and not creds.saved
        c.cookies.set("sid", sid)
        bad = _finish(c, **{"state": state + "x", "code": "c"})
        assert bad.status_code == 400 and not calls
        assert c.cookies.get("slc_oauth") is None  # a refused finish drops the one-shot verifier
        c.cookies.set("slc_oauth", verifier, path="/web/api/git-hosts")
        ok = _finish(c, **{"state": state, "code": "c"})
        assert ok.headers["location"] == DONE
        assert creds.saved[0][2] == "gho_realseam9999" and creds.saved[0][4] == "oauth"
        assert oauth.check_state  # real module in use
        import hashlib, base64
        ch = base64.urlsafe_b64encode(hashlib.sha256(calls[0]["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        assert ch == q["code_challenge"][0]


def test_web_list_has_bitbucket_oauth_false(env):
    login(env.c)
    assert env.c.get(BASE).json() == [{"host": "github", "connected": False, "oauth": True},
                                      {"host": "bitbucket", "connected": False, "oauth": False}]


def test_web_put_bitbucket_with_email(env):
    login(env.c)
    r = env.c.put(BASE + "/bitbucket", json={"token": "ATATTgood9012", "email": "atl@x.io"}, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["works"] is True
    assert "ATATTgood9012" not in r.text
    assert env.creds.saved == [(env.ada, "bitbucket", "ATATTgood9012", "atl@x.io", "pat")]


def test_web_put_bitbucket_without_email_passes_none(env):
    login(env.c)
    env.c.put(BASE + "/bitbucket", json={"token": "ATATTgood9012"}, headers=ORIGIN)
    assert env.creds.saved[0][3] is None


def test_web_put_github_ignores_body_email(env):
    login(env.c)
    env.c.put(BASE + "/github", json={"token": "ghp_good1234", "email": "evil@x.io"}, headers=ORIGIN)
    assert env.creds.saved[0][3] == "ada@example.com"


def test_connect_bitbucket_404(env):
    login(env.c)
    assert env.c.get(BASE + "/bitbucket/connect").status_code == 404


def test_callback_bitbucket_404(env):
    login(env.c)
    assert env.c.get(BASE + "/bitbucket/callback?code=x&state=y").status_code == 404


SECRET = "ghp_" + "S3cretTok3n9999"


@pytest.mark.parametrize("raw", [json.dumps(SECRET), json.dumps([SECRET]), json.dumps([{"token": SECRET}]),
                                 '{"token": "' + SECRET + '"', SECRET, json.dumps(5), "null"])
def test_put_non_object_body_never_echoes_token(env, raw):
    login(env.c)
    r = env.c.put(BASE + "/github", content=raw, headers={**ORIGIN, "content-type": "application/json"})
    assert r.status_code == 422
    assert SECRET not in r.text and "S3cret" not in r.text
    assert env.creds.saved == []


def test_put_non_object_body_still_origin_checked(env):
    login(env.c)
    r = env.c.put(BASE + "/github", content=json.dumps(SECRET), headers={"content-type": "application/json"})
    assert r.status_code == 403 and SECRET not in r.text


@pytest.mark.parametrize("why", ["cannot reach api.github.com", "This token can read acme/web but not push"])
def test_callback_refusal_reason_reaches_the_settings_page(env, monkeypatch, why):
    def save(member, host, token, email=None, source="pat"):
        raise Rejected(f"{why} {token}")

    monkeypatch.setattr(env.creds, "save", save)
    login(env.c)
    state, _ = _connect(env)
    r = _finish(env.c, code="abc", state=state)
    assert r.headers["location"] == "/settings?tab=git-hosts&error=rejected"
    login(env.c, "bob")
    assert "error" not in env.c.get(BASE).json()[0]
    login(env.c)
    listed = env.c.get(BASE)
    assert listed.json()[0]["error"].startswith(why) and "gho_oauthtoken9999" not in listed.text
    assert "error" not in env.c.get(BASE).json()[0]
