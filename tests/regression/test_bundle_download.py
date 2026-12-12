import asyncio
import json
import os
import subprocess
import threading
from types import SimpleNamespace

from repo_helpers import REPO, register_repo, serve_remote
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


def test_bundle_reused_and_removed_on_delete(monkeypatch, tmp_path):
    data_dir = str(tmp_path)
    store = Store(str(tmp_path / "store.db"))
    migrate.apply(store, data_dir, "test")
    workspace = auth.create_workspace(store, "artifact-team")
    owner = members.create_member(store, workspace, "chris", "chris@example.com", "admin")
    register_repo(store, workspace, owner)
    task = Engine(store).submit(
        workspace, REPO, "test artifact bundle", "claude", "main",
        owner=owner, name="thin_bundle",
    )
    who = Principal(workspace, "admin", owner, "chris")

    origin = tmp_path / "origin"
    _git("init", "-q", "-b", "main", str(origin))
    (origin / "README.md").write_text("base\n")
    _git("add", ".", cwd=origin)
    _git("commit", "-qm", "base", cwd=origin)
    serve_remote(monkeypatch, str(origin))
    cache = repocache.cache_for(data_dir, workspace, REPO)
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

    task = SimpleNamespace(
        id=task.id, name=task.name, ws=workspace, repo=REPO, base="main"
    )
    art = {
        "sha": sha,
        "ref": files.artifact_ref(task.id, sha),
        "source_ref": files.final_ref(task.id),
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
    bundle_dir = tmp_path / "bundles"
    bundle_dir.mkdir()
    old_bundle = bundle_dir / f"{task.id}.{sha}.bundle"
    _git("-C", cache.path, "update-ref", "refs/artifacts/other/base", sha)
    _git("-C", cache.path, "bundle", "create", str(old_bundle),
         files.final_ref(task.id), "refs/artifacts/other/base")
    response = asyncio.run(web_runs.run_bundle(request, task.id))
    download = os.path.join(data_dir, "bundles", f"{task.id}.{sha}.bundle")
    with open(download, "rb") as fh:
        expected = fh.read()
    os.unlink(download)

    async def read_body():
        return b"".join([chunk async for chunk in response.body_iterator])

    assert asyncio.run(read_body()) == expected
    asyncio.run(response.background())
    response = asyncio.run(web_runs.run_bundle(request, task.id))
    asyncio.run(response.background())
    make_bundle = files.make_bundle
    monkeypatch.setattr(files, "make_bundle", lambda *args: (_ for _ in ()).throw(AssertionError("rebuilt")))
    reused = asyncio.run(web_runs.run_bundle(request, task.id))
    asyncio.run(reused.background())
    monkeypatch.setattr(files, "make_bundle", make_bundle)

    fresh = tmp_path / "fresh.git"
    _git("init", "--bare", "-q", str(fresh))
    heads = _git("bundle", "list-heads", download).splitlines()
    assert len(heads) == 1
    bundle_head = heads[0].split()[1]
    assert bundle_head == files.final_ref(task.id)  # the run's stable ref name, not a build ref
    _git(
        "-C", str(fresh), "fetch", "-q", download,
        f"+{bundle_head}:refs/heads/download",
    )
    assert _git("-C", str(fresh), "rev-parse", "refs/heads/download") == sha

    started = threading.Event()
    resume = threading.Event()
    failures = []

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
                art["source_ref"],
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
