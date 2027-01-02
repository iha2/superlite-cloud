"""G21 pushed branches and G23 tier stats, over the real analytics and store."""
import dataclasses
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.testclient import TestClient

from slcloud import accounts, auth, keys, members, migrate, repos
from slcloud.config import Settings
from slcloud.store import Store
from slcloud.vault import Vault
from slcloud.webapi import common, product

PW = "correct horse battery"
REPO = "https://github.com/acme/app"
T0 = datetime.now(timezone.utc) - timedelta(days=1)


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    deps = {"store": store, "settings": settings, "vault": None}
    deps["vault"] = Vault(store, settings.master_key)

    async def guard(request: Request):
        request.state.webdeps = deps

    router = APIRouter(prefix="/web/api", route_class=common.JsonRoute, dependencies=[Depends(guard)])
    product.register(router, deps)
    app = FastAPI()
    app.include_router(router)
    ws, ids = {}, {}
    for w, people in (("acme", (("ada", "admin"), ("bob", "member"))), ("other", (("eve", "admin"),))):
        ws[w] = auth.create_workspace(store, w)
        for h, role in people:
            ids[h] = members.create_member(store, ws[w], h, f"{h}@example.com", role)
            store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), ids[h]))
    with TestClient(app, base_url="http://testserver") as c:
        c.vault, c.deps = deps["vault"], deps
        yield c, store, ws, ids


def session(env, handle):
    c, store = env[0], env[1]
    sid = accounts.sign_in(store, handle, PW, __import__("time").time())
    c.cookies.clear()
    c.cookies.set("sid", sid)
    return c


def run(env, tid, owner="ada", w="acme", repo=REPO, result=None, updated=T0, metrics=True):
    _, store, ws, ids = env
    store.exec("INSERT INTO tasks(id,workspace,repo,status,result,created,updated,owner,name) VALUES(?,?,?,?,?,?,?,?,?)",
               (tid, ws[w], repo, "done", json.dumps(result) if result is not None else None,
                T0.isoformat(), updated.isoformat(), ids[owner], tid))
    if metrics:
        store.exec("INSERT INTO run_metrics(task,workspace,started_by,owner,agent,repo,outcome,created,ended) "
                   "VALUES(?,?,?,?,?,?,?,?,?)",
                   (tid, ws[w], ids[owner], ids[owner], "claude", repo, "done", T0.isoformat(), T0.isoformat()))


def agent(env, tid, aid, label, state, minute, tier="haiku"):
    env[1].exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                (tid, "agent", json.dumps({"id": aid, "parent": None, "type": "impl", "tier": tier,
                                           "task": label, "state": state}),
                 (T0 + timedelta(minutes=minute)).isoformat()))


def tiers(env, handle="ada"):
    r = session(env, handle).get("/web/api/stats")
    assert r.status_code == 200, r.text
    return r.json()["by_tier"]


def test_by_tier(env):
    run(env, "t_1")
    agent(env, "t_1", "a1", "T1", "start", 0)
    agent(env, "t_1", "a1", "T1", "done", 2)
    agent(env, "t_1", "a2", "T2", "start", 0)
    agent(env, "t_1", "a2", "T2", "failed", 1)
    agent(env, "t_1", "a3", "T2", "start", 2, tier="sonnet")
    agent(env, "t_1", "a3", "T2", "done", 6, tier="sonnet")
    # tier of a task is its first agent's; avg_min covers its finished agents: (2 + 4) / 2
    assert tiers(env) == [{"tier": "haiku", "tasks": 2, "first_pass": 0.5, "avg_min": 3.0}]
    # the same label in another run is another task
    run(env, "t_2")
    agent(env, "t_2", "a1", "T1", "start", 0)
    agent(env, "t_2", "a1", "T1", "done", 3)
    assert tiers(env) == [{"tier": "haiku", "tasks": 3, "first_pass": 0.667, "avg_min": 3.0}]


def test_by_tier_edges(env):
    run(env, "t_1")
    assert tiers(env) == []
    agent(env, "t_1", "a1", "", "start", 0)  # no label: not a task
    agent(env, "t_1", "a1", "", "done", 1)
    agent(env, "t_1", "a2", "T2", "start", 0, tier="?")  # no end
    agent(env, "t_1", "a3", "T3", "done", 1)  # end without a start: finished, but no duration
    for data in ("not json", "[1]", json.dumps({"id": ["x"], "task": {"a": 1}})):
        env[1].exec("INSERT INTO events(task,kind,data,at) VALUES('t_1','agent',?,'bad')", (data,))
    assert tiers(env) == [{"tier": "?", "tasks": 1, "first_pass": 0.0, "avg_min": 0},
                          {"tier": "haiku", "tasks": 1, "first_pass": 1.0, "avg_min": 0}]


def test_by_tier_late_tier_and_many_runs(env):
    for i in range(1200):
        run(env, f"t_{i}")
    agent(env, "t_1199", "a1", "T1", "start", 0, tier="?")
    agent(env, "t_1199", "a1", "T1", "update", 1, tier="opus")  # the tier can arrive after the start
    agent(env, "t_1199", "a1", "T1", "done", 1, tier="opus")
    assert tiers(env) == [{"tier": "opus", "tasks": 1, "first_pass": 1.0, "avg_min": 1.0}]


def test_stats_scope(env):
    run(env, "t_1")
    run(env, "t_x", owner="eve", w="other")
    agent(env, "t_x", "a1", "T1", "start", 0)
    agent(env, "t_x", "a1", "T1", "done", 2)
    assert tiers(env) == []
    assert tiers(env, "bob") == []  # a member counts only the runs they started
    assert tiers(env, "eve")[0]["tasks"] == 1


def branches(env, handle, url=REPO):
    r = session(env, handle).get(f"/web/api/repo-branches?url={quote(url, safe='')}")
    assert r.status_code == 200, r.text
    return r.json()


def test_repo_branches(env):
    old, new = T0, T0 + timedelta(hours=1)
    # t_1 was renamed or given long after its push: that is no push
    run(env, "t_1", result={"branch": "superlite/a", "pushed": True}, updated=T0 + timedelta(hours=9))
    run(env, "t_2", result={"branch": "superlite/b", "pushed": True}, repo="HTTPS://GitHub.com/acme/app.git/")
    run(env, "t_0", result={"branch": "superlite/z", "pushed": True}, updated=T0 + timedelta(hours=9))  # no record
    for tid, at in (("t_1", old), ("t_2", T0 - timedelta(hours=3)), ("t_2", new)):  # t_2 was reopened and pushed again
        env[1].exec("INSERT INTO events(task,kind,data,at) VALUES(?,'handback',?,?)",
                    (tid, json.dumps({"text": "handed back"}), at.isoformat()))
    run(env, "t_3", result={"branch": "superlite/c", "pushed": False})
    run(env, "t_4", result={"branch": "superlite/d", "pushed": True}, repo="https://github.com/acme/other")
    run(env, "t_5", result=None)
    run(env, "t_6", result=["junk"])
    run(env, "t_7", result={"pushed": True})
    assert branches(env, "ada") == [
        {"branch": "superlite/b", "run_id": "t_2", "run": "t_2", "at": new.isoformat()},
        {"branch": "superlite/a", "run_id": "t_1", "run": "t_1", "at": old.isoformat()},
        {"branch": "superlite/z", "run_id": "t_0", "run": "t_0", "at": None}]
    session(env, "ada")
    assert env[0].get("/web/api/repo-branches").status_code == 400
    env[0].cookies.clear()
    assert env[0].get(f"/web/api/repo-branches?url={REPO}").status_code == 401


def test_repo_branches_no_leak(env):
    run(env, "t_1", result={"branch": "superlite/a", "pushed": True})
    run(env, "t_2", owner="bob", result={"branch": "superlite/b", "pushed": True})
    run(env, "t_x", owner="eve", w="other", result={"branch": "superlite/x", "pushed": True})
    assert [b["run_id"] for b in branches(env, "bob")] == ["t_2"]
    env[1].exec("INSERT INTO run_shares(task,member,level) VALUES('t_1',?,'view')", (env[3]["bob"],))
    assert sorted(b["run_id"] for b in branches(env, "bob")) == ["t_1", "t_2"]
    assert [b["run_id"] for b in branches(env, "eve")] == ["t_x"]


def test_provider_key_tested_at_for_admins_only(env):
    c, store, ws, ids = env
    keys.set_model_key(store, c.vault, ws["acme"], "openai", "sk-oai-12345678", ids["ada"])
    set_at = store.query("SELECT set_at FROM keys WHERE workspace=?", (ws["acme"],))[0]["set_at"]

    def tested(handle):
        r = session(env, handle).get("/web/api/provider-keys")
        assert r.status_code == 200, r.text
        return {k["provider"]: k["tested_at"] for k in r.json()}

    admin = tested("ada")
    assert set_at and admin.pop("openai") == set_at
    assert set(admin.values()) == {None}  # unset providers
    assert set(tested("bob").values()) == {None}


def test_push_time_is_unknown_when_a_later_attempt_handed_back(env):
    run(env, "t_1", result={"branch": "superlite/a", "pushed": True})
    for at in (T0, T0 + timedelta(hours=1)):
        env[1].exec("INSERT INTO events(task,kind,data,at) VALUES('t_1','handback','{}',?)", (at.isoformat(),))
    assert branches(env, "ada")[0]["at"] == (T0 + timedelta(hours=1)).isoformat()
    # reopened: the second hand back is an attempt that has saved no result, or failed before it could
    for status in ("running", "failed"):
        env[1].exec("UPDATE tasks SET status=? WHERE id='t_1'", (status,))
        assert branches(env, "ada")[0]["at"] is None
    env[1].exec("DELETE FROM events WHERE at=?", ((T0 + timedelta(hours=1)).isoformat(),))
    assert branches(env, "ada")[0]["at"] == T0.isoformat()


def test_event_queries_use_their_index(env):
    store = env[1]
    migrate.apply(store, "", "test")

    def plan(sql):
        return " ".join(r["detail"] for r in store.query("EXPLAIN QUERY PLAN " + sql, ("[]",)))

    assert "events_agent" in plan("SELECT task, data, at FROM events WHERE kind='agent' AND task IN "
                                  "(SELECT value FROM json_each(?)) ORDER BY id")
    assert "events_handback" in plan("SELECT MAX(id) FROM events WHERE kind='handback' AND task IN "
                                     "(SELECT value FROM json_each(?)) GROUP BY task")


def test_no_runs_reads_no_events(env, monkeypatch):
    seen = []
    ask = env[1].query
    monkeypatch.setattr(env[1], "query", lambda sql, *a: seen.append(sql) or ask(sql, *a))
    assert tiers(env, "bob") == []
    assert not [s for s in seen if "FROM events" in s]


@pytest.mark.parametrize("status, require_pr, want", [
    (200, True, True), (403, True, False), (404, True, False), (401, True, False), (301, True, None),
    (500, True, None), (None, True, False), (200, False, True), (403, False, None), (None, False, None)])  # None: the member has no token
def test_push_is_the_members_own_answer(env, monkeypatch, status, require_pr, want):
    c, store, ws, ids = env
    asked = []

    def http(method, url, headers, body):
        asked.append((method, url))
        return status, {}

    c.deps["http"] = http
    c.deps["settings"] = dataclasses.replace(c.deps["settings"], require_pr=require_pr)
    monkeypatch.setattr(repos, "check", lambda url: {"read": True, "push": None, "default_branch": "main", "error": None})
    if status is not None:
        store.exec("INSERT INTO git_credentials(member,host,ciphertext,login,source,set_at) VALUES(?,?,?,?,?,?)",
                   (ids["bob"], "github", c.vault.seal("ghp_x"), "bob", "pat", T0.isoformat()))
    session(env, "bob")
    h = {"Origin": "http://testserver"}
    assert c.get("/web/api/repo-push", params={"url": REPO}).json() == {"push": want}
    assert c.post("/web/api/repos/check", json={"url": REPO}, headers=h).json()["push"] is want
    assert all(m == "GET" and u.startswith("https://github.com/acme/app.git/") for m, u in asked)
    assert bool(asked) == (status is not None)
    assert c.get("/web/api/repo-push", params={"url": "https://git.example.com/a/b"}).json() == {"push": None}
    assert c.get("/web/api/repo-push", params={"url": "-x"}).json() == {"push": None}
    assert c.get("/web/api/repo-push").status_code == 400
    c.cookies.clear()
    assert c.get("/web/api/repo-push", params={"url": REPO}).status_code == 401


@pytest.mark.parametrize("read", [True, False])
def test_recheck_answers_push_without_storing_it(env, monkeypatch, read):
    c, store, ws, ids = env
    c.deps["http"] = lambda *a: (403, {})
    c.deps["settings"] = dataclasses.replace(c.deps["settings"], require_pr=True)
    monkeypatch.setattr(repos, "check", lambda url: {"read": read, "push": None, "default_branch": "main", "error": None})
    repos.add_repo(store, ws["acme"], REPO, ids["ada"])
    store.exec("INSERT INTO git_credentials(member,host,ciphertext,login,source,set_at) VALUES(?,?,?,?,?,?)",
               (ids["ada"], "github", c.vault.seal("ghp_x"), "ada", "pat", T0.isoformat()))
    session(env, "ada")
    r = c.post("/web/api/repos/acme%2Fapp/recheck", headers={"Origin": "http://testserver"})
    assert r.status_code == 200 and r.json()["push"] is False
    assert store.query("SELECT push_ok FROM repos")[0]["push_ok"] is None  # one member's token says nothing for all
