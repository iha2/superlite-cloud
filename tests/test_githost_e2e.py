"""End to end: a ProcessRunner run as a connected member pushes to a local origin and opens a PR."""
import logging
import os
import subprocess
from unittest import mock

import pytest

from slcloud import githosts, repocache
from slcloud.githost_types import Account
from test_worker import env, submit  # noqa: F401 - fixtures and helpers shared with test_worker

TOKEN = "ghp_e2eSecret1234wxyz"
PR_URL = "https://github.com/acme/web/pull/7"


class FakeGitHub:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if method == "POST" and url.endswith("/pulls"):
            return 201, {"html_url": PR_URL, "number": 7}
        if "/pulls?" in url:
            return 200, []
        return 200, {"default_branch": "main"}


@pytest.fixture
def e2e(env, tmp_path, monkeypatch):  # noqa: F811
    # serve_remote's url rewrite rides on GIT_CONFIG_COUNT/KEY_n, which the push's git_env replaces
    # wholesale (see report). A global config file is not clobbered, so the real git_env push still
    # reaches the local bare origin.
    rc = tmp_path / "gitconfig"
    rc.write_text(f'[url "{env.origin}"]\n\tinsteadOf = https://github.com/acme/web\n'
                  "\tinsteadOf = https://github.com/acme/web.git\n"  # the normalized push URL
                  "[safe]\n\tbareRepository = all\n")
    env.gitconfig = rc
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(rc))
    # repo_helpers.serve_remote's git wrapper has no extra_env parameter, which RepoCache.push now passes
    local = repocache._git

    def git_with_env(args, cwd=None, check=True, *, protocols=None, extra_env=None):
        with mock.patch.dict(os.environ, extra_env or {}):
            return local(args, cwd, check)

    monkeypatch.setattr(repocache, "_git", git_with_env)
    env.http = env.deps.githost_http = FakeGitHub()
    env.creds = githosts.GitCreds(env.store, env.deps.vault,
                                  lambda h, t, e: Account("octo", "Octo Cat", [], None))
    return env


def last_commit(origin, branch):
    return subprocess.run(["git", "-C", origin, "log", "-1", "--format=%an <%ae>|%cn <%ce>", branch],
                          capture_output=True, text=True, check=True).stdout.strip()


def test_connected_member_run_opens_pr(e2e):
    e2e.creds.save(e2e.chris, "github", TOKEN, "ada@x.io")
    t = submit(e2e, "Fix the login redirect")
    from slcloud import worker
    r = worker.run_task(t, e2e.deps)
    assert r.status == "done", r.error
    assert r.result["pushed"] is True and r.result["pr_url"] == PR_URL
    prs = [ev for ev in e2e.eng.events(t.id) if ev["kind"] == "pr"]
    assert prs and prs[0]["data"] == {"host": "github", "url": PR_URL, "number": 7}
    # the member's cloud email, not the credential's snapshot email (spec: commit email)
    assert last_commit(e2e.origin, r.result["branch"]) == "Octo Cat <chris@example.com>|superlite <superlite@localhost>"
    post = [c for c in e2e.http.calls if c[0] == "POST"][0]
    assert post[2]["Authorization"] == f"Bearer {TOKEN}" and post[3]["head"] == r.result["branch"]


def test_member_email_change_after_save_is_commit_author(e2e):
    from slcloud import members, worker
    e2e.creds.save(e2e.chris, "github", TOKEN, "ada@x.io")
    members.set_email(e2e.store, e2e.chris, "chris.new@example.com")
    t = submit(e2e, "Fix the login redirect")
    r = worker.run_task(t, e2e.deps)
    assert r.status == "done", r.error
    assert last_commit(e2e.origin, r.result["branch"]) == "Octo Cat <chris.new@example.com>|superlite <superlite@localhost>"


def test_unconnected_member_fallback_notice(e2e):
    from slcloud import worker
    t = submit(e2e, "Fix the login redirect")
    r = worker.run_task(t, e2e.deps)
    assert r.status == "done", r.error
    assert r.result["pushed"] is True and "pr_url" not in r.result
    notes = [ev["data"]["text"] for ev in e2e.eng.events(t.id) if ev["kind"] == "notice"]
    assert any("No GitHub credential for chris" in n and "no PR opened" in n for n in notes)
    assert e2e.http.calls == []
    assert not [ev for ev in e2e.eng.events(t.id) if ev["kind"] == "pr"]


def test_token_never_in_events_result_logs(e2e, caplog, capfd):
    from slcloud import worker
    e2e.creds.save(e2e.chris, "github", TOKEN, "ada@x.io")
    t = submit(e2e, "Fix the login redirect")
    with caplog.at_level(logging.DEBUG):
        r = worker.run_task(t, e2e.deps)
    assert r.status == "done", r.error
    assert r.result.get("pr_url") == PR_URL
    assert TOKEN not in repr(e2e.eng.events(t.id))
    assert TOKEN not in repr(r.result) and TOKEN not in str(r.error)
    out = capfd.readouterr()
    assert TOKEN not in caplog.text and TOKEN not in out.out and TOKEN not in out.err
    assert TOKEN not in (e2e.tmp / "claude.log").read_text()


def test_run_summary_exposes_only_github_pr_url():
    from slcloud import runviews
    assert runviews._pr_result('{"pr_url": "https://github.com/o/r/pull/7", "x": 1}') == {
        "pr_url": "https://github.com/o/r/pull/7"}
    assert runviews._pr_result('{"pr_url": "javascript:alert(1)"}') is None
    assert runviews._pr_result("not json") is None
    assert runviews._clean_result({"pr_url": "https://github.com/o/r/pull/7"}) == {
        "pr_url": "https://github.com/o/r/pull/7"}


def test_revoked_member_token_falls_back_to_worker_push(e2e, caplog, capfd):
    """C6: origin refuses the member's credential; the worker push lands, no PR, a push-failed notice."""
    hook = os.path.join(e2e.origin, "hooks", "pre-receive")
    with open(hook, "w") as f:  # the member's push carries GH_TOKEN: refuse it as a revoked token would
        f.write('#!/bin/sh\n[ -n "$GH_TOKEN" ] && { echo "token revoked" >&2; exit 1; }\nexit 0\n')
    os.chmod(hook, 0o755)
    e2e.creds.save(e2e.chris, "github", TOKEN, "ada@x.io")
    t = submit(e2e, "Fix the login redirect")
    from slcloud import worker
    with caplog.at_level(logging.DEBUG):
        r = worker.run_task(t, e2e.deps)
    assert r.status == "done", r.error
    assert r.result["pushed"] is True and r.result["bundle"] is None and "pr_url" not in r.result
    assert subprocess.run(["git", "-C", e2e.origin, "rev-parse", r.result["branch"]],
                          capture_output=True).returncode == 0
    evs = e2e.eng.events(t.id)
    assert not [ev for ev in evs if ev["kind"] == "pr"]
    notes = [ev["data"]["text"] for ev in evs if ev["kind"] == "notice"]
    assert ("Push with chris's GitHub credential failed (refused by origin): "
            "pushed with worker credentials, no PR opened.") in notes
    assert e2e.http.calls == []
    assert TOKEN not in repr(evs) and TOKEN not in repr(r.result)
    out = capfd.readouterr()
    assert TOKEN not in caplog.text and TOKEN not in out.out and TOKEN not in out.err
    assert TOKEN not in (e2e.tmp / "claude.log").read_text()


def test_ssh_repo_hand_back_pushes_over_https_with_member_token(e2e):
    """An SSH repo's cache origin is SSH: the member's push must still go to the HTTPS push URL."""
    mirror = str(e2e.tmp / "ssh-mirror.git")  # what the SSH URL resolves to: must stay untouched
    subprocess.run(["git", "clone", "-q", "--bare", e2e.origin, mirror], check=True, capture_output=True)
    with open(e2e.gitconfig, "a") as f:
        f.write(f'[url "{mirror}"]\n\tinsteadOf = git@github.com:acme/web\n')
    marker = e2e.tmp / "pushed-with-token"
    hook = os.path.join(e2e.origin, "hooks", "pre-receive")
    with open(hook, "w") as f:
        f.write(f'#!/bin/sh\n[ "$GH_TOKEN" = "{TOKEN}" ] && touch "{marker}"\nexit 0\n')
    os.chmod(hook, 0o755)
    e2e.creds.save(e2e.chris, "github", TOKEN, "ada@x.io")
    t = submit(e2e, "Fix the login redirect")
    t.repo = "git@github.com:acme/web.git"
    from slcloud import worker
    r = worker.run_task(t, e2e.deps)
    assert r.status == "done", r.error
    assert r.result["pushed"] is True
    assert subprocess.run(["git", "-C", e2e.origin, "rev-parse", "--verify", r.result["branch"]],
                          capture_output=True).returncode == 0
    assert subprocess.run(["git", "-C", mirror, "rev-parse", "--verify", r.result["branch"]],
                          capture_output=True).returncode != 0
    assert marker.exists()
