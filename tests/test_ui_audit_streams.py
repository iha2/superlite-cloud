"""UI audit G2, G9, G32: stream times, the waiting text in the run lists, names in the operator audit."""
import json
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from repo_helpers import register_repo
from slcloud import accounts, auth, filestore, keys, members, migrate, operator, runs, runviews, stream, webapi
from slcloud.auth import Principal
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store
from slcloud.vault import Vault
from slcloud.webapi import operator_routes

ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"
REPO = "https://github.com/acme/app"
KEY = "sk-" + "a1b2c3d4e5f6g7h8i9j0"
AT1, AT2, KEPT = "2026-12-28T10:00:00Z", "2026-12-28T10:00:05Z", "2020-01-01T00:00:00Z"


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    migrate.apply(store, "", "test")
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    eng = Engine(store)
    ops = auth.create_workspace(store, "ops")
    acme = auth.create_workspace(store, "acme")
    ids = {"op": members.create_member(store, ops, "op1", "op1@example.com", "admin"),
           "ada": members.create_member(store, acme, "ada", "ada@example.com", "admin"),
           "bob": members.create_member(store, acme, "bob", "bob@example.com", "member")}
    for m in ids.values():
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    operator.bootstrap(store, ids["op"])
    register_repo(store, acme, ids["ada"], REPO)
    who = {"ada": Principal(acme, "admin", ids["ada"], "ada"), "bob": Principal(acme, "member", ids["bob"], "bob")}
    app = FastAPI()
    vault = Vault(store, settings.master_key)
    app.include_router(webapi.make_router({"store": store, "settings": settings, "engine": eng, "vault": vault}))
    app.include_router(stream.make_router(store, eng, lambda: who["ada"]))
    with TestClient(app, base_url="http://testserver") as c:
        yield types.SimpleNamespace(c=c, store=store, eng=eng, ids=ids, who=who, ws=acme,
                                    vault=vault)


def login(env, handle):
    env.c.cookies.clear()
    assert env.c.post("/web/api/signin", json={"handle": handle, "password": PW}, headers=ORIGIN).status_code == 200


def submit(env, name="login_fix"):
    return env.eng.submit(env.ws, REPO, "Fix the login redirect", "claude", "main", owner=env.ids["ada"], name=name)


def set_status(env, t, status, waiting_on=None):
    env.store.exec("UPDATE tasks SET status=?, waiting_on=? WHERE id=?", (status, waiting_on, t.id))


def add_event(env, t, kind, data, at=AT1):
    env.store.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)", (t.id, kind, json.dumps(data), at))


def frames(text):
    """(id, kind, data) of each SSE frame."""
    out = []
    for block in text.split("\n\n"):
        if block.startswith("id: "):
            head, kind, data = block.split("\n")
            out.append((int(head[4:]), kind[7:], json.loads(data[6:])))
    return out


def finished_run(env):
    t = submit(env)
    env.store.exec("DELETE FROM events WHERE task=?", (t.id,))
    add_event(env, t, "text", {"text": "hi"}, AT1)
    add_event(env, t, "text", {"text": "old", "at": KEPT}, AT2)
    set_status(env, t, "done")
    return t


def test_cookie_feed_has_at(env):
    t = finished_run(env)
    login(env, "ada")
    cookie = frames(env.c.get("/web/api/run-events", params={"ref": t.id}).text)
    assert [d["at"] for _, _, d in cookie] == [AT1, KEPT]
    login(env, "op1")
    r = env.c.get(f"/web/api/operator/workspaces/{env.ws}/run-events", params={"ref": t.id})
    assert [d["at"] for _, _, d in frames(r.text)] == [AT1, KEPT]


def test_bearer_feed_unchanged(env):
    t = finished_run(env)
    a, b = [r["id"] for r in env.store.query("SELECT id FROM events WHERE task=? ORDER BY id", (t.id,))]
    assert env.c.get(f"/api/runs/{t.id}/events").text == (
        f'id: {a}\nevent: text\ndata: {{"run":"login_fix","text":"hi"}}\n\n'
        f'id: {b}\nevent: text\ndata: {{"run":"login_fix","text":"old","at":"{KEPT}"}}\n\n')


def rows(env, who):
    return {r["name"]: r["doing"] for r in runviews.team_runs(env.store, env.who[who], "team")}


def test_waiting_doing(env):
    plan, ask, long = submit(env, "plan_run"), submit(env, "ask_run"), submit(env, "long_run")
    add_event(env, plan, "tool", {"step": 2, "tool": "Edit", "target": "a.py"})
    set_status(env, plan, "waiting", "plan")
    add_event(env, ask, "question", {"text": "an older question"})
    add_event(env, ask, "question", {"text": f"Use key {KEY} here?\nsecond line"})
    set_status(env, ask, "waiting", "question")
    add_event(env, long, "question", {"text": "x" * 300})
    set_status(env, long, "waiting", "question")
    got = rows(env, "ada")
    assert got["plan_run"] == "plan ready"
    assert got["ask_run"].startswith("Use key ") and got["ask_run"].endswith(" here?")
    assert KEY not in got["ask_run"] and "second" not in got["ask_run"]
    assert got["long_run"] == "x" * 120
    assert runviews.view_run(env.store, env.who["ada"], "ask_run")["doing"] == got["ask_run"]
    login(env, "op1")
    detail = env.c.get(f"/web/api/operator/workspaces/{env.ws}").json()
    assert {r["name"]: r["doing"] for r in detail["runs"]} == got


def test_waiting_doing_no_access(env):
    plan, ask = submit(env, "plan_run"), submit(env, "ask_run")
    set_status(env, plan, "waiting", "plan")
    add_event(env, ask, "question", {"text": "private question?"})
    set_status(env, ask, "waiting", "question")
    assert rows(env, "bob") == {"plan_run": "waiting", "ask_run": "waiting"}
    assert runviews.view_run(env.store, env.who["bob"], "ada/ask_run")["doing"] == "waiting"
    runs.share(env.store, env.who["ada"], "ask_run", "bob", "view")
    assert rows(env, "bob")["ask_run"] == "private question?"


def test_audit_handles(env):
    t = submit(env)
    env.store.exec("INSERT INTO webhooks(id,workspace,url,secret) VALUES(?,?,?,?)",
                   ("wh_1", env.ws, "https://user:pw@hooks.example.com/T0/secretpath?k=v", "s"))
    op, bob = env.ids["op"], env.ids["bob"]
    targets = [bob, t.id, "wh_1", "wh_gone", "acme"]
    for target in targets:
        env.store.exec("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
                       (AT1, op, env.ws, "x", target, ""))
    env.store.exec("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
                   (AT1, "m_gone", env.ws, "y", "", ""))
    login(env, "op1")
    audit = env.c.get(f"/web/api/operator/workspaces/{env.ws}").json()["audit"]
    got = [(r["actor"], r["actor_name"], r["target"], r["target_name"]) for r in reversed(audit)]
    names = ["bob", "login_fix", "hooks.example.com", "wh_gone", "acme"]
    assert got[-6:] == [(op, "op1", target, name) for target, name in zip(targets, names)] + [("m_gone", "m_gone", "", "")]


def test_token_set_by_name(env, monkeypatch):
    monkeypatch.setattr(operator_routes, "_installed",
                        lambda data_dir: {a: f"{a} 1.0" for a in ("claude", "codex", "gemini", "cursor")})
    op = env.ids["op"]  # of another workspace than ada and bob

    def got():
        return {t["agent"]: (t["set_by"], t["set_by_name"]) for t in env.c.get("/web/api/agent-tokens").json()}

    keys.set_factory_token(env.store, env.vault, "anthropic", "sk-ant-1234", op)
    keys.set_factory_token(env.store, env.vault, "openai", "sk-oai-1234", "m_gone")
    login(env, "op1")
    rows = got()
    assert rows["claude"] == (op, "op1")
    assert rows["codex"] == ("m_gone", "m_gone")
    assert rows["gemini"] == (None, None)
    login(env, "ada")
    assert set(got().values()) == {(None, None)}


def test_reopened_by_is_a_handle_on_cookie_feeds_only(env):
    t = submit(env)
    set_status(env, t, "done")
    env.eng.reopen(t.id, env.ids["bob"], "add a test")  # as the nudge route calls it
    add_event(env, t, "reopened", {"from": "done", "by": "server", "text": "x"})
    set_status(env, t, "done")

    def by(r):
        return [d["by"] for _, kind, d in frames(r.text) if kind == "reopened"]

    assert by(env.c.get(f"/api/runs/{t.id}/events")) == [env.ids["bob"], "server"]  # frozen
    login(env, "ada")
    assert by(env.c.get("/web/api/run-events", params={"ref": t.id})) == ["bob", "server"]
    login(env, "op1")
    r = env.c.get(f"/web/api/operator/workspaces/{env.ws}/run-events", params={"ref": t.id})
    assert by(r) == ["bob", "server"]


def test_has_files_says_when_to_ask_for_the_list(env):
    t = submit(env)
    login(env, "ada")
    url = f"/web/api/runs/{t.id}"
    set_status(env, t, "failed")
    assert env.c.get(url).json()["has_files"] is False
    filestore.set_gate_sha(env.store, t.id, "a" * 40, [])
    assert env.c.get(url).json()["has_files"] is True  # a failed run keeps what its plan gate stored
    assert "has_files" not in env.c.get(f"/api/runs/{t.id}").json()  # frozen
    login(env, "bob")
    unshared = env.c.get(url).json()
    assert unshared["access"] == "none" and "has_files" not in unshared


def test_visible_runs_reads_the_questions_once(env, monkeypatch):
    t = submit(env)
    set_status(env, t, "waiting", "question")
    add_event(env, t, "question", {"text": "Which port?"})
    calls = []
    ask = runviews.open_questions
    monkeypatch.setattr(runviews, "open_questions", lambda *a: calls.append(a) or ask(*a))
    assert [r["doing"] for r in runviews.visible_runs(env.store, env.who["ada"])] == ["Which port?"]
    assert len(calls) == 1


def test_a_new_invite_names_its_row_in_the_list(env):
    login(env, "ada")
    made = [env.c.post("/web/api/invites", json={"member": "bob", "email": "bob@example.com"}, headers=ORIGIN).json()
            for _ in range(2)]
    listed = [i["code"] for i in env.c.get("/web/api/invites").json()]
    assert sorted(m["row"] for m in made) == sorted(listed) and made[0]["row"] != made[1]["row"]
    assert env.c.get(f"/web/api/invites/{made[0]['row']}").status_code == 404  # not a way in
