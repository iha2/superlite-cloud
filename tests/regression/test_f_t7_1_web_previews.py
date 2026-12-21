"""F-T7-1: the web run JSON carries previews[] (view or more only)."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from repo_helpers import REPO, register_repo
from slcloud import accounts, auth, members, previews, webapi
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store

ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    engine = Engine(store)
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver",
                        preview_domain="preview.localhost")
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings, "engine": engine}))
    ws = auth.create_workspace(store, "acme")
    ids = {}
    for h in ("chris", "pat"):
        ids[h] = members.create_member(store, ws, h, f"{h}@example.com", "member")
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), ids[h]))
    register_repo(store, ws, ids["chris"], REPO)
    t = engine.submit(ws, REPO, "go", "claude", "main", owner=ids["chris"], name="login_fix")
    store.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
               (t.id, "preview", json.dumps({"port": 3000, "label": "web", "url": "x"}), "x"))
    previews.record_sandbox(store, t.id, "slcloud-abc")
    with TestClient(app, base_url="http://testserver") as c:
        yield c


def login(c, handle):
    c.cookies.clear()
    assert c.post("/web/api/signin", json={"handle": handle, "password": PW}, headers=ORIGIN).status_code == 200


def test_web_run_json_has_previews(env):
    login(env, "chris")
    d = env.get("/web/api/runs/chris/login_fix").json()
    assert d["previews"][0]["live"] is True and d["previews"][0]["port"] == 3000
    login(env, "pat")
    d = env.get("/web/api/runs/chris/login_fix").json()
    assert d["access"] == "none" and "previews" not in d
