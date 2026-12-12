import os
import subprocess
import sys
import threading

import pytest
from fastapi.testclient import TestClient

from slcloud import app, files, repocache
from slcloud.config import Settings
from slcloud.webapi import runs as web_runs


@pytest.fixture
def cache(tmp_path):
    cache = repocache.RepoCache(str(tmp_path / "cache.git"), "unused")
    cache._ensure()
    tree = files._git(cache, ["mktree"], inp="").stdout.strip()
    sha = files._git(cache, ["commit-tree", tree, "-m", "test"]).stdout.strip()
    return cache, sha


def _refs(cache):
    return set(files._git(cache, ["for-each-ref", "--format=%(refname)",
                                  "refs/bundle-build/"]).stdout.splitlines())


@pytest.mark.parametrize("drop", [files.drop_refs, files.drop_artifact_refs])
def test_drop_removes_only_task_bundle_build_refs(cache, drop):
    cache, sha = cache
    own = [f"refs/bundle-build/t_1/{suffix}" for suffix in ("one", "two")]
    other = "refs/bundle-build/t_10/one"
    for ref in [*own, other]:
        files._git(cache, ["update-ref", ref, sha])

    with cache.lock():
        drop(cache, "t_1")
        drop(cache, "t_1")
    assert _refs(cache) == {other}


def test_cleanup_respects_pin_held_by_another_process(cache):
    cache, sha = cache
    ref = "refs/bundle-build/t_1/abandoned"
    other = "refs/bundle-build/deleted_task/abandoned"
    for name in (ref, other):
        files._git(cache, ["update-ref", name, sha])
    process = subprocess.Popen(
        [sys.executable, "-c",
         "import fcntl,sys; f=open(sys.argv[1], 'a+'); "
         "fcntl.flock(f, fcntl.LOCK_SH); print('ready', flush=True); sys.stdin.read()",
         cache.path + ".pin"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert process.stdout.readline().strip() == "ready"
        with cache.lock():
            assert not files.drop_bundle_build_refs(cache)
        assert _refs(cache) == {ref, other}
    finally:
        process.stdin.close()
        process.wait(timeout=5)

    with cache.lock():
        assert files.drop_bundle_build_refs(cache)
    assert not _refs(cache)


def test_drop_refs_preserves_live_bundle_build(cache, tmp_path, monkeypatch):
    cache, sha = cache
    ref = files.gate_ref("t_1")
    files._git(cache, ["update-ref", ref, sha])
    started, resume = threading.Event(), threading.Event()
    make_bundle = files.make_bundle
    errors = []

    def blocked(*args):
        started.set()
        assert resume.wait(5)
        return make_bundle(*args)

    def build():
        try:
            web_runs._make_bundle(cache, "t_1", str(tmp_path / "out.bundle"), ref, sha=sha)
        except Exception as exc:
            errors.append(exc)

    monkeypatch.setattr(files, "make_bundle", blocked)
    writer = threading.Thread(target=build)
    writer.start()
    try:
        assert started.wait(5)
        with cache.lock():
            files.drop_refs(cache, "t_1")
        assert len(_refs(cache)) == 1
    finally:
        resume.set()
        writer.join(10)

    assert not writer.is_alive()
    assert not errors
    assert os.path.isfile(tmp_path / "out.bundle")
    assert not _refs(cache)


def test_api_startup_sweeps_all_caches_but_skips_pinned(tmp_path):
    caches = [repocache.cache_for(str(tmp_path), workspace, repo)
              for workspace, repo in (("w1", "one"), ("w2", "two"))]
    for cache in caches:
        cache._ensure()
        tree = files._git(cache, ["mktree"], inp="").stdout.strip()
        sha = files._git(cache, ["commit-tree", tree, "-m", "test"]).stdout.strip()
        files._git(cache, ["update-ref", "refs/bundle-build/deleted/build", sha])
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "app.db"),
                        work_dir=str(tmp_path / "work"), master_key="k", sandbox="process")
    front = app.build(settings, runner=object())

    with caches[0].pin():
        with TestClient(front):
            assert _refs(caches[0]) == {"refs/bundle-build/deleted/build"}
            assert not _refs(caches[1])
    with TestClient(app.build(settings, runner=object())):
        assert not _refs(caches[0])


def test_startup_skips_locked_cache_and_retries(tmp_path):
    cache = repocache.cache_for(str(tmp_path), "w", "repo")
    cache._ensure()
    tree = files._git(cache, ["mktree"], inp="").stdout.strip()
    sha = files._git(cache, ["commit-tree", tree, "-m", "test"]).stdout.strip()
    files._git(cache, ["update-ref", "refs/bundle-build/t/build", sha])
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "app.db"),
                        work_dir=str(tmp_path / "work"), master_key="k", sandbox="process")
    with cache.lock():
        with TestClient(app.build(settings, runner=object())):
            assert _refs(cache)
    with TestClient(app.build(settings, runner=object())):
        assert not _refs(cache)


def test_sweep_catches_git_timeout(tmp_path, monkeypatch):
    cache = repocache.cache_for(str(tmp_path), "w", "repo")
    cache._ensure()
    monkeypatch.setattr(files, "drop_bundle_build_refs",
                        lambda *args: (_ for _ in ()).throw(subprocess.TimeoutExpired("git", 1)))
    files.sweep_bundle_build_refs(str(tmp_path))
