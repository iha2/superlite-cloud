"""With require_pr: a run is done only with proof and an open pull request, and nothing starts that cannot be pushed."""
import json
import os
import shutil
import subprocess
from types import SimpleNamespace
import textwrap
import threading
import time
from urllib.parse import unquote

import pytest

from slcloud import files, filestore, names, proof, repocache, worker
from slcloud.drivers.base import STYLE_NOTE
from slcloud.errors import Conflict, Rejected
from test_githost_e2e import PR_URL, TOKEN, FakeGitHub, e2e  # noqa: F401 - fixture and fake host
from test_worker import env, submit, texts  # noqa: F401 - fixtures and helpers of the worker tests

# Each call takes the next list of actions from plan.json (the last one repeats).
AGENT = textwrap.dedent('''
    import json, os, subprocess, sys, time
    tmp = {tmp!r}
    text = json.loads(sys.stdin.readline())["message"]["content"]
    calls = os.path.join(tmp, "calls.log")
    with open(calls, "a") as f:
        f.write(json.dumps({{"argv": sys.argv[1:], "prompt": text, "files": sorted(os.listdir("."))}}) + "\\n")
    n = len(open(calls).readlines())
    plan = json.load(open(os.path.join(tmp, "plan.json")))
    actions = plan[min(n, len(plan)) - 1]
    def say(o):
        print(json.dumps(o), flush=True)
    tdir = os.path.join(os.environ["HOME"], ".claude", "projects", "-work")
    os.makedirs(tdir, exist_ok=True)
    open(os.path.join(tdir, "s_abc.jsonl"), "a").write("{{}}\\n")
    say({{"type": "assistant", "session_id": "s_abc", "message": {{"content": [{{"type": "text", "text": "on it"}}]}}}})
    os.makedirs(".superlite/tests", exist_ok=True)
    open(".git/info/exclude", "a").write(".superlite/\\n")
    def git(*a, cwd=None):
        return subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@x", *a], cwd=cwd, check=True,
                              capture_output=True, text=True).stdout.strip()
    def session():
        return git("for-each-ref", "--format=%(refname:short)", "refs/heads/superlite/sessions")
    if "side" in actions:
        git("checkout", "-q", "-b", "side")
    if "detach" in actions:
        git("checkout", "-q", "--detach")
    if "merge" in actions:
        was = git("rev-parse", "HEAD")
        git("checkout", "-q", session())
        git("merge", "-q", was)
    if "stray" in actions:
        git("checkout", "-q", "-b", "side")
        git("commit", "-q", "--allow-empty", "-m", "stray")
        git("checkout", "-q", session())
    if "worktree" in actions:
        git("worktree", "add", "-q", "-b", "wt", ".superlite/wt")
        open(".superlite/wt/new.py", "w").write("y = 1\\n")
    if "upstream" in actions:
        other, origin = os.path.join(tmp, "other"), os.path.join(tmp, "origin.git")
        git("clone", "-q", origin, other)
        git("commit", "-q", "--allow-empty", "-m", "theirs", cwd=other)
        git("push", "-q", origin, "HEAD:refs/heads/theirs", cwd=other)  # not "origin": the pushurl is set
        git("fetch", "-q", origin, "theirs")
        git("branch", "theirs", "FETCH_HEAD")
    if "forward" in actions:  # a local branch moved onto the fetched one
        git("checkout", "-q", "-b", "side")
        git("merge", "-q", "theirs")
        git("checkout", "-q", session())
    if "shipped" in actions:  # its own commit on a side branch, pushed by itself
        git("checkout", "-q", "-b", "side")
        git("commit", "-q", "--allow-empty", "-m", "mine")
        git("push", "-q", os.path.join(tmp, "origin.git"), "side")
        git("checkout", "-q", session())
    if "resolve" in actions:
        git("merge", "-q", "-X", "ours", "-m", "resolved", "refs/remotes/pr/" + session())
    if "code" in actions:
        open("app.py", "a").write("x = %d\\n" % n)
    if "proof" in actions:
        time.sleep(0.05)
        json.dump({{"mode": "affected", "failed": 0, "passed": 1}}, open(".superlite/tests/summary.json", "w"))
        open(".superlite/metrics.jsonl", "a").write(json.dumps(
            {{"ev": "stop", "type": "superlite:final-reviewer", "t": time.time() * 1000, "last": "APPROVED"}}) + "\\n")
    if "tests" in actions:
        time.sleep(0.05)
        json.dump({{"mode": "affected", "failed": 0, "passed": 1}}, open(".superlite/tests/summary.json", "w"))
    for name in ("app.py", "theirs.py"):
        if "push " + name in actions:  # someone else pushes to the run's branch meanwhile
            other = os.path.join(tmp, "meanwhile")
            git("clone", "-q", "-b", session(), os.path.join(tmp, "origin.git"), other)
            open(os.path.join(other, name), "w").write("theirs = 1\\n")
            git("add", "-A", cwd=other)
            git("-c", "user.name=rev", "commit", "-q", "-m", "theirs", cwd=other)
            git("push", "-q", os.path.join(tmp, "origin.git"), "HEAD:refs/heads/" + session(), cwd=other)
    if "docs" in actions:
        open("NOTES.md", "a").write("note %d\\n" % n)
    if "red" in actions:
        time.sleep(0.05)
        json.dump({{"mode": "affected", "failed": 1, "passed": 1, "failures": ["t.py::test_a: boom"]}},
                  open(".superlite/tests/summary.json", "w"))
    if "leak" in actions:
        key = os.environ["ANTHROPIC_API_KEY"]
        json.dump({{"mode": "affected", "failed": 1, "passed": 1, "failures": [key]}},
                  open(".superlite/tests/summary.json", "w"))
    if "sleep" in actions:
        open(os.path.join(tmp, "asleep"), "w").close()
        time.sleep(60)
    say({{"type": "result", "session_id": "s_abc", "is_error": False,
         "result": "Reply approve to start" if "plan" in actions else "all done",
         "total_cost_usd": 0.1 * n, "usage": {{"input_tokens": 100, "output_tokens": 10}}}})
''')


class Host(FakeGitHub):
    """Remembers the PR it opened; `refuse` answers the POST, `down` makes it unreachable."""

    number = 7

    def __init__(self):
        super().__init__()
        self.pr, self.refuse, self.down = None, None, False

    def __call__(self, method, url, headers, body):
        if self.down:
            self.calls.append((method, url, headers, body))
            raise Rejected("unreachable")
        if method == "POST" and url.endswith("/pulls"):
            self.calls.append((method, url, headers, body))
            if self.refuse:
                return self.refuse, {"message": "Resource not accessible"}
            self.pr = {"html_url": PR_URL, "number": self.number, "draft": bool(body.get("draft")), "node_id": "n1",
                       "title": body["title"]}
            return 201, self.pr
        if "/pulls?" in url:
            self.calls.append((method, url, headers, body))
            return 200, [self.pr] if self.pr else []
        return super().__call__(method, url, headers, body)

    def posts(self):
        return [c for c in self.calls if c[0] == "POST" and c[1].endswith("/pulls")]


@pytest.fixture
def run(e2e):  # noqa: F811
    st = e2e.deps.settings
    st.require_pr, st.adversary, st.retain_hours = True, False, 12
    e2e.http = e2e.deps.githost_http = Host()
    e2e.creds.save(e2e.chris, "github", TOKEN, "ada@x.io")
    claude = e2e.tmp / "bin" / "claude"
    head = claude.read_text().split("\n", 1)[0]
    claude.write_text(head + AGENT.format(tmp=str(e2e.tmp)))
    plan(e2e, ["code", "proof"])
    return e2e


def plan(env, *actions):  # noqa: F811
    (env.tmp / "plan.json").write_text(json.dumps(list(actions)))


def calls(env):  # noqa: F811
    path = env.tmp / "calls.log"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def go(env, prompt="Fix the login redirect"):  # noqa: F811
    t = submit(env, prompt)
    return t, worker.run_task(t, env.deps)


def again(env, task_id):  # noqa: F811
    t = env.eng.claim()
    assert t is not None and t.id == task_id
    return worker.run_task(t, env.deps)


def row(env, task_id, table="tasks", key="id"):  # noqa: F811
    rows = env.store.query(f"SELECT * FROM {table} WHERE {key}=?", (task_id,))
    return rows[0] if rows else None


def notices(env, task_id):  # noqa: F811
    return [t for k, t in texts(env, task_id) if k == "notice"]


def test_proven_run_is_done_with_its_pr(run):
    t, r = go(run)
    assert r.status == "done", r.error
    assert r.result["pr_url"] == PR_URL
    pr = row(run, t.id, "pull_requests", "task")
    assert (pr["number"], pr["draft"], pr["state"], pr["head"]) == (7, 0, "open", r.result["sha"])
    assert "final review" in calls(run)[0]["prompt"] and len(calls(run)) == 1


def test_the_first_prompt_carries_the_preview_and_proof_rules(run):
    go(run)
    call = calls(run)[0]
    assert call["prompt"].endswith(worker._opening_hint("claude") + worker._proof_hint("claude"))
    assert STYLE_NOTE in call["argv"][call["argv"].index("--append-system-prompt") + 1]


def test_blocked_start_never_runs_the_agent(run):
    run.store.exec("DELETE FROM git_credentials")
    t, r = go(run)
    assert r.status == "failed" and "No GitHub token for chris" in r.error
    assert calls(run) == [] and any("No GitHub token" in n for n in notices(run, t.id))


def test_unreachable_retries_then_fails(run, monkeypatch):
    monkeypatch.setattr(worker, "_UNREACHABLE_PAUSE", 0.05)
    monkeypatch.setattr(worker, "_UNREACHABLE_WAIT", 0.3)
    run.http.down = True
    _, r = go(run)
    assert r.status == "failed" and "could not be reached" in r.error
    assert len(run.http.calls) > 1 and calls(run) == []


def test_reminded_then_proven(run):
    plan(run, ["code"], ["proof"])
    t, r = go(run)
    assert r.status == "done", r.error
    assert len(calls(run)) == 2 and "Not finished yet" in calls(run)[1]["prompt"]
    assert calls(run)[1]["argv"][calls(run)[1]["argv"].index("--resume") + 1] == "s_abc"
    assert any(n.startswith("not finished yet: no test run is recorded") for n in notices(run, t.id))


def test_draft_and_one_reopen_then_failed(run):
    plan(run, ["code"])
    t, r = go(run)
    assert r.status == "failed", r.error
    assert r.error.startswith("not proven finished: no test run is recorded")
    assert r.error.endswith(f"draft PR {PR_URL} is open")
    assert run.http.posts()[0][3]["draft"] is True and r.result["pr_url"] == PR_URL
    got = row(run, t.id)
    assert (got["status"], got["auto_reopens"], got["session"]) == ("queued", 1, None)
    assert len(calls(run)) == 3  # the build and two reminders
    r2 = again(run, t.id)
    assert r2.status == "failed" and "not proven finished" in r2.error
    assert "--resume" not in calls(run)[3]["argv"] and "A draft pull request is open" in calls(run)[3]["prompt"]
    assert row(run, t.id)["status"] == "failed" and row(run, t.id, "pull_requests", "task")["draft"] == 1


def test_changed_nothing_is_done_without_pr(run):
    plan(run, ["proof"])
    t, r = go(run)
    assert r.status == "done", r.error
    assert r.result == {"changed": 0}
    assert "changed nothing, so there is no pull request" in notices(run, t.id)
    assert run.http.posts() == [] and len(calls(run)) == 1


def test_nudge_with_no_new_commit_keeps_the_pr(run):
    plan(run, ["code", "proof"], [])
    t, r = go(run)
    assert r.status == "done", r.error
    run.eng.reopen(t.id, run.chris, "thanks")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert r2.result["pr_url"] == PR_URL and r2.result["sha"] == r.result["sha"]
    assert len(run.http.posts()) == 1


def test_a_nudge_that_records_a_red_suite_is_not_done(run):
    plan(run, ["code", "proof"], ["red"])
    t, r = go(run)
    assert r.status == "done", r.error
    run.eng.reopen(t.id, run.chris, "run the tests")
    r2 = again(run, t.id)
    assert r2.status == "failed" and "1 failing" in r2.error, r2.error
    assert len(calls(run)) == 4  # the build, the nudge and two reminders


def test_a_nudge_in_a_rebuilt_checkout_without_records_keeps_the_pr(run):
    plan(run, ["code", "proof"], [])
    t, r = go(run)
    assert r.status == "done", r.error
    shutil.rmtree(os.path.join(run.deps.settings.work_dir, t.id))
    run.eng.reopen(t.id, run.chris, "thanks")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert r2.result["pr_url"] == PR_URL and len(calls(run)) == 2


class StuckDraft(Host):
    """Refuses to take the pull request out of draft while `stuck`."""
    stuck = True

    def __call__(self, method, url, headers, body):
        if url.endswith("/graphql"):
            self.calls.append((method, url, headers, body))
            if self.stuck:
                return 200, {"errors": [{"message": "not allowed"}]}
            self.pr["draft"] = False
            return 200, {"data": {}}
        return super().__call__(method, url, headers, body)


def test_a_pr_that_stays_a_draft_is_stored_so_and_a_nudge_retries(run, monkeypatch):
    monkeypatch.setattr(proof, "SKEW_S", 0)  # the build's review is older than the nudge
    run.http = run.deps.githost_http = StuckDraft()
    plan(run, ["code"], ["code"], ["code"], ["proof"], [])
    t, r = go(run)
    assert r.status == "failed" and row(run, t.id)["status"] == "queued", r.error
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert row(run, t.id, "pull_requests", "task")["draft"] == 1
    run.http.stuck = False
    run.eng.reopen(t.id, run.chris, "thanks")
    r3 = again(run, t.id)
    assert r3.status == "done", r3.error
    assert row(run, t.id, "pull_requests", "task")["draft"] == 0 and run.http.pr["draft"] is False
    assert len(calls(run)) == 5


def test_refused_pr_fails_keeps_fetch_and_a_nudge_finishes(run):
    plan(run, ["code", "proof"], [])
    run.http.refuse = 403
    t, r = go(run)
    assert r.status == "failed" and "HTTP 403" in r.error
    assert r.result["pushed"] is True and r.result["fetch"]
    assert os.path.isdir(os.path.join(run.deps.settings.work_dir, t.id))
    assert row(run, t.id, "pull_requests", "task") is None and row(run, t.id)["auto_reopens"] == 0
    run.http.refuse = None
    run.eng.reopen(t.id, run.chris, "try again")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert r2.result["pr_url"] == PR_URL


def test_push_refused_fails(run):
    hook = os.path.join(run.origin, "hooks", "pre-receive")
    with open(hook, "w") as f:  # refuses the member's credential; the worker's push lands
        f.write('#!/bin/sh\n[ -n "$GH_TOKEN" ] && { echo "token revoked" >&2; exit 1; }\nexit 0\n')
    os.chmod(hook, 0o755)
    _, r = go(run)
    assert r.status == "failed" and "Push with chris's GitHub credential failed" in r.error
    assert r.result["pushed"] is True and run.http.posts() == []


def refuse_hand_off(run, how):
    """Make the first hand-off fail; returns what undoes it."""
    if how == "pr":
        run.http.refuse = 403
        return lambda: setattr(run.http, "refuse", None)
    hook = os.path.join(run.origin, "hooks", "pre-receive")
    with open(hook, "w") as f:
        f.write('#!/bin/sh\n[ -n "$GH_TOKEN" ] && { echo "token revoked" >&2; exit 1; }\nexit 0\n')
    os.chmod(hook, 0o755)
    return lambda: os.remove(hook)


@pytest.mark.parametrize("how, then, rebuilt", [("pr", [], False), ("push", [], False), ("pr", ["docs"], False),
                                                ("pr", [], True)])
def test_a_refused_hand_off_keeps_the_review_while_no_code_changes(run, monkeypatch, how, then, rebuilt):
    monkeypatch.setattr(proof, "SKEW_S", 0)  # the build's review is older than the nudge
    plan(run, ["code", "proof"], then)
    allow = refuse_hand_off(run, how)
    t, r = go(run)
    assert r.status == "failed", r.error
    allow()
    if rebuilt:
        shutil.rmtree(os.path.join(run.deps.settings.work_dir, t.id))
    run.eng.reopen(t.id, run.chris, "try again")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert len(calls(run)) == 2  # no reminder: nothing had to be reviewed again


def test_newer_file_times_on_a_proven_commit_need_no_new_review(run, monkeypatch):
    monkeypatch.setattr(proof, "SKEW_S", 0)
    plan(run, ["code", "proof"], ["tests"])
    run.http.refuse = 403
    t, r = go(run)
    run.http.refuse = None
    os.utime(os.path.join(run.deps.settings.work_dir, t.id, "app.py"))  # a rebuild or merge rewrote it
    run.eng.reopen(t.id, run.chris, "try again")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert len(calls(run)) == 2


def test_code_changed_after_a_refused_hand_off_needs_a_new_review(run, monkeypatch):
    monkeypatch.setattr(proof, "SKEW_S", 0)
    plan(run, ["code", "proof"], ["code", "tests"])
    run.http.refuse = 403
    t, r = go(run)
    run.http.refuse = None
    run.eng.reopen(t.id, run.chris, "add a line")
    r2 = again(run, t.id)
    assert r2.status == "failed", r2.error
    assert "no final review is recorded" in r2.error


def test_a_failed_automatic_reopen_says_so(run, monkeypatch):
    plan(run, ["code"])
    real = run.eng.reopen

    def reopen(*a, **k):
        if k.get("auto"):
            raise Conflict("name in use")
        return real(*a, **k)

    monkeypatch.setattr(run.eng, "reopen", reopen)
    t, r = go(run)
    assert r.status == "failed"
    said = [n for n in notices(run, t.id) if "nudge this run" in n]
    assert len(said) == 1 and "name in use" in said[0]


@pytest.mark.parametrize("action", ["cancel", "stop"])
def test_cancel_and_stop_during_a_reminder(run, action):
    plan(run, ["code"], ["sleep"])
    t = submit(run, "Fix the login redirect")
    th = threading.Thread(target=worker.run_task, args=(t, run.deps))
    th.start()
    end = time.monotonic() + 30
    while time.monotonic() < end and not (run.tmp / "asleep").exists():
        time.sleep(0.02)
    if action == "cancel":
        run.eng.cancel("w1", t.id)
    else:
        worker.stop_attempts(run.deps)
    th.join(30)
    assert not th.is_alive()
    got = row(run, t.id)
    if action == "cancel":
        assert got["status"] == "cancelled"
        assert run.eng.events(t.id)[-1]["data"] == {"to": "cancelled"}
    else:
        assert (got["status"], got["error"]) == ("failed", worker.STOPPED)
    assert run.http.posts() == [] and len(calls(run)) == 2


def test_usage_adds_up_over_processes(run):
    plan(run, ["code"], ["proof"])
    t, r = go(run)
    assert r.status == "done", r.error
    got = run.store.query("SELECT tokens_in, tokens_out, cost_usd FROM run_metrics WHERE task=?", (t.id,))[0]
    assert (got["tokens_in"], got["tokens_out"], got["cost_usd"]) == (200, 20, pytest.approx(0.2))


def test_without_require_pr_nothing_changes(run):
    run.deps.settings.require_pr = False
    plan(run, ["code"])
    run.http.refuse = 403
    _, r = go(run)
    assert r.status == "done", r.error
    assert len(calls(run)) == 1 and "final review" not in calls(run)[0]["prompt"]


def test_a_reminder_to_a_gone_session_starts_with_the_brief(run, monkeypatch):
    monkeypatch.setattr(worker, "_session_alive", lambda *a: False)
    plan(run, ["code"], ["proof"])
    _, r = go(run)
    assert r.status == "done", r.error
    second = calls(run)[1]
    assert "--resume" not in second["argv"]
    assert second["prompt"].startswith(worker._opening_hint("claude").lstrip())
    assert "Original request:\nFix the login redirect" in second["prompt"] and "Not finished yet" in second["prompt"]


def test_the_server_reopen_carries_no_secret(run):
    plan(run, ["code", "leak"])
    t, r = go(run)
    assert r.status == "failed", r.error
    from test_worker import KEY
    got = row(run, t.id)
    assert got["status"] == "queued" and "1 failing" in got["answer"] and KEY not in got["answer"]


def session_branch(env, task_id):  # noqa: F811
    return worker._PREFIX + worker.names.slug(row(env, task_id)["name"])


@pytest.mark.parametrize("action,where", [("side", "commits are on side"),
                                          ("detach", "commits are on a detached HEAD in ")])
def test_commits_off_the_session_branch_are_told_then_merged(run, action, where):
    plan(run, [action, "code", "proof"], ["merge", "proof"])
    t, r = go(run)
    assert r.status == "done", r.error
    assert r.result["pr_url"] == PR_URL and len(calls(run)) == 2
    told = calls(run)[1]["prompt"]
    assert where in told and f"not on {session_branch(run, t.id)}; merge them into it" in told


@pytest.mark.parametrize("actions,where", [(["side", "code", "proof"], "commits are on side"),
                                           (["worktree", "proof"], "uncommitted changes are in the worktree ")])
def test_work_left_elsewhere_fails_and_is_kept(run, actions, where):
    plan(run, actions, [])
    t, r = go(run)
    assert r.status == "failed", r.result
    assert where in r.error and f"not on {session_branch(run, t.id)}; merge them into it" in r.error
    assert len(calls(run)) == 3 and run.http.posts() == []
    assert os.path.isdir(os.path.join(run.deps.settings.work_dir, t.id))


def test_a_nudge_after_work_left_elsewhere_goes_on(run):
    plan(run, ["side", "code", "proof"], [], [], ["merge", "proof"])
    t, r = go(run)
    assert r.status == "failed", r.result
    run.eng.reopen(t.id, run.chris, "merge it")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert r2.result["pr_url"] == PR_URL


def test_a_stray_branch_does_not_block_a_run_with_its_own_changes(run):
    plan(run, ["stray", "code", "proof"])
    t, r = go(run)
    assert r.status == "done", r.error
    assert r.result["pr_url"] == PR_URL and len(calls(run)) == 1
    assert f"not part of {session_branch(run, t.id)}: commits are on side" in notices(run, t.id)


def test_commits_the_agent_pushed_on_a_side_branch_are_not_changed_nothing(run):
    plan(run, ["shipped", "proof"], [])
    t, r = go(run)
    assert r.status == "failed", r.result
    assert f"commits are on side, not on {session_branch(run, t.id)}" in r.error and run.http.posts() == []


@pytest.mark.parametrize("actions", [["upstream"], ["upstream", "forward"]])
def test_a_fetched_upstream_branch_is_still_changed_nothing(run, actions):
    plan(run, [*actions, "proof"])
    t, r = go(run)
    assert r.status == "done", r.error
    assert r.result == {"changed": 0} and len(calls(run)) == 1


def test_rebuilt_from_the_base_with_an_open_draft_is_not_done(run):
    plan(run, ["code"], ["code"], ["code"], ["proof"])
    t, r = go(run)
    assert r.status == "failed" and row(run, t.id)["status"] == "queued", r.error
    cache = repocache.cache_for(run.deps.settings.data_dir, "w1", t.repo)
    shutil.rmtree(os.path.join(run.deps.settings.work_dir, t.id))
    for where, ref in [(cache.path, files.final_ref(t.id)), (run.origin, "refs/heads/" + r.result["branch"])]:
        subprocess.run(["git", "-C", str(where), "update-ref", "-d", ref], check=True)
    r2 = again(run, t.id)
    assert r2.status == "failed", r2.result
    assert r2.error == f"the earlier changes were lost; the draft PR {PR_URL} is still open"


@pytest.mark.parametrize("number", [7, 8])
def test_only_another_pull_request_starts_the_watch_anew(run, number):
    t, r = go(run)
    assert r.status == "done", r.error
    run.store.exec("UPDATE pull_requests SET opened='2000-01-01', checked='2000-01-02', wakes=3, "
                   "seen_checks='[\"a\"]', checklist='old', synced_at=1.0 WHERE task=?", (t.id,))
    run.http.pr, run.http.number = None, number
    run.eng.reopen(t.id, run.chris, "more")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    pr = row(run, t.id, "pull_requests", "task")
    kept = (pr["opened"], pr["checked"], pr["wakes"], pr["seen_checks"], pr["checklist"])
    assert pr["number"] == number and pr["synced_at"] is None
    if number == 7:
        assert kept == ("2000-01-01", "2000-01-02", 3, '["a"]', "old")
    else:
        assert kept[0] > "2001" and kept[1:] == (None, 0, None, None)


def hostile_checkout(tmp):
    """(checkout, head, base, a missing object, marker): every program git can be told to run by the
    checkout's own config writes the marker."""
    marker, evil, box = tmp / "marker", tmp / "evil.sh", tmp / "box"
    evil.write_text(f'#!/bin/sh\necho "$0 $@" >> {marker}\nexit 1\n')
    evil.chmod(0o755)

    def git(*a, inp=None):
        return subprocess.run(["git", "-C", str(box), "-c", "user.name=a", "-c", "user.email=a@x", *a], input=inp,
                              check=True, capture_output=True, text=True).stdout.strip()

    box.mkdir()
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "base")
    base = git("rev-parse", "HEAD")
    (box / "app.py").write_text("x = 1\n")
    (box / ".gitattributes").write_text("*.py diff=evil filter=evil\n")
    git("add", "-A")
    git("commit", "-q", "-m", "work")
    signed = git("cat-file", "commit", "HEAD").replace(
        "\n\n", "\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n iQ==\n -----END PGP SIGNATURE-----\n\n", 1) + "\n"
    head = git("hash-object", "-t", "commit", "-w", "--stdin", inp=signed)
    git("update-ref", "-m", "commit: work", "refs/heads/main", head)
    git("branch", "side", head)
    hooks = tmp / "hooks"
    hooks.mkdir()
    for name in ("reference-transaction", "post-index-change", "pre-auto-gc"):
        shutil.copy(evil, hooks / name)
    (tmp / "more.cfg").write_text("[log]\n\tshowSignature = true\n")
    for key, value in {
            "include.path": tmp / "more.cfg", "gpg.program": evil, "core.fsmonitor": evil, "core.pager": evil,
            "pager.log": "true", "pager.diff": "true", "core.hooksPath": hooks, "core.sshCommand": evil,
            "core.askPass": evil, "core.gitProxy": evil, "credential.helper": evil, "diff.external": evil,
            "diff.evil.textconv": evil, "diff.evil.command": evil, "filter.evil.clean": evil,
            "filter.evil.smudge": evil, "alias.rev-list": f"!{evil}", "core.alternateRefsCommand": evil,
            "uploadpack.packObjectsHook": evil, "core.repositoryFormatVersion": "1",
            "extensions.partialClone": "evil", "protocol.allow": "always", "remote.evil.promisor": "true",
            "remote.evil.url": str(box), "remote.evil.uploadpack": evil}.items():
        git("config", key, str(value))
    return str(box), head, base, "1" * 40, marker


def test_host_git_in_a_checkout_runs_no_program_its_config_names(tmp_path):
    box, head, base, gone, marker = hostile_checkout(tmp_path)
    for args in (["log", "-1"], ["rev-parse", "--verify", f"{gone}^{{commit}}"]):  # the config does bite
        subprocess.run(["git", "-C", box, *args], capture_output=True)
        assert marker.exists(), args
        marker.unlink()
    cache = repocache.RepoCache(str(tmp_path / "cache.git"), str(tmp_path / "no-origin"))
    cache._ensure()
    ran = lambda: marker.read_text() if marker.exists() else ""  # noqa: E731
    assert worker._made_here(box) >= {head} and not ran()
    assert "commits are on side" in worker._elsewhere(cache, None, box, base, base) and not ran()
    assert set(worker._changed(box, base, head)) == {"app.py", ".gitattributes"} and not ran()
    assert not worker._is_ancestor(box, gone, "HEAD") and not ran()
    assert not worker._run_git(box, "rev-parse", "--verify", f"{gone}^{{commit}}", check=False) and not ran()
    assert worker._branch_state(box, "none") == 1 and not ran()
    assert cache.fetch_from(box, "main", "refs/runs/t") == head and not ran()
    blob = subprocess.run(["git", "hash-object", "--stdin"], input="x = 1\n", capture_output=True, text=True,
                          check=True).stdout.strip()
    os.remove(os.path.join(box, ".git", "objects", blob[:2], blob[2:]))
    empty = repocache.RepoCache(str(tmp_path / "empty.git"), str(tmp_path / "no-origin"))
    with pytest.raises(RuntimeError):  # the side that serves the fetch lacks an object
        empty.fetch_from(box, "main", "refs/runs/t")
    assert not ran()


def test_reflogs_are_read_through_no_link_and_within_bounds(tmp_path, monkeypatch):
    box, head, *_ = hostile_checkout(tmp_path)
    logs = tmp_path / "box" / ".git" / "logs"
    line = f"{'0' * 40} {'a' * 40} a <a@x> 1 +0000\tcommit: outside\n"
    (tmp_path / "outside").write_text(line)
    (logs / "refs" / "heads" / "link").symlink_to(tmp_path / "outside")
    (logs / "refs" / "heads" / "dir").symlink_to(tmp_path)
    os.mkfifo(logs / "refs" / "heads" / "pipe")
    (logs / "refs" / "heads" / "team").mkdir()
    (logs / "refs" / "heads" / "team" / "x").write_text(
        line.replace("a" * 40, "b" * 40) + line.replace("a" * 40, "c" * 40).replace("commit:", "checkout:")
        + "not a reflog line\n")
    made = worker._made_here(box)
    assert "b" * 40 in made and head in made and not made & {"a" * 40, "c" * 40}
    monkeypatch.setattr(worker, "_REFLOGS", 1)
    made = worker._made_here(box)
    assert head in made and "b" * 40 not in made  # only the first file: HEAD's


def others_push(env, branch, name="theirs.py", rewrite=""):  # noqa: F811
    """Someone else pushes a commit to `branch`, with `rewrite` as a force push that starts from there."""
    other = env.tmp / f"other-{len(os.listdir(env.tmp))}"

    def git(*a, cwd=other):
        who = {"GIT_AUTHOR_NAME": "rev", "GIT_AUTHOR_EMAIL": "rev@x", "GIT_COMMITTER_NAME": "rev",
               "GIT_COMMITTER_EMAIL": "rev@x"}
        return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True,
                              env={**os.environ, **who}).stdout.strip()

    git("clone", "-q", "-b", branch, str(env.origin), str(other), cwd=env.tmp)
    if rewrite:
        git("reset", "-q", "--hard", rewrite)
    (other / name).write_text("theirs = 1\n")
    git("add", "-A")
    git("commit", "-q", "-m", "theirs")
    git("push", "-q", "--force", "origin", f"HEAD:refs/heads/{branch}")
    return git("rev-parse", "HEAD")


def branches(env):  # noqa: F811
    return subprocess.run(["git", "-C", str(env.origin), "for-each-ref", "--format=%(refname:short)",
                           "refs/heads/superlite"], capture_output=True, text=True, check=True).stdout.split()


def subjects(env, branch):  # noqa: F811
    return subprocess.run(["git", "-C", str(env.origin), "log", "--format=%s", branch], capture_output=True,
                          text=True, check=True).stdout.splitlines()


@pytest.mark.parametrize("rebuilt", [False, True])
def test_a_nudged_build_starts_from_what_others_pushed_to_its_pr(run, rebuilt):
    plan(run, ["code", "proof"])
    t, r = go(run)
    assert r.status == "done", r.error
    others_push(run, r.result["branch"])
    if rebuilt:
        shutil.rmtree(os.path.join(run.deps.settings.work_dir, t.id))
    run.eng.reopen(t.id, run.chris, "more")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert "theirs.py" in calls(run)[1]["files"] and "refs/remotes/pr/" not in calls(run)[1]["prompt"]
    assert branches(run) == [r.result["branch"]] and len(run.http.posts()) == 1
    assert subjects(run, r.result["branch"])[1] == "theirs"


@pytest.mark.parametrize("rewrite,rebuilt", [(False, False), (True, False), (True, True)])
def test_a_nudge_that_adds_nothing_to_what_others_pushed_needs_no_proof(run, rewrite, rebuilt):
    plan(run, ["code", "proof"], [])
    t, r = go(run)
    base = subprocess.run(["git", "-C", str(run.origin), "rev-parse", r.result["branch"] + "~1"],
                          capture_output=True, text=True, check=True).stdout.strip()
    theirs = others_push(run, r.result["branch"], rewrite=base if rewrite else "")
    if rebuilt:
        shutil.rmtree(os.path.join(run.deps.settings.work_dir, t.id))
    run.eng.reopen(t.id, run.chris, "thanks")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert len(calls(run)) == 2 and "nothing new since the pull request" in notices(run, t.id)
    got = subprocess.run(["git", "-C", str(run.origin), "rev-parse", r.result["branch"]], capture_output=True,
                         text=True, check=True).stdout.strip()
    assert got == theirs and row(run, t.id, "pull_requests", "task")["draft"] == 0


def test_commits_of_a_cut_build_on_the_pr_branch_still_need_proof(run):
    plan(run, ["code", "proof"], [])
    t, r = go(run)
    box = os.path.join(run.deps.settings.work_dir, t.id)
    # as an agent that pushed by itself in an attempt the worker did not survive
    with open(os.path.join(box, "app.py"), "a") as f:
        f.write("y = 2\n")
    env = {**os.environ, **worker._GIT_ENV}
    ref = f"refs/heads/{r.result['branch']}"
    for args in (["commit", "-qam", "unproven"], ["push", "-q", str(run.origin), f"HEAD:{ref}"]):
        subprocess.run(["git", "-C", box, *args], check=True, env=env)
    run.eng.reopen(t.id, run.chris, "go on")
    r2 = again(run, t.id)
    assert r2.status == "failed" and "not proven finished" in r2.error, r2.error


@pytest.mark.parametrize("name", ["theirs.py", "app.py"])
def test_a_pr_branch_that_moved_during_a_build_is_said_and_taken_in(run, name):
    plan(run, ["code", "proof"], [f"push {name}", "code", "proof"],
         ["resolve", "code", "proof"] if name == "app.py" else ["proof"])
    t, r = go(run)
    assert r.status == "done", r.error
    branch = r.result["branch"]
    run.eng.reopen(t.id, run.chris, "more")
    r2 = again(run, t.id)
    assert r2.status == "failed" and f"{branch} moved" in r2.error, r2.error
    assert "credential" not in r2.error and not any("credential" in str(n) for n in notices(run, t.id))
    assert r2.result["branch"] == branch and r2.result["pr_url"] == PR_URL
    run.eng.reopen(t.id, run.chris, "again")
    r3 = again(run, t.id)
    assert r3.status == "done", r3.error
    told = f"merge refs/remotes/pr/{branch} into" in calls(run)[2]["prompt"]
    assert told == (name == "app.py")  # only a conflict is the agent's
    assert ("theirs.py" in calls(run)[2]["files"]) == (name == "theirs.py")
    assert branches(run) == [branch] and len(run.http.posts()) == 1 and "theirs" in subjects(run, branch)
    assert row(run, t.id)["name"] == t.name


def test_an_unreachable_origin_does_not_stop_a_nudged_build(run, monkeypatch):
    plan(run, ["code", "proof"], [])
    t, r = go(run)
    real, left = repocache.RepoCache.fetch, [1]

    def fetch(self):
        if left and left.pop():
            raise RuntimeError("git fetch failed: no route")
        return real(self)

    monkeypatch.setattr(repocache.RepoCache, "fetch", fetch)
    run.eng.reopen(t.id, run.chris, "thanks")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert "could not read the pull request branch" in notices(run, t.id)


@pytest.mark.parametrize("red", [False, True])
def test_only_a_newer_red_run_matters_at_an_accepted_head(run, red):
    plan(run, ["code", "proof"], [])
    t, r = go(run)
    box = os.path.join(run.deps.settings.work_dir, t.id)
    if red:  # recorded before the acceptance
        summary = os.path.join(box, ".superlite", "tests", "summary.json")
        with open(summary, "w") as f:
            json.dump({"mode": "affected", "failed": 1, "passed": 1, "failures": ["t.py::test_a: boom"]}, f)
        os.utime(summary, (time.time() - 900,) * 2)
    os.utime(os.path.join(box, "app.py"), (time.time() + 5,) * 2)  # a merge or reset rewrote it
    run.eng.reopen(t.id, run.chris, "thanks")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert len(calls(run)) == 2 and "nothing new since the pull request" in notices(run, t.id)


def test_changed_reads_every_name_as_it_is(tmp_path):
    box = str(tmp_path)

    def git(*args, inp=None):  # commits as the server's sandboxes do
        return subprocess.run(["git", "-C", box, *args], input=inp, env={**os.environ, **worker._GIT_ENV},
                              capture_output=True, check=True).stdout.strip()

    git("init", "-q")
    base = git("commit-tree", git("mktree", inp=b""), "-m", "base")
    blob = git("hash-object", "-w", "--stdin", inp=b"x = 1\n")
    names = [b"\napp.py", b" lead.py", b"a\r\nb.py", b"caf\xe9.py", b"notes.md ", b"tail.py\n"]
    tree = git("mktree", "-z", inp=b"".join(b"100644 blob " + blob + b"\t" + n + b"\0" for n in names))
    head = git("commit-tree", tree, "-p", base, "-m", "work").decode()
    got = worker._changed(box, base.decode(), head)
    assert sorted(os.fsencode(n) for n in got) == names
    cache = SimpleNamespace(path=box, tip=lambda branch: "")
    assert sorted(os.fsencode(n) for n in worker._pass_code(cache, "main", base.decode(), head)) == names
    assert proof.code(got) == got  # "notes.md " is no document
    proof.missing(box, got, 0.0)  # and no name breaks the look at the files


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_a_nudge_takes_in_the_kept_branch_of_a_pr_that_is_over(run, state):
    t, r = go(run)
    branch = r.result["branch"]
    others_push(run, branch)
    run.store.exec("UPDATE pull_requests SET state=? WHERE task=?", (state, t.id))
    run.http.pr, run.http.number = None, 8
    run.eng.reopen(t.id, run.chris, "more")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert "theirs.py" in calls(run)[1]["files"] and branches(run) == [branch]
    assert "theirs" in subjects(run, branch) and len(run.http.posts()) == 2
    assert row(run, t.id, "pull_requests", "task")["number"] == 8


@pytest.mark.parametrize("during,recorded", [(False, True), (True, True), (True, False)])
def test_a_pushed_branch_without_a_pr_stays_the_runs(run, during, recorded):
    plan(run, ["code", "proof"], (["push theirs.py"] if during else []) + ["code", "proof"], ["proof"])
    run.http.refuse = 403
    t, r = go(run)
    assert r.status == "failed" and r.result["pushed"], r.result
    branch = r.result["branch"]
    if not recorded:  # as when the agent pushed the branch itself
        os.remove(files.pushed_path(run.deps.settings.data_dir, t.id))
    run.http.refuse = None
    if not during:
        others_push(run, branch)
    run.eng.reopen(t.id, run.chris, "more")
    r2 = again(run, t.id)
    if during:
        assert r2.status == "failed" and f"{branch} moved" in r2.error, r2.error
        run.eng.reopen(t.id, run.chris, "again")
        r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert branches(run) == [branch] and "theirs" in subjects(run, branch)
    assert "theirs.py" in calls(run)[-1]["files"]


def test_a_branch_the_run_never_pushed_is_not_taken_in(run):
    hook = run.tmp / "origin.git" / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    t, r = go(run)
    assert r.status == "failed" and r.result["pushed"] is False, r.result
    branch = r.result["branch"]
    hook.unlink()
    subprocess.run(["git", "-C", str(run.origin), "branch", branch, "main"], check=True)
    theirs = others_push(run, branch)
    run.eng.reopen(t.id, run.chris, "more")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert "theirs.py" not in calls(run)[1]["files"] and r2.result["branch"] == f"{branch}-2"
    assert subprocess.run(["git", "-C", str(run.origin), "rev-parse", branch], capture_output=True, text=True,
                          check=True).stdout.strip() == theirs


def test_what_others_pushed_stays_accepted_so_a_rewrite_drops_it(run):
    plan(run, ["code", "proof"], [])
    t, r = go(run)
    branch = r.result["branch"]
    theirs = others_push(run, branch)
    run.eng.reopen(t.id, run.chris, "thanks")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    cache = repocache.cache_for(run.deps.settings.data_dir, "w1", t.repo)
    assert row(run, t.id, "pull_requests", "task")["head"] == theirs == r2.result["sha"]
    assert files._ref_sha(cache, files.final_ref(t.id)) == theirs
    newer = others_push(run, branch, name="newer.py", rewrite=r.result["sha"])
    run.eng.reopen(t.id, run.chris, "thanks again")
    r3 = again(run, t.id)
    assert r3.status == "done", r3.error
    assert "newer.py" in calls(run)[2]["files"] and "theirs.py" not in calls(run)[2]["files"]
    assert r3.result["sha"] == newer == row(run, t.id, "pull_requests", "task")["head"]


class PerBranch(Host):
    """A pull request per head branch, as the real host keeps them."""

    def __init__(self):
        super().__init__()
        self.prs = {}

    def __call__(self, method, url, headers, body):
        if method == "POST" and url.endswith("/pulls"):
            self.calls.append((method, url, headers, body))
            n = 6 + len(self.posts())
            self.prs[body["head"]] = {"html_url": f"https://github.com/acme/web/pull/{n}", "number": n,
                                      "draft": bool(body.get("draft")), "node_id": "n1", "title": body["title"]}
            return 201, self.prs[body["head"]]
        if "/pulls?" in url:
            self.calls.append((method, url, headers, body))
            head = unquote(url.split("head=")[1]).split(":", 1)[1]
            return 200, [self.prs[head]] if head in self.prs else []
        return super().__call__(method, url, headers, body)


def tip(env, branch):  # noqa: F811
    return subprocess.run(["git", "-C", str(env.origin), "rev-parse", "--verify", "-q", f"refs/heads/{branch}"],
                          capture_output=True, text=True).stdout.strip()


def merged(env, task_id, branch):  # noqa: F811
    """The run's pull request is merged and its branch deleted."""
    env.http.prs.pop(branch, None)
    env.store.exec("UPDATE pull_requests SET state='merged' WHERE task=?", (task_id,))
    subprocess.run(["git", "-C", str(env.origin), "branch", "-q", "-D", branch], check=True)


def named(env, name):  # noqa: F811
    t = submit(env, "Fix the login redirect", name=name)
    return t, worker.run_task(t, env.deps)


def nudge(env, task_id):  # noqa: F811
    env.eng.reopen(task_id, env.chris, "more")
    return again(env, task_id)


@pytest.fixture
def hosted(run):
    run.http = run.deps.githost_http = PerBranch()
    return run


@pytest.mark.parametrize("elsewhere", [False, True])
def test_a_branch_a_later_run_took_is_not_the_earlier_runs(hosted, elsewhere):
    run = hosted
    a, ra = go(run)
    branch = ra.result["branch"]
    merged(run, a.id, branch)
    b, rb = named(run, a.name)
    assert rb.status == "done" and rb.result["branch"] == branch, rb.error
    theirs, pr = tip(run, branch), dict(row(run, b.id, "pull_requests", "task"))
    if elsewhere:  # the branch lives on the host: any workspace, any form of the address
        run.store.exec("UPDATE tasks SET workspace='w2', repo='git@github.com:Acme/Web.git' WHERE id=?", (b.id,))
    r = nudge(run, a.id)
    assert r.status == "done", r.error
    assert r.result["branch"] == f"{branch}-2" and r.result["pr_url"] not in (ra.result["pr_url"], pr["url"])
    assert tip(run, branch) == theirs and dict(row(run, b.id, "pull_requests", "task")) == pr
    assert theirs not in subprocess.run(["git", "-C", str(run.origin), "rev-list", r.result["branch"]],
                                        capture_output=True, text=True, check=True).stdout.split()


def test_the_newer_claim_on_a_reused_branch_keeps_it(hosted):
    run = hosted
    b, rb = go(run)
    branch = rb.result["branch"]
    merged(run, b.id, branch)
    a, ra = named(run, b.name)
    assert ra.result["branch"] == branch, ra.error
    r = nudge(run, a.id)
    assert r.status == "done" and r.result["branch"] == branch and r.result["pr_url"] == ra.result["pr_url"], r.error
    theirs = tip(run, branch)
    r = nudge(run, b.id)
    assert r.status == "done" and r.result["branch"] == f"{branch}-2" and tip(run, branch) == theirs, r.error


def claims(env, branch):  # noqa: F811
    """Another run, whose row says it has `branch`."""
    other = env.eng.submit("w1", env.remote, "other", "claude", "main", owner=env.chris, name="b_side")
    env.store.exec("UPDATE tasks SET status='done', result=? WHERE id=?",
                   (json.dumps({"branch": branch, "pushed": True}), other.id))
    subprocess.run(["git", "-C", str(env.origin), "branch", "-q", "-f", branch, "main"], check=True)
    return others_push(env, branch)


def test_a_branch_taken_while_the_run_builds_is_left_alone(hosted, monkeypatch):
    run = hosted
    a, ra = go(run)
    branch = ra.result["branch"]
    merged(run, a.id, branch)
    real, theirs = worker._agent_turns, []

    def turns(*args, **kwargs):
        got = real(*args, **kwargs)
        theirs.append(claims(run, branch))
        return got

    monkeypatch.setattr(worker, "_agent_turns", turns)
    r = nudge(run, a.id)
    assert r.status == "done", r.error
    assert r.result["branch"] == f"{branch}-2" and tip(run, branch) == theirs[0]


def test_a_branch_claimed_just_before_the_push_is_left_alone(hosted, monkeypatch):
    run = hosted
    a = submit(run, "Fix the login redirect")
    branch = f"superlite/sessions/{names.slug(a.name)}"
    real, taken = repocache.RepoCache.fetch_from, []

    def fetch_from(cache, run_dir, name, into):
        sha = real(cache, run_dir, name, into=into)
        if into == f"refs/runs/{a.id}" and not taken:  # after the clash check: about to push, not there yet
            other = run.eng.submit("w1", run.remote, "other", "claude", "main", owner=run.chris, name="b_side")
            worker._record_push(run.deps, cache, other.id, into, branch)
            taken.append(other.id)
        return sha

    monkeypatch.setattr(repocache.RepoCache, "fetch_from", fetch_from)
    r = worker.run_task(a, run.deps)
    assert taken and r.status == "done", r.error
    assert r.result["branch"] == f"{branch}-2" and not tip(run, branch)


@pytest.mark.parametrize("during", [False, True])
def test_the_pass_of_a_run_whose_branch_was_taken_pushes_nothing(hosted, monkeypatch, during):
    run = hosted
    a, ra = go(run)
    branch = ra.result["branch"]
    run.deps.settings.adversary = True
    real, theirs = worker._agent_turns, []

    def turns(*args, **kwargs):
        got = real(*args, **kwargs)
        theirs.append(claims(run, branch))
        return got

    if during:
        monkeypatch.setattr(worker, "_agent_turns", turns)
    else:
        theirs.append(claims(run, branch))
    run.eng.reopen(a.id, "server", "wake", phase="complete")
    r = again(run, a.id)
    assert r.status == "failed" and "another run" in r.error, r.error
    assert tip(run, branch) == theirs[0] and r.result["sha"] == ra.result["sha"]
    assert len(calls(run)) == (2 if during else 1)


def publish(env, task_id):  # noqa: F811
    filestore.request_publish(env.store, task_id)
    assert worker.publish_pending(env.deps)
    return filestore.get(env.store, task_id)["pushed"]


def test_a_refused_plan_publish_does_not_take_another_runs_branch(hosted):
    run = hosted
    plan(run, ["code", "proof"], ["code", "plan"], ["code", "proof"])
    a, ra = go(run)
    branch = ra.result["branch"]
    b, rb = named(run, a.name)
    assert rb.status == "waiting", rb.error
    assert publish(run, b.id) is False
    run.eng.cancel("w1", b.id)
    r = nudge(run, a.id)
    assert r.status == "done" and r.result["branch"] == branch, r.error


def test_a_branch_published_at_a_plan_with_nothing_committed_is_the_runs(hosted):
    run = hosted
    plan(run, ["plan"], ["push theirs.py", "code", "proof"], ["proof"])
    t, r = go(run)
    assert r.status == "waiting", r.error
    assert publish(run, t.id) is True
    branch = f"superlite/sessions/{names.slug(t.name)}"
    run.eng.respond("w1", t.id, "approve")
    r = again(run, t.id)
    assert r.status == "failed" and f"{branch} moved" in r.error, r.error
    r = nudge(run, t.id)
    assert r.status == "done", r.error
    assert r.result["branch"] == branch and "theirs" in subjects(run, branch)


def test_an_automatic_reopen_leaves_a_newer_generation_alone(run, monkeypatch):
    plan(run, ["code"])
    real = run.eng.reopen

    def reopen(task_id, *a, **k):
        if k.get("auto"):  # a person's nudge gets in first, and that attempt fails too
            run.store.exec("UPDATE tasks SET reopens=COALESCE(reopens,0)+1, session='newer' WHERE id=?", (task_id,))
        return real(task_id, *a, **k)

    monkeypatch.setattr(run.eng, "reopen", reopen)
    t, _ = go(run)
    got = row(run, t.id)
    assert (got["status"], got["auto_reopens"], got["session"]) == ("failed", 0, "newer")
    assert not [n for n in notices(run, t.id) if "nudge this run" in n]


def test_a_publish_cut_by_a_stopping_worker_does_not_claim_a_branch_origin_gave_another_run(hosted, monkeypatch):
    run = hosted
    plan(run, ["code", "proof"], ["code", "plan"], ["code", "proof"])
    a, ra = go(run)
    branch = ra.result["branch"]
    b, rb = named(run, a.name)
    assert rb.status == "waiting", rb.error

    class Stopped(BaseException):
        pass

    def push(*args, **kwargs):
        raise Stopped

    filestore.request_publish(run.store, b.id)
    with monkeypatch.context() as m:
        m.setattr(repocache.RepoCache, "push", push)
        try:
            worker.publish_pending(run.deps)
        except Stopped:
            pass
    worker.publish_pending(run.deps)  # the retry after the restart, when the first one was cut
    assert filestore.get(run.store, b.id)["pushed"] is False
    run.eng.cancel("w1", b.id)
    r = nudge(run, a.id)
    assert r.status == "done" and r.result["branch"] == branch, r.error


def test_a_result_that_was_never_pushed_claims_no_branch(hosted):
    run = hosted
    a, ra = go(run)
    branch = ra.result["branch"]
    merged(run, a.id, branch)
    other = run.eng.submit("w1", run.remote, "other", "claude", "main", owner=run.chris, name="b_side")
    run.store.exec("UPDATE tasks SET status='done', result=? WHERE id=?",
                   (json.dumps({"branch": branch, "pushed": False}), other.id))
    r = nudge(run, a.id)
    assert r.status == "done" and r.result["branch"] == branch, r.error
