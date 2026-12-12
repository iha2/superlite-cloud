"""Sign-in, register and sign-out through /web/api JSON, plus the session principal."""
import threading
import time

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from slcloud import accounts, auth, members, webapi, webauth
from slcloud.config import Settings
from slcloud.store import Store
from slcloud.webapi import account as account_routes

OK = "https://cloud.example.com"
PW = "correct horse battery"


def settings(url=OK, tmp="/tmp"):
    return Settings(data_dir=tmp, db_path=f"{tmp}/x.db", work_dir=tmp, master_key="k", public_url=url)


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    ws = auth.create_workspace(store, "acme")
    pat = members.create_member(store, ws, "pat", "pat@example.com", "member")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), pat))
    return store, ws, pat


def client(store, url=OK):
    s = settings(url)
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": s}))
    return TestClient(app, base_url=url, follow_redirects=False), s


def post(c, path, body, origin=OK):
    return c.post(f"/web/api{path}", json=body, headers={"Origin": origin} if origin else {})


def test_cookie_flags(env):
    c, _ = client(env[0])
    r = post(c, "/signin", {"handle": "pat", "password": PW})
    assert r.status_code == 200
    sc = r.headers["set-cookie"]
    assert "sid=" in sc and "HttpOnly" in sc and "samesite=strict" in sc.lower()
    assert "Max-Age=43200" in sc and "Secure" in sc and "Path=/" in sc
    assert r.headers["cache-control"] == "no-store"
    c2, _ = client(env[0], url="http://localhost:8787")
    sc2 = post(c2, "/signin", {"handle": "pat", "password": PW}, "http://localhost:8787").headers["set-cookie"]
    assert "Secure" not in sc2 and "HttpOnly" in sc2


def test_origin_mismatch(env, monkeypatch):
    calls = []
    monkeypatch.setattr(account_routes.accounts, "sign_in", lambda *a: calls.append(a))
    c, _ = client(env[0])
    for origin in ("https://evil.example", None):
        r = post(c, "/signin", {"handle": "pat", "password": PW}, origin)
        assert r.status_code == 403 and "error" in r.json() and "set-cookie" not in r.headers
    assert post(c, "/register", {"code": "x", "password": PW}, "https://evil.example").status_code == 403
    assert post(c, "/signout", {}, None).status_code == 403
    assert calls == []


def test_same_error_bad_handle_and_password(env):
    c, _ = client(env[0])
    a = post(c, "/signin", {"handle": "ghost", "password": "x"})
    b = post(c, "/signin", {"handle": "pat", "password": "x"})
    assert a.status_code == b.status_code == 401 and a.text == b.text
    assert "set-cookie" not in a.headers and "set-cookie" not in b.headers


def test_lockout_after_five_misses(env):
    c, _ = client(env[0])
    for _ in range(5):
        assert post(c, "/signin", {"handle": "pat", "password": "wrong password!!"}).status_code == 401
    r = post(c, "/signin", {"handle": "pat", "password": PW})
    assert r.status_code == 401 and "set-cookie" not in r.headers


def test_invite_info_is_json_not_html(env):
    store, ws, pat = env
    code = accounts.create_invite(store, pat, time.time())
    c, _ = client(store)
    r = c.get(f"/web/api/invites/{code}")
    assert r.status_code == 200 and r.json() == {"handle": "pat", "email": "pat@example.com"}
    assert r.headers["content-type"].startswith("application/json")
    xss = members.create_member(store, ws, "x-ss", "a&b@example.com", "member")
    body = c.get(f"/web/api/invites/{accounts.create_invite(store, xss, time.time())}").json()
    assert body["email"] == "a&b@example.com"  # data is returned verbatim: the web app escapes on render
    assert c.get("/web/api/invites/nope").status_code == 404


def test_register_post(env):
    store, ws, pat = env
    code = accounts.create_invite(store, pat, time.time())
    c, _ = client(store)
    r = post(c, "/register", {"code": code, "password": PW})
    assert r.status_code == 200 and "sid=" in r.headers["set-cookie"]
    code = accounts.create_invite(store, pat, time.time())
    short = post(c, "/register", {"code": code, "password": "short"})
    assert short.status_code == 400 and "12 characters" in short.json()["error"]
    assert post(c, "/register", {"code": code, "password": "p" * 12}, None).status_code == 403


def test_no_cookie_none(env):
    store, *_ = env

    class Fake:
        calls = []

        def session_member(self, store, sid, now):
            self.calls.append(sid)
            return "m_found" if sid == "SID123" else None

    store.exec("INSERT INTO members(id,workspace,handle,email,role,locked) "
               "VALUES('m_found','w_ab12','pat2','p@example.com','member',0)")
    fake = Fake()
    who = webauth.session_principal(store, settings(), accounts=fake)
    app = FastAPI()

    @app.get("/me")
    def me(request: Request):
        p = who(request)
        return None if p is None else {"w": p.workspace, "role": p.role, "m": p.member, "h": p.handle}

    c = TestClient(app)
    assert c.get("/me").json() is None
    assert fake.calls == []
    c.cookies.set("sid", "bad")
    assert c.get("/me").json() is None
    c.cookies.set("sid", "SID123")
    assert c.get("/me").json() == {"w": "w_ab12", "role": "member", "m": "m_found", "h": "pat2"}
    store.exec("UPDATE members SET locked=1")
    assert c.get("/me").json() is None


def test_signout_clears(env):
    store, *_ = env
    c, _ = client(store)
    assert post(c, "/signin", {"handle": "pat", "password": PW}).status_code == 200
    assert c.get("/web/api/me").status_code == 200
    sid = c.cookies.get("sid")
    r = post(c, "/signout", {})
    assert r.status_code == 200
    sc = r.headers["set-cookie"]
    assert "sid=" in sc and ("Max-Age=0" in sc or "expires" in sc.lower())
    c.cookies.clear()
    c.cookies.set("sid", sid)  # replaying the old cookie: the server side session is gone
    assert c.get("/web/api/me").status_code == 401
    assert post(c, "/signout", {}, None).status_code == 403


def test_scrypt_work_runs_off_the_event_loop(env, monkeypatch):
    store, ws, pat = env
    seen = {}
    real_in, real_redeem = accounts.sign_in, accounts.redeem

    def sign_in(*a):
        seen["in"] = threading.current_thread()
        return real_in(*a)

    def redeem(*a):
        seen["redeem"] = threading.current_thread()
        return real_redeem(*a)

    monkeypatch.setattr(account_routes.accounts, "sign_in", sign_in)
    monkeypatch.setattr(account_routes.accounts, "redeem", redeem)
    c, _ = client(store)
    assert post(c, "/signin", {"handle": "pat", "password": PW}).status_code == 200
    code = accounts.create_invite(store, pat, time.time())
    assert post(c, "/register", {"code": code, "password": PW}).status_code == 200
    assert seen["in"] is not threading.main_thread() and seen["redeem"] is not threading.main_thread()
