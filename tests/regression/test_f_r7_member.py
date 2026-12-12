"""F-R7-3 / F-R7-4: role changes respect the operator guard; removal frees the email address."""
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, analytics, auth, members, operator, webapi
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
    ids = {"op": members.create_member(store, ws, "op", "op@example.com", "admin"),
           "ada": members.create_member(store, ws, "ada", "ada@example.com", "admin"),
           "alice": members.create_member(store, ws, "alice", "alice@example.com", "member")}
    for m in ids.values():
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    operator.bootstrap(store, ids["op"])
    with TestClient(app, base_url="http://testserver") as c:
        yield types.SimpleNamespace(c=c, store=store, ws=ws, ids=ids)


def login(env, handle):
    env.c.cookies.clear()
    return env.c.post("/web/api/signin", json={"handle": handle, "password": PW}, headers=ORIGIN)


def role(env, mid):
    return env.store.query("SELECT role FROM members WHERE id=?", (mid,))[0]["role"]


# F-R7-3: a non-operator admin could demote an operator
def test_admin_cannot_change_operator_role_but_operator_can(env):
    op, ada, alice = env.ids["op"], env.ids["ada"], env.ids["alice"]
    assert login(env, "ada").status_code == 200
    r = env.c.put(f"/web/api/members/{op}/role", json={"role": "member"}, headers=ORIGIN)
    assert r.status_code == 403, r.text
    assert role(env, op) == "admin"
    assert login(env, "op").status_code == 200
    r = env.c.put(f"/web/api/members/{ada}/role", json={"role": "member"}, headers=ORIGIN)
    assert r.status_code == 200 and role(env, ada) == "member"
    r = env.c.put(f"/web/api/members/{alice}/role", json={"role": "admin"}, headers=ORIGIN)
    assert r.status_code == 200 and role(env, alice) == "admin"


# F-R7-4: a removed member kept their email, so the address could never be reused
def test_removed_members_email_is_reusable_and_insights_unchanged(env):
    st, ws, ids = env.store, env.ws, env.ids
    for i in range(3):
        st.exec("INSERT INTO run_metrics(task,workspace,started_by,agent,created,ended,outcome) "
                "VALUES(?,?,?,'claude','2026-01-01','2026-01-01','done')", (f"t{i}", ws, ids["alice"]))
    who = auth.Principal(ws, "admin", ids["ada"])

    def people():
        return analytics.query(st, who, None, None, "person")["groups"]

    before = people()
    members.remove(st, ids["alice"], ids["ada"])
    row = st.query("SELECT handle, email, removed FROM members WHERE id=?", (ids["alice"],))[0]
    assert row["removed"] and row["handle"] == "alice" and row["email"] is None
    again = members.create_member(st, ws, "alice2", "alice@example.com", "member")  # was "email already in use"
    assert members.member_by_email(st, "alice@example.com")["id"] == again
    members.set_email(st, ids["ada"], "ada@example.com")  # unrelated rows unaffected
    after = people()
    assert [(g["key"], g["runs"], g["done"]) for g in after] == [(g["key"], g["runs"], g["done"]) for g in before]
    assert after[0]["key"] == "alice" and after[0]["runs"] == 3
