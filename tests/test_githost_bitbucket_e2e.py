"""End to end: a ProcessRunner run on a bitbucket.org repo pushes to a local origin and opens a PR."""
import logging
import os
import subprocess
from unittest import mock

import pytest

from slcloud import githosts, repocache
from slcloud.githost_types import Account
from test_worker import env, submit  # noqa: F401 - fixtures and helpers shared with test_worker

TOKEN = "ATATTbbE2eSecret1234567890abcdWXYZ"
PR_URL = "https://bitbucket.org/ws/r/pull-requests/5"
REPO = "https://bitbucket.org/ws/r"


class FakeBitbucket:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if method == "POST" and url.endswith("/pullrequests"):
            return 201, {"id": 5, "links": {"html": {"href": PR_URL}}}
        if "/pullrequests?" in url:
            return 200, {"values": []}
        return 200, {"mainbranch": {"name": "main"}}


@pytest.fixture
def e2e(env, tmp_path, monkeypatch):  # noqa: F811
    rc = tmp_path / "gitconfig"
    rc.write_text(f'[url "{env.origin}"]\n\tinsteadOf = {REPO}\n\tinsteadOf = {REPO}.git\n[safe]\n\tbareRepository = all\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(rc))
    local = repocache._git

    def git_with_env(args, cwd=None, check=True, *, protocols=None, extra_env=None):
        with mock.patch.dict(os.environ, extra_env or {}):
            return local(args, cwd, check)

    monkeypatch.setattr(repocache, "_git", git_with_env)
    env.http = env.deps.githost_http = FakeBitbucket()
    env.creds = githosts.GitCreds(env.store, env.deps.vault,
                                  lambda h, t, e: Account("bb", "Bee Bee", [], None))
    return env


def bb_submit(e2e):
    t = submit(e2e, "Fix the login redirect")
    t.repo = REPO
    return t


def last_commit(origin, branch):
    return subprocess.run(["git", "-C", origin, "log", "-1", "--format=%an <%ae>|%cn <%ce>", branch],
                          capture_output=True, text=True, check=True).stdout.strip()


def test_bitbucket_run_opens_pr(e2e):
    from slcloud import worker
    e2e.creds.save(e2e.chris, "bitbucket", TOKEN, "ada@atlassian.io")
    t = bb_submit(e2e)
    r = worker.run_task(t, e2e.deps)
    assert r.status == "done", r.error
    assert r.result["pushed"] is True and r.result["pr_url"] == PR_URL
    prs = [ev for ev in e2e.eng.events(t.id) if ev["kind"] == "pr"]
    assert prs and prs[0]["data"] == {"host": "bitbucket", "url": PR_URL, "number": 5}
    assert last_commit(e2e.origin, r.result["branch"]) == \
        "Bee Bee <chris@example.com>|superlite <superlite@localhost>"
    post = [c for c in e2e.http.calls if c[0] == "POST"][0]
    assert post[2]["Authorization"].startswith("Basic ")


def test_bitbucket_unconnected_notice(e2e):
    from slcloud import worker
    t = bb_submit(e2e)
    r = worker.run_task(t, e2e.deps)
    assert r.status == "done", r.error
    assert r.result["pushed"] is True and "pr_url" not in r.result
    notes = [ev["data"]["text"] for ev in e2e.eng.events(t.id) if ev["kind"] == "notice"]
    assert ("No Bitbucket credential for chris: pushed with worker credentials, no PR opened. "
            "Connect it in Settings → Git hosts.") in notes
    assert e2e.http.calls == []
    assert not [ev for ev in e2e.eng.events(t.id) if ev["kind"] == "pr"]


def test_bitbucket_token_never_leaks(e2e, caplog, capfd):
    from slcloud import worker
    e2e.creds.save(e2e.chris, "bitbucket", TOKEN, "ada@atlassian.io")
    t = bb_submit(e2e)
    with caplog.at_level(logging.DEBUG):
        r = worker.run_task(t, e2e.deps)
    assert r.status == "done", r.error
    assert r.result.get("pr_url") == PR_URL
    assert TOKEN not in repr(e2e.eng.events(t.id))
    assert TOKEN not in repr(r.result) and TOKEN not in str(r.error)
    out = capfd.readouterr()
    assert TOKEN not in caplog.text and TOKEN not in out.out and TOKEN not in out.err
    assert TOKEN not in (e2e.tmp / "claude.log").read_text()
