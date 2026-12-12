import asyncio
import json
import os
import shutil
import subprocess
import threading
from types import SimpleNamespace

from slcloud import auth, files, members, migrate, repocache, runviews
from slcloud.auth import Principal
from slcloud.engine import Engine
from slcloud.errors import NotFound
from slcloud.store import Store
from slcloud.webapi import runs as web_runs
from starlette.requests import Request


def _git(*args, cwd=None):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True
    ).stdout.strip()


def test_thin_snapshot_download_is_self_contained_and_removed_on_delete(monkeypatch, tmp_path):
    data_dir = str(tmp_path)
    store = Store(str(tmp_path / "store.db"))
    migrate.apply(store, data_dir, "test")
    workspace = auth.create_workspace(store, "artifact-team")
    owner = members.create_member(store, workspace, "chris", "chris@example.com", "admin")
    task = Engine(store).submit(
        workspace, "placeholder", "test artifact bundle", "claude", "main",
        owner=owner, name="thin_bundle",
    )
    who = Principal(workspace, "admin", owner, "chris")

    origin = tmp_path / "origin"
    _git("init", "-q", "-b", "main", str(origin))
    (origin / "README.md").write_text("base\n")
    _git("add", ".", cwd=origin)
    _git("commit", "-qm", "base", cwd=origin)
    cache = repocache.cache_for(data_dir, workspace, str(origin))
    cache.fetch()

    checkout = tmp_path / "checkout"
    _git("clone", "--shared", "--no-checkout", "-q", cache.path, str(checkout))
    _git("checkout", "-q", "-b", "artifact", "main", cwd=checkout)
    (checkout / "change.txt").write_text("run output\n")
    _git("add", ".", cwd=checkout)
    _git("commit", "-qm", "artifact", cwd=checkout)
    sha = _git("rev-parse", "HEAD", cwd=checkout)
    with cache.lock():
        cache.fetch_from(str(checkout), "artifact", files.final_ref(task.id))
    store.exec(
        "UPDATE tasks SET status='done', result=? WHERE id=?",
        (json.dumps({"sha": sha}), task.id),
    )

    snapshot = files.save_snapshot(
        cache, task.id, sha, files.final_ref(task.id), data_dir, "main", store
    )
    assert files._bundle_prerequisites(snapshot)
    shutil.rmtree(cache.path)
    assert not os.path.exists(cache.path)
    with open(snapshot, "rb") as fh:
        original_snapshot = fh.read()
    task = SimpleNamespace(
        id=task.id, name=task.name, ws=workspace, repo=str(origin), base="main"
    )
    art = {
        "sha": sha,
        "ref": files.snapshot_ref(task.id, sha),
        "source_ref": files.final_ref(task.id),
        "bundle": snapshot,
    }
    deps = {
        "store": store,
        "settings": SimpleNamespace(data_dir=data_dir),
    }
    request = Request({
        "type": "http", "method": "GET", "path": "/", "headers": [],
        "query_string": b"", "scheme": "http", "server": ("test", 80),
        "client": ("test", 1),
    })
    request.state.webdeps = deps
    monkeypatch.setattr(web_runs, "need_session", lambda _request: who)
    monkeypatch.setattr(web_runs, "deps_of", lambda _request: deps)
    monkeypatch.setattr(web_runs, "_artifact", lambda *args: art)
    monkeypatch.setattr(repocache, "cache_for", lambda *args: cache)
    monkeypatch.setattr(runviews.repocache, "cache_for", lambda *args: cache)
    prerequisite_threads = []
    bundle_prerequisites = files._bundle_prerequisites

    def record_prerequisite_thread(bundle):
        prerequisite_threads.append(threading.get_ident())
        return bundle_prerequisites(bundle)

    monkeypatch.setattr(files, "_bundle_prerequisites", record_prerequisite_thread)
    loop_thread = threading.get_ident()

    response = asyncio.run(web_runs.run_bundle(request, task.id))
    assert prerequisite_threads and prerequisite_threads[0] != loop_thread
    download = response.path
    assert download != snapshot
    assert not files._bundle_prerequisites(download)
    with open(snapshot, "rb") as fh:
        assert fh.read() == original_snapshot

    fresh = tmp_path / "fresh.git"
    _git("init", "--bare", "-q", str(fresh))
    bundle_head = _git("bundle", "list-heads", download).split()[1]
    _git(
        "-C", str(fresh), "fetch", "-q", download,
        f"+{bundle_head}:refs/heads/download",
    )
    assert _git("-C", str(fresh), "rev-parse", "refs/heads/download") == sha

    started = threading.Event()
    resume = threading.Event()
    failures = []
    make_bundle = files.make_bundle

    def blocked_bundle(*args):
        started.set()
        assert resume.wait(3)
        return make_bundle(*args)

    monkeypatch.setattr(files, "make_bundle", blocked_bundle)
    raced_download = os.path.join(
        data_dir, "bundles", f"{task.id}.race.download.bundle"
    )

    def build_during_delete():
        try:
            web_runs._make_bundle(
                cache, task.id, raced_download, art["ref"], store, sha,
                art["source_ref"], (task, art),
            )
        except Exception as exc:  # noqa: BLE001 - asserted after the race
            failures.append(exc)

    builder = threading.Thread(target=build_during_delete)
    builder.start()
    assert started.wait(3)

    runviews.delete_run(store, who, task.id, data_dir)
    resume.set()
    builder.join(3)
    assert not builder.is_alive()
    assert failures and isinstance(failures[0], NotFound)
    assert not os.path.exists(download)
    assert not os.path.exists(raced_download)
    assert not os.path.exists(snapshot)
