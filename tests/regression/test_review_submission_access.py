import pytest
from fastapi.testclient import TestClient

from slcloud import auth, gitops, mcp_server, members, runs
from slcloud.api import create_app
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.errors import Rejected
from slcloud.store import Store


@pytest.fixture
def setup(tmp_path):
    store = Store(str(tmp_path / "db"))
    ws = auth.create_workspace(store, "team")
    owner = members.create_member(store, ws, "owner", "owner@example.com", "admin")
    viewer = members.create_member(store, ws, "viewer", None, "member")
    engine = Engine(store)
    who = auth.Principal(ws, "member", viewer, "viewer")
    settings = Settings(str(tmp_path), str(tmp_path / "db"), str(tmp_path / "work"), "key")
    return store, ws, owner, viewer, engine, who, settings


def test_email_with_equals_is_valid_git_author():
    assert gitops.author_env("Person", "first=last@example.com")["GIT_AUTHOR_EMAIL"] == "first=last@example.com"
    with pytest.raises(Rejected):
        gitops.author_env("Person", "person@example.com\nbad")


def test_bearer_and_mcp_reject_missing_email_before_queueing(setup):
    store, ws, owner, viewer, engine, who, settings = setup
    with TestClient(create_app(settings, store, engine, lambda: who)) as client:
        response = client.post("/api/tasks", json={"repo": "r", "prompt": "p"})
        assert response.status_code == 400
        assert "email" in response.json()["error"]
    result = mcp_server.tools(engine, store, settings, lambda: who)["submit_task"]("r", "p")
    assert "email" in result["error"]
    assert store.query("SELECT id FROM tasks") == []
    members.set_email(store, viewer, "first=last@example.com")
    assert mcp_server.tools(engine, store, settings, lambda: who)["submit_task"]("r", "p")["status"] == "queued"


def test_shared_viewer_cannot_read_raw_bearer_task_or_events(setup):
    store, ws, owner, viewer, engine, who, settings = setup
    task = engine.submit(ws, "r", "secret prompt", "claude", "HEAD", owner=owner)
    runs.share(store, auth.Principal(ws, "admin", owner), task.id, "viewer", "view")
    with TestClient(create_app(settings, store, engine, lambda: who)) as client:
        assert client.get(f"/api/tasks/{task.id}").status_code == 404
        assert client.get(f"/api/tasks/{task.id}/events").status_code == 404
    assert mcp_server.tools(engine, store, settings, lambda: who)["get_task"](task.id) == {"error": "not found"}


def test_member_removal_renames_colliding_live_runs(setup):
    store, ws, owner, viewer, engine, who, settings = setup
    first = engine.submit(ws, "r", "one", "claude", "HEAD", owner=owner, name="same")
    second = engine.submit(ws, "r", "two", "claude", "HEAD", owner=viewer, name="different")
    store.exec("UPDATE tasks SET name=? WHERE id=?", ("same", second.id))
    members.remove(store, viewer, owner)
    moved = engine.get(ws, second.id)
    assert moved.owner == owner
    assert moved.name != engine.get(ws, first.id).name
    assert runs.get_run(store, auth.Principal(ws, "admin", owner), moved.name).id == second.id
