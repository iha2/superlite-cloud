"""The baseline check on every submit surface, the starting branch and fetch after a failed run."""
import asyncio
import dataclasses
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, auth, baseline, errors, hostapi, mcp_server, members, repos, webapi
from slcloud.api import create_app
from slcloud.baseline import Problem
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.githosts import GitCreds
from slcloud.store import Store
from slcloud.vault import Vault

ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"
URL = "https://github.com/acme/web"


BAD = [Problem("no_token", "No GitHub token for ada", "Add one in Settings, Git hosts"),
       Problem("no_email", "You have no email", "Add it in Settings")]
WANT = [{"code": p.code, "what": p.what, "fix": p.fix} for p in BAD]


@pytest.fixture
def fake(monkeypatch):
    """Swaps baseline.for_submit for a fake; `.problems` is what it reports and `.calls` what it was asked."""
    state = SimpleNamespace(problems=[], calls=[])
    def for_submit(store, vault, ws, member, repo, agent, base, *, adversary, http):
        state.calls.append((ws, member, repo, agent, base, adversary))
        start = None
        if base in ("", "HEAD"):
            start = next((r.get("start_branch") for r in store.query("SELECT * FROM repos WHERE workspace=?", (ws,))
                          if repos._key(r["url"]) == repos._key(repos.expand_shorthand(repo))), None)
        return start or ("main" if base in ("", "HEAD") else base), list(state.problems)

    monkeypatch.setattr(baseline, "for_submit", for_submit)  # also with SUPERLITE_REAL=1: the lists are made up
    return state


def make_env(tmp_path, require_pr=True):
    store = Store(str(tmp_path / "s.db"))
    engine = Engine(store)
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    object.__setattr__(settings, "require_pr", require_pr)
    ws = auth.create_workspace(store, "acme")
    ids = {}
    for h, role, email in (("ada", "admin", "ada@example.com"), ("bob", "member", "bob@example.com"),
                           ("noemail", "member", None)):
        ids[h] = members.create_member(store, ws, h, email, role)
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), ids[h]))
    who = lambda: auth.Principal(ws, "member", ids["bob"], "bob")
    web = FastAPI()
    web.include_router(webapi.make_router(
        {"store": store, "settings": settings, "engine": engine, "vault": Vault(store, "k")}))
    api = create_app(settings, store, engine, who)
    tools = mcp_server.tools(engine, store, settings, who)
    return SimpleNamespace(store=store, engine=engine, settings=settings, ws=ws, ids=ids, who=who,
                           web=TestClient(web, base_url="http://testserver"), api=TestClient(api), tools=tools)


@pytest.fixture
def env(tmp_path, fake):
    return make_env(tmp_path)


def login(c, handle):
    c.cookies.clear()
    assert c.post("/web/api/signin", json={"handle": handle, "password": PW}, headers=ORIGIN).status_code == 200
    return c


def runs_of(env):
    return env.store.query("SELECT base FROM tasks")


def list_repo(env, start=None):
    repos.list_repo(env.store, env.ws, URL, env.ids["ada"])
    if start:
        env.store.exec("UPDATE repos SET start_branch=?", (start,))


def test_api_refused_lists_all_and_creates_no_run(env, fake):
    fake.problems = BAD
    r = env.api.post("/api/tasks", json={"repo": URL, "prompt": "p"})
    assert r.status_code == 400
    assert r.json()["problems"] == WANT
    assert all(p["what"] in r.json()["error"] for p in WANT)
    assert runs_of(env) == []


def test_mcp_refused_same_list(env, fake):
    fake.problems = BAD
    out = env.tools["submit_task"](repo=URL, prompt="p")
    assert out["problems"] == WANT and "No GitHub token for ada" in out["error"]
    assert runs_of(env) == []


def test_web_check_and_create(env, fake):
    c = login(env.web, "bob")
    fake.problems = [BAD[0], Problem("pr_unconfirmed", "PR right unconfirmed", "Check the token", False)]
    body = {"repo": URL, "agent": "claude", "base": ""}
    r = c.post("/web/api/runs/check", json=body, headers=ORIGIN)
    assert r.status_code == 200
    assert r.json() == {"base": "main", "problems": [dataclasses.asdict(p) for p in fake.problems]}
    assert env.store.query("SELECT url FROM repos") == []  # check never lists a repo
    r = c.post("/web/api/runs", json={**body, "prompt": "p"}, headers=ORIGIN)
    assert r.status_code == 400 and r.json()["problems"][0] == WANT[0] and r.json()["error"]
    assert runs_of(env) == []
    fake.problems = fake.problems[1:]  # a warning alone does not refuse
    assert c.post("/web/api/runs", json={**body, "prompt": "p"}, headers=ORIGIN).status_code == 201
    assert [t["base"] for t in runs_of(env)] == ["main"]


def test_no_email_is_one_of_the_problems(env, fake):
    fake.problems = BAD
    c = login(env.web, "noemail")
    r = c.post("/web/api/runs", json={"repo": URL, "prompt": "p"}, headers=ORIGIN)
    assert r.status_code == 400 and r.json()["problems"] == WANT


def test_develop_setting_used_and_stored(env):
    list_repo(env, "develop")
    assert env.api.post("/api/tasks", json={"repo": URL, "prompt": "p"}).json()["base"] == "develop"
    env.tools["submit_task"](repo="acme/web", prompt="q")
    login(env.web, "bob").post("/web/api/runs", json={"repo": URL, "prompt": "r"}, headers=ORIGIN)
    assert [t["base"] for t in runs_of(env)] == ["develop"] * 3


def test_named_branch_wins(env):
    list_repo(env, "develop")
    assert env.api.post("/api/tasks", json={"repo": URL, "prompt": "p", "base": "rel"}).json()["base"] == "rel"


def test_require_pr_off_applies_start_branch_only(tmp_path, fake):
    env = make_env(tmp_path, require_pr=False)
    fake.problems = BAD
    assert env.api.post("/api/tasks", json={"repo": URL, "prompt": "p"}).json()["base"] == "HEAD"
    env.store.exec("UPDATE repos SET start_branch='develop'")
    assert env.api.post("/api/tasks", json={"repo": "acme/web.git", "prompt": "q"}).json()["base"] == "develop"
    assert fake.calls == []
    c = login(env.web, "noemail")
    r = c.post("/web/api/runs", json={"repo": URL, "prompt": "p"}, headers=ORIGIN)
    assert r.json() == {"error": members.NO_EMAIL_MSG}


def test_mcp_tool_runs_off_the_event_loop(env, fake):
    inner, on_loop = baseline.for_submit, []

    def spy(*a, **k):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return inner(*a, **k)

    who = env.who()
    with pytest.MonkeyPatch.context() as m:
        m.setattr(baseline, "for_submit", spy)
        m.setattr(auth, "current_principal", lambda: who)
        mcp = mcp_server.build_mcp(env.engine, env.store, env.settings)
        asyncio.run(mcp.call_tool("submit_task", {"repo": URL, "prompt": "p"}))
    assert on_loop == [False]


def test_start_branch_admin_only_and_clearable(env):
    list_repo(env)
    path = "/web/api/repos/acme/web/start-branch"
    c = login(env.web, "bob")
    assert c.put(path, json={"branch": "develop"}, headers=ORIGIN).status_code == 403
    c = login(env.web, "ada")
    r = c.put(path, json={"branch": "develop"}, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["repo"]["start_branch"] == "develop"
    assert [a["action"] for a in env.store.query("SELECT action FROM audit")][-1] == "repo.start_branch"
    assert c.put(path, json={"branch": None}, headers=ORIGIN).json()["repo"]["start_branch"] is None
    assert c.put(path, json={}, headers=ORIGIN).status_code == 400
    assert c.put("/web/api/repos/no/such/start-branch", json={"branch": "x"}, headers=ORIGIN).status_code == 404


def test_fetch_command_for_failed_run_with_work(env):
    tid = env.engine.submit(env.ws, URL, "p", "claude", "main", owner=env.ids["bob"]).id
    set_ = lambda result: env.store.exec("UPDATE tasks SET status='failed', result=? WHERE id=?",
                                         (result and json.dumps(result), tid))
    set_({"fetch": "git fetch origin slcloud/x"})
    assert env.tools["fetch_command"](task_id=tid) == {"command": "git fetch origin slcloud/x"}
    set_(None)
    assert env.tools["fetch_command"](task_id=tid) == {"error": "task is not done"}


def test_check_needs_session(env):
    r = env.web.post("/web/api/runs/check", json={"repo": URL}, headers=ORIGIN)
    assert r.status_code == 401


def test_real_baseline_refuses_on_every_surface(tmp_path):
    """No fake: the real baseline.for_submit, with no token saved (so no network is needed)."""
    env = make_env(tmp_path)

    def no_net(*a):
        raise errors.Rejected("unreachable")

    with pytest.MonkeyPatch.context() as m:
        m.setattr(hostapi, "urllib_http", no_net)
        r = env.api.post("/api/tasks", json={"repo": URL, "prompt": "p"})
        assert r.status_code == 400 and r.json()["problems"] and r.json()["error"]
        assert {"code", "what", "fix"} == set(r.json()["problems"][0])
        r = login(env.web, "bob").post("/web/api/runs/check", json={"repo": URL}, headers=ORIGIN)
        assert r.status_code == 200 and r.json()["problems"][0]["blocks"] is True
    assert runs_of(env) == [] and env.store.query("SELECT url FROM repos") == []


def test_real_baseline_names_the_callers_missing_token(tmp_path, monkeypatch):
    """No fake: the API caller is bob, who has saved no token."""
    env = make_env(tmp_path)

    def no_net(*a):
        raise errors.Rejected("unreachable")

    monkeypatch.setattr(hostapi, "urllib_http", no_net)
    r = env.api.post("/api/tasks", json={"repo": URL, "prompt": "p"})
    assert r.status_code == 400
    assert "no_token" in [p["code"] for p in r.json()["problems"]]
    assert runs_of(env) == []


def test_real_baseline_passes_and_stores_the_real_branch(tmp_path):
    """No fake: a saved token, a model key and a fake git host."""
    env = make_env(tmp_path)
    vault = Vault(env.store, "k")
    vault.set(env.ws, "anthropic", "sk-ant-test")
    account = SimpleNamespace(login="bob", name="Bob", email="bob@example.com", expires_at=None)
    GitCreds(env.store, vault, lambda *a: account).save(env.ids["bob"], "github", "ghp_x")
    asked = []

    def host(method, url, headers, body):
        asked.append((method, url))
        return 200, {"default_branch": "trunk"}

    with pytest.MonkeyPatch.context() as m:
        m.setattr(hostapi, "urllib_http", host)
        assert env.api.post("/api/tasks", json={"repo": URL, "prompt": "p"}).json()["base"] == "trunk"
        env.store.exec("UPDATE repos SET start_branch='develop'")
        assert "task_id" in env.tools["submit_task"](repo="acme/web", prompt="q")
    assert [t["base"] for t in runs_of(env)] == ["trunk", "develop"]
    assert asked and all(method == "GET" for method, _ in asked)


def test_api_null_base_means_the_default(env, fake):
    assert env.api.post("/api/tasks", json={"repo": URL, "prompt": "p", "base": None}).status_code == 200
    assert fake.calls[-1][4] == "HEAD"


@pytest.mark.parametrize(("extra", "error"), [
    ({"agent": "codex", "orchestrator": "human"}, "human orchestration requires claude"),
    ({"agent": "nope"}, "unknown agent"),
    ({"orchestrator": "robot"}, "orchestrator must be ai or human"),
    ({"name": "Not A Name"}, "name must be"),
])
def test_wrong_request_is_refused_before_the_baseline(env, fake, extra, error):
    fake.problems = BAD
    body = {"repo": URL, "prompt": "p", **extra}
    answers = [env.api.post("/api/tasks", json=body)]
    web = login(env.web, "bob")
    if extra.get("orchestrator") != "robot":  # the web takes anything but "ai" as human
        answers.append(web.post("/web/api/runs", json={"orchestrator": "ai", **body}, headers=ORIGIN))
    for r in answers:
        assert r.status_code == 400 and error in r.json()["error"], r.text
        assert "problems" not in r.json()
    if "name" not in extra:  # MCP takes no name
        out = env.tools["submit_task"](**body)
        assert error in out["error"] and "problems" not in out
    assert fake.calls == [] and runs_of(env) == []
