"""The session cookie is `__Host-sid` on https and `sid` on http; plain `sid` migrates once, pre-cutover only."""
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, auth, members, webapi
from slcloud.config import Settings
from slcloud.store import Store
from slcloud.webapi.common import cookie_name

PW = "correct horse battery"
URL = "https://x.test"


def make(tmp_path, url):
    store = Store(str(tmp_path / "s.db"))
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url=url)
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings}))
    ws = auth.create_workspace(store, "acme")
    m = members.create_member(store, ws, "ada", "ada@example.com", "admin")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    return app, store, m


def signin(c, url):
    return c.post("/web/api/signin", json={"handle": "ada", "password": PW}, headers={"Origin": url})


def plain_session(store, member, sid, created):
    store.exec("INSERT INTO web_sessions(sid_hash, member, expires) VALUES(?,?,?)",
               (accounts._sha(sid), member, created + accounts.SESSION_TTL))


def test_cookie_name():
    assert cookie_name("https://x.test") == "__Host-sid"
    assert cookie_name("HTTPS://x.test") == "__Host-sid"
    assert cookie_name("http://x.test") == "sid"


def test_https_set_read_delete(tmp_path):
    app, *_ = make(tmp_path, URL)
    with TestClient(app, base_url=URL) as c:
        sc = signin(c, URL).headers["set-cookie"]
        assert sc.startswith("__Host-sid=") and "Secure" in sc and "Path=/" in sc
        assert "domain" not in sc.lower()
        assert c.get("/web/api/me").status_code == 200
        out = c.post("/web/api/signout", headers={"Origin": URL})
        assert any(h.startswith("__Host-sid=") and "Secure" in h and "Max-Age=0" in h
                   for h in out.headers.get_list("set-cookie"))
        assert c.get("/web/api/me").status_code == 401


def test_pre_cutover_plain_sid_is_swapped_once(tmp_path):
    app, store, m = make(tmp_path, URL)
    plain_session(store, m, "OLDSID", time.time() - 3600)
    with TestClient(app, base_url=URL) as c:
        c.cookies.set("sid", "OLDSID", domain="x.test")
        r = c.get("/web/api/me")
        assert r.status_code == 200
        heads = r.headers.get_list("set-cookie")
        assert any(h.startswith("__Host-sid=OLDSID") and "Secure" in h for h in heads)
        assert any(h.startswith("sid=") and "Max-Age=0" in h for h in heads)
        r2 = c.get("/web/api/me")
        assert r2.status_code == 200 and not r2.headers.get_list("set-cookie")


def test_pre_cutover_plain_sid_not_migrated_same_site(tmp_path):
    # A preview page (sibling host) can plant a plain `sid`; a navigation from it is Sec-Fetch-Site: same-site.
    app, store, m = make(tmp_path, URL)
    plain_session(store, m, "OLDSID", time.time() - 3600)
    with TestClient(app, base_url=URL) as c:
        c.cookies.set("sid", "OLDSID", domain="x.test")
        for site in ("same-site", "cross-site"):
            r = c.get("/web/api/me", headers={"Sec-Fetch-Site": site})
            assert r.status_code == 401
            assert not any(h.startswith("__Host-sid=") for h in r.headers.get_list("set-cookie"))


def test_pre_cutover_plain_sid_migrated_same_origin(tmp_path):
    app, store, m = make(tmp_path, URL)
    plain_session(store, m, "OLDSID", time.time() - 3600)
    with TestClient(app, base_url=URL) as c:
        c.cookies.set("sid", "OLDSID", domain="x.test")
        r = c.get("/web/api/me", headers={"Sec-Fetch-Site": "same-origin"})
        assert r.status_code == 200
        assert any(h.startswith("__Host-sid=OLDSID") for h in r.headers.get_list("set-cookie"))


def test_post_cutover_plain_sid_ignored(tmp_path):
    app, store, m = make(tmp_path, URL)
    with TestClient(app, base_url=URL) as c:
        c.cookies.set("sid", "NOPE", domain="x.test")
        assert c.get("/web/api/me").status_code == 401  # stamps the cutover
        plain_session(store, m, "PLANTED", time.time() + 5)
        c.cookies.set("sid", "PLANTED", domain="x.test")
        assert c.get("/web/api/me").status_code == 401


def test_http_unchanged(tmp_path):
    u = "http://x.test"
    app, *_ = make(tmp_path, u)
    with TestClient(app, base_url=u) as c:
        r = signin(c, u)
        assert r.headers["set-cookie"].startswith("sid=") and "Secure" not in r.headers["set-cookie"]
        assert c.get("/web/api/me").status_code == 200
        out = c.post("/web/api/signout", headers={"Origin": u})
        assert out.headers["set-cookie"].startswith("sid=")


def test_no_settings_behaves_as_plain_sid(tmp_path):
    app, store, m = make(tmp_path, URL)
    app2 = FastAPI()
    app2.include_router(webapi.make_router({"store": store}))
    c = TestClient(app2)
    sid = "legacy-sid"
    plain_session(store, m, sid, time.time())
    c.cookies.set("sid", sid)
    r = c.get("/web/api/me")
    assert r.status_code != 500
    assert "__Host-sid" not in r.headers.get("set-cookie", "")
