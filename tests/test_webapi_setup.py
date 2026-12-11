"""Cookie twins of /api/agents and /api/connect: same data, cookie only, never a bearer, never the sid."""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, auth, members, setup, webapi
from slcloud.config import Settings
from slcloud.store import Store
from slcloud.webapi import setup_routes

ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"


def fake_run(argv, **kw):
    if argv[0] == "cursor":
        return SimpleNamespace(returncode=1, stdout="", stderr="")
    return SimpleNamespace(returncode=0, stdout="2.1.3\n", stderr="")


class V:
    def list(self, ws):
        return []


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(setup_routes, "_run", fake_run)
    store = Store(str(tmp_path / "s.db"))
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings}))
    ws = auth.create_workspace(store, "acme")
    m = members.create_member(store, ws, "ada", "ada@example.com", "admin")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    # the bearer twin, mounted on the same app, to compare payloads
    app.include_router(setup.make_router(V(), settings, lambda: {"role": "admin", "workspace": ws}, run=fake_run))
    with TestClient(app, base_url="http://testserver") as c:
        yield c,


def login(c):
    r = c.post("/web/api/signin", json={"handle": "ada", "password": PW}, headers=ORIGIN)
    assert r.status_code == 200


def test_agents_needs_cookie(env):
    c, *_ = env
    assert c.get("/web/api/agents").status_code == 401
    assert c.get("/web/api/connect").status_code == 401
    assert c.get("/web/api/agents", headers={"Authorization": "Bearer anything"}).status_code == 401


def test_agents_same_data_as_bearer_route(env):
    c, *_ = env
    bearer = c.get("/api/agents").json()
    login(c)
    r = c.get("/web/api/agents")
    assert r.status_code == 200
    assert r.json() == bearer
    assert [a["name"] for a in r.json()] == list(setup.AGENTS)


def test_connect_same_command_as_bearer_route_without_token(env):
    c, *_ = env
    bearer = c.get("/api/connect?agent=codex").json()
    login(c)
    sid = c.cookies.get("sid")
    r = c.get("/web/api/connect?agent=codex")
    assert r.status_code == 200
    assert r.json() == bearer  # the bearer route falls back to the same placeholder
    assert sid not in r.json()["command"]
    assert "<your-token>" in r.json()["command"]
    assert c.get("/web/api/connect?agent=nope").status_code == 400


def test_bearer_header_never_authenticates_web_api(env):
    c, *_ = env
    login(c)
    c.cookies.clear()
    r = c.get("/web/api/connect", headers={"Authorization": "Bearer whatever"})
    assert r.status_code == 401
