

# ---- group B: product routes, analytics routes, repos (F-PRB-1) ----
import time as _time
from repo_helpers import REPO as _REPO, register_repo as _register_repo
from types import SimpleNamespace

from slcloud import accounts as _accounts, auth as _auth, keytest as _keytest, members as _members
from slcloud import learning as _learning, operator as _operator, repos as _repos, webhooks as _webhooks
from slcloud.api import create_app as _create_app
from slcloud.config import Settings as _Settings
from slcloud.engine import Engine as _Engine
from slcloud.store import Store as _Store
from slcloud.webapi import common as _common, product as _product
from fastapi import APIRouter as _APIRouter, Depends as _Depends, FastAPI as _FastAPI, Request as _Request
from fastapi.testclient import TestClient as _TestClient
import pytest as _pytest

_ORIGIN = {"Origin": "http://testserver"}
_PW = "correct horse battery"


class _Vault:
    def __init__(self):
        self.keys = {}

    def info(self, ws):
        return [{"provider": p, "last4": k[-4:], "set_at": "2026-12-11T00:00:00Z"}
                for (w, p), k in self.keys.items() if w == ws]

    def set(self, ws, provider, key):
        self.keys[(ws, provider)] = key
        return key[-4:]

    def delete(self, ws, provider):
        return self.keys.pop((ws, provider), None) is not None


@_pytest.fixture
def b1(tmp_path):
    store = _Store(str(tmp_path / "s.db"))
    settings = _Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                         master_key="k", sandbox="process", public_url="http://testserver")
    vault = _Vault()
    deps = {"store": store, "settings": settings, "engine": _Engine(store), "vault": vault}

    async def guard(request: _Request):
        request.state.webdeps = deps
        if request.method in _common.UNSAFE:
            _common.check_origin(request)

    router = _APIRouter(prefix="/web/api", route_class=_common.JsonRoute, dependencies=[_Depends(guard)])
    _product.register(router, deps)
    app = _FastAPI()
    app.include_router(router)
    ws = _auth.create_workspace(store, "acme")
    ids = {}
    for h, role in (("ada", "admin"), ("bob", "member")):
        ids[h] = _members.create_member(store, ws, h, f"{h}@example.com", role)
        store.exec("UPDATE members SET password=? WHERE id=?", (_accounts.hash_password(_PW), ids[h]))
    tok = _auth.create_token(store, ws, "member", ids["bob"], "t")
    api = _create_app(settings, store, deps["engine"], lambda: _auth.Principal(ws, "member", ids["bob"], "bob"))
    with _TestClient(app, base_url="http://testserver") as c, _TestClient(api) as a:
        yield SimpleNamespace(c=c, a=a, store=store, ws=ws, ids=ids, tok=tok, vault=vault)


def _as(b1, handle):
    sid = _accounts.sign_in(b1.store, handle, _PW, _time.time())
    b1.c.cookies.clear()
    b1.c.cookies.set("sid", sid)
    return b1.c


def _metric(store, ws, member, n, day="2026-12-10"):
    for i in range(n):
        store.exec("INSERT INTO run_metrics(task,workspace,started_by,owner,agent,repo,outcome,created,ended,"
                   "total_min,cost_usd) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (f"{ws}-{member}-{i}", ws, member, member, "claude", "r", "done", day + "T00:00:00Z",
                    day + "T01:00:00Z", 2, 0.5))


def test_r1_analytics_forwards_workspace_and_limit(b1):
    _metric(b1.store, b1.ws, b1.ids["ada"], 5)
    c = _as(b1, "ada")
    assert len(c.get("/web/api/analytics?limit=2").json()["rows"]) == 2
    assert c.get("/web/api/analytics?limit=x").status_code == 400
    assert c.get("/web/api/analytics?workspace=other").status_code == 403  # a foreign workspace stays refused
    assert c.get("/web/api/analytics?workspace=all").status_code == 403
    b1.store.exec("INSERT INTO operators(member,granted_by,at) VALUES(?,?,?)", (b1.ids["ada"], "t", "now"))
    other = _auth.create_workspace(b1.store, "zeta")
    _metric(b1.store, other, "m-z", 3)
    assert len(c.get(f"/web/api/analytics?workspace={other}").json()["rows"]) == 3
    assert len(c.get("/web/api/analytics").json()["rows"]) == 5  # an operator's default is their own workspace
    assert len(c.get("/web/api/analytics?workspace=all").json()["rows"]) == 8


def test_r1_bearer_analytics_forwards_workspace_and_limit(b1):
    _metric(b1.store, b1.ws, b1.ids["bob"], 4)
    h = {"Authorization": f"Bearer {b1.tok}"}
    assert len(b1.a.get("/api/analytics?limit=3", headers=h).json()["rows"]) == 3
    assert b1.a.get("/api/analytics?limit=x", headers=h).status_code == 400
    r = b1.a.get("/api/analytics?workspace=all", headers=h)
    assert r.status_code == 403 and r.json() == {"error": "Forbidden"}
    assert b1.a.get("/api/analytics?workspace=other", headers=h).status_code == 403


def test_r1_stats_reads_rows_and_pages(b1, monkeypatch):
    from slcloud import analytics
    monkeypatch.setattr(analytics, "MAX_LIMIT", 2)
    day = _time.strftime("%Y-%m-%d", _time.gmtime())
    _metric(b1.store, b1.ws, b1.ids["ada"], 5, day)
    out = _as(b1, "ada").get("/web/api/stats?range=7d").json()
    assert out["runs"] == 5 and out["done"] == 5 and out["cost_usd"] == 2.5


def test_r1_repo_list_reports_persisted_check_and_live_runs(b1, monkeypatch):
    _repos.add_repo(b1.store, b1.ws, "https://github.com/acme/app", b1.ids["ada"])
    monkeypatch.setattr(_repos, "check", lambda url: {"read": False, "push": None, "default_branch": None,
                                                     "error": "cannot read the repository"})
    _repos.recheck(b1.store, b1.ws, "https://github.com/acme/app")
    b1.store.exec("INSERT INTO tasks(id,workspace,owner,repo,status,created,name) VALUES('t1',?,?,?,?,?,'n1')",
                  (b1.ws, b1.ids["ada"], "https://github.com/acme/app", "running", "2026-12-11"))
    r = _as(b1, "ada").get("/web/api/repos").json()[0]
    assert r["read"] is False and r["error"] == "cannot read the repository" and r["live_runs"] == 1
    monkeypatch.setattr(_repos, "check", lambda url: {"read": True, "push": None, "default_branch": "trunk",
                                                     "error": None})
    _repos.recheck(b1.store, b1.ws, "https://github.com/acme/app")
    r = b1.c.get("/web/api/repos").json()[0]
    assert r["read"] is True and r["default_branch"] == "trunk" and r["error"] is None


def test_r1_members_read_keys_without_tails(b1):
    b1.vault.set(b1.ws, "openai", "sk-secret-wxyz")
    c = _as(b1, "bob")
    r = c.get("/web/api/provider-keys")
    assert r.status_code == 200 and "wxyz" not in r.text
    assert {k["provider"]: bool(k["masked"]) for k in r.json()}["openai"] is True
    assert c.put("/web/api/provider-keys/openai", json={"key": "k"}, headers=_ORIGIN).status_code == 403
    assert "wxyz" in _as(b1, "ada").get("/web/api/provider-keys").text


def test_r1_key_replacement_is_tested_and_keeps_old_key(b1, monkeypatch):
    b1.vault.set(b1.ws, "openai", "sk-good-0000")
    seen = []
    monkeypatch.setattr(_keytest, "test_key", lambda p, k: (seen.append((p, k)) or (False, "HTTP 401")))
    c = _as(b1, "ada")
    r = c.put("/web/api/provider-keys/openai", json={"key": "sk-typo-1111"}, headers=_ORIGIN)
    assert r.status_code == 400 and "HTTP 401" in r.json()["error"] and seen == [("openai", "sk-typo-1111")]
    assert b1.vault.keys[(b1.ws, "openai")] == "sk-good-0000"
    monkeypatch.setattr(_keytest, "test_key", lambda p, k: (True, "works"))
    assert c.put("/web/api/provider-keys/openai", json={"key": "sk-new-2222"}, headers=_ORIGIN).status_code == 200
    assert b1.vault.keys[(b1.ws, "openai")] == "sk-new-2222"


def test_r1_test_hook_runs_off_the_event_loop(b1, monkeypatch):
    import threading
    b1.store.exec("INSERT INTO webhooks(id,workspace,url,secret) VALUES('h1',?,?,?)",
                  (b1.ws, "https://hooks.example.com/x", "s"))
    where = []
    monkeypatch.setattr(_webhooks, "test_hook",
                        lambda s, ws, h: where.append(threading.current_thread()) or {"ok": True, "status": 200})
    r = _as(b1, "ada").post("/web/api/webhooks/h1/test", headers=_ORIGIN)
    assert r.status_code == 200 and where and where[0] is not threading.main_thread()
    assert where[0].name != "MainThread"


def test_r1_members_read_approved_lessons_only(b1):
    a = _learning.propose(b1.store, b1.ws, b1.ids["ada"], "approved one")["id"]
    _learning.propose(b1.store, b1.ws, b1.ids["ada"], "still held")
    _learning.approve(b1.store, b1.ws, a, b1.ids["ada"])
    c = _as(b1, "bob")
    r = c.get("/web/api/lessons")
    assert r.status_code == 200 and [x["text"] for x in r.json()] == ["approved one"]
    assert c.post(f"/web/api/lessons/{a}/withdraw", headers=_ORIGIN).status_code == 403
    assert len(_as(b1, "ada").get("/web/api/lessons").json()) == 2


# ---- group A: security, operators, webhooks (F-PRA-1) ----
import time as _a_time
import types as _a_types

import pytest as _a_pytest
from fastapi import FastAPI as _a_FastAPI
from fastapi.testclient import TestClient as _a_TestClient

from slcloud import accounts as _a_accounts, auth as _a_auth, keytest as _a_keytest, members as _a_members
from slcloud import migrate as _a_migrate, operator as _a_operator, stream as _a_stream, webapi as _a_webapi
from slcloud import webhooks as _a_webhooks
from slcloud.config import Settings as _a_Settings
from slcloud.engine import Engine as _a_Engine
from slcloud.errors import Conflict as _a_Conflict
from slcloud.store import Store as _a_Store
from slcloud.vault import Vault as _a_Vault
from slcloud.webapi import operator_routes as _a_routes

_A_ORIGIN = {"Origin": "http://testserver"}
_A_PW = "correct horse battery"
_A_BASE = "/web/api/operator"


@_a_pytest.fixture
def a_env(tmp_path, monkeypatch):
    store = _a_Store(str(tmp_path / "s.db"))
    _a_migrate.apply(store, "", "test")
    settings = _a_Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                           master_key="k", sandbox="process", public_url="http://testserver")
    engine = _a_Engine(store)
    app = _a_FastAPI()
    app.include_router(_a_webapi.make_router({"store": store, "settings": settings, "engine": engine,
                                              "vault": _a_Vault(store, "k")}))
    ops = _a_auth.create_workspace(store, "ops")
    acme = _a_auth.create_workspace(store, "acme")
    ids = {"op": _a_members.create_member(store, ops, "op1", "op1@example.com", "admin"),
           "op2": _a_members.create_member(store, ops, "op2", "op2@example.com", "member"),
           "ada": _a_members.create_member(store, acme, "ada", "ada@example.com", "admin"),
           "bob": _a_members.create_member(store, acme, "bob", "bob@example.com", "member")}
    for m in ids.values():
        store.exec("UPDATE members SET password=? WHERE id=?", (_a_accounts.hash_password(_A_PW), m))
    _a_operator.bootstrap(store, ids["op"])
    _register_repo(store, ops, ids["op"])
    _register_repo(store, acme, ids["ada"])
    # only claude and codex are installed in the worker sandbox
    monkeypatch.setattr(_a_routes, "_installed", lambda data_dir: {
        name: f"{name} 1.2.3" if name in ("claude", "codex") else None
        for name in ("claude", "codex", "gemini", "cursor")})
    tested = []
    monkeypatch.setattr(_a_keytest, "test_key",
                        lambda provider, key, **kw: (tested.append((provider, key)) or
                                                     ((True, "works") if key.startswith("good") else
                                                      (False, f"HTTP 401 for {key}"))))
    with _a_TestClient(app, base_url="http://testserver") as c:
        yield _a_types.SimpleNamespace(c=c, store=store, ids=ids, ws={"ops": ops, "acme": acme},
                                       engine=engine, tested=tested)


def _a_login(env, handle):
    env.c.cookies.clear()
    assert env.c.post("/web/api/signin", json={"handle": handle, "password": _A_PW},
                      headers=_A_ORIGIN).status_code == 200


# c4893985577: promotion spends earlier invites and needs a finished sign-up
def test_a_c577_grant_spends_old_invites_and_needs_enrollment(a_env):
    st, ids = a_env.store, a_env.ids
    code = _a_accounts.create_invite(st, ids["bob"], _a_time.time())  # held back by a workspace admin
    _a_operator.grant(st, ids["bob"], ids["op"])
    assert _a_accounts.invite_info(st, code, _a_time.time()) is None
    with _a_pytest.raises(ValueError):
        _a_accounts.redeem(st, code, "a brand new password", _a_time.time())
    fresh = _a_members.create_member(st, a_env.ws["acme"], "newbie", None, "member")  # invited, never signed up
    _a_accounts.create_invite(st, fresh, _a_time.time())
    with _a_pytest.raises(_a_Conflict):
        _a_operator.grant(st, fresh, ids["op"])
    assert not _a_operator.is_operator(st, fresh)


# c4893985663: an operator in a soft-deleted workspace does not count as the remaining one
def test_a_c663_revoke_ignores_operators_in_deleted_workspaces(a_env):
    st, ids = a_env.store, a_env.ids
    _a_operator.grant(st, ids["ada"], ids["op"])  # operators in ops and in acme
    _a_operator.delete_workspace(st, a_env.ws["acme"], ids["op"])
    with _a_pytest.raises(_a_Conflict):
        _a_operator.revoke(st, ids["op"], ids["op"])
    assert _a_operator.is_operator(st, ids["op"])


# c4893985705: no soft delete while the workspace still has live runs
def test_a_c705_delete_refused_with_live_runs(a_env):
    st, ids = a_env.store, a_env.ids
    _a_operator.grant(st, ids["ada"], ids["op"])
    t = a_env.engine.submit(a_env.ws["ops"], _REPO, "p", "claude", "main", owner=ids["op2"], name="busy")
    with _a_pytest.raises(_a_Conflict, match="live runs"):
        _a_operator.delete_workspace(st, a_env.ws["ops"], ids["ada"])  # an operator from another workspace
    a_env.engine.cancel(a_env.ws["ops"], t.id)
    assert _a_operator.delete_workspace(st, a_env.ws["ops"], ids["ada"])["deleted_at"]


# c4893985752: the shared stream liveness check sees workspace deletion
def test_a_c752_open_stream_closes_on_workspace_delete(a_env):
    st, ids = a_env.store, a_env.ids
    assert _a_stream._member_ok(st, ids["bob"])
    _a_operator.delete_workspace(st, a_env.ws["acme"], ids["op"])
    assert not _a_stream._member_ok(st, ids["bob"])
    who = _a_types.SimpleNamespace(workspace=a_env.ws["acme"], member=ids["bob"], role="member", handle="bob")
    lines = _a_stream._workspace_lines(st, who, 0, lambda: _a_stream._member_ok(st, ids["bob"]), lambda s: None)
    assert list(lines) == []  # the open workspace stream ends instead of serving a deleted workspace


# c4893985812: a cross-workspace removal hands runs to an admin of that workspace
def test_a_c812_operator_remove_keeps_owner_in_workspace(a_env):
    st, ids = a_env.store, a_env.ids
    t = a_env.engine.submit(a_env.ws["acme"], _REPO, "p", "claude", "main", owner=ids["bob"], name="job")
    _a_login(a_env, "op1")
    assert a_env.c.delete(f"{_A_BASE}/workspaces/{a_env.ws['acme']}/members/{ids['bob']}", headers=_A_ORIGIN).status_code == 200
    row = st.query("SELECT owner, started_by FROM tasks WHERE id=?", (t.id,))[0]
    assert row["owner"] == ids["ada"] and row["started_by"] == ids["bob"]
    assert st.query("SELECT actor FROM audit WHERE action='member.remove'")[0]["actor"] == ids["op"]


# c4893985873: real deliveries get the same public-address and pinning policy as Test
def test_a_c873_notifier_refuses_private_hosts_and_pins(a_env):
    st = a_env.store
    st.exec("INSERT INTO webhooks(id,workspace,url,secret) VALUES('h1','w1','http://127.0.0.1:8787/x','s')")
    st.exec("INSERT INTO webhooks(id,workspace,url,secret) VALUES('h2','w1','https://hooks.example.com/y','s')")

    def resolve(host, port, **kw):
        return [(2, 1, 6, "", ("127.0.0.1" if host == "127.0.0.1" else "93.184.216.34", port))]

    calls = []
    task = _a_types.SimpleNamespace(workspace="w1", public=lambda: {"id": "t"})
    _a_webhooks.Notifier(st, post=lambda url, **kw: calls.append((url, kw)), resolve=resolve)(task)
    assert [u for u, _ in calls] == ["https://93.184.216.34/y"]
    kw = calls[0][1]
    assert kw["headers"]["Host"] == "hooks.example.com" and kw["extensions"] == {"sni_hostname": "hooks.example.com"}
    assert kw["follow_redirects"] is False


# c4893986244: admin handle validated first; workspace, admin and invite created together
def test_a_c244_workspace_create_handle_and_atomic(a_env, monkeypatch):
    _a_login(a_env, "op1")
    c, st = a_env.c, a_env.store
    r = c.post(f"{_A_BASE}/workspaces", json={"name": "jd", "admin_email": "jane.doe@example.com"}, headers=_A_ORIGIN)
    assert r.status_code == 200, r.text
    assert st.query("SELECT role FROM members WHERE handle='jane-doe'") == [{"role": "admin"}]
    r = c.post(f"{_A_BASE}/workspaces", json={"name": "taken", "admin_email": "ada@other.com"}, headers=_A_ORIGIN)
    assert r.status_code == 200, r.text  # ada is used: the next free handle is allocated
    assert st.query("SELECT email FROM members WHERE handle='ada-2'") == [{"email": "ada@other.com"}]

    def boom(*a, **kw):
        raise ValueError("invite store down")
    monkeypatch.setattr(_a_accounts, "create_invite", boom)
    r = c.post(f"{_A_BASE}/workspaces", json={"name": "half", "admin_email": "half@example.com"}, headers=_A_ORIGIN)
    assert r.status_code == 400
    assert st.query("SELECT 1 FROM workspaces WHERE name='half'") == []
    assert st.query("SELECT 1 FROM members WHERE handle='half'") == []
    monkeypatch.undo()
    r = c.post(f"{_A_BASE}/workspaces", json={"name": "half", "admin_email": "half@example.com"}, headers=_A_ORIGIN)
    assert r.status_code == 200, r.text


# c4893986303: workspace-qualified operator run detail and actions
def test_a_c303_operator_run_detail_and_actions(a_env):
    st, ids = a_env.store, a_env.ids
    a_env.engine.submit(a_env.ws["acme"], _REPO, "fix the bug", "claude", "main", owner=ids["bob"], name="fix")
    _a_login(a_env, "op1")
    c = a_env.c
    assert c.get("/web/api/runs/bob/fix").status_code == 404  # the operator's own workspace has no such run
    d = c.get(f"{_A_BASE}/workspaces/{a_env.ws['acme']}").json()
    assert [(r["ref"], r["access"]) for r in d["runs"]] == [("bob/fix", "owner")]
    r = c.get(f"{_A_BASE}/workspaces/{a_env.ws['acme']}/runs/bob/fix")
    assert r.status_code == 200 and r.json()["prompt"] == "fix the bug" and r.json()["access"] == "owner"
    assert c.post(f"{_A_BASE}/workspaces/{a_env.ws['acme']}/runs/bob/fix/nudge", json={"text": "hi"},
                  headers=_A_ORIGIN).status_code == 202
    assert c.post(f"{_A_BASE}/workspaces/{a_env.ws['acme']}/runs/bob/fix/cancel", json={}, headers=_A_ORIGIN).status_code == 202
    assert st.query("SELECT status FROM tasks WHERE name='fix'")[0]["status"] == "cancelled"
    assert st.query("SELECT actor, workspace FROM audit WHERE action='run.cancel'") == [
        {"actor": ids["op"], "workspace": a_env.ws["acme"]}]
    assert c.get(f"{_A_BASE}/workspaces/{a_env.ws['ops']}/runs/bob/fix").status_code == 404  # qualified by workspace
    assert c.request("DELETE", f"{_A_BASE}/workspaces/{a_env.ws['acme']}/runs/bob/fix", headers=_A_ORIGIN).status_code == 200
    _a_login(a_env, "ada")
    a_env.engine.submit(a_env.ws["acme"], _REPO, "p", "claude", "main", owner=ids["bob"], name="two")
    assert c.get(f"{_A_BASE}/workspaces/{a_env.ws['acme']}/runs/bob/two").status_code == 403
    assert c.post(f"{_A_BASE}/workspaces/{a_env.ws['acme']}/runs/bob/two/cancel", json={}, headers=_A_ORIGIN).status_code == 403


# c4893986352: members and admins get a sanitized agent inventory; writes stay operator-only
def test_a_c352_agent_inventory_for_everyone(a_env):
    _a_login(a_env, "op1")
    assert a_env.c.put("/web/api/agent-tokens/claude", json={"token": "good-secret-9876"},
                       headers=_A_ORIGIN).status_code == 200
    op_rows = {r["agent"]: r for r in a_env.c.get("/web/api/agent-tokens").json()}
    assert op_rows["claude"]["masked"].endswith("9876") and op_rows["claude"]["set_by"]
    for who in ("ada", "bob"):
        _a_login(a_env, who)
        r = a_env.c.get("/web/api/agent-tokens")
        assert r.status_code == 200 and "9876" not in r.text
        rows = {x["agent"]: x for x in r.json()}
        assert rows["claude"]["ready"] and rows["claude"]["masked"] is None and rows["claude"]["set_by"] is None
        assert a_env.c.put("/web/api/agent-tokens/claude", json={"token": "good-x"},
                           headers=_A_ORIGIN).status_code == 403
        assert a_env.c.delete("/web/api/agent-tokens/claude", headers=_A_ORIGIN).status_code == 403
    a_env.c.cookies.clear()
    assert a_env.c.get("/web/api/agent-tokens").status_code == 401


# c4893986408: rows are agents, from the installed-agent probe, with versions
def test_a_c408_agent_rows_from_install_probe(a_env):
    _a_login(a_env, "op1")
    c = a_env.c
    assert c.put("/web/api/agent-tokens/gemini", json={"token": "good-gem-1111"}, headers=_A_ORIGIN).status_code == 200
    assert c.put("/web/api/agent-tokens/codex", json={"token": "good-oai-2222"}, headers=_A_ORIGIN).status_code == 200
    rows = {r["agent"]: r for r in c.get("/web/api/agent-tokens").json()}
    assert set(rows) == {"claude", "codex", "gemini", "cursor"}
    assert rows["claude"]["installed"] and rows["claude"]["version"] == "claude 1.2.3"
    assert rows["gemini"]["installed"] is False and rows["gemini"]["version"] is None
    assert rows["gemini"]["ready"] is False and "not installed" in rows["gemini"]["hint"]
    assert rows["codex"]["ready"] and rows["codex"]["masked"].endswith("2222")  # codex runs on the openai token
    assert a_env.store.query("SELECT agent FROM factory_tokens ORDER BY agent") == [{"agent": "gemini"},
                                                                                   {"agent": "openai"}]
    assert c.put("/web/api/agent-tokens/nope", json={"token": "good"}, headers=_A_ORIGIN).status_code == 404


# c4893986466: a token is tested with its provider before it replaces the stored one
def test_a_c466_token_tested_before_save(a_env):
    _a_login(a_env, "op1")
    c, st = a_env.c, a_env.store
    assert c.put("/web/api/agent-tokens/claude", json={"token": "good-first-1111"}, headers=_A_ORIGIN).status_code == 200
    r = c.put("/web/api/agent-tokens/claude", json={"token": "junk-text-2222"}, headers=_A_ORIGIN)
    assert r.status_code == 400 and "junk-text" not in r.text
    assert a_env.tested[-1] == ("anthropic", "junk-text-2222")
    assert st.query("SELECT last4 FROM factory_tokens WHERE agent='anthropic'") == [{"last4": "1111"}]
    row = next(x for x in c.get("/web/api/agent-tokens").json() if x["agent"] == "claude")
    assert row["masked"].endswith("1111") and row["ready"]


# ---- group C: metrics, worker, run artifacts, migrations (F-PRC-1) ----
import json as _cjson
import os as _cos
import subprocess as _csub
import sys as _csys
import threading as _cthreading
import datetime as _cdt

_csys.path.insert(0, _cos.path.join(_cos.path.dirname(__file__), ".."))
import pytest as _cpytest  # noqa: E402
from fastapi import FastAPI as _CFastAPI  # noqa: E402
from fastapi.testclient import TestClient as _CTestClient  # noqa: E402
from test_worker import env as _worker_env  # noqa: E402,F401  (a fixture)
from test_worker import submit as _csubmit  # noqa: E402

from slcloud import accounts as _caccounts, analytics as _canalytics, files as _cfiles  # noqa: E402
from slcloud import filestore as _cfilestore, metrics as _cmetrics, migrate as _cmigrate  # noqa: E402
from slcloud import operator as _coperator, repocache as _crepocache, runviews as _cviews  # noqa: E402
from slcloud import webapi as _cwebapi, worker as _cworker  # noqa: E402
from slcloud.auth import Principal as _CPrincipal  # noqa: E402
from slcloud.config import Settings as _CSettings  # noqa: E402
from slcloud.engine import Engine as _CEngine  # noqa: E402
from slcloud.store import Store as _CStore  # noqa: E402

_CPLAN = "docs/plans/2026-12-11-login-fix.review.md"
_CORIGIN = {"Origin": "http://testserver"}
_CPW = "correct horse battery"


def _cstamp(minutes: float) -> str:
    return (_cdt.datetime(2026, 12, 1, tzinfo=_cdt.timezone.utc) + _cdt.timedelta(minutes=minutes)).isoformat()



def _cclock(store, task_id, steps):
    """Rewrite the run's status events to (status, minute) pairs, and its created/updated to match."""
    store.exec("DELETE FROM events WHERE task=?", (task_id,))
    for status, minute in steps:
        store.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
                   (task_id, "status", _cjson.dumps({"to": status}), _cstamp(minute)))
    store.exec("UPDATE tasks SET status=?, created=?, updated=? WHERE id=?",
               (steps[-1][0], _cstamp(steps[0][1]), _cstamp(steps[-1][1]), task_id))


@_cpytest.fixture
def cstore(tmp_path):
    st = _CStore(str(tmp_path / "c.db"))
    eng = _CEngine(st)
    _register_repo(st, "w_1", "m_1", "https://github.com/a/b")
    t = eng.submit("w_1", "https://github.com/a/b", "p", "claude", "main", owner="m_1", name="run1")
    return st, eng, t


# c4893985500: two stores on one file migrate one after the other, once
def test_c500_concurrent_migration_is_serialized(tmp_path, monkeypatch):
    path = str(tmp_path / "o.db")
    old = _CStore(path, migrate=False)
    old._db.executescript("DROP TABLE IF EXISTS task_files;")
    old.existed = True
    other = _CStore(path, migrate=False)
    other.existed = True
    results, errors, started = {}, [], []
    real = _cmigrate._backup

    def second(store):
        try:
            results["other"] = _cmigrate.apply(store, str(tmp_path), "9.9.9")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def backup(store, data_dir, version):
        if not started:  # the first process is mid-migration: the second starts now
            started.append(1)
            th = _cthreading.Thread(target=second, args=(other,))
            th.start()
            th.join(0.7)
            results["thread"] = th
        real(store, data_dir, version)

    monkeypatch.setattr(_cmigrate, "_backup", backup)
    results["first"] = _cmigrate.apply(old, str(tmp_path), "9.9.9")
    results["thread"].join(30)
    assert errors == []
    assert "tasks.started_by" in results["first"] and results["other"] == []
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1  # one backup, taken by the one that migrated


# c4893986039: pushed comes from the hand-back result, files_changed from its diff
def test_c039_pushed_and_files_changed_from_handback(cstore):
    st, eng, t = cstore
    eng.claim()
    eng.transition(t.id, "done", result={"branch": "b", "sha": "abc", "pushed": True, "bundle": None, "fetch": "x"})
    _cmetrics.record_run(st, t.id, None, 3)
    r = st.query("SELECT pushed, files_changed FROM run_metrics WHERE task=?", (t.id,))[0]
    assert r == {"pushed": 1, "files_changed": 3}
    _cmetrics.record_run(st, t.id, None)  # diff unreadable: unknown, not 0
    assert st.query("SELECT files_changed FROM run_metrics WHERE task=?", (t.id,))[0]["files_changed"] is None


# c4893985986: durations come from the status events; unknown stays NULL
def test_c986_durations_from_events_and_null_when_unknown(cstore):
    st, eng, t = cstore
    _cclock(st, t.id, [("queued", 0), ("running", 2), ("waiting", 5), ("queued", 11), ("running", 12),
                       ("done", 20)])
    _cmetrics.record_run(st, t.id, None)
    r = st.query("SELECT * FROM run_metrics WHERE task=?", (t.id,))[0]
    assert (r["queued_min"], r["running_min"], r["waiting_min"], r["human_wait_min"]) == (3.0, 11.0, 6.0, 6.0)
    assert r["total_min"] == 20.0 and r["duration_s"] == 1200.0
    st.exec("DELETE FROM events WHERE task=?", (t.id,))  # history gone: unknown
    _cmetrics.record_run(st, t.id, None)
    r = st.query("SELECT * FROM run_metrics WHERE task=?", (t.id,))[0]
    assert (r["queued_min"], r["running_min"], r["waiting_min"], r["human_wait_min"]) == (None,) * 4


def test_c986_analytics_keeps_unknown_unknown(cstore):
    st, eng, t = cstore
    eng.claim()
    eng.transition(t.id, "failed", error="x")
    st.exec("DELETE FROM events WHERE task=?", (t.id,))
    _cmetrics.record_run(st, t.id, None)
    who = _CPrincipal("w_1", "admin", "m_1", "root")
    g = _canalytics.query(st, who, None, None, "agent")["groups"][0]
    assert g["human_wait_min"] is None and g["runs"] == 1
    assert _canalytics.query(st, who, None, None, None)["rows"][0]["human_wait_min"] is None


# c4893986969: a cancel of a queued or waiting run records it; a running one is left to its worker
def test_c969_cancel_records_without_double_count(cstore):
    st, eng, t = cstore
    eng.cancel("w_1", t.id)  # queued
    rows = st.query("SELECT outcome, pushed FROM run_metrics WHERE task=?", (t.id,))
    assert rows == [{"outcome": "cancelled", "pushed": 0}]
    t2 = eng.submit("w_1", "https://github.com/a/b", "p", "claude", "main", owner="m_1", name="run2")
    eng.claim()
    eng.cancel("w_1", t2.id)  # running: the worker records it
    assert st.query("SELECT 1 FROM run_metrics WHERE task=?", (t2.id,)) == []
    _cmetrics.record_run(st, t2.id, {"model": "m", "input_tokens": 5})
    assert len(st.query("SELECT 1 FROM run_metrics WHERE task=?", (t2.id,))) == 1


def test_c969_cancel_waiting_keeps_planning_usage(cstore):
    st, eng, t = cstore
    eng.claim()
    eng.transition(t.id, "waiting", waiting_on="plan")
    _cmetrics.save_usage(st, t.id, {"model": "m", "input_tokens": 70, "output_tokens": 7, "cost_usd": 0.5})
    eng.cancel("w_1", t.id)
    r = st.query("SELECT outcome, tokens_in, cost_usd FROM run_metrics WHERE task=?", (t.id,))
    assert r == [{"outcome": "cancelled", "tokens_in": 70, "cost_usd": 0.5}]


# c4893986910: every attempt's usage counts
def test_c910_usage_adds_up_across_attempts(cstore):
    st, eng, t = cstore
    _cmetrics.set_price(st, "m", 1.0, 1.0, "op")
    _cmetrics.save_usage(st, t.id, {"model": "m", "input_tokens": 1_000_000, "output_tokens": 0})
    _cmetrics.save_usage(st, t.id, {"model": "m", "input_tokens": 0, "output_tokens": 500_000, "cost_usd": 2.0})
    out = _cmetrics.record_run(st, t.id, {"model": "m", "input_tokens": 10, "output_tokens": 20, "cost_usd": 0.25})
    assert (out["input_tokens"], out["output_tokens"], out["cost_usd"]) == (1_000_010, 500_020, 3.25)
    again = _cmetrics.record_run(st, t.id, {"model": "m", "input_tokens": 10, "output_tokens": 20, "cost_usd": 0.25})
    assert again == out  # recording twice does not add the last attempt twice


@_cpytest.fixture
def cenv(_worker_env):
    claude = _worker_env.tmp / "bin" / "claude"
    claude.write_text(claude.read_text().replace(
        'open("out.txt", "a")',
        'os.makedirs("docs/plans", exist_ok=True); open("' + _CPLAN + '", "w").write("# plan\\n"); '
        'open("out.txt", "a")'))
    return _worker_env


def _cplan_then_done(cenv, monkeypatch=None):
    t = _csubmit(cenv, "plan the login fix", name="login_fix")
    r = _cworker.run_task(t, cenv.deps)
    assert r.status == "waiting", r.error
    return t


def _cwho(cenv):
    return _CPrincipal("w1", "member", cenv.chris, "chris")


def test_c910_worker_sums_planning_and_execution_usage(cenv, monkeypatch):
    calls = iter([{"model": "m", "input_tokens": 100, "output_tokens": 10, "cost_usd": None},
                  {"model": "m", "input_tokens": 40, "output_tokens": 4, "cost_usd": None}])
    monkeypatch.setattr(_cworker, "usage_of", lambda driver: next(calls))
    _cmetrics.set_price(cenv.store, "m", 1.0, 1.0, "op")
    t = _cplan_then_done(cenv)
    assert cenv.store.query("SELECT 1 FROM run_metrics WHERE task=?", (t.id,)) == []  # paused, not ended
    cenv.eng.respond("w1", t.id, "approve")
    assert _cworker.run_task(cenv.eng.claim(), cenv.deps).status == "done"
    r = cenv.store.query("SELECT tokens_in, tokens_out FROM run_metrics WHERE task=?", (t.id,))
    assert r == [{"tokens_in": 140, "tokens_out": 14}]


# c4893986039 end to end, and c4893986190 / c4893986810: the finished run keeps its artifacts
def test_c039_c190_c810_finished_run_keeps_metrics_plan_and_files(cenv):
    t = _cplan_then_done(cenv)
    gate = _cfilestore.get(cenv.store, t.id)["sha"]
    cenv.eng.respond("w1", t.id, "approve")
    done = _cworker.run_task(cenv.eng.claim(), cenv.deps)
    assert done.status == "done", done.error
    m = cenv.store.query("SELECT pushed, files_changed FROM run_metrics WHERE task=?", (t.id,))[0]
    assert m["pushed"] == 1 and m["files_changed"] >= 2  # out.txt and the plan
    row = _cfilestore.get(cenv.store, t.id)
    assert row["sha"] == done.result["sha"] and row["plans"] == [_CPLAN] and row["sha"] != gate
    docs = _cviews.plan_docs(cenv.store, cenv.deps.settings.data_dir, _cwho(cenv), "login_fix")
    assert [(d["path"], d["markdown"], d["kind"]) for d in docs] == [(_CPLAN, "# plan\n", "review")]
    # a run finished before final rows existed: the plan is read from the handed-back commit
    cenv.store.exec("DELETE FROM task_files WHERE task_id=?", (t.id,))
    docs = _cviews.plan_docs(cenv.store, cenv.deps.settings.data_dir, _cwho(cenv), "login_fix")
    assert [d["path"] for d in docs] == [_CPLAN]


def _capp(cenv):
    st = cenv.store
    s = cenv.deps.settings
    settings = _CSettings(data_dir=s.data_dir, db_path=str(cenv.tmp / "t.db"), work_dir=s.work_dir,
                          master_key="k", sandbox="process", public_url="http://testserver")
    app = _CFastAPI()
    app.include_router(_cwebapi.make_router({"store": st, "settings": settings, "engine": cenv.eng}))
    st.exec("UPDATE members SET password=? WHERE id=?", (_caccounts.hash_password(_CPW), cenv.chris))
    c = _CTestClient(app, base_url="http://testserver")
    assert c.post("/web/api/signin", json={"handle": "chris", "password": _CPW},
                  headers=_CORIGIN).status_code == 200
    return c


def _cheads(tmp_path, content: bytes) -> str:
    p = tmp_path / "dl.bundle"
    p.write_bytes(content)
    return _csub.run(["git", "bundle", "list-heads", str(p)], capture_output=True, text=True).stdout


def test_c810_files_diff_bundle_served_while_waiting_and_after_done(cenv):
    t = _cplan_then_done(cenv)
    c = _capp(cenv)
    ref = "chris/login_fix"
    assert _cfilestore.get(cenv.store, t.id)["state"] == "gated"  # never published
    names = {f["path"] for f in c.get(f"/web/api/runs/{ref}/files").json()}
    assert {"out.txt", _CPLAN} <= names
    assert "out.txt" in c.get(f"/web/api/runs/{ref}/diff", params={"path": "out.txt"}).text
    gate = _cfilestore.get(cenv.store, t.id)["sha"]
    assert gate in _cheads(cenv.tmp, c.get(f"/web/api/runs/{ref}/bundle").content)
    cenv.eng.respond("w1", t.id, "approve")
    done = _cworker.run_task(cenv.eng.claim(), cenv.deps)
    assert done.status == "done", done.error
    assert _cfilestore.get(cenv.store, t.id)["state"] == "ready"
    names = {f["path"] for f in c.get(f"/web/api/runs/{ref}/files").json()}
    assert {"out.txt", _CPLAN} <= names
    assert c.get(f"/web/api/runs/{ref}/diff", params={"path": "out.txt"}).status_code == 200
    assert done.result["sha"] in _cheads(cenv.tmp, c.get(f"/web/api/runs/{ref}/bundle").content)


# c4893986855: the bundle holds the edits commit the files show
def test_c855_bundle_contains_edits(cenv):
    t = _cplan_then_done(cenv)
    cache = _crepocache.cache_for(cenv.deps.settings.data_dir, t.ws, t.repo)
    gate = _cfilestore.get(cenv.store, t.id)["sha"]
    sha, edited = _cfiles.write_file(cache, t.id, gate, "README.md", "edited text\n")
    _cfilestore.set_edits(cenv.store, t.id, sha, edited)
    c = _capp(cenv)
    heads = _cheads(cenv.tmp, c.get("/web/api/runs/chris/login_fix/bundle").content)
    assert sha in heads and gate not in heads
    # the bearer route bundles the same commit
    from slcloud.files_api import make_files_router
    app = _CFastAPI()
    app.include_router(make_files_router(cenv.store, cenv.eng, lambda: _cwho(cenv), cenv.deps.settings))
    _cfilestore.request_publish(cenv.store, t.id)
    assert _cworker.publish_pending(cenv.deps) is True
    r = _CTestClient(app).get("/api/tasks/chris/login_fix/files/bundle")
    assert r.status_code == 200 and sha in _cheads(cenv.tmp, r.content)


# c4893986088: the worker loop purges workspaces past their undo window, idle or not
def test_c088_loop_purges_when_idle(cenv, monkeypatch):
    seen = []
    monkeypatch.setattr(_coperator, "purge_due", lambda store, now: seen.append(now) or [])
    now = [1_800_000_000.0]
    cenv.deps.clock = lambda: now[0]
    assert _cworker.loop_once(cenv.deps) is False  # nothing to claim
    assert len(seen) == 1 and seen[0].endswith("Z")
    _cworker.loop_once(cenv.deps)
    assert len(seen) == 1  # not again within the interval
    now[0] += cenv.deps.purge_every + 1
    _cworker.loop_once(cenv.deps)
    assert len(seen) == 2


def test_c088_loop_purge_removes_expired_workspace(cenv):
    st = cenv.store
    st.exec("INSERT INTO workspaces(id,name,created,deleted_at,purge_at) VALUES('w_gone','gone','x','2020-01-01T00:00:00Z','2020-01-31T00:00:00Z')")
    _cworker.loop_once(cenv.deps)
    assert st.query("SELECT 1 FROM workspaces WHERE id='w_gone'") == []


# ---- group E: webhook subscriptions, purge leftovers (F-PRE-1) ----
import os as _eos
import subprocess as _esub

from slcloud import files as _efiles, migrate as _emigrate, repocache as _erepocache, runviews as _eviews
from slcloud.webhooks import Notifier as _ENotifier


def _epublic(host, port, **kw):
    return [(2, 1, 6, "", ("93.184.216.34", port))]


def _etask(status, ws="w1"):
    return SimpleNamespace(workspace=ws, status=status, public=lambda: {"id": "t1", "status": status})


def _esend(store, task, ws="w1"):
    calls = []
    _ENotifier(store, post=lambda url, **kw: calls.append(url), resolve=_epublic)(task)
    return calls


# c4893986613: webhooks.events is migrated, stored, listed, and enforced on delivery
def test_e_c613_migration_adds_events_and_backfills_existing_hooks(tmp_path):
    st = _Store(str(tmp_path / "old.db"), migrate=False)
    st.exec("INSERT INTO webhooks(id,workspace,url,secret) VALUES('h1','w1','http://x/h','s')")
    assert not _emigrate.has_column(st, "webhooks", "events")
    assert "webhooks.events" in _emigrate.apply(st, str(tmp_path), "9.9.9")
    assert st.query("SELECT events FROM webhooks")[0]["events"] == "[]"
    assert "webhooks.events" not in _emigrate.apply(st, str(tmp_path), "9.9.9")  # idempotent
    assert len(_esend(st, _etask("running"))) == 1  # the old hook still gets everything
    assert len(_esend(st, _etask("failed"))) == 1


def test_e_c613_create_stores_and_list_returns_selection(b1):
    c = _as(b1, "ada")
    hid = c.post("/web/api/webhooks", json={"url": "https://h.example/x", "secret": "s",
                                            "events": ["done", "failed", "bogus"]}, headers=_ORIGIN).json()["id"]
    assert b1.store.query("SELECT events FROM webhooks WHERE id=?", (hid,))[0]["events"] == '["run.done", "run.failed"]'
    assert c.get("/web/api/webhooks").json()[0]["events"] == ["done", "failed"]


def test_e_c613_notifier_delivers_only_subscribed_events(b1):
    st = b1.store
    for hid, ev in (("hd", '["run.done"]'), ("hs", '["run.started","run.waiting"]'), ("hall", "[]"), ("hnull", None)):
        st.exec("INSERT INTO webhooks(id,workspace,url,secret,events) VALUES(?,?,?,?,?)",
                (hid, "w1", f"http://{hid}.example/h", "s", ev))
    # the pinned address replaces the host in the URL, so tell hooks apart by their Host header
    seen = {}
    def post(url, **kw):
        seen.setdefault(kw["headers"]["Host"], 0)
        seen[kw["headers"]["Host"]] += 1
    def run(status):
        seen.clear()
        _ENotifier(st, post=post, resolve=_epublic)(_etask(status))
        return sorted(seen)
    assert run("running") == ["hall.example", "hnull.example", "hs.example"]
    assert run("waiting") == ["hall.example", "hnull.example", "hs.example"]
    assert run("done") == ["hall.example", "hd.example", "hnull.example"]
    assert run("failed") == ["hall.example", "hnull.example"]


def test_e_c613_notifier_still_refuses_private_hosts(b1):
    b1.store.exec("INSERT INTO webhooks(id,workspace,url,secret,events) VALUES('h','w1','http://10.0.0.5/h','s','[]')")
    calls = []
    _ENotifier(b1.store, post=lambda url, **kw: calls.append(url),
               resolve=lambda host, port, **kw: [(2, 1, 6, "", ("10.0.0.5", port))])(_etask("done"))
    assert calls == []


# purge leftovers
def _egit(path, *args, inp=None):
    return _esub.run(["git", "-C", path, *args], input=inp, capture_output=True, text=True, check=True).stdout.strip()


def _eref_cache(tmp_path, ws, repo, task_ids):
    cache = _erepocache.cache_for(str(tmp_path), ws, repo)
    cache._ensure()
    tree = _egit(cache.path, "mktree", inp="")
    env = {"GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@x", "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@x"}
    sha = _esub.run(["git", "-C", cache.path, "commit-tree", tree, "-m", "x"], env={**_eos.environ, **env},
                    capture_output=True, text=True, check=True).stdout.strip()
    for t in task_ids:
        _egit(cache.path, "update-ref", _efiles.final_ref(t), sha)
    return cache


def _ehas(cache, task_id):
    return _esub.run(["git", "-C", cache.path, "rev-parse", "--verify", "-q", _efiles.final_ref(task_id)],
                     capture_output=True).returncode == 0


def test_e_purge_drops_run_usage_and_final_refs(b1, tmp_path):
    st = b1.store
    st.exec("INSERT INTO workspaces(id,name,created,deleted_at,purge_at) VALUES('w_gone','gone','x',"
            "'2020-01-01T00:00:00Z','2020-01-31T00:00:00Z')")
    st.exec("INSERT INTO tasks(id,workspace,owner,repo,status,name) VALUES('tg','w_gone','m','https://x.io/a','done','a')")
    st.exec("INSERT INTO tasks(id,workspace,owner,repo,status,name) VALUES('tk',?,'m','https://x.io/a','done','b')",
            (b1.ws,))
    for t in ("tg", "tk"):
        st.exec("INSERT INTO run_usage(task,usage,at) VALUES(?,'{}','x')", (t,))
    gone = _eref_cache(tmp_path, "w_gone", "https://x.io/a", ["tg"])
    keep = _eref_cache(tmp_path, b1.ws, "https://x.io/a", ["tk"])
    assert _operator.purge_due(st, "2030-01-01T00:00:00Z") == ["gone"]
    assert [r["task"] for r in st.query("SELECT task FROM run_usage")] == ["tk"]
    assert not _ehas(gone, "tg") and _ehas(keep, "tk")


def test_e_purge_without_a_repo_cache_is_quiet(b1):
    st = b1.store
    st.exec("INSERT INTO workspaces(id,name,created,deleted_at,purge_at) VALUES('w_gone','gone','x',"
            "'2020-01-01T00:00:00Z','2020-01-31T00:00:00Z')")
    st.exec("INSERT INTO tasks(id,workspace,owner,repo,status,name) VALUES('tg','w_gone','m','https://x.io/a','done','a')")
    assert _operator.purge_due(st, "2030-01-01T00:00:00Z") == ["gone"]


def test_e_delete_run_drops_final_ref(b1, tmp_path):
    st = b1.store
    st.exec("INSERT INTO tasks(id,workspace,owner,repo,status,name,created) VALUES('t1',?,?,'https://x.io/a','done','mine','c')",
            (b1.ws, b1.ids["ada"]))
    st.exec("INSERT INTO tasks(id,workspace,owner,repo,status,name,created) VALUES('t2',?,?,'https://x.io/a','done','other','c')",
            (b1.ws, b1.ids["ada"]))
    cache = _eref_cache(tmp_path, b1.ws, "https://x.io/a", ["t1", "t2"])
    who = _auth.Principal(b1.ws, "admin", b1.ids["ada"], "ada")
    _eviews.delete_run(st, who, "ada/mine")
    assert not _ehas(cache, "t1") and _ehas(cache, "t2")
