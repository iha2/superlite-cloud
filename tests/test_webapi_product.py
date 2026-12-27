"""Product routes over fake domain modules that return exactly the plan's examples."""
import json
import sys
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.testclient import TestClient

from slcloud import accounts, auth, members, webapi
from slcloud.api import create_app
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.errors import NotFound
from slcloud.store import Store
from slcloud.webapi import common, product, runs as web_runs

ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"
CALLS: list = []


def _fakes(monkeypatch):
    CALLS.clear()

    def rec(name, ret=None):
        def f(*a, **k):
            CALLS.append((name, a[2:] if name.startswith(("keys", "webhooks")) else a))
            return ret
        return f

    def remove_repo(s, ws, url):
        if url != "https://github.com/acme/app":
            raise NotFound(url)
        CALLS.append(("remove_repo", (ws, url)))

    repo = {"url": "https://github.com/acme/app", "added_by": "chris", "runs": 3,
            "last_run": "2026-12-11T09:00:00Z", "source": "added"}
    def add_repo(s, ws, url, by, *, verify=False):
        CALLS.append(("add_repo", (ws, url, by, verify)))
        return {**repo, "url": url, "runs": 0}

    def recheck(s, ws, url):
        CALLS.append(("recheck", (ws, url)))
        return {"read": True, "push": None, "default_branch": "trunk", "error": None}

    key = {"provider": "openai", "tail": "x9Qz", "set_at": "2026-12-11T09:00:00Z", "source": "workspace"}
    mods = {
        "repos": SimpleNamespace(list_repos=lambda s, ws: [repo], remove_repo=remove_repo,
                                 add_repo=add_repo, recheck=recheck, set_start_branch=rec("start_branch")),
        "keys": SimpleNamespace(list_model_keys=lambda s, v, ws: [key], set_model_key=rec("keys.set", key),
                                remove_model_key=rec("keys.rm")),
        "webhooks": SimpleNamespace(
            list_hooks=lambda s, ws: [{"id": "h1", "url": "https://hooks.example.com/x", "events": ["run.done"],
                                       "created": "2026-12-11T09:00:00Z"}],
            remove_hook=rec("webhooks.rm"), test_hook=lambda s, ws, h: {"ok": True, "status": 200}),
        "learning": SimpleNamespace(
            all_lessons=lambda s, ws: [{"id": "l1", "text": "t", "status": "pending", "by": "chris"}],
            approve=rec("learning.approve"), withdraw=rec("learning.withdraw")),
        "analytics": SimpleNamespace(query=_query),
    }
    for n, m in mods.items():
        monkeypatch.setitem(sys.modules, f"slcloud.{n}", m)
    from slcloud import keytest
    monkeypatch.setattr(keytest, "test_key", lambda provider, key: (True, "works"))  # no network


def _query(store, who, frm, to, group_by, fmt="json", since=None, workspace=None, limit=None):
    CALLS.append(("query", (who.handle, who.role, frm, to, group_by, fmt, since)))
    if group_by not in (None, "person"):
        raise ValueError("bad group_by")
    if fmt == "csv":
        return "task,started_by\n"
    if group_by:
        return {"groups": [{"key": who.handle}]}
    return {"rows": [{"outcome": "done", "agent": "claude", "total_min": 3, "cost_usd": 0.5}], "next": None}


@pytest.fixture
def env(tmp_path, monkeypatch):
    _fakes(monkeypatch)
    store = Store(str(tmp_path / "s.db"))
    engine = Engine(store)
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    deps = {"store": store, "settings": settings, "engine": engine, "vault": object()}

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
    tok = auth.create_token(store, ws, "member", ids["bob"], "t")
    api = create_app(settings, store, engine, lambda: auth.Principal(ws, "member", ids["bob"], "bob"))
    with TestClient(app, base_url="http://testserver") as c, TestClient(api) as a:
        yield c, a, store, tok


def login(c, h):
    c.cookies.clear()
    assert c.post("/web/api/signin", json={"handle": h, "password": PW}, headers=ORIGIN).status_code == 200


@pytest.fixture(autouse=True)
def _signin_route():
    # the product router has no signin: log in through the account routes on a twin app
    yield


def session(env, handle):
    c = env[0]
    # build a cookie by hand: sign in via accounts directly
    store = env[2]
    sid = accounts.sign_in(store, handle, PW, __import__("time").time())
    c.cookies.clear()
    c.cookies.set("sid", sid)
    return c


def test_admin_routes_403(env):
    c = session(env, "bob")
    for method, path, body in (("put", "provider-keys/openai", {"key": "sk-x"}), ("delete", "provider-keys/openai", None),
                               ("post", "webhooks", {"url": "https://h.example", "secret": "s"}),
                               ("delete", "webhooks/h1", None), ("post", "webhooks/h1/test", None),
                               ("get", "webhooks", None),
                               ("post", "lessons/l1/approve", None), ("post", "lessons/l1/withdraw", None),
                               ("delete", "repos/acme/app", None)):  # anyone adds a repo; only admins remove
        r = c.request(method, f"/web/api/{path}", json=body, headers=ORIGIN)
        assert r.status_code == 403 and r.json() == {"error": "forbidden"}, (method, path)
    assert not [x for x in CALLS if x[0] != "query"]
    c.cookies.clear()
    assert c.get("/web/api/provider-keys").status_code == 401
    assert c.get("/web/api/lessons").status_code == 401
    session(env, "ada")
    assert c.put("/web/api/provider-keys/openai", json={"key": "sk-x"}).status_code == 403  # no Origin


def test_admin_flow_and_shapes(env):
    c = session(env, "ada")
    assert c.put("/web/api/provider-keys/openai", json={"key": "sk-abc"}, headers=ORIGIN).status_code == 200
    assert CALLS[-1][0] == "keys.set" and CALLS[-1][1][1] == "openai"
    listed = c.get("/web/api/provider-keys")
    assert {k["provider"]: k["masked"] for k in listed.json()}["openai"] == "…x9Qz" and "sk-abc" not in listed.text
    assert c.put("/web/api/provider-keys/openai", json={}, headers=ORIGIN).status_code == 400
    assert c.get("/web/api/repos").json()[0]["name"] == "acme/app"
    assert c.delete("/web/api/repos/acme%2Fapp", headers=ORIGIN).status_code == 200
    assert c.delete("/web/api/repos/acme/nope", headers=ORIGIN).status_code == 404
    r = c.post("/web/api/repos", json={"url": "https://github.com/acme/new"}, headers=ORIGIN)
    assert r.json()["repo"]["url"].endswith("acme/new")
    assert CALLS[-1][0] == "add_repo"
    assert CALLS[-1][1][1] == "https://github.com/acme/new" and CALLS[-1][1][3] is True
    r = c.post("/web/api/repos/acme/app/recheck", headers=ORIGIN)
    assert r.status_code == 200 and r.json()["default_branch"] == "trunk"
    assert c.get("/web/api/webhooks").json()[0]["events"] == ["done"]
    assert "secret" not in c.get("/web/api/webhooks").text
    assert c.post("/web/api/webhooks/h1/test", headers=ORIGIN).json() == {"status": 200}
    r = c.post("/web/api/webhooks", json={"url": "https://x.example/h", "secret": "s", "events": ["done"]}, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["id"].startswith("wh_")
    assert c.post("/web/api/webhooks", json={"url": "ftp://x", "secret": "s"}, headers=ORIGIN).status_code == 400
    assert c.get("/web/api/lessons").json()[0]["state"] == "pending"
    assert c.post("/web/api/lessons/l1/approve", headers=ORIGIN).status_code == 200
    s = c.get("/web/api/stats?range=7d").json()
    assert s["runs"] == 1 and s["done"] == 1 and s["by_agent"][0]["agent"] == "claude"
    assert c.get("/web/api/stats?range=1y").status_code == 400


@pytest.mark.parametrize("name", ["https://github.com/acme/app", "acme/app"])
def test_start_branch_takes_what_the_web_page_sends(env, name):
    c = session(env, "ada")  # web/lib/apiWorkspace.ts sends encodeURIComponent(repo.url)
    r = c.put(f"/web/api/repos/{quote(name, safe='')}/start-branch", json={"branch": "develop"}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    assert CALLS[-1][0] == "start_branch" and CALLS[-1][1][2:] == ("https://github.com/acme/app", "develop")


@pytest.mark.parametrize("sent,stored", [(["complete"], ["run.complete"]), ([], []), (None, []),
                                         (["bogus"], None), ("done", None)])
def test_webhook_events_are_never_widened(env, sent, stored):
    c, store = session(env, "ada"), env[2]
    body = {"url": "https://x.example/h", "secret": "s", **({} if sent is None else {"events": sent})}
    r = c.post("/web/api/webhooks", json=body, headers=ORIGIN)
    assert r.status_code == (400 if stored is None else 200)
    rows = store.query("SELECT events FROM webhooks")
    assert [json.loads(x["events"]) for x in rows] == ([] if stored is None else [stored])


def test_new_run_needs_email():
    # POST /web/api/runs lives in webapi/runs.py (T7) and is covered by test_webapi_runs.new_run_requires_email;
    # it answers 400 there, the plan text says 409: see the report.
    assert any(r.path == "/runs" and "POST" in r.methods for r in web_runs.router.routes)


def test_bearer_analytics(env):
    c, a, store, tok = env
    r = a.get("/api/analytics?group_by=person&from=2026-12-01", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200 and r.json() == {"groups": [{"key": "bob"}]}
    assert CALLS[-1][1] == ("bob", "member", "2026-12-01", None, "person", "json", None)
    web = session(env, "bob").get("/web/api/analytics?group_by=person&from=2026-12-01")
    assert web.json() == r.json() and CALLS[-1][1] == CALLS[-2][1]  # same scoping, same call
    assert a.get("/api/analytics?group_by=nope", headers={"Authorization": f"Bearer {tok}"}).status_code == 400
    assert a.get("/api/analytics?format=xml", headers={"Authorization": f"Bearer {tok}"}).status_code == 400


def test_csv_headers(env):
    c, a, store, tok = env
    for r in (session(env, "ada").get("/web/api/analytics?format=csv"), a.get("/api/analytics?format=csv")):
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
        assert r.headers["content-disposition"].startswith("attachment")
        assert r.text == "task,started_by\n"
    c.cookies.clear()
    assert c.get("/web/api/analytics").status_code == 401


def test_provider_keys_lists_unset_providers(env):
    """Regression F-T26-1: a workspace with no key still gets one row per provider, so the page can add one."""
    c = session(env, "ada")
    rows = c.get("/web/api/provider-keys").json()
    assert [r["provider"] for r in rows] == ["anthropic", "openai", "gemini", "cursor"]
    by = {r["provider"]: r for r in rows}
    assert by["openai"]["masked"] == "…x9Qz" and by["anthropic"]["masked"] is None
    assert by["anthropic"]["used_by"] == ["claude"] and by["openai"]["used_by"] == ["codex"]
