"""The cookie JSON account routes: sign-in, lockout, origin, members, invites and tokens."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, auth, members, webapi
from slcloud.config import Settings
from slcloud.store import Store

ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings}))
    ws = auth.create_workspace(store, "acme")
    admin = members.create_member(store, ws, "ada", "ada@example.com", "admin")
    bob = members.create_member(store, ws, "bob", "bob@example.com", "member")
    for m in (admin, bob):
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    with TestClient(app, base_url="http://testserver") as c:
        yield c, store, ws, admin, bob


def login(c, handle="ada", pw=PW):
    return c.post("/web/api/signin", json={"handle": handle, "password": pw}, headers=ORIGIN)


def as_user(env, handle):
    c = env[0]
    assert login(c, handle).status_code == 200
    return c


def test_signin_json_lockout(env):
    c, *_ = env
    for _ in range(5):
        assert login(c, "bob", "wrong password!!").status_code == 401
    r = login(c, "bob")
    assert r.status_code == 401 and r.json() == {"error": "wrong handle or password"}
    r = login(c, "ada")
    assert r.status_code == 200
    cookie = r.headers["set-cookie"].lower()
    assert "sid=" in cookie and "httponly" in cookie and "samesite=strict" in cookie
    me = c.get("/web/api/me").json()
    assert me["handle"] == "ada" and me["role"] == "admin" and me["workspace"] == "acme"
    assert me["operator"] is False


def test_origin_required(env):
    c, *_ = env
    assert c.post("/web/api/signin", json={"handle": "ada", "password": PW}).status_code == 403
    r = c.post("/web/api/signin", json={"handle": "ada", "password": PW}, headers={"Origin": "http://evil.test"})
    assert r.status_code == 403 and "error" in r.json()
    assert login(c).status_code == 200
    assert c.post("/web/api/tokens", json={"name": "x"}).status_code == 403
    assert c.delete("/web/api/members/m_x").status_code == 403


def test_bearer_cannot_open(env):
    c, store, ws, admin, _ = env
    tok = auth.create_token(store, ws, "admin", admin, "t")
    r = c.get("/web/api/me", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 401 and r.json() == {"error": "unauthorized"}
    assert c.get("/web/api/members", headers={"Authorization": f"Bearer {tok}"}).status_code == 401


def test_member_forbidden_on_admin_routes(env):
    c = as_user(env, "bob")
    assert c.get("/web/api/members").status_code == 403
    assert c.get("/web/api/invites").status_code == 403
    assert c.post("/web/api/invites", json={"member": "x"}, headers=ORIGIN).status_code == 403


def test_remove_member_moves_runs(env):
    c, store, ws, admin, bob = env
    store.exec("INSERT INTO tasks(id,workspace,status,owner,name) VALUES('t1',?,'done',?,'n')", (ws, bob))
    t = auth.create_token(store, ws, "member", bob, "k")
    c = as_user(env, "ada")
    assert c.delete(f"/web/api/members/{bob}", headers=ORIGIN).status_code == 200
    row = store.query("SELECT owner, started_by FROM tasks WHERE id='t1'")[0]
    assert row == {"owner": admin, "started_by": bob}
    assert auth.check_token(store, t) is None
    assert login(c, "bob").status_code == 401
    listed = {m["id"]: m for m in c.get("/web/api/members").json()}
    assert listed[bob]["removed"] is True
    assert c.post(f"/web/api/members/{bob}/unlock", headers=ORIGIN).status_code == 404


def test_remove_self_and_last_admin_409(env):
    c, store, ws, admin, bob = env
    c = as_user(env, "ada")
    r = c.delete(f"/web/api/members/{admin}", headers=ORIGIN)
    assert r.status_code == 409 and "yourself" in r.json()["error"]
    with pytest.raises(PermissionError, match="last admin"):  # the guard itself, actor not an admin
        members.remove(store, admin, bob)
    assert store.query("SELECT removed FROM members WHERE id=?", (admin,))[0]["removed"] == 0
    r = c.put(f"/web/api/members/{admin}/role", json={"role": "member"}, headers=ORIGIN)
    assert r.status_code == 409


def test_lock_unlock(env):
    c, store, ws, admin, bob = env
    c = as_user(env, "ada")
    assert c.post(f"/web/api/members/{bob}/lock", headers=ORIGIN).status_code == 200
    assert login(c, "bob").status_code == 401
    assert c.post(f"/web/api/members/{admin}/lock", headers=ORIGIN).status_code == 409
    assert c.post(f"/web/api/members/{bob}/unlock", headers=ORIGIN).status_code == 200
    row = store.query("SELECT locked FROM members WHERE id=?", (bob,))[0]
    assert row["locked"] == 0
    # the password was cleared by lock: a new invite is needed to sign in again
    assert login(c, "bob").status_code == 401


def test_unlock(env):
    c, store, ws, admin, bob = env
    members.lock(store, bob)
    c = as_user(env, "ada")
    assert {m["id"]: m["locked"] for m in c.get("/web/api/members").json()}[bob] is True
    assert c.post(f"/web/api/members/{bob}/unlock", headers=ORIGIN).status_code == 200
    assert {m["id"]: m["locked"] for m in c.get("/web/api/members").json()}[bob] is False
    assert c.post("/web/api/members/m_nope/unlock", headers=ORIGIN).status_code == 404


def test_cancel_invite_blocks_register(env):
    c, store, ws, admin, bob = env
    c = as_user(env, "ada")
    r = c.post("/web/api/invites", json={"member": "cy"}, headers=ORIGIN)
    code = r.json()["code"]
    assert r.json()["url"] == f"/register?code={code}"
    assert c.get(f"/web/api/invites/{code}").json() == {"handle": "cy", "email": ""}
    listed = c.get("/web/api/invites").json()
    assert [i["handle"] for i in listed] == ["cy"] and code not in str(listed)
    assert c.delete(f"/web/api/invites/{code}", headers=ORIGIN).status_code == 200
    assert c.get(f"/web/api/invites/{code}").status_code == 404
    r = c.post("/web/api/register", json={"code": code, "password": PW}, headers=ORIGIN)
    assert r.status_code == 404
    assert c.delete(f"/web/api/invites/{code}", headers=ORIGIN).status_code == 404
    # cancel by the listed hash also works
    code2 = c.post("/web/api/invites", json={"member": "cy"}, headers=ORIGIN).json()["code"]
    h = c.get("/web/api/invites").json()[0]["code"]
    assert c.delete(f"/web/api/invites/{h}", headers=ORIGIN).status_code == 200
    assert c.get(f"/web/api/invites/{code2}").status_code == 404


def test_register_flow(env):
    c, *_ = env
    c = as_user(env, "ada")
    code = c.post("/web/api/invites", json={"member": "dee"}, headers=ORIGIN).json()["code"]
    c.cookies.clear()
    assert c.post("/web/api/register", json={"code": code, "password": "short"}, headers=ORIGIN).status_code == 400
    r = c.post("/web/api/register", json={"code": code, "password": PW}, headers=ORIGIN)
    assert r.status_code == 200 and "httponly" in r.headers["set-cookie"].lower()
    assert c.get("/web/api/me").json()["handle"] == "dee"
    assert c.post("/web/api/register", json={"code": code, "password": PW}, headers=ORIGIN).status_code == 404


def test_token_shown_once(env):
    c, store, ws, admin, bob = env
    c = as_user(env, "ada")
    assert c.post("/web/api/tokens", json={"name": " "}, headers=ORIGIN).status_code == 400
    r = c.post("/web/api/tokens", json={"name": "laptop"}, headers=ORIGIN).json()
    tok = r["token"]
    assert tok.startswith("slc_") and f"SUPERLITE_CLOUD_TOKEN={tok}" in r["env"]
    listed = c.get("/web/api/tokens")
    assert tok not in listed.text and listed.json()[0]["name"] == "laptop"
    assert auth.check_token(store, tok) is not None
    tid = listed.json()[0]["id"]
    other = auth.create_token(store, ws, "member", bob, "b")
    bob_id = auth.list_tokens(store, bob)[0]["id"]
    assert c.post(f"/web/api/tokens/{bob_id}/revoke", headers=ORIGIN).status_code == 404  # not yours
    assert auth.check_token(store, other) is not None
    assert c.post(f"/web/api/tokens/{tid}/revoke", headers=ORIGIN).status_code == 200
    assert auth.check_token(store, tok) is None


def test_signout_and_role(env):
    c, store, ws, admin, bob = env
    c = as_user(env, "ada")
    assert c.put(f"/web/api/members/{bob}/role", json={"role": "admin"}, headers=ORIGIN).status_code == 200
    assert store.query("SELECT role FROM members WHERE id=?", (bob,))[0]["role"] == "admin"
    assert c.put(f"/web/api/members/{bob}/role", json={"role": "root"}, headers=ORIGIN).status_code == 400
    assert c.post("/web/api/signout", headers=ORIGIN).status_code == 200
    assert c.get("/web/api/me").status_code == 401


def test_set_email_admin_own_only(env):
    c, store, ws, admin, bob = env
    as_user(env, "ada")
    r = c.put("/web/api/me/email", json={"email": "Ada.New@Example.com", "member": bob}, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["email"] == "ada.new@example.com" and r.json()["handle"] == "ada"
    assert c.get("/web/api/me").json()["email"] == "ada.new@example.com"
    mails = {m["handle"]: m["email"] for m in store.query("SELECT handle, email FROM members")}
    assert mails == {"ada": "ada.new@example.com", "bob": "bob@example.com"}
    rows = store.query("SELECT actor, action, target, detail FROM audit WHERE action='member.email'")
    assert len(rows) == 1 and rows[0]["actor"] == admin
    assert "example.com" not in "".join(str(v) for v in rows[0].values())
    c.post("/web/api/signout", json={}, headers=ORIGIN)
    assert c.put("/web/api/me/email", json={"email": "x@example.com"}, headers=ORIGIN).status_code == 401


def test_member_cannot_set_email(env):
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    r = c.put("/web/api/me/email", json={"email": "ada.fake@example.com"}, headers=ORIGIN)
    assert r.status_code == 403 and "admin" in r.json()["error"]
    assert c.get("/web/api/me").json()["email"] == "bob@example.com"
    assert store.query("SELECT email FROM members WHERE id=?", (bob,))[0]["email"] == "bob@example.com"
    assert not store.query("SELECT 1 FROM audit WHERE action='member.email'")


@pytest.mark.parametrize("bad", ["", "no-at", "a@b@c.com", "a b@c.com", "a\n@c.com", "a\x00@c.com", "@c.com",
                                 "a@", "a" * 250 + "@c.com", "bob@example.com"])
def test_set_email_rejects_bad(env, bad):
    c, store, ws, admin, bob = env
    as_user(env, "ada")
    r = c.put("/web/api/me/email", json={"email": bad}, headers=ORIGIN)
    assert r.status_code == 400 and r.json()["error"]
    assert c.get("/web/api/me").json()["email"] == "ada@example.com"
    assert c.put("/web/api/me/email", json={"email": 5}, headers=ORIGIN).status_code == 400


def test_set_email_needs_origin(env):
    c, *_ = env
    as_user(env, "ada")
    assert c.put("/web/api/me/email", json={"email": "new@example.com"}).status_code == 403
    r = c.put("/web/api/me/email", json={"email": "new@example.com"}, headers={"Origin": "http://evil.test"})
    assert r.status_code == 403
    assert c.get("/web/api/me").json()["email"] == "ada@example.com"
