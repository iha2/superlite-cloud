"""The acceptance checks of the done-means-done plan, by their words: submitted through the real API, run by the real
worker with real git, a fake claude and a fake git host, and read back as a client sees it."""
import dataclasses
import json
import subprocess
import textwrap
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, app, auth, hostapi, repos, webapi, worker
from slcloud.api import create_app
from slcloud.config import load_settings
from slcloud.errors import Rejected
from test_githost_e2e import PR_URL, TOKEN, e2e  # noqa: F401 - fixture
from test_worker import env, git  # noqa: F401 - fixtures and helpers of the worker tests

REPO = "https://github.com/acme/web"
ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"

# Build calls take the next list of actions from plan.json (the last repeats); a pass is told by its prompt.
AGENT = textwrap.dedent('''
    import json, os, subprocess, sys, time
    tmp = {tmp!r}

    def say(o):
        print(json.dumps(o), flush=True)

    def read():
        line = sys.stdin.readline()
        if not line:
            sys.exit(0)
        o = json.loads(line)
        if o["type"] == "user" and "--replay-user-messages" in sys.argv:
            say({{"type": "user", "isReplay": True, "message": o["message"]}})
        return o

    def wait(name):
        path = os.path.join(tmp, name)
        end = time.time() + 90
        while os.path.exists(path + ".hold") and time.time() < end:
            time.sleep(0.02)

    def speak(text):
        say({{"type": "assistant", "session_id": "s_abc", "message": {{"content": [{{"type": "text", "text": text}}]}}}})

    def result(text):
        say({{"type": "result", "session_id": "s_abc", "result": text, "is_error": False}})

    def proof(failed=0, review=True):
        time.sleep(0.05)
        json.dump({{"mode": "affected", "failed": failed, "passed": 1, "failures": ["test_a"] * failed}},
                  open(".superlite/tests/summary.json", "w"))
        if review:
            open(".superlite/metrics.jsonl", "a").write(json.dumps(
                {{"ev": "stop", "type": "superlite:final-reviewer", "t": time.time() * 1000, "last": "APPROVED"}})
                + "\\n")

    prompt = read()["message"]["content"]
    tdir = os.path.join(os.environ["HOME"], ".claude", "projects", "-work")
    os.makedirs(tdir, exist_ok=True)
    open(os.path.join(tdir, "s_abc.jsonl"), "a").write("{{}}\\n")

    if "superlite:adversary" in prompt:
        with open(os.path.join(tmp, "passes.log"), "a") as f:
            f.write(json.dumps(prompt) + "\\n")
        speak("auditing")
        wait("review")
        head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        items = [{{"id": "C1", "state": "fixed", "head": head}}]
        path = os.path.join(tmp, "comments.json")
        for n, c in enumerate(json.load(open(path)) if os.path.exists(path) else [], 1):
            items.append({{"id": "P%d" % n, "state": "answered", "url": c["html_url"]}})
            open(os.path.join(tmp, "replies.log"), "a").write(c["html_url"] + "\\n")
        header = {{"repo": "acme/web", "pr": 7, "head": head, "synced_at": time.time(), "rows": len(items)}}
        os.makedirs(".superlite/adversary", exist_ok=True)
        rows = ["# list <!-- %s -->" % json.dumps(header)]
        rows += ["- [x] item <!-- %s -->" % json.dumps(i) for i in items]
        open(".superlite/adversary/github.com-acme__web-7.md", "w").write("\\n".join(rows) + "\\n")
        result("pass done")
        sys.exit(0)

    calls = os.path.join(tmp, "calls.log")
    with open(calls, "a") as f:
        f.write(json.dumps({{"argv": sys.argv[1:], "prompt": prompt}}) + "\\n")
    plan = json.load(open(os.path.join(tmp, "plan.json")))
    actions = plan[min(len(open(calls).readlines()), len(plan)) - 1]
    speak("on it")
    os.makedirs(".superlite/tests", exist_ok=True)
    open(".git/info/exclude", "a").write(".superlite/\\n")
    wait("build")
    if "ask" in actions:
        result("Which login page: web or mobile?\\nReply to answer")
        sys.exit(0)
    if "code" in actions:
        open("app.py", "a").write("x = 1\\n")
    if "red" in actions:
        proof(failed=1)
    if "unreviewed" in actions:
        proof(review=False)
    if "proof" in actions:
        proof()
    if "suite" in actions or "server" in actions:
        label = "npm run dev" if "server" in actions else "full test suite"
        say({{"type": "system", "subtype": "task_started", "task_id": "b1", "is_backgrounded": True,
             "description": label}})
        result("the suite is still running in the background")
    if "suite" in actions:
        open(os.path.join(tmp, "in-background"), "w").close()
        wait("suite")
        proof()
        say({{"type": "system", "subtype": "task_notification", "task_id": "b1", "status": "completed"}})
        speak("the suite ended")
        result("closing: all tests passed")
    elif "server" in actions:
        while True:
            o = read()
            if o["type"] == "control_request" and o["request"]["subtype"] == "stop_task":
                say({{"type": "system", "subtype": "task_notification", "task_id": "b1", "status": "stopped"}})
            elif o["type"] == "user":
                speak("finishing")
                result("closing: the server is no longer needed")
                break
    else:
        result("all done")
    while True:
        read()
''')


class Host:
    """One fake GitHub: git's receive-pack question, the REST and GraphQL calls, and the PR's state."""

    def __init__(self, origin):
        self.origin, self.calls = origin, []
        self.pr, self.comments, self.push, self.refuse, self.down, self.read_gate = None, [], 200, None, False, None

    def _git(self, *args):
        return subprocess.run(["git", "-C", self.origin, *args], capture_output=True, text=True).stdout.strip()

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url))
        if self.down:
            raise Rejected("cannot reach github.com")
        path = url.split("?")[0]
        if "/info/refs" in url:
            return self.push, {}
        if path.endswith("/user"):
            return 200, {"login": "octo", "name": "Octo Cat"}
        if path.endswith("/graphql"):
            self.pr["draft"] = False
            return 200, {}
        if "/branches/" in path:
            name = path.rsplit("/", 1)[1]
            return (200, {"name": name}) if self._git("rev-parse", "--verify", "-q", name) else (404, {})
        if method == "POST" and path.endswith("/pulls"):
            if self.refuse:
                return self.refuse, {"message": "Resource not accessible by personal access token"}
            self.pr = {"html_url": PR_URL, "number": 7, "draft": bool(body.get("draft")), "node_id": "n1",
                       "title": body["title"], "body": body["body"], "head_ref": body["head"],
                       "base": {"ref": body["base"]}}
            return 201, self.pr
        if path.endswith("/pulls"):
            return 200, [self.pr] if self.pr else []
        if path.endswith("/pulls/7"):
            if self.read_gate:
                self.read_gate.wait(120)
            return 200, {**self.pr, "state": "open", "head": {"sha": self._git("rev-parse", self.pr["head_ref"])}}
        if path.endswith("/issues/7/comments"):
            return 200, self.comments
        if path.endswith(("/comments", "/reviews")):
            return 200, []
        if path.endswith("/check-runs"):
            return 200, {"check_runs": []}
        if path.endswith("/status"):
            return 200, {"statuses": []}
        if path.endswith("/permission"):
            return 200, {"permission": "read"}
        return 200, {"default_branch": "main"}


@pytest.fixture
def cloud(e2e, monkeypatch):  # noqa: F811
    """The API as a signed-in client uses it, on the same store the worker runs from."""
    data = e2e.deps.settings
    settings = load_settings({"SLCLOUD_MASTER_KEY": "mk", "SLCLOUD_DATA": data.data_dir, "SLCLOUD_SANDBOX": "process",
                              "SLCLOUD_URL": "http://testserver", "SLCLOUD_WORK": data.work_dir})
    e2e.deps.settings = settings
    e2e.deps.watch_every = 3600
    host = Host(e2e.origin)
    monkeypatch.setattr(hostapi, "urllib_http", host)
    e2e.deps.githost_http = host
    store, eng = e2e.store, e2e.eng
    store.exec("UPDATE members SET password=?, role='admin' WHERE id=?", (accounts.hash_password(PW), e2e.chris))
    who = lambda: auth.Principal("w1", "admin", e2e.chris, "chris")
    router = FastAPI()
    router.include_router(webapi.make_router(
        {"store": store, "settings": settings, "engine": eng, "vault": e2e.deps.vault}))
    web = TestClient(router, base_url="http://testserver")
    assert web.post("/web/api/signin", json={"handle": "chris", "password": PW}, headers=ORIGIN).status_code == 200
    c = SimpleNamespace(env=e2e, host=host, web=web, api=TestClient(create_app(settings, store, eng, who)),
                        tmp=e2e.tmp, deps=e2e.deps)
    claude = e2e.tmp / "bin" / "claude"
    claude.write_text(claude.read_text().split("\n", 1)[0] + AGENT.format(tmp=str(e2e.tmp)))
    assert save_token(c).json()["works"] is True
    plan(c, ["code", "proof"])
    yield c
    for hold in e2e.tmp.glob("*.hold"):
        hold.unlink()


def save_token(c, token=TOKEN):
    return c.web.put("/web/api/git-hosts/github", json={"token": token}, headers=ORIGIN)


def plan(c, *actions):
    (c.tmp / "plan.json").write_text(json.dumps(list(actions)))


def submit(c, **extra):
    r = c.api.post("/api/tasks", json={"repo": REPO, "prompt": "Fix the login redirect", **extra})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def view(c, tid):
    r = c.api.get(f"/api/runs/{tid}")
    assert r.status_code == 200, r.text
    return r.json()


def feed(c, tid):
    return [(e["data"] or {}).get("text") or "" for e in c.api.get(f"/api/tasks/{tid}/events").json()]


def work(c):
    """One turn of the real worker loop."""
    assert worker.loop_once(c.deps) is True


def run(c, **extra):
    tid = submit(c, **extra)
    work(c)
    return tid, view(c, tid)


def lines(c, name):
    path = c.tmp / name
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def until(cond, what):
    end = time.monotonic() + 90
    while not cond():
        assert time.monotonic() < end, f"never {what}"
        time.sleep(0.02)


def hold(c, name):
    (c.tmp / f"{name}.hold").touch()


def release(c, name):
    (c.tmp / f"{name}.hold").unlink()


def background(c):
    th = threading.Thread(target=worker.loop_once, args=(c.deps,), daemon=True)
    th.start()
    return th


def test_load_settings_turns_the_gates_on(tmp_path):
    settings = load_settings({"SLCLOUD_MASTER_KEY": "k", "SLCLOUD_DATA": str(tmp_path), "SLCLOUD_SANDBOX": "process"})
    assert settings.require_pr is True and settings.adversary is True
    deps = app._parts(settings)[3]  # what `slcloud worker` hands to the supervisor
    assert deps.settings.require_pr is True and deps.settings.adversary is True


def test_suite_in_background_stays_building_and_result_is_the_closing_message(cloud):
    plan(cloud, ["code", "suite"])
    hold(cloud, "suite")
    tid = submit(cloud)
    th = background(cloud)
    until((cloud.tmp / "in-background").exists, "went to the background")
    time.sleep(0.5)  # the turn has ended; the run has not
    seen = view(cloud, tid)
    assert (seen["status"], seen["phase"]) == ("running", "building"), seen.get("error")
    release(cloud, "suite")
    th.join(90)
    seen = view(cloud, tid)
    assert seen["status"] == "done", seen["error"]
    results = [e["data"]["text"] for e in cloud.api.get(f"/api/tasks/{tid}/events").json() if e["kind"] == "result"]
    assert results == ["closing: all tests passed"]


def test_dev_server_left_running_still_ends_and_the_feed_says_it_was_stopped(cloud):
    cloud.deps.settings = dataclasses.replace(cloud.deps.settings, background_max_hours=1 / 3600)
    plan(cloud, ["code", "proof", "server"])
    tid, seen = run(cloud)
    assert seen["status"] == "done", seen["error"]
    assert any(t.startswith("stopped background work") and "npm run dev" in t for t in feed(cloud, tid))


def test_skipped_final_review_is_told_then_draft_pr_one_reopen_then_failed(cloud):
    plan(cloud, ["code", "unreviewed"], ["unreviewed"])
    tid, seen = run(cloud)
    assert "final review" in lines(cloud, "calls.log")[1]["prompt"]  # told so
    assert seen["status"] == "queued" and cloud.host.pr["draft"] is True  # reopened by itself
    assert "no final review is recorded" in cloud.host.pr["body"]
    work(cloud)
    seen = view(cloud, tid)
    assert seen["status"] == "failed" and "no final review is recorded" in seen["error"]
    assert seen["result"]["pr_url"] == PR_URL and cloud.host.pr["draft"] is True
    assert worker.loop_once(cloud.deps) is False and lines(cloud, "passes.log") == []  # once, not again


def test_suite_that_stopped_at_a_failure_never_becomes_done(cloud):
    plan(cloud, ["code", "red"], [])
    tid, _ = run(cloud)
    while worker.loop_once(cloud.deps):
        pass
    seen = view(cloud, tid)
    assert seen["status"] == "failed" and "1 failing" in seen["error"]
    assert not any(e["data"].get("to") == "done" for e in cloud.api.get(f"/api/tasks/{tid}/events").json()
                   if e["kind"] == "status")


def test_pr_refused_403_fails_with_reason_and_after_a_new_token_a_nudge_finishes(cloud):
    plan(cloud, ["code", "proof"], [])
    cloud.host.refuse = 403
    tid, seen = run(cloud)
    assert seen["status"] == "failed", seen
    assert "HTTP 403" in seen["error"] and "Resource not accessible" in seen["error"]
    cloud.host.refuse = None
    assert save_token(cloud, "ghp_newSecret5678abcd").json()["works"] is True
    r = cloud.web.post(f"/web/api/runs/{tid}/nudge", json={"text": "try again"}, headers=ORIGIN)
    assert r.status_code == 202, r.text
    work(cloud)
    seen = view(cloud, tid)
    assert seen["status"] == "done", seen["error"]
    assert seen["result"]["pr_url"] == PR_URL


def test_read_only_token_and_no_anthropic_key_refused_with_both_on_web_api_and_mcp(cloud):
    cloud.host.push = 403
    assert cloud.env.store.exec("DELETE FROM keys WHERE provider='anthropic'") == 1
    body = {"repo": REPO, "prompt": "p"}
    web = cloud.web.post("/web/api/runs", json=body, headers=ORIGIN)
    check = cloud.web.post("/web/api/runs/check", json={"repo": REPO}, headers=ORIGIN)
    api = cloud.api.post("/api/tasks", json=body)
    from slcloud import mcp_server
    who = lambda: auth.Principal("w1", "admin", cloud.env.chris, "chris")
    mcp = mcp_server.tools(cloud.env.eng, cloud.env.store, cloud.deps.settings, who)["submit_task"](**body)
    assert web.status_code == 400 and api.status_code == 400
    for got in (web.json(), check.json(), api.json(), mcp):
        assert [p["code"] for p in got["problems"]] == ["read_only", "no_key"], got
        assert all(p["what"] and p["fix"] for p in got["problems"])
    for got in (web.json(), api.json(), mcp):
        assert "can read acme/web but not push" in got["error"] and "no Anthropic key" in got["error"]
    assert cloud.api.get("/api/runs").json() == []


def test_gitlab_repo_is_refused_and_so_is_any_run_while_the_host_cannot_be_reached(cloud):
    r = cloud.api.post("/api/tasks", json={"repo": "https://gitlab.com/acme/web", "prompt": "p"})
    assert r.status_code == 400 and "gitlab.com is not supported" in r.json()["error"]
    cloud.host.down = True
    r = cloud.api.post("/api/tasks", json={"repo": REPO, "prompt": "p"})
    assert r.status_code == 400 and "could not be reached" in r.json()["error"]
    assert cloud.api.get("/api/runs").json() == []


def test_develop_is_the_start_and_the_pr_base_a_named_branch_wins_and_a_missing_one_refuses(cloud):
    seed = cloud.tmp / "seed"
    for branch in ("develop", "release"):
        git("checkout", "-q", "-B", branch, "main", cwd=seed)
        (seed / f"{branch}.txt").write_text(f"{branch}\n")
        git("add", "-A", cwd=seed)
        git("commit", "-q", "-m", branch, cwd=seed)
        git("push", "-q", cloud.env.origin, branch, cwd=seed)
    path = "/web/api/repos/acme/web/start-branch"
    assert cloud.web.put(path, json={"branch": "develop"}, headers=ORIGIN).status_code == 200
    for extra, base in (({}, "develop"), ({"base": "release"}, "release")):
        cloud.host.pr = None
        tid, seen = run(cloud, **extra)
        assert seen["status"] == "done", seen["error"]
        assert cloud.host.pr["base"]["ref"] == base
        history = cloud.host._git("log", "--format=%s", cloud.host.pr["head_ref"]).splitlines()
        assert base in history, history
    repos.set_start_branch(cloud.env.store, "w1", cloud.env.remote, None)
    assert cloud.web.put(path, json={"branch": "develop"}, headers=ORIGIN).status_code == 200
    cloud.host._git("branch", "-D", "develop")
    r = cloud.api.post("/api/tasks", json={"repo": REPO, "prompt": "p"})
    assert r.status_code == 400 and "Branch develop does not exist" in r.json()["error"]


@pytest.mark.parametrize("state", ["queued", "waiting"])
def test_token_revoked_while_queued_or_waiting_never_starts_the_agent(cloud, state):
    plan(cloud, ["ask"], ["code", "proof"])
    tid = submit(cloud, orchestrator="human" if state == "waiting" else "ai")
    if state == "waiting":
        work(cloud)
        assert view(cloud, tid)["status"] == "waiting"
    started = len(lines(cloud, "calls.log"))
    cloud.host.push = 401
    if state == "waiting":
        assert cloud.api.post(f"/api/tasks/{tid}/respond", json={"answer": "web"}).status_code == 200
    work(cloud)
    seen = view(cloud, tid)
    assert seen["status"] == "failed" and "rejected your token" in seen["error"]
    assert len(lines(cloud, "calls.log")) == started
    assert any("rejected your token" in t for t in feed(cloud, tid))


def test_saving_a_read_only_token_is_refused(cloud):
    assert cloud.web.delete("/web/api/git-hosts/github", headers=ORIGIN).status_code == 200
    cloud.host.push = 403
    got = save_token(cloud).json()
    assert got["works"] is False and "can read acme/web but not push" in got["message"]
    listed = cloud.web.get("/web/api/git-hosts").json()
    assert [h["connected"] for h in listed if h["host"] == "github"] == [False]


def test_normal_run_shows_building_complete_then_done_with_nobody_typing(cloud):
    hold(cloud, "build")
    hold(cloud, "review")
    tid = submit(cloud)
    th = background(cloud)
    until(lambda: lines(cloud, "calls.log"), "started")
    seen = view(cloud, tid)
    assert (seen["status"], seen["phase"]) == ("running", "building")
    release(cloud, "build")
    until(lambda: lines(cloud, "passes.log"), "started adversary")
    seen = view(cloud, tid)
    assert (seen["status"], seen["phase"], seen["doing"]) == ("running", "complete", "PR open, adversary working")
    assert seen["result"]["pr_url"] == PR_URL
    release(cloud, "review")
    th.join(90)
    seen = view(cloud, tid)
    assert (seen["status"], seen["phase"], seen["needs_you"]) == ("done", "done", 0), seen["error"]
    assert len(lines(cloud, "calls.log")) == 1 and len(lines(cloud, "passes.log")) == 1


def comment(author, association, n):
    return {"id": n, "html_url": f"{PR_URL}#issuecomment-{n}", "user": {"login": author, "type": "User"},
            "author_association": association, "body": "Please handle the empty case",
            "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def watch(c):
    """The worker's own look at the open PRs, due again."""
    c.env.store.exec("UPDATE pull_requests SET checked=NULL")
    c.deps.watch_every, c.deps.last_watch = 0, None
    worker.upkeep(c.deps)
    c.deps.watch_every = 3600
    c.deps.watcher.join(60)
    assert not c.deps.watcher.is_alive()


def test_comment_on_a_done_runs_pr_wakes_adversary_and_a_strangers_does_not(cloud):
    tid, seen = run(cloud)
    assert seen["status"] == "done", seen["error"]
    cloud.host.comments = [comment("mallory", "NONE", 1)]
    watch(cloud)
    assert view(cloud, tid)["status"] == "done" and worker.loop_once(cloud.deps) is False
    cloud.host.comments.append(comment("rev", "OWNER", 2))
    (cloud.tmp / "comments.json").write_text(json.dumps(cloud.host.comments[1:]))
    watch(cloud)
    seen = view(cloud, tid)
    assert (seen["status"], seen["phase"]) == ("queued", "complete")
    work(cloud)
    seen = view(cloud, tid)
    assert seen["status"] == "done", seen["error"]
    passes = lines(cloud, "passes.log")
    assert len(passes) == 2 and "comment by rev" in passes[1] and len(lines(cloud, "calls.log")) == 1
    assert (cloud.tmp / "replies.log").read_text().split() == [f"{PR_URL}#issuecomment-2"]


def test_while_the_server_only_watches_a_pr_the_slot_is_free_for_another_run(cloud):
    first, seen = run(cloud)
    assert seen["status"] == "done", seen["error"]
    cloud.host.read_gate = threading.Event()  # the look at the first PR hangs
    cloud.env.store.exec("UPDATE pull_requests SET checked=NULL")
    cloud.deps.watch_every, cloud.deps.last_watch = 0, None
    try:
        second = submit(cloud, name="second")
        cloud.host.pr, first_pr = None, cloud.host.pr
        hold(cloud, "build")
        th = background(cloud)
        until(lambda: len(lines(cloud, "calls.log")) == 2, "started the second run")
        assert cloud.deps.watcher.is_alive()  # still hung on the first PR
        assert view(cloud, second)["status"] == "running" and view(cloud, first)["status"] == "done"
        cloud.host.pr = first_pr
    finally:
        cloud.host.read_gate.set()
    cloud.deps.watcher.join(60)
    cloud.deps.watch_every, cloud.host.pr = 3600, None
    release(cloud, "build")
    th.join(90)
    assert view(cloud, second)["status"] == "done", view(cloud, second)["error"]


def test_worker_crash_in_complete_runs_only_the_pass_again(cloud):
    tid, seen = run(cloud)
    assert seen["status"] == "done", seen["error"]
    cloud.env.store.exec("UPDATE tasks SET status='running', phase='complete', worker='w9' WHERE id=?", (tid,))
    assert cloud.env.eng.recover(tid, "w9", None) == "queued"
    work(cloud)
    seen = view(cloud, tid)
    assert (seen["status"], seen["phase"]) == ("done", "done"), seen["error"]
    assert len(lines(cloud, "calls.log")) == 1 and len(lines(cloud, "passes.log")) == 2
