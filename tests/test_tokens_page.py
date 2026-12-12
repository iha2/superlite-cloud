"""Tokens, members and invites through the cookie JSON routes (the pages live in the web app)."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, auth, members, webapi
from slcloud.config import Settings
from slcloud.store import Store

URL = "https://cloud.example.com"
ORIGIN = {"Origin": URL}
PW = "correct horse battery"


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    s = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                 master_key="k", sandbox="process", public_url=URL)
    ws, ws2 = auth.create_workspace(store, "acme"), auth.create_workspace(store, "other")
    ids = SimpleNamespace(
        ws=ws, admin=members.create_member(store, ws, "chris", "chris@example.com", "admin"),
        pat=members.create_member(store, ws, "pat", "pat@example.com", "member"),
        foreign=members.create_member(store, ws2, "zed", "zed@example.com", "member"))
    for m in (ids.admin, ids.pat, ids.foreign):
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": s}))
    c = TestClient(app, base_url=URL)

    def as_(handle):
        c.cookies.clear()
        r = c.post("/web/api/signin", json={"handle": handle, "password": PW}, headers=ORIGIN)
        assert r.status_code == 200
        return c

    return SimpleNamespace(c=c, store=store, ids=ids, as_=as_)


def test_token_shown_once(env):
    c = env.as_("chris")
    r = c.post("/web/api/tokens", json={"name": "laptop"}, headers=ORIGIN)
    assert r.status_code == 200
    body = r.json()
    assert f"SUPERLITE_CLOUD_URL={URL}" in body["env"]
    assert f"SUPERLITE_CLOUD_TOKEN={body['token']}" in body["env"] and body["token"].startswith("slc_")
    listed = c.get("/web/api/tokens")
    assert body["token"] not in listed.text and listed.json()[0]["name"] == "laptop"


def test_admin_only_actions(env):
    c = env.as_("pat")
    assert c.post("/web/api/invites", json={"member": "pat"}, headers=ORIGIN).status_code == 403
    assert c.get("/web/api/members").status_code == 403
    admin_tok = auth.create_token(env.store, env.ids.ws, "admin", env.ids.admin, "laptop")
    admin_tid = auth.list_tokens(env.store, env.ids.admin)[0]["id"]
    assert c.post(f"/web/api/tokens/{admin_tid}/revoke", headers=ORIGIN).status_code in (403, 404)
    assert auth.check_token(env.store, admin_tok) is not None
    assert c.post(f"/web/api/members/{env.ids.admin}/lock", headers=ORIGIN).status_code == 403
    assert env.store.query("SELECT locked FROM members WHERE id=?", (env.ids.admin,))[0]["locked"] == 0
    own = auth.create_token(env.store, env.ids.ws, "member", env.ids.pat, "mine")
    own_id = auth.list_tokens(env.store, env.ids.pat)[0]["id"]
    assert c.post(f"/web/api/tokens/{own_id}/revoke", headers=ORIGIN).status_code == 200  # own token
    assert auth.check_token(env.store, own) is None


def test_lock_keeps_runs(env):
    env.store.exec("INSERT INTO tasks(id,workspace,status,owner,name) VALUES('t1',?,'done',?,'n')",
                   (env.ids.ws, env.ids.pat))
    c = env.as_("chris")
    assert c.post(f"/web/api/members/{env.ids.pat}/lock", headers=ORIGIN).status_code == 200
    assert env.store.query("SELECT locked FROM members WHERE id=?", (env.ids.pat,))[0]["locked"] == 1
    assert env.store.query("SELECT owner FROM tasks WHERE id='t1'")[0]["owner"] == env.ids.pat
    assert c.post("/web/api/members/m_other/lock", headers=ORIGIN).status_code == 404
    assert c.post(f"/web/api/members/{env.ids.foreign}/lock", headers=ORIGIN).status_code == 404


def test_responses_are_json_never_html(env):
    c = env.as_("chris")
    name = "<script>alert(1)</script>"
    r = c.post("/web/api/tokens", json={"name": name}, headers=ORIGIN)
    assert r.headers["content-type"].startswith("application/json")
    listed = c.get("/web/api/tokens")
    assert listed.headers["content-type"].startswith("application/json")
    assert listed.json()[0]["name"] == name  # verbatim data: escaping is the web app's job


def test_shows_email(env):
    rows = env.as_("chris").get("/web/api/members").json()
    assert {m["email"] for m in rows} == {"chris@example.com", "pat@example.com"}


def test_post_checks_origin(env):
    c = env.as_("chris")
    bad = {"Origin": "https://evil.example"}
    pat = env.ids.pat
    assert c.post("/web/api/tokens", json={"name": "x"}, headers=bad).status_code == 403
    assert c.post("/web/api/tokens", json={"name": "x"}).status_code == 403
    assert c.post(f"/web/api/members/{pat}/lock", headers=bad).status_code == 403
    assert c.post("/web/api/invites", json={"member": "new"}, headers=bad).status_code == 403
    assert env.store.query("SELECT locked FROM members WHERE id=?", (pat,))[0]["locked"] == 0
    assert auth.list_tokens(env.store, env.ids.admin) == []
    assert c.get("/web/api/tokens").status_code == 200


def test_invite_and_anonymous(env):
    c = env.as_("chris")
    r = c.post("/web/api/invites", json={"member": "pat"}, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["code"] and r.json()["url"].startswith("/register?code=")
    c.cookies.clear()
    assert c.get("/web/api/tokens").status_code == 401
    assert c.get("/web/api/members").status_code == 401
    assert c.post("/web/api/invites", json={"member": "pat"}, headers=ORIGIN).status_code == 401


def test_admin_revoke_stays_in_workspace(env):
    foreign_tok = auth.create_token(env.store, env.ids.ws, "member", env.ids.foreign, "f")
    foreign_id = auth.list_tokens(env.store, env.ids.foreign)[0]["id"]
    c = env.as_("chris")
    assert c.post(f"/web/api/tokens/{foreign_id}/revoke", headers=ORIGIN).status_code == 404
    assert auth.check_token(env.store, foreign_tok) is not None
