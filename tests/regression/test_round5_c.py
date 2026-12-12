"""PR 10 round 5, group C: one shared bundle build for both routes, and no history rows in /web/api/repos."""
import asyncio
import os
import subprocess
import threading
import time
from types import SimpleNamespace

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.testclient import TestClient
from repo_helpers import REPO, register_repo, serve_remote
from slcloud import accounts, auth, bundles, files, filestore, members, migrate, repocache, repos
from slcloud.api import create_app
from slcloud.auth import Principal
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store
from slcloud.webapi import common, product
from slcloud.webapi import runs as web_runs
from starlette.requests import Request as StarletteRequest

PW = "correct horse battery"


def _git(*args, cwd=None):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True,
                          check=True).stdout.strip()


def test_bearer_and_web_download_share_one_build(monkeypatch, tmp_path):
    data_dir = str(tmp_path)
    store = Store(str(tmp_path / "store.db"))
    migrate.apply(store, data_dir, "test")
    ws = auth.create_workspace(store, "bundle-team")
    owner = members.create_member(store, ws, "chris", "chris@example.com", "admin")
    register_repo(store, ws, owner)
    engine = Engine(store)
    task = engine.submit(ws, REPO, "bundle", "claude", "main", owner=owner, name="shared_bundle")
    who = Principal(ws, "admin", owner, "chris")

    origin = tmp_path / "origin"
    _git("init", "-q", "-b", "main", str(origin))
    (origin / "README.md").write_text("base\n")
    _git("add", ".", cwd=origin)
    _git("commit", "-qm", "base", cwd=origin)
    serve_remote(monkeypatch, str(origin))
    cache = repocache.cache_for(data_dir, ws, REPO)
    cache.fetch()
    checkout = tmp_path / "checkout"
    _git("clone", "--shared", "--no-checkout", "-q", cache.path, str(checkout))
    _git("checkout", "-q", "-b", "gate", "main", cwd=checkout)
    (checkout / "change.txt").write_text("gate\n")
    _git("add", ".", cwd=checkout)
    _git("commit", "-qm", "gate", cwd=checkout)
    sha = _git("rev-parse", "HEAD", cwd=checkout)
    with cache.lock():
        cache.fetch_from(str(checkout), "gate", files.gate_ref(task.id))
    engine.transition(task.id, "running")
    engine.transition(task.id, "waiting")
    filestore.set_gate(store, task.id, "gate", sha, True, [])

    deps = {"store": store, "settings": SimpleNamespace(data_dir=data_dir)}
    request = StarletteRequest({"type": "http", "method": "GET", "path": "/", "headers": [],
                                "query_string": b"", "scheme": "http", "server": ("t", 80),
                                "client": ("t", 1)})
    monkeypatch.setattr(web_runs, "need_session", lambda _r: who)
    monkeypatch.setattr(web_runs, "deps_of", lambda _r: deps)
    settings = Settings(data_dir=data_dir, db_path=str(tmp_path / "store.db"),
                        work_dir=str(tmp_path / "work"), master_key="k")
    api = TestClient(create_app(settings, store, engine, lambda: who))

    started, resume = threading.Event(), threading.Event()
    builds = []
    real = files.make_bundle

    def blocked(*args):
        builds.append(args[2])
        started.set()
        assert resume.wait(5)
        return real(*args)

    monkeypatch.setattr(files, "make_bundle", blocked)
    results = {}

    async def web_download():
        resp = await web_runs.run_bundle(request, task.id)
        body = b"".join([c async for c in resp.body_iterator])
        await resp.background()
        return body

    web = threading.Thread(target=lambda: results.__setitem__("web", asyncio.run(web_download())))
    bearer = threading.Thread(target=lambda: results.__setitem__(
        "bearer", api.get(f"/api/tasks/{task.id}/files/bundle")))
    web.start()
    assert started.wait(5)
    bearer.start()  # blocks on the shared lock while the web build is mid-write
    time.sleep(0.3)
    resume.set()
    web.join(10)
    bearer.join(10)
    assert not web.is_alive() and not bearer.is_alive()

    assert len(builds) == 1  # the second download reuses the first build
    assert results["bearer"].status_code == 200
    assert results["bearer"].content == results["web"] and results["web"]
    names = os.listdir(os.path.join(data_dir, "bundles"))
    assert names == [f"{task.id}.{sha}.bundle"]  # one name; the web sweep took nothing it did not make
    heads = _git("bundle", "list-heads", os.path.join(data_dir, "bundles", names[0]))
    assert heads.split()[0] == sha


def test_sweep_only_removes_names_the_helper_creates(monkeypatch, tmp_path):
    data_dir = str(tmp_path)
    store = Store(str(tmp_path / "store.db"))
    migrate.apply(store, data_dir, "test")
    ws = auth.create_workspace(store, "sweep-team")
    owner = members.create_member(store, ws, "chris", "chris@example.com", "admin")
    register_repo(store, ws, owner)
    task = Engine(store).submit(ws, REPO, "sweep", "claude", "main", owner=owner, name="sweep_me")
    origin = tmp_path / "origin"
    _git("init", "-q", "-b", "main", str(origin))
    (origin / "a").write_text("a\n")
    _git("add", ".", cwd=origin)
    _git("commit", "-qm", "a", cwd=origin)
    serve_remote(monkeypatch, str(origin))
    cache = repocache.cache_for(data_dir, ws, REPO)
    cache.fetch()
    sha = _git("rev-parse", "main", cwd=origin)
    with cache.lock():
        cache.fetch_from(str(origin), "main", files.gate_ref(task.id))

    bdir = os.path.join(data_dir, "bundles")
    os.makedirs(bdir)
    stale = f"{task.id}.{'1' * 40}.bundle"
    keep = [f"{task.id}.{sha[:8]}.bundle", f"{task.id}.gate.bundle", f"other.{'2' * 40}.bundle",
            f"{task.id}.{'3' * 40}.bundle.part"]
    for n in [stale, *keep]:
        open(os.path.join(bdir, n), "w").write("x")
    out = bundles.bundle_path(data_dir, task.id, sha)
    bundles.make_bundle(cache, task.id, out, files.gate_ref(task.id), store, sha)
    left = set(os.listdir(bdir))
    assert stale not in left and os.path.basename(out) in left
    assert set(keep) <= left


def _web_client(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    migrate.apply(store, str(tmp_path), "test")
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", public_url="http://testserver")
    deps = {"store": store, "settings": settings, "engine": Engine(store), "vault": object()}

    async def guard(request: Request):
        request.state.webdeps = deps
        if request.method in common.UNSAFE:
            common.check_origin(request)

    router = APIRouter(prefix="/web/api", route_class=common.JsonRoute, dependencies=[Depends(guard)])
    product.register(router, deps)
    app = FastAPI()
    app.include_router(router)
    ws = auth.create_workspace(store, "acme")
    ada = members.create_member(store, ws, "ada", "ada@example.com", "admin")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), ada))
    c = TestClient(app, base_url="http://testserver")
    c.cookies.set("sid", accounts.sign_in(store, "ada", PW, time.time()))
    return c, store, ws, ada, deps["engine"]


def test_history_repo_is_listed_with_its_source(tmp_path):
    c, store, ws, ada, engine = _web_client(tmp_path)
    repos.add_repo(store, ws, "https://github.com/acme/kept", ada)
    repos.add_repo(store, ws, "https://github.com/acme/gone", ada)
    engine.submit(ws, "https://github.com/acme/gone", "x", "claude", "main", owner=ada, name="old")
    repos.remove_repo(store, ws, "https://github.com/acme/gone")
    assert any(r["source"] == "history" for r in repos.list_repos(store, ws))  # the premise
    assert [(r["url"], r["source"]) for r in c.get("/web/api/repos").json()] == [
        ("https://github.com/acme/kept", "added"), ("https://github.com/acme/gone", "history")]


def test_one_repo_on_two_hosts_or_schemes_lists_each_url(tmp_path):
    c, store, ws, ada, _ = _web_client(tmp_path)
    for u in ("https://github.com/acme/app", "git@github.com:acme/app",
              "https://gitlab.example.com/acme/app"):
        repos.add_repo(store, ws, u, ada)
    rows = c.get("/web/api/repos").json()
    assert sorted(r["url"] for r in rows) == [
        "git@github.com:acme/app", "https://github.com/acme/app", "https://gitlab.example.com/acme/app"]
    assert {r["name"] for r in rows} == {"acme/app"}  # same name, so the UI must key by url
