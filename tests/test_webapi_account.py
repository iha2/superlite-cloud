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


def _sessions(store, member):
    return store.query("SELECT sid_hash FROM web_sessions WHERE member=?", (member,))


def test_signin_revokes_the_session_the_browser_had(env):
    c, store, ws, admin, bob = env
    assert login(c, "ada").status_code == 200
    assert len(_sessions(store, admin)) == 1
    assert login(c, "bob").status_code == 200  # same browser, still carrying ada's cookie
    assert _sessions(store, admin) == [] and len(_sessions(store, bob)) == 1
    assert c.get("/web/api/me").json()["handle"] == "bob"


def test_fresh_signin_keeps_other_sessions(env):
    c, store, ws, admin, bob = env
    assert login(c, "ada").status_code == 200
    c.cookies.clear()
    assert login(c, "ada").status_code == 200  # another browser: no prior cookie
    assert len(_sessions(store, admin)) == 2


def test_failed_signin_keeps_the_current_session(env):
    c, store, ws, admin, bob = env
    assert login(c, "ada").status_code == 200
    assert login(c, "bob", "wrong password!!").status_code == 401
    assert len(_sessions(store, admin)) == 1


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


def test_invite_with_email_member_can_submit(env):
    c, store, ws, admin, bob = env
    c = as_user(env, "ada")
    r = c.post("/web/api/invites", json={"member": "dee", "email": "Dee@Example.com"}, headers=ORIGIN)
    assert r.status_code == 200
    assert c.get(f"/web/api/invites/{r.json()['code']}").json() == {"handle": "dee", "email": "dee@example.com"}
    row = store.query("SELECT id, email FROM members WHERE handle='dee'")[0]
    assert row["email"] == "dee@example.com"
    members.require_email(store, ws, row["id"])  # what a run submission checks
    # without an email the member still cannot submit
    assert c.post("/web/api/invites", json={"member": "eve"}, headers=ORIGIN).status_code == 200
    eve = store.query("SELECT id FROM members WHERE handle='eve'")[0]["id"]
    with pytest.raises(Exception, match="email"):
        members.require_email(store, ws, eve)
    # a re-invite with an email sets it on the existing member
    assert c.post("/web/api/invites", json={"member": "eve", "email": "eve@example.com"}, headers=ORIGIN).status_code == 200
    members.require_email(store, ws, eve)
    assert not any("example.com" in str(v) for a in store.query("SELECT * FROM audit") for v in dict(a).values())


@pytest.mark.parametrize("bad", ["no-at", "a b@c.com", "a@", 5, "bob@example.com"])
def test_invite_rejects_bad_or_taken_email(env, bad):
    c, store, ws, admin, bob = env
    c = as_user(env, "ada")
    assert c.post("/web/api/invites", json={"member": "fay", "email": bad}, headers=ORIGIN).status_code == 400
    assert not store.query("SELECT 1 FROM members WHERE handle='fay'")  # nothing created
    assert not store.query("SELECT 1 FROM invites")


def test_admin_sets_member_email(env):
    c, store, ws, admin, bob = env
    c = as_user(env, "ada")
    r = c.put(f"/web/api/members/{bob}/email", json={"email": "Bob.New@Example.com"}, headers=ORIGIN)
    assert r.status_code == 200
    assert store.query("SELECT email FROM members WHERE id=?", (bob,))[0]["email"] == "bob.new@example.com"
    assert {m["id"]: m["email"] for m in c.get("/web/api/members").json()}[bob] == "bob.new@example.com"
    rows = store.query("SELECT actor, target, detail FROM audit WHERE action='member.email'")
    assert len(rows) == 1 and rows[0]["actor"] == admin and rows[0]["target"] == bob
    assert "example.com" not in "".join(str(v) for v in rows[0].values())
    for bad in ("", "nope", "ada@example.com", 5):  # invalid, then another member's address
        assert c.put(f"/web/api/members/{bob}/email", json={"email": bad}, headers=ORIGIN).status_code == 400
    assert c.put(f"/web/api/members/{bob}/email", json={"email": "x@example.com"}).status_code == 403  # origin
    assert store.query("SELECT email FROM members WHERE id=?", (bob,))[0]["email"] == "bob.new@example.com"


def test_member_cannot_set_other_email(env):
    c, store, ws, admin, bob = env
    c = as_user(env, "bob")
    r = c.put(f"/web/api/members/{admin}/email", json={"email": "evil@example.com"}, headers=ORIGIN)
    assert r.status_code == 403
    assert store.query("SELECT email FROM members WHERE id=?", (admin,))[0]["email"] == "ada@example.com"
    c.post("/web/api/signout", json={}, headers=ORIGIN)
    assert c.put(f"/web/api/members/{bob}/email", json={"email": "x@example.com"}, headers=ORIGIN).status_code == 401


def test_set_member_email_other_workspace_and_operator(env):
    c, store, ws, admin, bob = env
    ws2 = auth.create_workspace(store, "other")
    zed = members.create_member(store, ws2, "zed", "zed@example.com", "member")
    cy = members.create_member(store, ws, "cy", "cy@example.com", "admin")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), cy))
    from slcloud import operator
    operator.bootstrap(store, cy)
    c = as_user(env, "ada")
    assert c.put(f"/web/api/members/{zed}/email", json={"email": "z2@example.com"}, headers=ORIGIN).status_code == 404
    assert c.put("/web/api/members/m_nope/email", json={"email": "z2@example.com"}, headers=ORIGIN).status_code == 404
    assert store.query("SELECT email FROM members WHERE id=?", (zed,))[0]["email"] == "zed@example.com"
    # a plain admin cannot touch an operator, directly or through an invite
    assert c.put(f"/web/api/members/{cy}/email", json={"email": "c2@example.com"}, headers=ORIGIN).status_code == 403
    assert c.post("/web/api/invites", json={"member": "cy", "email": "c2@example.com"}, headers=ORIGIN).status_code == 403
    assert store.query("SELECT email FROM members WHERE id=?", (cy,))[0]["email"] == "cy@example.com"
    # an operator may
    c = as_user(env, "cy")
    assert c.put(f"/web/api/members/{bob}/email", json={"email": "b2@example.com"}, headers=ORIGIN).status_code == 200


# --- change password (POST /web/api/me/password) ---

NEW = "a brand new passphrase"


def change(c, current=PW, new=NEW, confirm=None, headers=ORIGIN):
    return c.post("/web/api/me/password",
                  json={"current": current, "password": new, "confirm": new if confirm is None else confirm},
                  headers=headers)


def _other_browser(app_client, handle, pw=PW):
    """Sign in from a second browser: a fresh client on the same app, returns it."""
    other = TestClient(app_client.app, base_url="http://testserver")
    assert login(other, handle, pw).status_code == 200
    return other


def test_member_changes_password_and_other_sessions_end(env, caplog):
    c, store, ws, admin, bob = env
    other = _other_browser(c, "bob")
    as_user(env, "bob")
    assert len(_sessions(store, bob)) == 2
    caplog.set_level("DEBUG")
    r = change(c)
    assert r.status_code == 200 and r.json() == {}
    assert r.headers["cache-control"] == "no-store"
    assert PW not in r.text and NEW not in r.text
    assert PW not in caplog.text and NEW not in caplog.text
    assert len(_sessions(store, bob)) == 1
    assert c.get("/web/api/me").json()["handle"] == "bob"  # this session stays
    assert other.get("/web/api/me").status_code == 401  # the other one is signed out
    c.cookies.clear()
    assert login(c, "bob", PW).status_code == 401
    assert login(c, "bob", NEW).status_code == 200
    rows = store.query("SELECT action, target, detail FROM audit WHERE action='member.password'")
    assert rows == [{"action": "member.password", "target": bob, "detail": ""}]
    stored = store.query("SELECT password FROM members WHERE id=?", (bob,))[0]["password"]
    assert stored.startswith("scrypt$") and NEW not in stored


def test_change_password_keeps_other_members_sessions(env):
    c, store, ws, admin, bob = env
    _other_browser(c, "ada")
    as_user(env, "bob")
    assert change(c).status_code == 200
    assert len(_sessions(store, admin)) == 1


def test_change_password_wrong_current(env):
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    r = change(c, current="not my password!")
    assert r.status_code == 403 and r.json() == {"error": "current password is wrong"}
    assert "not my password!" not in r.text
    assert accounts.verify(PW, store.query("SELECT password FROM members WHERE id=?", (bob,))[0]["password"])
    assert c.get("/web/api/me").status_code == 200  # a wrong try does not sign you out


@pytest.mark.parametrize("body,msg", [
    ({"current": PW, "password": "short", "confirm": "short"}, "password must be at least 12 characters"),
    ({"current": PW, "password": NEW, "confirm": NEW + "x"}, "the new passwords don't match"),
    ({"current": "", "password": NEW, "confirm": NEW}, "enter your current password"),
    ({"current": PW, "password": 123456789012345, "confirm": 123456789012345},
     "password must be at least 12 characters"),
])
def test_change_password_validation(env, body, msg):
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    r = c.post("/web/api/me/password", json=body, headers=ORIGIN)
    assert r.status_code == 400 and r.json() == {"error": msg}
    assert store.query("SELECT * FROM sign_in_misses") == []  # validation never counts as a wrong try


def test_change_password_needs_session_and_origin(env):
    c, *_ = env
    assert change(c).status_code == 401
    as_user(env, "bob")
    assert change(c, headers={"Origin": "https://evil.example"}).status_code == 403
    assert change(c, headers={}).status_code == 403


def test_change_password_lockout_like_signin(env):
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    for _ in range(accounts.MAX_MISSES):
        assert change(c, current="wrong password!!").status_code == 403
    r = change(c)  # even the right password waits
    assert r.status_code == 429 and "try again" in r.json()["error"]
    other = TestClient(c.app, base_url="http://testserver")
    assert login(other, "bob").status_code == 401  # sign-in shares the same limit
    assert accounts.verify(PW, store.query("SELECT password FROM members WHERE id=?", (bob,))[0]["password"])
    store.exec("UPDATE sign_in_misses SET until=0")  # the wait is over
    assert change(c).status_code == 200
    assert store.query("SELECT * FROM sign_in_misses") == []


def test_signin_misses_count_toward_change_password(env):
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    other = TestClient(c.app, base_url="http://testserver")
    for _ in range(accounts.MAX_MISSES):
        assert login(other, "bob", "wrong password!!").status_code == 401
    assert change(c).status_code == 429


def test_accounts_change_password_unit(tmp_path):
    from slcloud.store import Store as S
    store = S(str(tmp_path / "u.db"))
    ws = auth.create_workspace(store, "acme")
    m = members.create_member(store, ws, "cy", "cy@example.com", "member")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    mine = accounts.sign_in(store, "cy", PW, 1000.0)
    other = accounts.sign_in(store, "cy", PW, 1000.0)
    with pytest.raises(ValueError):
        accounts.change_password(store, m, PW, "short", mine, 1000.0)
    assert accounts.change_password(store, m, "nope nope nope", NEW, mine, 1000.0) == ("wrong", None)
    outcome, sid = accounts.change_password(store, m, PW, NEW, mine, 1000.0)
    assert outcome == "ok" and sid and sid not in (mine, other)
    assert accounts.session_member(store, sid, 1001.0) == m
    assert accounts.session_member(store, mine, 1001.0) is None  # rotated: a copy of the old cookie dies
    assert accounts.session_member(store, other, 1001.0) is None
    store.exec("UPDATE members SET locked=1 WHERE id=?", (m,))
    assert accounts.change_password(store, m, NEW, PW + "!", sid, 1002.0) == ("stale", None)
    assert accounts.change_password(store, m, "wrong wrong wrong", PW + "!", sid, 1002.0) == ("stale", None)
    assert store.query("SELECT * FROM sign_in_misses") == []  # a locked member's tries are not counted here


def test_copied_cookie_dies_but_this_browser_stays(env):
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    copy = TestClient(c.app, base_url="http://testserver")
    copy.cookies.set("sid", c.cookies.get("sid"))
    assert copy.get("/web/api/me").status_code == 200
    r = change(c)
    assert r.status_code == 200 and "sid=" in r.headers["set-cookie"].lower()
    assert copy.get("/web/api/me").status_code == 401
    assert c.get("/web/api/me").json()["handle"] == "bob"
    assert len(_sessions(store, bob)) == 1


def test_right_password_in_a_race_is_not_a_miss(env, monkeypatch):
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    real = accounts.verify

    def verify_then_race(pw, stored):  # another tab changes the password while this scrypt runs
        out = real(pw, stored)
        store.exec("UPDATE members SET password=? WHERE id=?", ("scrypt$changed", bob))
        return out

    monkeypatch.setattr(accounts, "verify", verify_then_race)
    r = change(c)
    assert r.status_code == 409 and "changed meanwhile" in r.json()["error"]
    assert store.query("SELECT * FROM sign_in_misses") == []


def test_change_password_ends_previews_of_other_sessions(env):
    from slcloud import previews
    c, store, ws, admin, bob = env
    other = _other_browser(c, "bob")
    old = accounts._sha(other.cookies.get("sid"))
    key = previews.preview_key("k")
    ref = previews.session_ref(key, old)
    import time as _t
    assert previews.session_live(store, key, bob, ref, _t.time())
    as_user(env, "bob")
    assert change(c).status_code == 200
    assert not previews.session_live(store, key, bob, ref, _t.time())


def test_https_legacy_plain_sid_is_rotated_into_host_cookie(tmp_path):
    store = Store(str(tmp_path / "h.db"))
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "h.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="https://testserver")
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings}))
    ws = auth.create_workspace(store, "acme")
    bob = members.create_member(store, ws, "bob", "bob@example.com", "member")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), bob))
    import time as _t
    legacy = accounts.sign_in(store, "bob", PW, _t.time() - 100)  # made before the cutover
    store.exec("INSERT INTO meta(k, v) VALUES(?, ?)", ("host_cookie_cutover", str(_t.time() - 50)))
    with TestClient(app, base_url="https://testserver") as c:
        c.cookies.set("sid", legacy)
        assert c.get("/web/api/me").status_code == 200
        r = c.post("/web/api/me/password", json={"current": PW, "password": NEW, "confirm": NEW},
                   headers={"Origin": "https://testserver"})
        assert r.status_code == 200
        cookies = r.headers.get_list("set-cookie")
        host = [h for h in cookies if h.startswith("__Host-sid=")]
        assert len(host) == 1 and legacy not in host[0]
        assert any(h.startswith('sid=""') or h.startswith("sid=;") for h in cookies)  # plain sid cleared
        fresh = host[0].split(";", 1)[0].split("=", 1)[1]
        assert accounts.session_member(store, fresh, _t.time()) == bob
        assert accounts.session_member(store, legacy, _t.time()) is None


def test_change_password_revokes_unused_invites(env):
    """review: Copilot. An invite issued before the change must not reset the password afterwards."""
    import time as _t
    c, store, ws, admin, bob = env
    code = accounts.create_invite(store, bob, _t.time())
    as_user(env, "bob")
    assert change(c).status_code == 200
    assert accounts.invite_info(store, code, _t.time()) is None
    anon = TestClient(c.app, base_url="http://testserver")
    r = anon.post("/web/api/register", json={"code": code, "password": "attacker password 1"}, headers=ORIGIN)
    assert r.status_code == 404
    assert accounts.verify(NEW, store.query("SELECT password FROM members WHERE id=?", (bob,))[0]["password"])


def _during_verify(monkeypatch, action):
    real = accounts.verify

    def verify(pw, stored):
        out = real(pw, stored)
        action()
        return out

    monkeypatch.setattr(accounts, "verify", verify)


def test_signout_during_change_is_not_undone(env, monkeypatch):
    """review: Copilot. Signing out while scrypt runs must not be followed by a fresh session."""
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    _during_verify(monkeypatch, lambda: store.exec("DELETE FROM web_sessions WHERE member=?", (bob,)))
    r = change(c)
    assert r.status_code == 409 and "set-cookie" not in r.headers
    assert _sessions(store, bob) == []  # still signed out
    assert accounts.verify(PW, store.query("SELECT password FROM members WHERE id=?", (bob,))[0]["password"])
    assert store.query("SELECT * FROM sign_in_misses") == []


def test_second_change_after_rotation_is_not_a_miss(env, monkeypatch):
    """Two submits at once: the loser's session was rotated away, so it gets 409, not a counted 403."""
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    sid = c.cookies.get("sid")
    first = []

    def rotate_first():  # the other request commits while this one hashes
        if not first:
            first.append(None)  # set before the call: the nested change runs this hook too
            first[0] = accounts.change_password(store, bob, PW, NEW, sid, __import__("time").time())

    _during_verify(monkeypatch, rotate_first)
    r = change(c, new="third password 789")
    assert first[0][0] == "ok"
    assert r.status_code == 409
    assert store.query("SELECT * FROM sign_in_misses") == []
    assert accounts.verify(NEW, store.query("SELECT password FROM members WHERE id=?", (bob,))[0]["password"])


def test_locked_during_change_is_409_not_a_miss(env, monkeypatch):
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    _during_verify(monkeypatch, lambda: store.exec("UPDATE members SET locked=1 WHERE id=?", (bob,)))
    r = change(c)
    assert r.status_code in (401, 409)  # locked: the session is refused, or the change is stale
    assert store.query("SELECT * FROM sign_in_misses") == []
    assert accounts.verify(PW, store.query("SELECT password FROM members WHERE id=?", (bob,))[0]["password"])


def test_failed_write_rolls_back_everything(tmp_path, monkeypatch):
    from slcloud.store import Store as S
    store = S(str(tmp_path / "r.db"))
    ws = auth.create_workspace(store, "acme")
    m = members.create_member(store, ws, "cy", "cy@example.com", "member")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    import time as _t
    sid = accounts.sign_in(store, "cy", PW, _t.time())
    real = store._db

    class Boom:
        def __getattr__(self, name):
            return getattr(real, name)

        def execute(self, sql, *a):
            if sql.startswith("DELETE FROM invites"):
                raise RuntimeError("disk full")
            return real.execute(sql, *a)

    monkeypatch.setattr(store, "_db", Boom())
    with pytest.raises(RuntimeError):
        accounts.change_password(store, m, PW, NEW, sid, _t.time())
    monkeypatch.setattr(store, "_db", real)
    assert accounts.verify(PW, store.query("SELECT password FROM members WHERE id=?", (m,))[0]["password"])
    assert accounts.session_member(store, sid, _t.time()) == m


def test_lone_surrogate_new_password_is_400(env):
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    bad = "abcdefghijkl\ud800"
    import json as _json
    r = c.post("/web/api/me/password", content=_json.dumps({"current": PW, "password": bad, "confirm": bad}),
               headers={**ORIGIN, "Content-Type": "application/json"})
    assert r.status_code == 400 and r.json() == {"error": "the new password has characters that can't be used"}
    assert store.query("SELECT * FROM sign_in_misses") == []


def test_password_change_closes_other_sessions_streams(tmp_path, monkeypatch):
    """review: Copilot. The web event streams are bound to the session that opened them."""
    from fastapi.responses import JSONResponse
    from slcloud import stream
    store = Store(str(tmp_path / "st.db"))
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "st.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings, "engine": None}))
    ws = auth.create_workspace(store, "acme")
    bob = members.create_member(store, ws, "bob", "bob@example.com", "member")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), bob))
    seen = {}

    def capture(name):
        def fake(*a, session_ok=None, **k):
            seen[name] = session_ok
            return JSONResponse({})
        return fake

    monkeypatch.setattr(stream, "workspace_stream", capture("ws"))
    monkeypatch.setattr(stream, "run_stream", capture("run"))
    with TestClient(app, base_url="http://testserver") as other, TestClient(app, base_url="http://testserver") as c:
        assert login(other, "bob").status_code == 200
        assert other.get("/web/api/events").status_code == 200
        assert other.get("/web/api/run-events?ref=x").status_code == 200
        assert seen["ws"]() and seen["run"]()  # open while the session lives
        assert login(c, "bob").status_code == 200
        assert change(c).status_code == 200
        assert not seen["ws"]() and not seen["run"]()  # the other browser's streams now close


def test_audit_row_is_part_of_the_change(env, monkeypatch):
    """adversary F2: a failed audit write must not leave a changed password and no session to show for it."""
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    rows = lambda: store.query("SELECT workspace, target FROM audit WHERE action='member.password'")
    real = store._db

    class Boom:
        def __getattr__(self, name):
            return getattr(real, name)

        def execute(self, sql, *a):
            if sql.startswith("INSERT INTO audit"):
                raise RuntimeError("audit table full")
            return real.execute(sql, *a)

    monkeypatch.setattr(store, "_db", Boom())
    with pytest.raises(RuntimeError):
        change(c)
    monkeypatch.setattr(store, "_db", real)
    assert rows() == []
    assert accounts.verify(PW, store.query("SELECT password FROM members WHERE id=?", (bob,))[0]["password"])
    assert c.get("/web/api/me").status_code == 200  # nothing changed: still signed in on the same session
    assert change(c).status_code == 200
    assert rows() == [{"workspace": ws, "target": bob}]


def test_invite_redeemed_during_a_wrong_try_is_not_a_miss(env, monkeypatch):
    """review: Copilot. A password reset by invite while scrypt runs makes the check stale: 409, uncounted."""
    import time as _t
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    code = accounts.create_invite(store, bob, _t.time())
    _during_verify(monkeypatch, lambda: accounts.redeem(store, code, "reset by invite 1", _t.time()))
    r = change(c, current="not my password!")
    assert r.status_code == 409
    assert store.query("SELECT * FROM sign_in_misses") == []



@pytest.mark.parametrize("raw", ["{", "[]", "null", '"just a string"'])
def test_change_password_bad_body_is_400(env, raw):
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    r = c.post("/web/api/me/password", content=raw, headers={**ORIGIN, "Content-Type": "application/json"})
    assert r.status_code == 400 and r.json() == {"error": "invalid JSON body"}
    assert store.query("SELECT * FROM sign_in_misses") == []


def test_session_expiring_during_change_is_409(env, monkeypatch):
    """review: Copilot. Expiry is judged when the change commits, not when the request started."""
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    import time as _t

    def expire_soon():  # valid when the request started, expired by the time scrypt is done
        store.exec("UPDATE web_sessions SET expires=? WHERE member=?", (_t.time() + 0.05, bob))
        _t.sleep(0.2)

    _during_verify(monkeypatch, expire_soon)
    r = change(c)
    assert r.status_code == 409 and "set-cookie" not in r.headers
    assert accounts.verify(PW, store.query("SELECT password FROM members WHERE id=?", (bob,))[0]["password"])
    assert store.query("SELECT * FROM sign_in_misses") == []


def test_workspace_deleted_during_change_is_409(env, monkeypatch):
    """review: Copilot. A workspace soft-deleted while scrypt runs gets no password change."""
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    _during_verify(monkeypatch, lambda: store.exec("UPDATE workspaces SET deleted_at='2026-12-23T00:00:00Z' "
                                                  "WHERE id=?", (ws,)))
    r = change(c)
    assert r.status_code == 409
    assert accounts.verify(PW, store.query("SELECT password FROM members WHERE id=?", (bob,))[0]["password"])
    assert store.query("SELECT * FROM sign_in_misses") == []


def test_fresh_signin_during_change_keeps_its_cookie(env, monkeypatch):
    """review: Copilot. Signing in again in this browser while a change runs: the change goes stale and
    sets no cookie, so the new sign-in is not overwritten."""
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    old = c.cookies.get("sid")
    fresh = {}

    def sign_in_as_ada():  # what /signin does in this browser: revoke the old session, make a new one
        accounts.sign_out(store, old)
        fresh["sid"] = accounts._finish_sign_in(store, "ada", {"id": admin}, True, __import__("time").time())
        store._db.commit()  # _finish_sign_in leaves the commit to sign_in's transaction

    _during_verify(monkeypatch, sign_in_as_ada)
    r = change(c)
    assert r.status_code == 409 and "set-cookie" not in r.headers
    assert accounts.session_member(store, fresh["sid"], __import__("time").time()) == admin


def test_change_password_work_does_not_depend_on_the_guess(env, monkeypatch):
    """adversary F1: a right and a wrong current password do the same scrypt work, so the timing of an
    uncounted answer (429 in flight, 409) cannot tell a right guess from a wrong one."""
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    calls = []
    real_verify, real_hash = accounts.verify, accounts.hash_password
    monkeypatch.setattr(accounts, "verify", lambda pw, stored: (calls.append("verify"), real_verify(pw, stored))[1])
    monkeypatch.setattr(accounts, "hash_password", lambda pw: (calls.append("hash"), real_hash(pw))[1])
    assert change(c, current="not my password!").status_code == 403
    wrong, calls[:] = list(calls), []
    assert change(c).status_code == 200
    assert wrong == calls == ["verify", "hash"]


def test_session_expiring_while_queued_is_409(env, monkeypatch):
    """review: Copilot. The expiry clock starts in the worker, so time waiting in the scrypt queue counts."""
    import time as _t
    from slcloud.webapi import account as account_routes
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    real = account_routes._offload

    async def queued(fn, *args):  # a busy pool: the job starts after the session has expired
        # valid for longer than the scrypt work takes, shorter than the queue wait
        store.exec("UPDATE web_sessions SET expires=? WHERE member=?", (_t.time() + 0.6, bob))
        await __import__("asyncio").sleep(1.0)
        return await real(fn, *args)

    monkeypatch.setattr(account_routes, "_offload", queued)
    r = change(c)
    assert r.status_code == 409 and "set-cookie" not in r.headers
    assert accounts.verify(PW, store.query("SELECT password FROM members WHERE id=?", (bob,))[0]["password"])


def test_https_legacy_sid_is_not_reissued_on_a_stale_change(tmp_path, monkeypatch):
    """review: Copilot. A 409 for a pre-cutover plain `sid` must not re-issue that revoked id as __Host-sid
    over the cookie a competing sign-in just set."""
    import time as _t
    store = Store(str(tmp_path / "h.db"))
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "h.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="https://testserver")
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings}))
    ws = auth.create_workspace(store, "acme")
    bob = members.create_member(store, ws, "bob", "bob@example.com", "member")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), bob))
    legacy = accounts.sign_in(store, "bob", PW, _t.time() - 100)
    store.exec("INSERT INTO meta(k, v) VALUES(?, ?)", ("host_cookie_cutover", str(_t.time() - 50)))
    _during_verify(monkeypatch, lambda: accounts.sign_out(store, legacy))  # a competing sign-in revoked it
    with TestClient(app, base_url="https://testserver") as c:
        c.cookies.set("sid", legacy)
        r = c.post("/web/api/me/password", json={"current": PW, "password": NEW, "confirm": NEW},
                   headers={"Origin": "https://testserver"})
        assert r.status_code == 409
        assert not [h for h in r.headers.get_list("set-cookie") if legacy in h]


def test_lockout_landing_during_a_right_try_wins(env, monkeypatch):
    """adversary audit: a right password whose request was in flight when the 5th wrong try locked the
    handle gets 429 and changes nothing (the lockout re-check at commit)."""
    import time as _t
    c, store, ws, admin, bob = env
    other = _other_browser(c, "bob")
    as_user(env, "bob")
    _during_verify(monkeypatch, lambda: store.exec(
        "INSERT INTO sign_in_misses(handle, count, until) VALUES('bob', ?, ?) "
        "ON CONFLICT(handle) DO UPDATE SET count=excluded.count, until=excluded.until",
        (accounts.MAX_MISSES, _t.time() + accounts.WAIT)))
    r = change(c)
    assert r.status_code == 429 and "set-cookie" not in r.headers
    assert accounts.verify(PW, store.query("SELECT password FROM members WHERE id=?", (bob,))[0]["password"])
    assert other.get("/web/api/me").status_code == 200  # other sessions untouched
    assert store.query("SELECT count FROM sign_in_misses WHERE handle='bob'") == [{"count": accounts.MAX_MISSES}]


def test_revoked_legacy_sid_is_never_reissued_by_any_route(tmp_path, monkeypatch):
    """review: Copilot. If a competing sign-in revokes a pre-cutover plain `sid` while a request runs, no
    response (here an early 400 for a bad body) re-issues it as __Host-sid over the fresh cookie."""
    import time as _t
    from slcloud.webapi import account as account_routes
    store = Store(str(tmp_path / "h.db"))
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "h.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="https://testserver")
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings}))
    ws = auth.create_workspace(store, "acme")
    bob = members.create_member(store, ws, "bob", "bob@example.com", "member")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), bob))
    legacy = accounts.sign_in(store, "bob", PW, _t.time() - 100)
    store.exec("INSERT INTO meta(k, v) VALUES(?, ?)", ("host_cookie_cutover", str(_t.time() - 50)))
    real_body = account_routes._body

    async def body_then_revoked(request):  # the competing sign-in lands while the body is read
        accounts.sign_out(store, legacy)
        return await real_body(request)

    monkeypatch.setattr(account_routes, "_body", body_then_revoked)
    with TestClient(app, base_url="https://testserver") as c:
        c.cookies.set("sid", legacy)
        r = c.post("/web/api/me/password", content="{", headers={"Origin": "https://testserver",
                                                                  "Content-Type": "application/json"})
        assert r.status_code == 400
        assert not [h for h in r.headers.get_list("set-cookie") if legacy in h]
        monkeypatch.setattr(account_routes, "_body", real_body)
        live = accounts.sign_in(store, "bob", PW, _t.time() - 100)  # a live legacy sid still migrates
        c.cookies.clear()
        c.cookies.set("sid", live)
        r = c.get("/web/api/me")
        assert r.status_code == 200 and any(h.startswith("__Host-sid=") and live in h
                                            for h in r.headers.get_list("set-cookie"))


def test_sign_in_cannot_create_a_session_after_a_password_change_on_another_connection(tmp_path, monkeypatch):
    """review: Copilot. A password change on another Store connection must not land between a sign-in's
    hash recheck and its session insert: the change waits for the sign-in's write transaction, then deletes
    the session it made, so no session outlives the old password."""
    import threading
    import time as _t
    path = str(tmp_path / "h.db")
    s1, s2 = Store(path), Store(path)
    ws = auth.create_workspace(s1, "acme")
    bob = members.create_member(s1, ws, "bob", "bob@example.com", "member")
    s1.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), bob))
    cur = accounts.sign_in(s1, "bob", PW, _t.time())
    real, started, result = accounts._misses, [], {}

    def misses_then_change(store, handle, now):  # runs after the recheck, before the session insert
        if not started:
            started.append(1)
            t = threading.Thread(target=lambda: result.update(
                r=accounts.change_password(s2, bob, PW, "a-brand-new-password", cur, None, ws)))
            t.start()
            t.join(0.5)  # an unserialized change would finish here, before the insert
            result["early"] = not t.is_alive()
            result["t"] = t
        return real(store, handle, now)

    monkeypatch.setattr(accounts, "_misses", misses_then_change)
    sid = accounts.sign_in(s1, "bob", PW, _t.time())
    result["t"].join(30)
    assert sid and result["early"] is False and result["r"][0] == "ok"
    assert accounts.session_member(s1, sid, _t.time()) is None  # the change deleted it
    assert len(s1.query("SELECT 1 FROM web_sessions WHERE member=?", (bob,))) == 1  # only the change's own


def test_rename_during_wrong_change_charges_no_budget(env, monkeypatch):
    """review: Copilot. A handle rename while scrypt runs: the old handle's lockout budget is not charged."""
    c, store, ws, admin, bob = env
    as_user(env, "bob")
    _during_verify(monkeypatch, lambda: store.exec("UPDATE members SET handle='robert' WHERE id=?", (bob,)))
    r = change(c, current="not my password!")
    assert r.status_code == 409
    assert store.query("SELECT count FROM sign_in_misses") == []
