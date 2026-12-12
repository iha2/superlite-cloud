import json
import os

import pytest

from repo_helpers import register_repo
from slcloud import auth, filestore, members, repocache, runviews
from slcloud.auth import Principal
from slcloud.engine import Engine
from slcloud.errors import NotFound
from slcloud.store import Store


@pytest.fixture
def run(tmp_path):
    store = Store(str(tmp_path / "store.db"))
    ws = auth.create_workspace(store, "team")
    owner = members.create_member(store, ws, "chris", "chris@example.com", "admin")
    register_repo(store, ws, owner, "https://github.com/acme/app")
    task = Engine(store).submit(ws, "https://github.com/acme/app", "test", "claude", "main",
                                owner=owner, name="run")
    return store, task, Principal(ws, "admin", owner, "chris"), str(tmp_path)


def test_empty_stored_plans_do_not_recompute_or_create_cache(run, monkeypatch):
    store, task, who, data = run
    filestore.set_gate_sha(store, task.id, "a" * 40, [])
    monkeypatch.setattr(runviews, "_plans_of", lambda *args: pytest.fail("unexpected plan discovery"))
    assert runviews.plan_docs(store, data, who, task.id) == []
    assert not os.path.exists(os.path.dirname(repocache.cache_for(data, task.ws, task.repo).path))


def test_missing_cache_and_artifact_do_not_create_cache(run):
    store, task, who, data = run
    store.exec("UPDATE tasks SET status='done', result=? WHERE id=?",
               (json.dumps({"sha": "a" * 40}), task.id))
    assert runviews.plan_docs(store, data, who, task.id) == []
    assert not os.path.exists(os.path.dirname(repocache.cache_for(data, task.ws, task.repo).path))


def test_delete_rejects_member_without_workspace(run):
    store, task, who, data = run
    store.exec("UPDATE tasks SET status='done' WHERE id=?", (task.id,))
    store.exec("DELETE FROM workspaces WHERE id=?", (task.ws,))
    with pytest.raises(NotFound):
        runviews.delete_run(store, who, task.id, data)
    assert store.query("SELECT id FROM tasks WHERE id=?", (task.id,))
