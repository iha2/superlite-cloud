import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from slcloud import accounts, auth, mcp_server, members, repocache, repos, webapi
from slcloud.api import create_app
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store


LISTED = "https://github.com/acme/project"
PASSWORD = "correct horse battery"


@pytest.fixture
def submission(tmp_path):
    store = Store(str(tmp_path / "db"))
    ws = auth.create_workspace(store, "team")
    other = auth.create_workspace(store, "other")
    member = members.create_member(store, ws, "alice", "alice@example.com", "member")
    repos.add_repo(store, ws, LISTED, member)
    repos.add_repo(store, other, "https://github.com/acme/other", member)
    engine = Engine(store)
    settings = Settings(str(tmp_path), str(tmp_path / "db"), str(tmp_path / "work"),
                        "key", public_url="http://testserver")
    who = auth.Principal(ws, "member", member, "alice")
    now = time.time()
    accounts.redeem(store, accounts.create_invite(store, member, now), PASSWORD, now)
    sid = accounts.sign_in(store, "alice", PASSWORD, now)
    app = create_app(settings, store, engine, lambda: who)
    app.include_router(webapi.make_router({"store": store, "settings": settings, "engine": engine}))
    with TestClient(app) as client:
        client.cookies.set("sid", sid)
        yield store, engine, settings, who, client


@pytest.mark.parametrize("route", ["cookie", "bearer", "mcp"])
def test_submission_takes_any_valid_remote_and_lists_it(submission, route):
    """Check 9: the repo list is not an allow-list. Any valid URL runs as before and is put on the
    list on first use; an invalid one is still refused."""
    store, engine, settings, who, client = submission

    def submit(repo):
        if route == "cookie":
            response = client.post("/web/api/runs", json={"repo": repo, "prompt": "fix"},
                                   headers={"Origin": "http://testserver"})
            return response.status_code, response.json()
        if route == "bearer":
            response = client.post("/api/tasks", json={"repo": repo, "prompt": "fix"})
            return response.status_code, response.json()
        result = mcp_server.tools(engine, store, settings, lambda: who)["submit_task"](repo, "fix")
        return (400 if "error" in result else 201), result

    for repo in ("/srv/private", "file:///srv/private", "-u", "ext::sh -c x"):
        status, result = submit(repo)
        assert status == 400, result
    assert store.query("SELECT id FROM tasks") == []
    status, result = submit("  https://github.com/acme/project.git/  ")
    assert status in (200, 201), result
    for repo in ("https://github.com/acme/unlisted.git", "git@git.internal:team/app"):
        status, result = submit(repo)
        assert status in (200, 201), result
    assert [r["repo"] for r in store.query("SELECT repo FROM tasks ORDER BY rowid")] == [
        LISTED, "https://github.com/acme/unlisted", "git@git.internal:team/app"]
    listed = store.query("SELECT url, added_by FROM repos WHERE workspace=? ORDER BY url", (who.workspace,))
    assert [r["url"] for r in listed] == [
        "git@git.internal:team/app", LISTED, "https://github.com/acme/unlisted"]
    assert {r["added_by"] for r in listed} == {who.member}
    status, _ = submit("https://github.com/acme/unlisted")  # listed once, whatever the form
    assert status in (200, 201)
    assert len(store.query("SELECT 1 FROM repos WHERE workspace=?", (who.workspace,))) == 3


@pytest.fixture
def allow_test_bare_repos(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "safe.bareRepository")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "all")


def test_origin_fetch_refuses_local_protocol_even_when_inherited(tmp_path, monkeypatch, allow_test_bare_repos):
    origin = tmp_path / "origin"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file:https:ssh")
    for i, url in enumerate((str(origin), origin.as_uri())):
        cache = repocache.RepoCache(str(tmp_path / f"cache{i}.git"), url)
        with pytest.raises(RuntimeError, match="transport 'file' not allowed"):
            cache.fetch()


def test_origin_fetch_refuses_git_url_rewrite_to_file(tmp_path, monkeypatch, allow_test_bare_repos):
    origin = tmp_path / "origin"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    config = tmp_path / "gitconfig"
    config.write_text(f'[url "{origin.as_uri()}"]\n\tinsteadOf = {LISTED}\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    cache = repocache.RepoCache(str(tmp_path / "cache.git"), LISTED)
    with pytest.raises(RuntimeError, match="transport 'file' not allowed"):
        cache.fetch()


def test_local_fetch_from_run_remains_available(tmp_path, allow_test_bare_repos):
    run = tmp_path / "run"
    subprocess.run(["git", "init", "-q", "-b", "main", str(run)], check=True)
    subprocess.run(["git", "-C", str(run), "-c", "user.name=Test", "-c", "user.email=t@example.com",
                    "commit", "--allow-empty", "-qm", "test"], check=True)
    cache = repocache.RepoCache(str(tmp_path / "cache.git"), LISTED)
    sha = cache.fetch_from(str(run), "main", "refs/runs/t_1")
    assert sha == subprocess.check_output(["git", "-C", str(run), "rev-parse", "HEAD"], text=True).strip()
