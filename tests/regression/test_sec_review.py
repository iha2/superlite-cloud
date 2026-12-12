"""F-SEC-1: security review of the integration. Each test fails without its fix."""
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from repo_helpers import register_repo
from slcloud import accounts, auth, errors, members, operator, runs, runviews, webapi
from slcloud.auth import Principal
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store

ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"
REPO = "https://github.com/acme/app"


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings}))
    ws = auth.create_workspace(store, "acme")
    ids = {"op": members.create_member(store, ws, "op", "op@example.com", "member"),
           "ada": members.create_member(store, ws, "ada", "ada@example.com", "admin"),
           "bob": members.create_member(store, ws, "bob", "bob@example.com", "member")}
    for m in ids.values():
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    operator.bootstrap(store, ids["op"])
    with TestClient(app, base_url="http://testserver") as c:
        yield types.SimpleNamespace(c=c, store=store, ws=ws, ids=ids)


def login(env, handle, pw=PW):
    env.c.cookies.clear()
    return env.c.post("/web/api/signin", json={"handle": handle, "password": pw}, headers=ORIGIN)


def audit(env, action):
    return env.store.query("SELECT * FROM audit WHERE action=?", (action,))


# high: a workspace admin issued an invite for the operator, redeemed it and signed in as the operator
def test_admin_cannot_take_over_operator_by_invite(env):
    assert login(env, "ada").status_code == 200
    for ref in ("op", env.ids["op"]):
        r = env.c.post("/web/api/invites", json={"member": ref}, headers=ORIGIN)
        assert r.status_code == 403, r.text
    assert not env.store.query("SELECT 1 FROM invites WHERE member=?", (env.ids["op"],))
    assert login(env, "op").status_code == 200  # the operator's password is untouched


# medium: a workspace admin locked or removed the only operator, leaving nobody who can sign in as one
def test_admin_cannot_lock_or_remove_operator(env):
    assert login(env, "ada").status_code == 200
    op = env.ids["op"]
    assert env.c.post(f"/web/api/members/{op}/lock", headers=ORIGIN).status_code == 403
    assert env.c.delete(f"/web/api/members/{op}", headers=ORIGIN).status_code == 403
    row = env.store.query("SELECT locked, removed FROM members WHERE id=?", (op,))[0]
    assert not row["locked"] and not row["removed"]
    assert login(env, "op").status_code == 200
    # an operator can still manage another operator in its own workspace
    operator.grant(env.store, env.ids["bob"], op)
    assert env.c.post(f"/web/api/members/{env.ids['bob']}/lock", headers=ORIGIN).status_code == 403


# medium: revoke counted removed or locked operators, so the last live operator could be revoked
def test_revoke_keeps_a_live_operator(env):
    st, op, bob = env.store, env.ids["op"], env.ids["bob"]
    operator.grant(st, bob, op)
    members.remove(st, bob, op)  # bob's operators row stays, but bob can never sign in again
    with pytest.raises(errors.Conflict):
        operator.revoke(st, op, op)
    assert operator.is_operator(st, op)


# low: an operator could lock itself out through the operator route (the admin route refuses self-lock)
def test_operator_cannot_lock_itself(env):
    assert login(env, "op").status_code == 200
    r = env.c.post(f"/web/api/operator/workspaces/{env.ws}/members/{env.ids['op']}/lock", headers=ORIGIN)
    assert r.status_code == 409
    assert not env.store.query("SELECT locked FROM members WHERE id=?", (env.ids["op"],))[0]["locked"]


# medium: deletes and role changes by a workspace admin left no audit row
def test_admin_deletes_and_role_changes_are_audited(env):
    st = env.store
    assert login(env, "ada").status_code == 200
    bob = env.ids["bob"]
    assert env.c.put(f"/web/api/members/{bob}/role", json={"role": "admin"}, headers=ORIGIN).status_code == 200
    assert [r["target"] for r in audit(env, "member.role.admin")] == [bob]
    assert env.c.post(f"/web/api/members/{bob}/lock", headers=ORIGIN).status_code == 200
    assert [r["actor"] for r in audit(env, "member.lock")] == [env.ids["ada"]]
    code = env.c.post("/web/api/invites", json={"member": "carl"}, headers=ORIGIN).json()["code"]
    assert env.c.delete(f"/web/api/invites/{code}", headers=ORIGIN).status_code == 200
    (row,) = audit(env, "invite.cancel")
    assert code not in str(row)  # the invite code itself is a credential
    assert env.c.delete(f"/web/api/members/{bob}", headers=ORIGIN).status_code == 200
    (row,) = audit(env, "member.remove")
    assert row["target"] == bob and row["workspace"] == env.ws and row["actor"] == env.ids["ada"]


def test_repo_remove_is_audited(env):
    st = env.store
    assert login(env, "ada").status_code == 200
    st.exec("INSERT INTO repos(workspace,url,name,added_by,checked_at) VALUES(?,?,?,?,?)",
            (env.ws, REPO, "app", env.ids["ada"], "2026-01-01"))
    assert env.c.delete("/web/api/repos/acme/app", headers=ORIGIN).status_code == 200
    (row,) = audit(env, "repo.remove")
    assert row["target"] == REPO and row["actor"] == env.ids["ada"] and row["workspace"] == env.ws


def test_run_delete_is_audited(env):
    st = env.store
    eng = Engine(st)
    register_repo(st, env.ws, env.ids["ada"], REPO)
    t = eng.submit(env.ws, REPO, "fix it", "claude", "main", owner=env.ids["bob"], name="fix")
    st.exec("UPDATE tasks SET status='done' WHERE id=?", (t.id,))
    ada = Principal(env.ws, "admin", env.ids["ada"], "ada")
    runviews.delete_run(st, ada, "bob/fix")
    (row,) = audit(env, "run.delete")
    assert row["target"] == t.id and row["actor"] == env.ids["ada"] and row["workspace"] == env.ws
    # a refused delete writes nothing
    t2 = eng.submit(env.ws, REPO, "live", "claude", "main", owner=env.ids["bob"], name="live")
    with pytest.raises(runviews.Conflict):
        runviews.delete_run(st, ada, "bob/live")
    assert len(audit(env, "run.delete")) == 1 and runs.get_run(st, ada, t2.id)
