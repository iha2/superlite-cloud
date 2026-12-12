"""F-T18-1: integration gaps across the plan-2 modules."""
import inspect
import socket
import subprocess
import time
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.testclient import TestClient

from repo_helpers import register_repo
from slcloud import (accounts, analytics, auth, errors, members, metrics, migrate, operator, repos, vault,
                     webauth, webhooks)
from slcloud.api import create_app
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store
from slcloud.webapi import common, operator_routes, product, runs as web_runs

ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"


@pytest.fixture
def st(tmp_path):
    return Store(str(tmp_path / "s.db"))


# 1. error types

def test_conflict_maps_409(st):
    assert issubclass(errors.Conflict, errors.BadTransition) and issubclass(errors.BadRequest, errors.Rejected)
    assert operator.Conflict is errors.Conflict and metrics.BadRequest is errors.BadRequest
    assert analytics.BadRequest is errors.BadRequest
    for mod in (metrics, operator, analytics, operator_routes):
        assert "getattr(errors" not in inspect.getsource(mod)

    async def conflict():
        raise errors.Conflict("nope")

    async def bad():
        raise errors.BadRequest("bad")

    import asyncio
    for mapped in (web_runs.mapped, operator_routes.mapped):
        with pytest.raises(common.ApiError) as e:
            asyncio.run(mapped(conflict)())
        assert e.value.status == 409
        with pytest.raises(common.ApiError) as e:
            asyncio.run(mapped(bad)())
        assert e.value.status == 400

    settings = Settings(data_dir=".", db_path="x", work_dir="w", master_key="k")
    p = auth.Principal("w", "admin", "m", "h")
    app = create_app(settings, st, Engine(st), lambda: p)

    @app.get("/boom")
    def boom():
        raise errors.Conflict("clash")

    r = TestClient(app).get("/boom")
    assert r.status_code == 409 and r.json() == {"error": "clash"}

    from slcloud import mcp_server
    st.exec("INSERT INTO members(id,workspace,handle,email,role) VALUES(?,?,?,?,?)",
            ("m", "w", "h", "h@example.com", "admin"))

    class Eng:
        def submit(self, *a, **k):
            raise errors.Conflict("clash")

    tools = mcp_server.tools(Eng(), st, settings, lambda: p)
    assert tools["submit_task"]("https://github.com/a/b", "x") == {"error": "clash"}


# 3. deleted workspaces

def test_deleted_workspace_locks_sessions(st):
    ws = auth.create_workspace(st, "demo")
    mid = members.create_member(st, ws, "boss", "b@x.io", "admin")
    st.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), mid))
    operator.bootstrap(st, mid)
    other = auth.create_workspace(st, "other")
    op2 = members.create_member(st, other, "op2", "o@x.io", "admin")
    st.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), op2))  # enrolled first
    operator.grant(st, op2, mid)
    now = time.time()
    sid = accounts.sign_in(st, "boss", PW, now)
    assert sid
    code = accounts.create_invite(st, mid, now)
    request = SimpleNamespace(cookies={"sid": sid})
    who = webauth.session_principal(st, None)
    assert who(request).member == mid
    operator.delete_workspace(st, ws, op2)
    assert who(request) is None
    assert accounts.sign_in(st, "boss", PW, now) is None
    assert accounts.invite_info(st, code, now) is None
    deps = {"store": st}
    req = SimpleNamespace(cookies={"sid": sid}, state=SimpleNamespace(webdeps=deps))
    assert common.session_who(req) is None


# 4. run_metrics columns

def test_metrics_cost_source_stored(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    register_repo(st, "w_1", "m_1", "https://github.com/a/b")
    t = Engine(st).submit("w_1", "https://github.com/a/b", "p", "claude", "main", owner="m_1", name="r")
    st.exec("UPDATE tasks SET status='done', created=?, updated=? WHERE id=?",
            ("2099-01-01T00:00:00+00:00", "2099-01-01T00:03:00+00:00", t.id))
    assert migrate.has_column(st, "run_metrics", "cost_source") and migrate.has_column(st, "run_metrics", "duration_s")
    metrics.record_run(st, t.id, {"cost_usd": 0.5, "model": "x"})
    r = st.query("SELECT cost_source, duration_s FROM run_metrics WHERE task=?", (t.id,))[0]
    assert r == {"cost_source": "reported", "duration_s": 180.0}
    metrics.record_run(st, t.id, None)
    assert st.query("SELECT cost_source FROM run_metrics")[0]["cost_source"] == "none"


# 5. keys.set_at

def test_keys_set_at_migrated(tmp_path):
    st = Store(str(tmp_path / "s.db"), migrate=False)
    assert not migrate.has_column(st, "keys", "set_at")
    assert "set_at" in [c[1] for c in migrate.COLUMNS]
    assert "ALTER" not in inspect.getsource(vault)
    first = migrate.apply(st, str(tmp_path), "0.2.0")
    assert "keys.set_at" in first
    assert migrate.apply(st, str(tmp_path), "0.2.0") == []
    v = vault.Vault(st, "k" * 44)
    v.set("w", "openai", "sk-abcd1234")
    assert v.info("w")[0]["set_at"]


# 6. webhook DNS rebinding

def test_hook_pins_resolved_ip(st):
    st.exec("INSERT INTO webhooks(id,workspace,url,secret) VALUES('h1','demo','https://hooks.example.com:8443/x?a=1','S')")
    answers = [["93.184.216.34"], ["10.0.0.5"]]  # the second lookup would be the rebind
    lookups = []

    def resolve(host, port, proto=0):
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (answers[min(len(lookups) - 1, 1)][0], port))]

    seen = {}

    def post(url, **kw):
        seen["url"], seen["kw"] = url, kw
        return SimpleNamespace(status_code=204)

    assert webhooks.test_hook(st, "demo", "h1", post=post, resolve=resolve) == {"ok": True, "status": 204}
    assert seen["url"] == "https://93.184.216.34:8443/x?a=1"
    assert seen["kw"]["headers"]["Host"] == "hooks.example.com:8443"
    assert seen["kw"]["extensions"] == {"sni_hostname": "hooks.example.com"}
    assert lookups == ["hooks.example.com"]  # resolved once, so nothing can change under the connect


# 7. removed members

def test_remove_member_drops_shares(st):
    ws = auth.create_workspace(st, "demo")
    admin = members.create_member(st, ws, "boss", "b@x.io", "admin")
    pat = members.create_member(st, ws, "pat", "p@x.io", "member")
    keep = members.create_member(st, ws, "kim", "k@x.io", "member")
    for m in (pat, keep):
        st.exec("INSERT INTO run_shares(task,member,level,at) VALUES('t_1',?,'view','x')", (m,))
    members.remove(st, pat, admin)
    assert [r["member"] for r in st.query("SELECT member FROM run_shares")] == [keep]


# 8. repo checks

def _fake_run(stdout="", code=0, exc=None):
    calls = []

    def run(args, timeout):
        calls.append((args, timeout))
        if exc:
            raise exc
        return subprocess.CompletedProcess(args, code, stdout, "")

    run.calls = calls
    return run


def test_repo_check_unit(monkeypatch):
    run = _fake_run("ref: refs/heads/trunk\tHEAD\nabc\tHEAD\n")
    monkeypatch.setattr(repos, "_run", run)
    out = repos.check("https://github.com/acme/app.git")
    assert out == {"read": True, "push": None, "default_branch": "trunk", "error": None}
    (args, timeout), = run.calls
    assert args[:2] == ["ls-remote", "--symref"] and "https://github.com/acme/app" in args and timeout > 0
    monkeypatch.setattr(repos, "_run", _fake_run(code=128))
    assert repos.check("git@github.com:acme/app")["read"] is False
    monkeypatch.setattr(repos, "_run", _fake_run(exc=subprocess.TimeoutExpired("git", 20)))
    assert repos.check("https://github.com/acme/app")["error"]
    with pytest.raises(errors.Rejected):
        repos.check("-oProxyCommand=x")


@pytest.fixture
def web(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    deps = {"store": store, "settings": settings, "engine": Engine(store), "vault": object()}

    async def guard(request: Request):
        request.state.webdeps = deps
        if request.method in common.UNSAFE:
            common.check_origin(request)

    router = APIRouter(prefix="/web/api", route_class=common.JsonRoute, dependencies=[Depends(guard)])
    product.register(router, deps)
    app = FastAPI()
    app.include_router(router)
    ws = auth.create_workspace(store, "acme")
    ids = {}
    for h, role in (("ada", "admin"), ("bob", "member")):
        ids[h] = members.create_member(store, ws, h, f"{h}@example.com", role)
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), ids[h]))
    with TestClient(app, base_url="http://testserver") as c:
        yield c, store, ws, ids


def _as(c, store, handle):
    c.cookies.clear()
    c.cookies.set("sid", accounts.sign_in(store, handle, PW, time.time()))


def test_repo_check_routes(web, monkeypatch):
    c, store, ws, ids = web
    run = _fake_run("ref: refs/heads/main\tHEAD\n")
    monkeypatch.setattr(repos, "_run", run)
    _as(c, store, "ada")
    r = c.post("/web/api/repos/check", json={"url": "https://github.com/acme/app"}, headers=ORIGIN)
    assert r.status_code == 200
    assert r.json() == {"read": True, "push": None, "default_branch": "main", "error": None}
    assert c.post("/web/api/repos", json={"url": "https://github.com/acme/app"}, headers=ORIGIN).status_code == 200
    monkeypatch.setattr(repos, "_run", _fake_run(code=128))
    r = c.post("/web/api/repos/acme/app/recheck", headers=ORIGIN)
    assert r.status_code == 200 and r.json()["read"] is False and r.json()["push"] is None
    row = store.query("SELECT read_ok, push_ok, error FROM repos")[0]
    assert row["read_ok"] == 0 and row["push_ok"] is None and row["error"]
    assert c.post("/web/api/repos/acme/nope/recheck", headers=ORIGIN).status_code == 404
    _as(c, store, "bob")  # a member: the Add repo dialog checks access for anyone
    monkeypatch.setattr(repos, "_run", run)
    assert c.post("/web/api/repos/check", json={"url": "https://github.com/acme/app"}, headers=ORIGIN).status_code == 200
    assert c.post("/web/api/repos/acme/app/recheck", headers=ORIGIN).status_code == 403


def test_repo_check_invalid_url(web, monkeypatch):
    c, store, ws, ids = web
    run = _fake_run()
    monkeypatch.setattr(repos, "_run", run)
    _as(c, store, "ada")
    for bad in ("-oProxyCommand=x", "ftp://x.io/a", "file:///etc/passwd", "https://x.io"):
        r = c.post("/web/api/repos/check", json={"url": bad}, headers=ORIGIN)
        assert r.status_code == 400, bad
    assert c.post("/web/api/repos/check", json={}, headers=ORIGIN).status_code == 400
    assert run.calls == []
