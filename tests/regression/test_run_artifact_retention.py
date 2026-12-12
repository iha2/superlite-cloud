import asyncio
import contextlib
import json
import os
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from slcloud import auth, files, members, migrate, operator, repocache, runviews
from slcloud.auth import Principal
from slcloud.engine import Engine
from slcloud.errors import NotFound
from slcloud.store import Store
from slcloud.webapi import operator_routes, runs as web_runs
from starlette.requests import Request


REPO = "https://github.com/acme/app"


def test_worker_cleanup_retains_cache_for_existing_runs(monkeypatch, tmp_path):
    seen = {}

    class StoreStub:
        def query(self, sql):
            assert "FROM tasks" in sql
            return [{"id": "t_live", "workspace": "w", "repo": REPO, "status": "running"}]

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

    assert web_runs._artifact(object(), task)["ref"] == files.snapshot_ref(task.id, "a" * 40)


def test_failed_after_handback_prefers_existing_final_ref(monkeypatch):
    task = SimpleNamespace(id="t_failed", status="failed", result=None)
    cache = object()
    monkeypatch.setattr(web_runs.filestore, "get", lambda store, task_id: {
        "sha": "c" * 40, "edits": None, "bundle": "",
    })
    monkeypatch.setattr(web_runs.files, "_has", lambda _cache, ref: ref == files.final_ref(task.id))

    assert web_runs._artifact(object(), task, cache)["ref"] == files.snapshot_ref(task.id, "c" * 40)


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

    def make_bundle(cache, task_id, out, ref):
        thread_ids.append(threading.get_ident())
        assert cache.lock_depth == 0
        with open(out, "wb") as fh:
            fh.write(b"bundle")
        return out

    monkeypatch.setattr(web_runs.files, "make_bundle", make_bundle)
    monkeypatch.setattr(web_runs.files, "_git", lambda cache, args, **kwargs: SimpleNamespace(
        returncode=0, stdout=("b" * 40 + "\n" if args[0] == "rev-parse" else "")))
    loop_thread = threading.get_ident()
    response = asyncio.run(web_runs.run_bundle(request, "bundle"))

    assert thread_ids and thread_ids[0] != loop_thread
    assert cache.lock_count == 3
    assert response.path == str(tmp_path / "bundles" / f"t_bundle.{'b' * 40}.bundle")


def test_delete_handlers_offload_runview_io(monkeypatch, tmp_path):
    who = object()
    deps = {"store": object(), "settings": SimpleNamespace(data_dir=str(tmp_path))}
    request = Request({"type": "http", "method": "DELETE", "path": "/", "headers": [],
                       "query_string": b"", "scheme": "http", "server": ("test", 80),
                       "client": ("test", 1)})
    request.state.webdeps = deps
    loop_thread = threading.get_ident()
    observed = []
    monkeypatch.setattr(web_runs, "need_session", lambda request: who)
    monkeypatch.setattr(web_runs, "deps_of", lambda request: deps)
    monkeypatch.setattr(operator_routes, "_op_run", lambda *args: ({"id": "w"}, who, who))
    monkeypatch.setattr(operator_routes, "deps_of", lambda request: deps)
    monkeypatch.setattr(runviews, "delete_run",
                        lambda *args: observed.append(threading.get_ident()))

    asyncio.run(web_runs.run_delete(request, "run"))
    asyncio.run(operator_routes.op_run_delete(request, "workspace", "run"))

    assert len(observed) == 2 and all(thread_id != loop_thread for thread_id in observed)


class _CacheStub:
    def __init__(self, path):
        self.path = path
        self.dropped = []
        self.lock_count = 0
        self.lock_depth = 0

    @contextlib.contextmanager
    def lock(self):
        self.lock_count += 1
        self.lock_depth += 1
        try:
            yield
        finally:
            self.lock_depth -= 1

    @contextlib.contextmanager
    def pin(self):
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


def _git(*args, cwd=None):
    env = {**os.environ, "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.com",
           "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.com"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True,
                          check=True).stdout.strip()


def _seed_cached_commit(tmp_path, data_dir, task, store):
    origin = tmp_path / "origin"
    _git("init", "-q", "-b", "main", str(origin))
    (origin / "README.md").write_text("base\n")
    _git("add", ".", cwd=origin)
    _git("commit", "-qm", "base", cwd=origin)

    cache = repocache.cache_for(data_dir, task.ws, str(origin))
    cache.fetch()
    checkout = tmp_path / "checkout"
    _git("clone", "--shared", "--no-checkout", cache.path, str(checkout))
    _git("checkout", "-q", "-b", "artifact", "main", cwd=checkout)
    plan = checkout / "docs" / "plans" / "run.review.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("# Retained plan\n")
    _git("add", ".", cwd=checkout)
    _git("commit", "-qm", "artifact", cwd=checkout)
    sha = _git("rev-parse", "HEAD", cwd=checkout)
    with cache.lock():
        cache.fetch_from(str(checkout), "artifact", files.final_ref(task.id))
    store.exec("UPDATE tasks SET status='done', result=? WHERE id=?",
               (json.dumps({"sha": sha, "fetch": "git fetch origin artifact"}), task.id))
    return cache, sha, plan.relative_to(checkout).as_posix()


def test_legacy_finished_artifact_is_snapshotted_before_cache_eviction(
        store_env, monkeypatch, tmp_path):
    store, task, who, data_dir = store_env
    cache, sha, plan_path = _seed_cached_commit(tmp_path, data_dir, task, store)
    monkeypatch.setattr(repocache, "cache_for", lambda *args: cache)
    old = time.time() - 20 * 86400
    os.utime(cache.path, (old, old))

    from slcloud import worker
    worker._cleanup(SimpleNamespace(
        settings=SimpleNamespace(data_dir=data_dir),
        engine=SimpleNamespace(store=store),
        clock=lambda: time.time() + 15 * 86400,
    ))

    snapshot = files.snapshot_path(data_dir, task.id, sha)
    assert os.path.isfile(snapshot)
    assert not os.path.exists(cache.path)
    plans = runviews.plan_docs(store, data_dir, who, task.id)
    assert plans == [{"path": plan_path, "markdown": "# Retained plan\n", "kind": "review"}]

    restored = repocache.cache_for(data_dir, task.ws, task.repo)
    art = web_runs._artifact(store, runs_task(store, who, task.id), restored)
    assert web_runs._artifact_files(restored, runs_task(store, who, task.id), art) == [
        {"path": plan_path, "added": 1, "removed": 0}]


def test_snapshots_share_base_and_restore_after_eviction(store_env, tmp_path):
    store, task, _, data_dir = store_env
    cache, sha, _ = _seed_cached_commit(tmp_path, data_dir, task, store)
    with cache.lock():
        tree = files._git(cache, ["rev-parse", f"{sha}^{{tree}}"]).stdout.strip()
        newer = files._git(cache, ["commit-tree", tree, "-p", sha, "-m", "edit"]).stdout.strip()
        files._git(cache, ["update-ref", files.edits_ref(task.id), newer])
    first = files.save_snapshot(cache, task.id, sha, files.final_ref(task.id), data_dir, "main", store)
    second = files.save_snapshot(cache, task.id, newer, files.edits_ref(task.id), data_dir, "main", store)
    base = files._git(cache, ["rev-parse", "main"]).stdout.strip()
    assert os.path.isfile(files._snapshot_base_path(data_dir, task.ws, base))
    assert files._bundle_prerequisites(first) == [base]
    assert files._bundle_prerequisites(second) == [base]

    import shutil
    shutil.rmtree(cache.path)
    assert files.restore_snapshot(cache, task.id, newer, files.edits_ref(task.id), second, store)
    assert files._git(cache, ["rev-parse", files.edits_ref(task.id)]).stdout.strip() == newer
    assert files._has(cache, files.snapshot_base_ref(task.id))
    assert files.restore_snapshot(cache, task.id, sha, files.final_ref(task.id), first, store)


def test_base_only_snapshot_uses_shared_bundle(store_env, tmp_path):
    store, task, _, data_dir = store_env
    cache, _, _ = _seed_cached_commit(tmp_path, data_dir, task, store)
    base = files._git(cache, ["rev-parse", "main"]).stdout.strip()
    snapshot = files.save_snapshot(cache, task.id, base, files.final_ref(task.id), data_dir, "main", store)
    shared = files._snapshot_base_path(data_dir, task.ws, base)
    assert os.path.samefile(snapshot, shared)
    import shutil
    shutil.rmtree(cache.path)
    assert files.restore_snapshot(cache, task.id, base, files.final_ref(task.id), snapshot, store)
    assert files._has(cache, files.snapshot_base_ref(task.id))


def test_shared_base_survives_other_run_deletion_and_is_collected(store_env, monkeypatch, tmp_path):
    store, task, who, data_dir = store_env
    cache, sha, _ = _seed_cached_commit(tmp_path, data_dir, task, store)
    other = Engine(store).submit(task.ws, REPO, "other", "claude", "main",
                                 owner=who.member, name="other_run")
    store.exec("UPDATE tasks SET status='done' WHERE id=?", (other.id,))
    monkeypatch.setattr(runviews.repocache, "cache_for", lambda *args: cache)
    first = files.save_snapshot(cache, task.id, sha, files.final_ref(task.id), data_dir, "main", store)
    second = files.save_snapshot(cache, other.id, sha, files.final_ref(other.id), data_dir, "main", store)
    base = files._git(cache, ["rev-parse", "main"]).stdout.strip()
    base_path = files._snapshot_base_path(data_dir, task.ws, base)
    assert len(os.listdir(os.path.dirname(base_path))) == 1
    runviews.delete_run(store, who, task.id, data_dir)
    files.gc_snapshot_bases(data_dir)
    assert not os.path.exists(first) and os.path.exists(base_path)
    import shutil
    shutil.rmtree(cache.path)
    assert files.restore_snapshot(cache, other.id, sha, files.final_ref(other.id), second, store)
    runviews.delete_run(store, who, other.id, data_dir)
    files.gc_snapshot_bases(data_dir)
    assert not os.path.exists(base_path)


def test_base_gc_skips_inflight_snapshot(store_env, monkeypatch, tmp_path):
    store, task, _, data_dir = store_env
    cache, sha, _ = _seed_cached_commit(tmp_path, data_dir, task, store)
    original = cache.bundle
    started, resume = threading.Event(), threading.Event()

    def blocked(ref, out):
        result = original(ref, out)
        if isinstance(ref, list):
            started.set()
            assert resume.wait(5)
        return result

    monkeypatch.setattr(cache, "bundle", blocked)
    failures = []
    writer = threading.Thread(target=_save_snapshot_capturing_error,
                              args=(files, cache, task.id, sha, data_dir, store, failures))
    writer.start()
    assert started.wait(5)
    gc = threading.Thread(target=files.gc_snapshot_bases, args=(data_dir,))
    gc.start()
    gc.join(5)
    assert not gc.is_alive()
    resume.set()
    writer.join(5)
    gc.join(5)
    assert not writer.is_alive() and not gc.is_alive() and not failures
    base = files._git(cache, ["rev-parse", "main"]).stdout.strip()
    assert os.path.isfile(files._snapshot_base_path(data_dir, task.ws, base))


def test_cleanup_retries_failed_snapshots_and_skips_missing_refs(store_env, monkeypatch, tmp_path):
    from slcloud import worker
    store, task, _, data_dir = store_env
    cache, sha, _ = _seed_cached_commit(tmp_path, data_dir, task, store)
    monkeypatch.setattr(repocache, "cache_for", lambda *args: cache)
    old = time.time() - 20 * 86400
    os.utime(cache.path, (old, old))
    now = time.time()
    deps = SimpleNamespace(settings=SimpleNamespace(data_dir=data_dir),
                           engine=SimpleNamespace(store=store), clock=lambda: now)
    original = files.save_snapshot
    monkeypatch.setattr(files, "save_snapshot", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    worker._cleanup(deps)
    assert os.path.isdir(cache.path)
    monkeypatch.setattr(files, "save_snapshot", original)
    worker._cleanup(deps)
    assert not os.path.exists(cache.path)
    assert os.path.isfile(files.snapshot_path(data_dir, task.id, sha))

    # A stale database SHA with no remaining ref cannot be recovered; it must not pin forever.
    cache._ensure()
    os.utime(cache.path, (old, old))
    os.unlink(files.snapshot_path(data_dir, task.id, sha))
    worker._cleanup(deps)
    assert not os.path.exists(cache.path)


def test_cleanup_timer_runs_idle_and_skips_recent_cache(store_env, monkeypatch, tmp_path):
    from slcloud import worker
    store, task, _, data_dir = store_env
    cache, _, _ = _seed_cached_commit(tmp_path, data_dir, task, store)
    monkeypatch.setattr(repocache, "cache_for", lambda *args: cache)
    monkeypatch.setattr(files, "save_snapshot", lambda *a, **k: pytest.fail("recent cache snapshotted"))
    now = [time.time()]
    deps = worker.Deps(engine=SimpleNamespace(store=store, claim=lambda: None), vault=None,
                       runner=None, settings=SimpleNamespace(data_dir=data_dir),
                       clock=lambda: now[0], last_purge=now[0])
    calls = []
    cleanup = worker._cleanup
    monkeypatch.setattr(worker, "_cleanup", lambda d: (calls.append(now[0]), cleanup(d)))
    worker.loop_once(deps)
    worker.loop_once(deps)
    now[0] += deps.cleanup_every
    worker.loop_once(deps)
    assert len(calls) == 2
    assert os.path.isdir(cache.path)


def test_final_gate_recorded_when_snapshot_fails(store_env, monkeypatch, tmp_path):
    from slcloud import filestore, worker
    store, task, _, data_dir = store_env
    cache, sha, _ = _seed_cached_commit(tmp_path, data_dir, task, store)
    monkeypatch.setattr(files, "save_snapshot", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    deps = SimpleNamespace(settings=SimpleNamespace(data_dir=data_dir),
                           engine=SimpleNamespace(store=store))
    hb = SimpleNamespace(sha=sha, branch="artifact", pushed=False, bundle="")
    worker._keep_final(task, deps, cache, hb, {})
    assert filestore.get(store, task.id)["sha"] == sha


def test_gate_recorded_when_snapshot_ref_fails(store_env, monkeypatch, tmp_path, caplog):
    from slcloud import filestore, worker
    store, task, _, data_dir = store_env
    cache, sha, _ = _seed_cached_commit(tmp_path, data_dir, task, store)
    original = files._git

    def fail_snapshot_ref(cache_arg, args, **kwargs):
        if args[:2] == ["update-ref", files.snapshot_ref(task.id, sha)]:
            raise OSError("disk")
        return original(cache_arg, args, **kwargs)

    monkeypatch.setattr(files, "_git", fail_snapshot_ref)
    deps = SimpleNamespace(settings=SimpleNamespace(data_dir=data_dir),
                           engine=SimpleNamespace(store=store, add_live_event=lambda *a: None))
    sb = SimpleNamespace(run_dir=str(tmp_path / "checkout"), sh=lambda *a: None)
    worker._gate(task, deps, cache, sb, "artifact")
    assert filestore.get(store, task.id)["sha"] == sha
    assert "Unable to retain gate snapshot" in caplog.text


def runs_task(store, who, task_id):
    from slcloud import runs
    return runs.get_run(store, who, task_id, need="view")


def test_cache_eviction_waits_for_shared_snapshot_pin(tmp_path):
    cache = repocache.cache_for(str(tmp_path), "w", REPO)
    os.makedirs(os.path.join(cache.path, "objects"))
    old = time.time() - 20 * 86400
    os.utime(cache.path, (old, old))
    now = time.time() + 15 * 86400

    with cache.pin():
        assert repocache.cleanup(str(tmp_path), set(), now) == []
        assert os.path.isdir(cache.path)
    assert repocache.cleanup(str(tmp_path), set(), now) == [cache.path]
    assert not os.path.exists(cache.path)


def test_snapshot_writer_cannot_publish_after_concurrent_delete(
        store_env, monkeypatch, tmp_path):
    store, task, who, data_dir = store_env
    cache, sha, _ = _seed_cached_commit(tmp_path, data_dir, task, store)
    monkeypatch.setattr(runviews.repocache, "cache_for", lambda *args: cache)
    original_bundle = cache.bundle
    bundled, resume = threading.Event(), threading.Event()

    def blocked_bundle(ref, out):
        result = original_bundle(ref, out)
        bundled.set()
        assert resume.wait(2)
        return result

    monkeypatch.setattr(cache, "bundle", blocked_bundle)
    failure = []
    writer = threading.Thread(
        target=lambda: _save_snapshot_capturing_error(files, cache, task.id, sha, data_dir,
                                                       store, failure),
        daemon=True,
    )
    writer.start()
    assert bundled.wait(2)
    runviews.delete_run(store, who, task.id, data_dir)
    resume.set()
    writer.join(3)

    assert not writer.is_alive()
    assert failure and isinstance(failure[0], FileNotFoundError)
    assert not os.path.exists(files.snapshot_path(data_dir, task.id, sha))
    assert not store.query("SELECT 1 FROM tasks WHERE id=?", (task.id,))


def test_bundle_writer_uses_immutable_ref_and_cannot_publish_after_delete(
        store_env, monkeypatch, tmp_path):
    store, task, who, data_dir = store_env
    cache, sha, _ = _seed_cached_commit(tmp_path, data_dir, task, store)
    monkeypatch.setattr(runviews.repocache, "cache_for", lambda *args: cache)
    original_bundle = web_runs.files.make_bundle
    bundled, resume = threading.Event(), threading.Event()

    def blocked_bundle(cache_arg, task_id, out, ref):
        result = original_bundle(cache_arg, task_id, out, ref)
        bundled.set()
        assert resume.wait(2)
        return result

    monkeypatch.setattr(web_runs.files, "make_bundle", blocked_bundle)
    out = files.snapshot_path(data_dir, task.id, sha)
    failure = []
    writer = threading.Thread(
        target=lambda: _make_bundle_capturing_error(web_runs, cache, task.id, out,
                                                     files.final_ref(task.id), store, sha, failure),
        daemon=True,
    )
    writer.start()
    assert bundled.wait(2)
    runviews.delete_run(store, who, task.id, data_dir)
    resume.set()
    writer.join(3)

    assert not writer.is_alive()
    assert failure and isinstance(failure[0], NotFound)
    assert not os.path.exists(out)
    refs = subprocess.run(["git", "-C", cache.path, "for-each-ref", "--format=%(refname)",
                           f"refs/bundle-build/{task.id}/"], capture_output=True, text=True)
    assert refs.returncode == 0 and not refs.stdout.strip()


def test_bundle_uses_commit_captured_before_source_ref_mutates(
        store_env, monkeypatch, tmp_path):
    store, task, _, data_dir = store_env
    cache, sha, _ = _seed_cached_commit(tmp_path, data_dir, task, store)
    edited_ref = files.edits_ref(task.id)
    with cache.lock():
        files._git(cache, ["update-ref", edited_ref, sha])
        tree = files._git(cache, ["rev-parse", f"{sha}^{{tree}}"]).stdout.strip()
        newer = files._git(cache, ["commit-tree", tree, "-p", sha, "-m", "later edit"]).stdout.strip()

    original_bundle = web_runs.files.make_bundle
    started, resume = threading.Event(), threading.Event()

    def blocked_bundle(cache_arg, task_id, out, ref):
        assert ref.startswith(f"refs/bundle-build/{task.id}/")
        started.set()
        assert resume.wait(2)
        return original_bundle(cache_arg, task_id, out, ref)

    monkeypatch.setattr(web_runs.files, "make_bundle", blocked_bundle)
    out = str(tmp_path / "stable.bundle")
    failure = []
    writer = threading.Thread(
        target=lambda: _make_bundle_capturing_error(web_runs, cache, task.id, out,
                                                     edited_ref, store, sha, failure),
        daemon=True,
    )
    writer.start()
    assert started.wait(2)
    with cache.lock():
        files._git(cache, ["update-ref", edited_ref, newer])
    resume.set()
    writer.join(3)

    assert not writer.is_alive() and not failure
    heads = files._git(cache, ["bundle", "list-heads", out]).stdout.split()
    assert heads[0] == sha
    assert files._git(cache, ["rev-parse", edited_ref]).stdout.strip() == newer


def _make_bundle_capturing_error(web_runs, cache, task_id, out, ref, store, sha, failure):
    try:
        web_runs._make_bundle(cache, task_id, out, ref, store, sha)
    except Exception as exc:  # noqa: BLE001 - captured for the race assertion
        failure.append(exc)


def _save_snapshot_capturing_error(files, cache, task_id, sha, data_dir, store, failure):
    try:
        files.save_snapshot(cache, task_id, sha, files.final_ref(task_id), data_dir,
                            "main", store)
    except Exception as exc:  # noqa: BLE001 - captured for the race assertion
        failure.append(exc)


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
