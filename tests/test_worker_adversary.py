"""After its pull request opens, a run is done only once adversary finished a pass on it."""
import functools
import json
import os
import shutil
import subprocess
import textwrap
import threading
import time

import pytest

from slcloud import files, proof, repocache, worker
from slcloud.waiting import BackgroundWait
from test_githost_e2e import PR_URL, TOKEN, e2e  # noqa: F401 - fixture
from test_worker import env, git, submit  # noqa: F401 - fixtures and helpers of the worker tests
from test_worker_finish import AGENT, Host, StuckDraft, again, go, notices, others_push, plan, row

# The build follows test_worker_finish's plan; the pass takes its actions from review.json (the last repeats).
REVIEW = textwrap.dedent('''
    import json, os, re, subprocess, sys, time
    tmp = {tmp!r}
    line = sys.stdin.readline()
    text = json.loads(line)["message"]["content"]
    if "superlite:adversary" not in text:
        import io
        sys.stdin = io.StringIO(line)
        exec({build!r})
        sys.exit(0)
    log = os.path.join(tmp, "review.log")
    with open(log, "a") as f:
        keys = sorted(k for k in os.environ if k.endswith("API_KEY"))
        f.write(json.dumps({{"argv": sys.argv[1:], "prompt": text, "keys": keys}}) + "\\n")
    steps = json.load(open(os.path.join(tmp, "review.json")))
    actions = steps[min(len(open(log).readlines()), len(steps)) - 1]
    def say(o):
        print(json.dumps(o), flush=True)
    say({{"type": "assistant", "session_id": "s_adv", "message": {{"content": [{{"type": "text", "text": "ok"}}]}}}})
    if "die" in actions:
        sys.exit(3)
    if "sleep" in actions:
        open(os.path.join(tmp, "asleep"), "w").close()
        time.sleep(60)
    if "fix" in actions:
        open("fix.md", "a").write("fixed\\n")
        subprocess.run(["git", "add", "-A", "fix.md"], check=True)
        subprocess.run(["git", "commit", "-qm", "adversary fix"], check=True)
    def sh(*a, cwd=None, **env):
        subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, env={{**os.environ, **env}})
    if "theirs" in actions:  # someone else pushes during the pass, and the pass takes it in
        branch = subprocess.run(["git", "branch", "--show-current"], capture_output=True, text=True).stdout.strip()
        other = os.path.join(tmp, "during")
        sh("clone", "-q", "-b", branch, os.path.join(tmp, "origin.git"), other)
        open(os.path.join(other, "theirs.py"), "w").write("z = 1\\n")
        sh("add", "-A", cwd=other)
        sh("commit", "-qm", "theirs", cwd=other, GIT_COMMITTER_NAME="rev", GIT_COMMITTER_EMAIL="rev@x")
        sh("push", "-q", os.path.join(tmp, "origin.git"), "HEAD:refs/heads/" + branch, cwd=other)
        sh("fetch", "-q", os.path.join(tmp, "origin.git"), branch)
        sh("merge", "-q", "--ff-only", "FETCH_HEAD")
    if "diverge" in actions:  # someone else pushes during the pass, and the pass does not take it in
        branch = subprocess.run(["git", "branch", "--show-current"], capture_output=True, text=True).stdout.strip()
        other = os.path.join(tmp, "apart")
        sh("clone", "-q", "-b", branch, os.path.join(tmp, "origin.git"), other)
        sh("commit", "-q", "--allow-empty", "-m", "apart", cwd=other, GIT_COMMITTER_NAME="rev",
           GIT_COMMITTER_EMAIL="rev@x")
        sh("push", "-q", os.path.join(tmp, "origin.git"), "HEAD:refs/heads/" + branch, cwd=other)
    if "code" in actions:
        time.sleep(0.05)
        open("fix.py", "a").write("fixed = 1\\n")
        sh("add", "-A", "fix.py")
        sh("commit", "-qm", "adversary code")
    if "test" in actions:
        time.sleep(0.05)
        os.makedirs(".superlite/tests", exist_ok=True)
        json.dump({{"mode": "affected", "failed": 0, "passed": 1}}, open(".superlite/tests/summary.json", "w"))
    if "red" in actions:
        time.sleep(0.05)
        os.makedirs(".superlite/tests", exist_ok=True)
        json.dump({{"mode": "affected", "failed": 1, "passed": 1, "failures": ["t.py::test_a: boom"]}},
                  open(".superlite/tests/summary.json", "w"))
    if "list" in actions:
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        items = [{{"id": "C1", "state": "fixed", "head": head}}]
        if "needs" in actions:
            items.append({{"id": "P1", "state": "needs me"}})
        header = {{"repo": "acme/web", "pr": 7, "head": head, "synced_at": time.time(), "rows": len(items),
                  "checks": {{"lint": "fail"}}}}
        os.makedirs(".superlite/adversary", exist_ok=True)
        rows = ["# list <!-- %s -->" % json.dumps(header)]
        rows += ["- [x] item <!-- %s -->" % json.dumps(i) for i in items]
        open(".superlite/adversary/github.com-acme__web-7.md", "w").write("\\n".join(rows) + "\\n")
    if "server" in actions:
        say({{"type": "system", "subtype": "task_started", "task_id": "b1", "is_backgrounded": True,
             "description": "npm run dev", "session_id": "s_adv"}})
    say({{"type": "result", "session_id": "s_adv", "result": "Plan ready. Reply approve to start",
         "is_error": False, "total_cost_usd": 0.05, "usage": {{"input_tokens": 1, "output_tokens": 1}}}})
    if "server" in actions:
        open(os.path.join(tmp, "serving"), "w").close()
        for got in map(json.loads, iter(sys.stdin.readline, "")):
            if got["type"] != "user":
                continue
            say({{"type": "system", "subtype": "init", "session_id": "s_adv"}})
            say({{"type": "user", "isReplay": True, "session_id": "s_adv", "message": got["message"]}})
            say({{"type": "result", "session_id": "s_adv", "result": "ok", "is_error": False}})
        time.sleep(60 if "stays" in actions else 0)
''')

WAKE = "New on the pull request: comment by rev. Make one more pass."


@pytest.fixture
def run(e2e):  # noqa: F811
    st = e2e.deps.settings
    st.require_pr, st.adversary, st.retain_hours = True, True, 12
    e2e.http = e2e.deps.githost_http = Host()
    e2e.creds.save(e2e.chris, "github", TOKEN, "ada@x.io")
    claude = e2e.tmp / "bin" / "claude"
    head = claude.read_text().split("\n", 1)[0]
    build = AGENT.format(tmp=str(e2e.tmp))
    claude.write_text(head + REVIEW.format(tmp=str(e2e.tmp), build=build))
    plan(e2e, ["code", "proof"])
    review(e2e, ["fix", "list"])
    return e2e


def review(env, *steps):  # noqa: F811
    (env.tmp / "review.json").write_text(json.dumps(list(steps)))


def passes(env):  # noqa: F811
    path = env.tmp / "review.log"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def builds(env):  # noqa: F811
    return len((env.tmp / "calls.log").read_text().splitlines())


def tip(env, branch):  # noqa: F811
    return subprocess.run(["git", "-C", env.origin, "rev-parse", branch], capture_output=True,
                          text=True, check=True).stdout.strip()


def log_of(env, branch):  # noqa: F811
    return subprocess.run(["git", "-C", env.origin, "log", "--format=%s", branch], capture_output=True,
                          text=True, check=True).stdout


def wake(env, task_id):  # noqa: F811
    env.eng.reopen(task_id, "server", WAKE, phase="complete")


def test_complete_then_done(run):
    t, r = go(run)
    assert r.status == "done", r.error
    assert r.result["pr_url"] == PR_URL and r.result["sha"] == tip(run, r.result["branch"])
    assert "adversary fix" in log_of(run, r.result["branch"])
    events = [e["data"].get("phase") for e in run.eng.events(t.id) if e["kind"] == "status"]
    assert "complete" in events
    pr = row(run, t.id, "pull_requests", "task")
    assert pr["head"] == r.result["sha"] and pr["synced_at"] and "C1" in pr["checklist"]
    assert json.loads(pr["seen_checks"]) == [f"{pr['head']}:lint"]


def test_needs_you_saved(run):
    review(run, ["list", "needs"])
    t, r = go(run)
    assert r.status == "done", r.error
    assert row(run, t.id)["needs_you"] == 1


def test_one_retry_then_failed_pr_kept(run):
    review(run, ["die"], ["fix"])
    t, r = go(run)
    assert r.status == "failed"
    assert r.error.startswith("adversary did not finish: ") and r.error.endswith("The pull request stays open")
    assert len(passes(run)) == 2 and "did not finish: agent failed (exit 3)" in passes(run)[1]["prompt"]
    assert r.result["pr_url"] == PR_URL and "adversary fix" in log_of(run, r.result["branch"])
    assert r.result["sha"] == tip(run, r.result["branch"]) and row(run, t.id, "pull_requests", "task")
    run.eng.reopen(t.id, run.chris, "go on")  # nothing new to build: the missing pass runs
    review(run, ["list"])
    plan(run, [])
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert len(passes(run)) == 3


def test_adversary_session_is_not_the_runs_session(run):
    t, r = go(run)
    assert r.status == "done", r.error
    assert row(run, t.id)["session"] == "s_abc" and "--resume" not in passes(run)[0]["argv"]


def test_crash_in_complete_resumes_the_pass_only(run):
    review(run, ["list"])
    t, r = go(run)
    run.store.exec("UPDATE tasks SET status='running', phase='complete', worker='w9' WHERE id=?", (t.id,))
    assert run.eng.recover(t.id, "w9", None) == "queued"
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert builds(run) == 1 and len(passes(run)) == 2 and "Why now" not in passes(run)[1]["prompt"]


def test_wake_after_the_checkout_expired(run):
    t, r = go(run)
    shutil.rmtree(os.path.join(run.deps.settings.work_dir, t.id))
    review(run, ["list"])
    wake(run, t.id)
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert builds(run) == 1 and f"Why now: {WAKE}" in passes(run)[-1]["prompt"]
    assert r2.result["sha"] == r.result["sha"] and row(run, t.id)["session"] == "s_abc"


def test_someone_pushed_to_the_pr_branch(run):
    t, r = go(run)
    other = run.tmp / "other"
    git("clone", "-q", "-b", r.result["branch"], run.origin, str(other))
    (other / "theirs.txt").write_text("theirs\n")
    git("add", "-A", cwd=other)
    git("commit", "-q", "-m", "theirs", cwd=other)
    git("push", "-q", "origin", "HEAD", cwd=other)
    wake(run, t.id)
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert log_of(run, r.result["branch"]).splitlines()[:2] == ["adversary fix", "theirs"]


def test_adversary_off_done_when_pr_opens(run):
    run.deps.settings.adversary = False
    _, r = go(run)
    assert r.status == "done", r.error
    assert passes(run) == []


@pytest.mark.parametrize("action", ["cancel", "stop"])
def test_cancel_during_the_pass(run, action):
    review(run, ["sleep"])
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
    assert not th.is_alive() and len(passes(run)) == 1
    assert row(run, t.id)["status"] == ("cancelled" if action == "cancel" else "failed")
    assert row(run, t.id, "pull_requests", "task")["state"] == "open"


@pytest.mark.parametrize("stays", [False, True])
def test_a_pass_that_leaves_a_server_takes_nudges_and_ends(run, monkeypatch, stays):
    """Its answer reads like a plan, but nobody approves a pass: it goes on until the background limit."""
    run.deps.settings.background_max_hours = 3 / 3600
    monkeypatch.setattr(worker, "BackgroundWait", functools.partial(BackgroundWait, grace_s=0.5))
    review(run, ["list", "server", *(["stays"] if stays else [])])
    t = submit(run, "Fix the login redirect")
    th = threading.Thread(target=worker.run_task, args=(t, run.deps))
    th.start()
    end = time.monotonic() + 60
    while time.monotonic() < end and not (run.tmp / "serving").exists():
        time.sleep(0.02)
    nudge = run.eng.add_nudge(t.id, run.chris, "check the header too")
    th.join(45)
    assert not th.is_alive()
    got = row(run, t.id)
    assert got["status"] == "done", got["error"]
    assert row(run, nudge, "nudges")["status"] == "delivered"
    assert len(passes(run)) == 1 and got["session"] == "s_abc"
    assert any(str(n).startswith("stopped background work after") and "npm run dev" in n for n in notices(run, t.id))


def test_merged_pr_is_done_without_a_retry(run):
    review(run, [])
    run.http.__class__ = type("Merged", (Host,), {"__call__": lambda self, m, u, h, b: (
        (200, {"head": {"sha": "x"}, "state": "closed", "merged": True}) if u.endswith("/pulls/7")
        else (200, {}) if "per_page" in u else Host.__call__(self, m, u, h, b))})
    t, r = go(run)
    assert r.status == "done", r.error
    assert passes(run) == [] and row(run, t.id, "pull_requests", "task")["state"] == "merged"
    assert "The pull request was merged; nothing more to check." in notices(run, t.id)


def test_a_failed_wake_pass_is_still_owed_after_a_nudge(run):
    review(run, ["list"])
    t, r = go(run)
    assert r.status == "done", r.error
    review(run, ["die"])
    wake(run, t.id)
    assert again(run, t.id).status == "failed"
    review(run, ["list"])
    plan(run, [])  # the nudged build changes nothing
    run.eng.reopen(t.id, run.chris, "go on")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert len(passes(run)) == 4


def test_crash_after_the_pull_request_row_still_gets_its_pass(run):
    review(run, ["list"])
    t, r = go(run)
    assert r.status == "done", r.error
    # as a worker dying right after the row was written: no saved result, no pass
    run.store.exec("UPDATE pull_requests SET synced_at=NULL WHERE task=?", (t.id,))
    run.store.exec("UPDATE tasks SET status='running', phase='building', result=NULL, worker='w9' WHERE id=?",
                   (t.id,))
    assert run.eng.recover(t.id, "w9", None) == "queued"
    plan(run, [])
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert len(passes(run)) == 2 and r2.result["sha"] == r.result["sha"] and r2.result["pr_url"] == PR_URL


def test_the_pass_of_another_agents_run_is_claude(run):
    review(run, ["list"])
    t, r = go(run)
    assert r.status == "done", r.error
    run.deps.vault.set("w1", "openai", "sk-openai-test-key")
    run.store.exec("UPDATE tasks SET agent='codex' WHERE id=?", (t.id,))
    wake(run, t.id)
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert len(passes(run)) == 2 and passes(run)[1]["keys"] == ["ANTHROPIC_API_KEY"]


def test_cost_counts_the_build_session_once_after_a_pass(run):
    review(run, ["list"])
    t, r = go(run)
    assert r.status == "done", r.error
    plan(run, [])  # resumes s_abc, whose running total goes from 0.1 to 0.2
    run.eng.reopen(t.id, run.chris, "thanks")
    assert again(run, t.id).status == "done"
    got = run.store.query("SELECT cost_usd FROM run_metrics WHERE task=?", (t.id,))[0]
    assert got["cost_usd"] == pytest.approx(0.25)  # build 0.1, pass 0.05, nudge 0.1


def test_a_pass_that_changes_code_records_tests_on_its_retry(run):
    review(run, ["code", "list"], ["test", "list"])
    t, r = go(run)
    assert r.status == "done", r.error
    assert len(passes(run)) == 2 and "code changed after the last test run" in passes(run)[1]["prompt"]


def test_a_pass_that_changes_code_without_tests_fails_and_keeps_the_pr(run):
    review(run, ["code", "list"])
    t, r = go(run)
    assert r.status == "failed" and "code changed after the last test run" in r.error, r.error
    assert r.result["pr_url"] == PR_URL and row(run, t.id, "pull_requests", "task")["state"] == "open"
    assert len(passes(run)) == 2


def test_a_pass_that_tests_its_code_is_done_at_once(run):
    review(run, ["code", "test", "list"])
    t, r = go(run)
    assert r.status == "done", r.error
    assert len(passes(run)) == 1


def test_a_pass_that_only_records_a_red_suite_is_not_done(run):
    review(run, ["red", "list"])
    t, r = go(run)
    assert r.status == "failed" and "1 failing" in r.error, r.error
    assert r.result["pr_url"] == PR_URL and len(passes(run)) == 2


def test_a_green_rerun_in_the_retry_clears_a_red_suite(run):
    review(run, ["red", "list"], ["test", "list"])
    t, r = go(run)
    assert r.status == "done", r.error
    assert len(passes(run)) == 2 and "1 failing" in passes(run)[1]["prompt"]


def test_a_red_record_from_before_the_pass_does_not_block_it(run):
    plan(run, ["docs", "red"])
    review(run, ["list"])
    t, r = go(run)
    assert r.status == "done", r.error
    assert len(passes(run)) == 1


def test_code_pushed_by_others_during_the_pass_needs_no_test_of_it(run):
    review(run, ["theirs", "list"])
    t, r = go(run)
    assert r.status == "done", r.error
    assert len(passes(run)) == 1 and log_of(run, r.result["branch"]).splitlines()[0] == "theirs"


def test_a_woken_pass_does_not_announce_complete_again(run, monkeypatch):
    review(run, ["list"])
    t, r = go(run)
    assert r.status == "done", r.error
    fired, real = [], run.eng._fire
    monkeypatch.setattr(run.eng, "_fire", lambda task: (fired.append((task.status, task.phase)), real(task)))
    wake(run, t.id)
    assert again(run, t.id).status == "done"
    assert fired.count(("running", "complete")) == 1  # the claim's


def test_a_nudge_marks_ready_after_a_pass_that_committed(run, monkeypatch):
    monkeypatch.setattr(proof, "SKEW_S", 0)  # the build's review is older than the nudge
    run.http = run.deps.githost_http = StuckDraft()
    plan(run, ["code"], ["code"], ["code"], ["proof"], [])
    t, r = go(run)
    assert r.status == "failed", r.error
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    run.http.stuck = False
    run.eng.reopen(t.id, run.chris, "thanks")
    r3 = again(run, t.id)
    assert r3.status == "done", r3.error
    assert row(run, t.id, "pull_requests", "task")["draft"] == 0 and builds(run) == 5


def test_the_background_limit_is_over_the_build_and_the_pass(run, monkeypatch):
    given = []

    class Spy(BackgroundWait):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            given.append(k.get("spent"))

        def spent(self):
            return 100.0 * len(given)

    monkeypatch.setattr(worker, "BackgroundWait", Spy)
    _, r = go(run)
    assert r.status == "done", r.error
    assert given == [0.0, 100.0]


def test_the_pass_is_told_what_people_said_later(run):
    plan(run, ["code", "proof"])  # also after the nudge: a new commit owes a new pass
    t, r = go(run)
    run.eng.reopen(t.id, run.chris, "also handle the footer")
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert "also handle the footer" in passes(run)[-1]["prompt"]
    wake(run, t.id)
    r3 = again(run, t.id)
    assert r3.status == "done", r3.error
    contract = passes(run)[-1]["prompt"].split("REQUEST-", 1)[1]
    assert "also handle the footer" in contract and "Make one more pass" not in contract


def test_commits_the_pass_cannot_push_are_kept(run):
    review(run, ["fix", "diverge", "list"], ["list"])
    t, r = go(run)
    assert r.status == "failed" and "could not be pushed" in r.error, r.error
    branch = r.result["branch"]
    cache = repocache.cache_for(run.deps.settings.data_dir, "w1", t.repo).path

    def kept(where, ref):
        return subprocess.run(["git", "-C", str(where), "log", "--format=%s", ref], capture_output=True,
                              text=True, check=True).stdout

    assert "adversary fix" in kept(cache, files.final_ref(t.id))
    assert r.result["sha"] == tip(run, branch) and "adversary fix" not in log_of(run, branch)
    assert row(run, t.id, "pull_requests", "task")["head"] != r.result["sha"]
    assert r.result["bundle"] == os.path.join(run.deps.settings.data_dir, "bundles", f"{t.id}.bundle")
    assert r.result["fetch"] == f"git fetch <bundle-url> refs/runs/{t.id}:refs/heads/{branch}"
    git("bundle", "verify", r.result["bundle"], cwd=cache)
    checkout = os.path.join(run.deps.settings.work_dir, t.id)
    shutil.rmtree(checkout)  # as after the retention
    wake(run, t.id)
    again(run, t.id)
    assert "adversary fix" in kept(checkout, "HEAD")


@pytest.mark.parametrize("onto", ["~1", "~2"])
def test_a_rewritten_pr_branch_is_where_the_pass_starts(run, onto):
    """~1 only drops the pass's own last commit, so the checkout is ahead of nothing but accepted work."""
    t, r = go(run)
    branch = r.result["branch"]
    theirs = others_push(run, branch, rewrite=tip(run, branch + onto))
    review(run, ["list"])
    wake(run, t.id)
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert tip(run, branch) == theirs == r2.result["sha"] and len(passes(run)) == 2
    assert row(run, t.id, "pull_requests", "task")["head"] == theirs


def test_a_pr_branch_put_back_stays_so(run):
    t, r = go(run)
    branch = r.result["branch"]
    was = tip(run, branch + "~1")
    git("update-ref", f"refs/heads/{branch}", was, cwd=run.origin)
    review(run, ["list"])
    wake(run, t.id)
    r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert tip(run, branch) == was


@pytest.mark.parametrize("committed", [False, True])
def test_a_rewritten_pr_branch_never_costs_unaccepted_work(run, committed):
    t, r = go(run)
    branch, box = r.result["branch"], os.path.join(run.deps.settings.work_dir, t.id)
    with open(os.path.join(box, "own.md"), "w") as f:
        f.write("mine\n")
    if committed:
        git("add", "own.md", cwd=box)
        git("commit", "-q", "-m", "mine", cwd=box)
    theirs = others_push(run, branch, rewrite=tip(run, branch + "~1"))
    review(run, ["list"])
    wake(run, t.id)
    r2 = again(run, t.id)
    assert r2.status == "failed" and "could not be pushed" in r2.error, r2.error
    assert tip(run, branch) == theirs  # never forced
    with open(os.path.join(box, "own.md")) as f:
        assert f.read() == "mine\n"


@pytest.mark.parametrize("fails", [False, True])
def test_what_others_pushed_gets_its_pass_before_done(run, fails):
    plan(run, ["code", "proof"], [])
    review(run, ["list"], *([["die"], ["die"]] if fails else []), ["list"])
    t, r = go(run)
    assert r.status == "done", r.error
    theirs = others_push(run, r.result["branch"])
    run.eng.reopen(t.id, run.chris, "thanks")
    r2 = again(run, t.id)
    if fails:  # the pass is still owed
        assert r2.status == "failed", r2.result
        run.eng.reopen(t.id, run.chris, "again")
        r2 = again(run, t.id)
    assert r2.status == "done", r2.error
    assert len(passes(run)) == (4 if fails else 2)
    pr = row(run, t.id, "pull_requests", "task")
    assert pr["head"] == theirs == r2.result["sha"] and pr["synced_at"] is not None


def test_a_red_suite_on_a_pr_without_code_does_not_block_it(run):
    plan(run, ["docs"])
    review(run, ["red", "list"])
    t, r = go(run)
    assert r.status == "done", r.error
    assert len(passes(run)) == 1
