"""With require_pr: a run is done only with proof and an open pull request, and nothing starts that cannot be pushed."""
import json
import os
import textwrap
import threading
import time

import pytest

from slcloud import worker
from slcloud.drivers.base import STYLE_NOTE
from slcloud.errors import Rejected
from test_githost_e2e import PR_URL, TOKEN, FakeGitHub, e2e  # noqa: F401 - fixture and fake host
from test_worker import env, submit, texts  # noqa: F401 - fixtures and helpers of the worker tests

# Each call takes the next list of actions from plan.json (the last one repeats).
AGENT = textwrap.dedent('''
    import json, os, sys, time
    tmp = {tmp!r}
    text = json.loads(sys.stdin.readline())["message"]["content"]
    calls = os.path.join(tmp, "calls.log")
    with open(calls, "a") as f:
        f.write(json.dumps({{"argv": sys.argv[1:], "prompt": text}}) + "\\n")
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
    if "code" in actions:
        open("app.py", "a").write("x = %d\\n" % n)
    if "proof" in actions:
        time.sleep(0.05)
        json.dump({{"mode": "affected", "failed": 0, "passed": 1}}, open(".superlite/tests/summary.json", "w"))
        open(".superlite/metrics.jsonl", "a").write(json.dumps(
            {{"ev": "stop", "type": "superlite:final-reviewer", "t": time.time() * 1000, "last": "APPROVED"}}) + "\\n")
    if "sleep" in actions:
        open(os.path.join(tmp, "asleep"), "w").close()
        time.sleep(60)
    say({{"type": "result", "session_id": "s_abc", "result": "all done", "is_error": False,
         "total_cost_usd": 0.1 * n, "usage": {{"input_tokens": 100, "output_tokens": 10}}}})
''')


class Host(FakeGitHub):
    """Remembers the PR it opened; `refuse` answers the POST, `down` makes it unreachable."""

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
            self.pr = {"html_url": PR_URL, "number": 7, "draft": bool(body.get("draft")), "node_id": "n1",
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
