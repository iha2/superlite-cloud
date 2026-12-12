import pytest
from fastapi.testclient import TestClient

from repo_helpers import REPO, register_repo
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
    register_repo(store, ws, owner)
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
        response = client.post("/api/tasks", json={"repo": REPO, "prompt": "p"})
        assert response.status_code == 400
        assert "email" in response.json()["error"]
    result = mcp_server.tools(engine, store, settings, lambda: who)["submit_task"](REPO, "p")
    assert "email" in result["error"]
    assert store.query("SELECT id FROM tasks") == []
    members.set_email(store, viewer, "first=last@example.com")
    assert mcp_server.tools(engine, store, settings, lambda: who)["submit_task"](REPO, "p")["status"] == "queued"


def _secret_task(engine, ws, owner, secret, name="shared"):
    task = engine.submit(ws, REPO, f"prompt {secret}", "claude", "HEAD", owner=owner, name=name)
    engine.claim()
    engine.transition(task.id, "waiting", waiting_on="question", plan=f"plan {secret}",
                     result={"fetch": f"fetch {secret}"}, error=f"error {secret}")
    engine.add_event(task.id, "question", {"text": f"question {secret}"})
    engine.add_event(task.id, "custom", {"nested": [f"event {secret}"]})
    return task


def test_view_sharee_sees_the_prompt_unmasked(setup):
    """The plan: view means full detail and live feed, with no masking below owner."""
    store, ws, owner, viewer, engine, who, settings = setup
    secret = "sk-12345678901234567890"
    task = _secret_task(engine, ws, owner, secret)
    owner_who = auth.Principal(ws, "admin", owner)
    runs.share(store, owner_who, task.id, "viewer", "view")
    with TestClient(create_app(settings, store, engine, lambda: who)) as client:
        response = client.get(f"/api/tasks/{task.id}")
        assert response.status_code == 200
        assert response.json()["prompt"] == f"prompt {secret}"
        assert response.json()["plan"] == f"plan {secret}"
        assert secret in client.get(f"/api/tasks/{task.id}/events").text
        # the levels stay: view reads, edit acts
        assert client.post(f"/api/tasks/{task.id}/respond", json={"answer": "a"}).status_code == 404
        assert client.post(f"/api/tasks/{task.id}/cancel").status_code == 404

        runs.share(store, owner_who, task.id, "viewer", "edit")
        response = client.post(f"/api/tasks/{task.id}/respond", json={"answer": "answer"})
        assert response.status_code == 200 and response.json()["prompt"] == f"prompt {secret}"
        engine.claim()
        engine.transition(task.id, "waiting", waiting_on="question")
        cancelled = client.post(f"/api/tasks/{task.id}/cancel")
        assert cancelled.status_code == 200 and secret in cancelled.text


def test_shared_mcp_task_and_question_are_unmasked(setup):
    store, ws, owner, viewer, engine, who, settings = setup
    secret = "sk-12345678901234567890"
    task = _secret_task(engine, ws, owner, secret)
    owner_who = auth.Principal(ws, "admin", owner)
    runs.share(store, owner_who, task.id, "viewer", "view")
    tools = mcp_server.tools(engine, store, settings, lambda: who)

    assert tools["get_task"](task.id)["prompt"] == f"prompt {secret}"
    assert tools["get_question"](task.id) == {"question": f"question {secret}"}
    assert tools["respond"](task.id, "answer") == {"error": "not found"}
    assert tools["cancel_task"](task.id) == {"error": "not found"}

    runs.share(store, owner_who, task.id, "viewer", "edit")
    response = tools["respond"](task.id, "answer")
    assert response["status"] == "queued" and secret in str(response)
    engine.claim()
    engine.transition(task.id, "waiting", waiting_on="question")
    cancelled = tools["cancel_task"](task.id)
    assert cancelled["status"] == "cancelled" and secret in str(cancelled)


def test_member_removal_renames_colliding_live_runs(setup):
    store, ws, owner, viewer, engine, who, settings = setup
    first = engine.submit(ws, REPO, "one", "claude", "HEAD", owner=owner, name="same")
    second = engine.submit(ws, REPO, "two", "claude", "HEAD", owner=viewer, name="different")
    store.exec("UPDATE tasks SET name=? WHERE id=?", ("same", second.id))
    members.remove(store, viewer, owner)
    moved = engine.get(ws, second.id)
    assert moved.owner == owner
    assert moved.name != engine.get(ws, first.id).name
    assert runs.get_run(store, auth.Principal(ws, "admin", owner), moved.name).id == second.id
