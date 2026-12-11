import asyncio
import contextlib
import os
import threading
from types import SimpleNamespace

import pytest

from slcloud import auth, files, members, migrate, operator, repocache, runviews
from slcloud.auth import Principal
from slcloud.engine import Engine
from slcloud.errors import NotFound
from slcloud.store import Store
from slcloud.webapi import runs as web_runs
from starlette.requests import Request


REPO = "https://github.com/acme/app"


def test_worker_cleanup_retains_cache_for_existing_runs(monkeypatch, tmp_path):
    seen = {}

    class StoreStub:
        def query(self, sql):
            assert "FROM tasks" in sql
            return [{"workspace": "w", "repo": REPO}]

    deps = SimpleNamespace(
        settings=SimpleNamespace(data_dir=str(tmp_path)),
        engine=SimpleNamespace(store=StoreStub()),
        clock=lambda: 123,
    )
    expected = repocache.cache_for(str(tmp_path), "w", REPO).path
    monkeypatch.setattr(repocache, "cleanup",
                        lambda data_dir, in_use, now: seen.update(data_dir=data_dir, in_use=in_use, now=now))

    from slcloud import worker
    worker._cleanup(deps)

    assert seen == {"data_dir": str(tmp_path), "in_use": {expected}, "now": 123}


def test_numstat_parser_handles_nul_paths_and_renames():
    out = "2\t1\tname\twith\nnewline\0" "3\t4\t\0old\tname\0new\nname\0"
    assert web_runs._numstat_rows(out) == [
        {"path": "name\twith\nnewline", "added": 2, "removed": 1},
        {"path": "new\nname", "added": 3, "removed": 4},
    ]


def test_new_run_returns_stable_task_id(monkeypatch):
    who = Principal("w", "member", "m", "chris")
    task = SimpleNamespace(id="t_stable", name="ambiguous_name")
    store = SimpleNamespace(query=lambda *args: [{"email": "chris@example.com"}])
    submitted = []

    def submit(*args, **kwargs):
        submitted.append((args, kwargs))
        return task

    engine = SimpleNamespace(submit=submit)
    deps = {"store": store, "engine": engine}
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": [],
                       "query_string": b"", "scheme": "http", "server": ("test", 80),
                       "client": ("test", 1)})
    request.state.webdeps = deps
    monkeypatch.setattr(web_runs, "need_session", lambda request: who)
    monkeypatch.setattr(web_runs, "deps_of", lambda request: deps)
    monkeypatch.setattr(web_runs, "_body", lambda request: asyncio.sleep(0, result={
        "prompt": "fix", "repo": REPO,
    }))

    response = asyncio.run(web_runs.run_create(request))

    assert response == {"ref": "t_stable"}
    assert submitted[0][0][4] == "HEAD"


@pytest.mark.parametrize(
    ("after", "last_event_id", "expected"),
    [(None, "", None), (None, "invalid", None), (None, "17", 17), (4, "", 4)],
)
def test_workspace_events_preserve_cursor(monkeypatch, after, last_event_id, expected):
    seen = []
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [
        (b"last-event-id", last_event_id.encode()),
    ], "query_string": b"", "scheme": "http", "server": ("test", 80), "client": ("test", 1)})
    request.state.webdeps = {"engine": object(), "store": object()}
    who = object()
    monkeypatch.setattr(web_runs, "need_session", lambda request: who)
    monkeypatch.setattr(web_runs.stream, "workspace_stream",
                        lambda engine, store, principal, cursor: seen.append(cursor))

    asyncio.run(web_runs.events(request, after=after))

    assert seen == [expected]


def test_cancelled_waiting_run_uses_retained_gate_ref(monkeypatch):
    monkeypatch.setattr(web_runs.filestore, "get", lambda store, task_id: {
        "sha": "a" * 40, "edits": None, "bundle": "",
    })
    task = SimpleNamespace(id="t_wait", status="cancelled", result=None)

    assert web_runs._artifact(object(), task)["ref"] == files.gate_ref(task.id)


def test_failed_after_handback_prefers_existing_final_ref(monkeypatch):
    task = SimpleNamespace(id="t_failed", status="failed", result=None)
    cache = object()
    monkeypatch.setattr(web_runs.filestore, "get", lambda store, task_id: {
        "sha": "c" * 40, "edits": None, "bundle": "",
    })
    monkeypatch.setattr(web_runs.files, "_has", lambda _cache, ref: ref == files.final_ref(task.id))

    assert web_runs._artifact(object(), task, cache)["ref"] == files.final_ref(task.id)


def test_bundle_generation_runs_off_event_loop_thread(monkeypatch, tmp_path):
    thread_ids = []
    task = SimpleNamespace(id="t_bundle", name="bundle", ws="w", repo=REPO, base="main")
    settings = SimpleNamespace(data_dir=str(tmp_path))
    cache = _cache_stub(tmp_path)

    scope = {"type": "http", "method": "GET", "path": "/", "headers": [],
             "query_string": b"", "scheme": "http", "server": ("test", 80), "client": ("test", 1)}
    request = Request(scope)
    request.state.webdeps = {"store": object(), "settings": settings}
    monkeypatch.setattr(web_runs, "need_session", lambda request: object())
    monkeypatch.setattr(web_runs.runs, "get_run", lambda *args, **kwargs: task)
    monkeypatch.setattr(web_runs, "_artifact", lambda *args: {
        "sha": "b" * 40, "ref": "refs/final/t_bundle", "bundle": "",
    })
    monkeypatch.setattr(web_runs.repocache, "cache_for", lambda *args: cache)
    monkeypatch.setattr(web_runs.files, "_has", lambda *args: True)

    def make_bundle(*args):
        thread_ids.append(threading.get_ident())
        return str(tmp_path / "made.bundle")

    monkeypatch.setattr(web_runs.files, "make_bundle", make_bundle)
    loop_thread = threading.get_ident()
    response = asyncio.run(web_runs.run_bundle(request, "bundle"))

    assert thread_ids and thread_ids[0] != loop_thread
    assert cache.lock_count == 1
    assert response.path == str(tmp_path / "made.bundle")


class _CacheStub:
    def __init__(self, path):
        self.path = path
        self.dropped = []
        self.lock_count = 0

    @contextlib.contextmanager
    def lock(self):
        self.lock_count += 1
        yield

    def drop_ref(self, ref):
        self.dropped.append(ref)


class _BlockingCache(_CacheStub):
    def __init__(self, path):
        super().__init__(path)
        self.gate = threading.Lock()
        self.waiting = threading.Event()

    @contextlib.contextmanager
    def lock(self):
        self.lock_count += 1
        self.waiting.set()
        with self.gate:
            yield


@pytest.fixture
def store_env(tmp_path):
    store = Store(str(tmp_path / "store.db"))
    migrate.apply(store, str(tmp_path), "test")
    ws = auth.create_workspace(store, "artifact-team")
    owner = members.create_member(store, ws, "chris", "chris@example.com", "admin")
    engine = Engine(store)
    task = engine.submit(ws, REPO, "test artifacts", "claude", "main", owner=owner, name="artifact_run")
    who = Principal(ws, "admin", owner, "chris")
    return store, task, who, str(tmp_path)


def _cache_stub(tmp_path):
    cache_path = tmp_path / "cache.git"
    (cache_path / "objects").mkdir(parents=True)
    return _CacheStub(str(cache_path))


def _seed_run_bundles(data_dir, task_id):
    bundle_dir = os.path.join(data_dir, "bundles")
    os.makedirs(bundle_dir, exist_ok=True)
    paths = [f"{task_id}.bundle", f"{task_id}.gate.bundle", f"{task_id}.abcdef12.bundle",
             "other.bundle"]
    for path in paths:
        with open(os.path.join(bundle_dir, path), "wb") as fh:
            fh.write(b"bundle")


def test_delete_run_removes_bundles_and_all_run_refs(store_env, monkeypatch, tmp_path):
    store, task, who, data_dir = store_env
    store.exec("UPDATE tasks SET status='done' WHERE id=?", (task.id,))
    cache = _cache_stub(tmp_path)
    monkeypatch.setattr(runviews.repocache, "cache_for", lambda *args: cache)
    _seed_run_bundles(data_dir, task.id)

    runviews.delete_run(store, who, task.name, data_dir)

    assert {files.gate_ref(task.id), files.edits_ref(task.id), files._incoming_ref(task.id),
            files.final_ref(task.id), f"refs/published/{task.id}"} <= set(cache.dropped)
    assert sorted(os.listdir(os.path.join(data_dir, "bundles"))) == ["other.bundle"]


def test_delete_run_io_failure_keeps_row_for_retry(store_env, monkeypatch, tmp_path):
    store, task, who, data_dir = store_env
    store.exec("UPDATE tasks SET status='done' WHERE id=?", (task.id,))
    cache = _cache_stub(tmp_path)
    monkeypatch.setattr(runviews.repocache, "cache_for", lambda *args: cache)
    _seed_run_bundles(data_dir, task.id)

    attempts = []

    def fail_unlink(path):
        attempts.append(path)
        raise PermissionError("bundle directory is read-only")

    monkeypatch.setattr(runviews.os, "unlink", fail_unlink)
    with pytest.raises(PermissionError, match="read-only"):
        runviews.delete_run(store, who, task.name, data_dir)

    assert store.query("SELECT 1 FROM tasks WHERE id=?", (task.id,))
    assert not store.query("SELECT 1 FROM audit WHERE action='run.delete' AND target=?", (task.id,))
    assert cache.dropped == []
    assert len(attempts) == 3


def test_delete_run_revalidates_owner_after_cache_lock_wait(store_env, monkeypatch, tmp_path):
    store, task, who, data_dir = store_env
    store.exec("UPDATE members SET role='member' WHERE id=?", (who.member,))
    who = Principal(who.workspace, "member", who.member, who.handle)
    store.exec("UPDATE tasks SET status='done' WHERE id=?", (task.id,))
    new_owner = members.create_member(store, task.ws, "pat", "pat@example.com", "member")

    class BlockingCache(_CacheStub):
        def __init__(self, path):
            super().__init__(path)
            self.gate = threading.Lock()
            self.waiting = threading.Event()

        @contextlib.contextmanager
        def lock(self):
            self.lock_count += 1
            self.waiting.set()
            with self.gate:
                yield

    cache = _cache_stub(tmp_path)
    blocking_cache = BlockingCache(cache.path)
    monkeypatch.setattr(runviews.repocache, "cache_for", lambda *args: blocking_cache)
    _seed_run_bundles(data_dir, task.id)

    failure = []
    blocking_cache.gate.acquire()
    delete = threading.Thread(
        target=lambda: _delete_capturing_error(runviews, store, who, task.id, data_dir, failure),
        daemon=True,
    )
    delete.start()
    assert blocking_cache.waiting.wait(2)
    store.exec("UPDATE tasks SET owner=? WHERE id=?", (new_owner, task.id))
    blocking_cache.gate.release()
    delete.join(2)

    assert not delete.is_alive()
    assert failure and isinstance(failure[0], NotFound)
    assert store.query("SELECT owner FROM tasks WHERE id=?", (task.id,))[0]["owner"] == new_owner
    assert blocking_cache.dropped == []
    assert f"{task.id}.bundle" in os.listdir(os.path.join(data_dir, "bundles"))


def test_delete_run_revalidates_role_after_cache_lock_wait(store_env, monkeypatch, tmp_path):
    store, task, who, data_dir = store_env
    other_owner = members.create_member(store, task.ws, "pat", "pat@example.com", "member")
    store.exec("UPDATE tasks SET status='done', owner=? WHERE id=?", (other_owner, task.id))

    class BlockingCache(_CacheStub):
        def __init__(self, path):
            super().__init__(path)
            self.gate = threading.Lock()
            self.waiting = threading.Event()

        @contextlib.contextmanager
        def lock(self):
            self.lock_count += 1
            self.waiting.set()
            with self.gate:
                yield

    cache = _cache_stub(tmp_path)
    blocking_cache = BlockingCache(cache.path)
    monkeypatch.setattr(runviews.repocache, "cache_for", lambda *args: blocking_cache)
    _seed_run_bundles(data_dir, task.id)

    failure = []
    blocking_cache.gate.acquire()
    delete = threading.Thread(
        target=lambda: _delete_capturing_error(runviews, store, who, task.id, data_dir, failure),
        daemon=True,
    )
    delete.start()
    assert blocking_cache.waiting.wait(2)
    store.exec("UPDATE members SET role='member' WHERE id=?", (who.member,))
    blocking_cache.gate.release()
    delete.join(2)

    assert not delete.is_alive()
    assert failure and isinstance(failure[0], NotFound)
    assert store.query("SELECT 1 FROM tasks WHERE id=?", (task.id,))
    assert blocking_cache.dropped == []
    assert f"{task.id}.bundle" in os.listdir(os.path.join(data_dir, "bundles"))


def _delete_capturing_error(runviews, store, who, ref, data_dir, failure):
    try:
        runviews.delete_run(store, who, ref, data_dir)
    except Exception as exc:  # noqa: BLE001 - captured for the race assertion
        failure.append(exc)


def test_workspace_purge_removes_bundles_and_all_run_refs(store_env, monkeypatch, tmp_path):
    store, task, who, data_dir = store_env
    store.exec("UPDATE workspaces SET deleted_at='2020-01-01T00:00:00Z', "
               "purge_at='2020-01-02T00:00:00Z' WHERE id=?", (task.ws,))
    store.exec("UPDATE tasks SET status='done' WHERE id=?", (task.id,))
    cache = _cache_stub(tmp_path)
    monkeypatch.setattr(runviews.repocache, "cache_for", lambda *args: cache)
    _seed_run_bundles(data_dir, task.id)

    assert operator.purge_due(store, "2020-01-03T00:00:00Z", data_dir) == ["artifact-team"]

    assert {files.gate_ref(task.id), files.edits_ref(task.id), files._incoming_ref(task.id),
            files.final_ref(task.id), f"refs/published/{task.id}"} <= set(cache.dropped)
    assert sorted(os.listdir(os.path.join(data_dir, "bundles"))) == ["other.bundle"]


def _cross_workspace_operator_run(store, source_who):
    target_ws = auth.create_workspace(store, "target-team")
    owner = members.create_member(store, target_ws, "target-owner", "target@example.com", "member")
    task = Engine(store).submit(target_ws, REPO, "target run", "claude", "main",
                                owner=owner, name="target_run")
    store.exec("UPDATE tasks SET status='done' WHERE id=?", (task.id,))
    store.exec("INSERT INTO operators(member,granted_by,at) VALUES(?,?,?)",
               (source_who.member, source_who.member, "x"))
    projected = Principal(target_ws, "admin", source_who.member, source_who.handle)
    return target_ws, task, projected


def test_cross_workspace_operator_can_delete_run(store_env, monkeypatch, tmp_path):
    store, _, who, data_dir = store_env
    target_ws, task, projected = _cross_workspace_operator_run(store, who)
    cache = _cache_stub(tmp_path)
    monkeypatch.setattr(runviews.repocache, "cache_for", lambda *args: cache)
    _seed_run_bundles(data_dir, task.id)

    runviews.delete_run(store, projected, task.id, data_dir)

    assert not store.query("SELECT 1 FROM tasks WHERE id=?", (task.id,))
    assert sorted(os.listdir(os.path.join(data_dir, "bundles"))) == ["other.bundle"]


def test_revoked_cross_workspace_operator_cannot_delete_after_lock_wait(store_env, monkeypatch, tmp_path):
    store, _, who, data_dir = store_env
    _, task, projected = _cross_workspace_operator_run(store, who)
    cache = _cache_stub(tmp_path)
    blocking_cache = _BlockingCache(cache.path)
    monkeypatch.setattr(runviews.repocache, "cache_for", lambda *args: blocking_cache)
    _seed_run_bundles(data_dir, task.id)

    failure = []
    blocking_cache.gate.acquire()
    delete = threading.Thread(
        target=lambda: _delete_capturing_error(runviews, store, projected, task.id, data_dir, failure),
        daemon=True,
    )
    delete.start()
    assert blocking_cache.waiting.wait(2)
    store.exec("DELETE FROM operators WHERE member=?", (who.member,))
    blocking_cache.gate.release()
    delete.join(2)

    assert not delete.is_alive()
    assert failure and isinstance(failure[0], NotFound)
    assert store.query("SELECT 1 FROM tasks WHERE id=?", (task.id,))
    assert blocking_cache.dropped == []
    assert f"{task.id}.bundle" in os.listdir(os.path.join(data_dir, "bundles"))
