"""previews[] in run JSON: view or more only, live follows the sandboxes row."""
import json
import os

import pytest
from fastapi.testclient import TestClient

from repo_helpers import register_repo
from slcloud import members, migrate, previews, runs, runviews
from slcloud.api import create_app
from slcloud.auth import Principal
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store

REPO = "https://github.com/acme/app"
WS = "w_ab12"


@pytest.fixture
def env(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    migrate.apply(st, str(tmp_path), "t")
    st.exec("INSERT INTO workspaces(id,name,created) VALUES(?,?,?)", (WS, "acme", "now"))
    eng = Engine(st)
    ids = {h: members.create_member(st, WS, h, f"{h}@example.com", "admin" if h == "root" else "member")
           for h in ("chris", "pat", "root")}
    register_repo(st, WS, ids["root"], REPO)
    who = {h: Principal(WS, "admin" if h == "root" else "member", ids[h], h) for h in ids}
    os.makedirs(tmp_path / "data")
    settings = Settings(str(tmp_path / "data"), str(tmp_path / "s.db"), str(tmp_path / "work"), "k",
                        public_url="http://localhost:8787", preview_domain="preview.localhost")
    t = eng.submit(WS, REPO, "go", "claude", "main", owner=ids["chris"], name="login_fix")
    st.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
            (t.id, "preview", json.dumps({"port": 3000, "label": "web", "url": "x"}), "x"))
    return st, who, t, settings


def test_previews_for_view_and_live_flips(env):
    st, who, t, settings = env
    runs.share(st, who["chris"], "login_fix", "pat", "view")
    url = f"http://{t.id.removeprefix('t_')}-3000.preview.localhost:8787/"
    d = runviews.view_run(st, who["pat"], "chris/login_fix", settings)
    assert d["previews"] == [{"port": 3000, "label": "web", "url": url, "live": False}]
    previews.record_sandbox(st, t.id, "slcloud-abc")
    assert runviews.view_run(st, who["pat"], "chris/login_fix", settings)["previews"][0]["live"] is True
    previews.clear_sandbox(st, t.id, "slcloud-abc")
    assert runviews.view_run(st, who["chris"], "login_fix", settings)["previews"][0]["live"] is False


def test_absent_without_access(env):
    st, who, t, settings = env
    d = runviews.view_run(st, who["pat"], "chris/login_fix", settings)
    assert d["access"] == "none" and "previews" not in d


def test_empty_list_when_none_announced(env):
    st, who, t, settings = env
    st.exec("DELETE FROM events WHERE kind='preview'")
    assert runviews.view_run(st, who["chris"], "login_fix", settings)["previews"] == []


def test_bearer_get_run(env):
    st, who, t, settings = env
    previews.record_sandbox(st, t.id, "slcloud-abc")
    cur = {"p": who["chris"]}
    c = TestClient(create_app(settings, st, Engine(st), lambda: cur["p"]))
    d = c.get("/api/runs/login_fix").json()
    assert d["previews"][0]["live"] is True and d["access"] == "owner"
    cur["p"] = who["pat"]
    assert "previews" not in c.get("/api/runs/chris/login_fix").json()
