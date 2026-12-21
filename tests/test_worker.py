import json
import os
import stat
import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace

import pytest

from repo_helpers import register_repo, serve_remote
from slcloud import members, worker
from slcloud.engine import Engine
from slcloud.sandbox import ProcessRunner
from slcloud.store import Store
from slcloud.vault import Vault

KEY = "sk-ant-xyz1234"
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@x"}

FAKE_CLAUDE = textwrap.dedent('''\
    #!{py}
    import json, os, sys, time
    with open("{log}", "a") as f:
        f.write(json.dumps(sys.argv[1:]) + "\\n")

    def say(o):
        print(json.dumps(o), flush=True)

    def user():
        line = sys.stdin.readline()
        if not line:
            return None
        text = json.loads(line)["message"]["content"]
        if "--replay-user-messages" in sys.argv:  # claude echoes a user message as it takes it in
            say({{"type": "user", "isReplay": True, "message": {{"role": "user", "content": text}}}})
        return text

    prompt = user()
    sess = "s_abc"
    tdir = os.path.join(os.environ["HOME"], ".claude", "projects", "-work")
    os.makedirs(tdir, exist_ok=True)
    open(os.path.join(tdir, sess + ".jsonl"), "a").write("{{}}\\n")  # the transcript --resume reads
    say({{"type": "assistant", "session_id": sess, "message": {{"content": [
        {{"type": "tool_use", "name": "Edit", "input": {{"file_path": "out.txt"}}}}]}}}})
    open("out.txt", "a").write(prompt + "\\n")
    text = "all done"
    if prompt.startswith("slow"):
        time.sleep(0.8)
    if prompt.startswith("hang"):
        time.sleep(60)
    if prompt.startswith("plan"):
        text = "Plan ready. Reply approve to start"
    if prompt.startswith("ask"):
        text = "Which login page: web or mobile?\\nReply to answer"
    if prompt.startswith("leakq"):
        text = prompt + "\\nReply to answer"
    if prompt.startswith("both"):
        text = "Plan ready. Reply approve to start\\nReply to answer"
    if prompt == "web":
        text = "Plan ready. Reply approve to start"
    if prompt.startswith("bgnudge"):
        # A long Bash call that only a background_tasks control request lets go of.
        say({{"type": "assistant", "session_id": sess, "message": {{"content": [
            {{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {{"command": "sleep 540"}}}}]}}}})
        say({{"type": "system", "subtype": "task_started", "task_id": "b1", "tool_use_id": "toolu_1",
              "is_backgrounded": False}})
        queued = []
        while True:
            o = json.loads(sys.stdin.readline())
            if o["type"] == "user":
                queued.append(o["message"]["content"])
            elif o["type"] == "control_request":
                assert o["request"] == {{"subtype": "background_tasks", "tool_use_id": "toolu_1"}}, o
                say({{"type": "control_response", "response": {{"subtype": "success",
                      "request_id": o["request_id"], "response": {{"backgrounded": True}}}}}})
                break
        say({{"type": "system", "subtype": "task_updated", "task_id": "b1", "patch": {{"is_backgrounded": True}}}})
        say({{"type": "user", "message": {{"role": "user", "content": [
            {{"type": "tool_result", "tool_use_id": "toolu_1", "content": "Command was manually backgrounded"}}]}}}})
        for q in queued:
            say({{"type": "user", "isReplay": True, "message": {{"role": "user", "content": q}}}})
        say({{"type": "result", "session_id": sess, "result": "ack " + queued[0], "is_error": False}})
        time.sleep(0.3)
        say({{"type": "system", "subtype": "task_notification", "task_id": "b1", "tool_use_id": "toolu_1",
              "status": "completed"}})
        say({{"type": "result", "session_id": sess, "result": "tests passed", "is_error": False,
              "origin": {{"kind": "task-notification", "producer": "session-task"}}}})
        sys.exit(0)
    if prompt.startswith("wait"):
        say({{"type": "assistant", "session_id": sess, "message": {{"content": [
            {{"type": "text", "text": "waiting for you"}}]}}}})
        text = "got " + str(user())
    say({{"type": "result", "session_id": sess, "result": text, "is_error": False}})
''')

FAKE_CLI = textwrap.dedent('''\
    import subprocess, sys
    a = sys.argv[1:]
    def g(*x): subprocess.run(["git", *x], check=True)
    assert a[0] == "session"
    if a[1] == "create":
        g("checkout", "-q", "-b", "superlite/sessions/" + a[a.index("--slug") + 1])
    elif a[1] == "rename":
        g("branch", "-m", "superlite/sessions/" + a[a.index("--slug") + 1],
          "superlite/sessions/" + a[a.index("--to") + 1])
''')


def git(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={**os.environ, **GIT_ENV})


@pytest.fixture
def env(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    git("init", "-q", "-b", "main", str(seed))
    (seed / "a.txt").write_text("a\n")
    git("add", "-A", cwd=seed)
    git("commit", "-q", "-m", "init", cwd=seed)
    git("push", "-q", str(origin), "main", cwd=seed)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    claude = bindir / "claude"
    claude.write_text(FAKE_CLAUDE.format(py=sys.executable, log=tmp_path / "claude.log"))
    claude.chmod(claude.stat().st_mode | stat.S_IEXEC)
    cli = tmp_path / "fakecli.py"
    cli.write_text(FAKE_CLI)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    store = Store(str(tmp_path / "t.db"))
    eng = Engine(store)
    vault = Vault(store, "mk")
    vault.set("w1", "anthropic", KEY)
    settings = SimpleNamespace(work_dir=str(tmp_path / "work"), data_dir=str(tmp_path / "data"),
                               worker_image="img:1", retain_hours=0)
    deps = worker.Deps(eng, vault, ProcessRunner(), settings, poll=0.1,
                       cli=[sys.executable, str(cli)])
    chris = members.create_member(store, "w1", "chris", "chris@example.com", "member")
    remote = register_repo(store, "w1", chris)
    serve_remote(monkeypatch, origin)
    return SimpleNamespace(eng=eng, deps=deps, origin=str(origin), remote=remote, tmp=tmp_path, chris=chris,
                           store=store)


def submit(env, prompt, name=None):
    env.eng.submit("w1", env.remote, prompt, "claude", "main", owner=env.chris, name=name)
    return env.eng.claim()


def branches(origin):
    out = subprocess.run(["git", "-C", origin, "for-each-ref", "--format=%(refname:short)",
                          "refs/heads"], capture_output=True, text=True).stdout
    return set(out.split())


def texts(env, task_id):
    return [(e["kind"], (e["data"] or {}).get("text")) for e in env.eng.events(task_id)]


def test_done_hands_back(env):
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    assert r.result["pushed"] is True and r.result["branch"] == "superlite/sessions/login-fix"
    assert "superlite/sessions/login-fix" in branches(env.origin)
    assert ("handback", "handed back on superlite/sessions/login-fix") in texts(env, t.id)
    assert any(e["kind"] == "tool" for e in env.eng.events(t.id))
    assert not os.path.exists(os.path.join(env.deps.settings.work_dir, t.id))


def test_agent_state_removed_with_run_dir(env):
    from slcloud.sandbox import state_root
    t = submit(env, "Fix the login redirect")
    run_dir = os.path.join(env.deps.settings.work_dir, t.id)
    os.makedirs(os.path.join(state_root(run_dir), "claude"))
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    assert not os.path.exists(state_root(run_dir))


def test_waiting_keeps_checkout(env):
    t = submit(env, "plan the thing")
    r = worker.run_task(t, env.deps)
    assert r.status == "waiting" and r.session == "s_abc"
    run_dir = os.path.join(env.deps.settings.work_dir, t.id)
    assert os.path.isfile(os.path.join(run_dir, "out.txt"))
    env.eng.respond("w1", t.id, "approve")
    t2 = env.eng.claim()
    r2 = worker.run_task(t2, env.deps)
    assert r2.status == "done", r2.error
    calls = [json.loads(x) for x in open(env.tmp / "claude.log")]
    assert "--resume" not in calls[0] and calls[1][calls[1].index("--resume") + 1] == "s_abc"
    assert not os.path.exists(run_dir)


@pytest.mark.parametrize(("prompt", "orchestrator"), [("plan the thing", "ai"), ("ask the thing", "human")])
@pytest.mark.parametrize("action", ["resume", "cancel"])
def test_pause_saves_usage_before_notification(env, prompt, orchestrator, action):
    claude = env.tmp / "bin" / "claude"
    code = claude.read_text().replace(
        '"result": text, "is_error": False',
        '"result": text, "is_error": False, "total_cost_usd": 0.2 if prompt == "approve" else 0.1, '
        '"usage": {"input_tokens": 100, "output_tokens": 10}')
    claude.write_text(code)
    task = submit_as(env, prompt, orchestrator)
    observed = []
    other_engine = Engine(Store(str(env.tmp / "t.db")))

    def notify(current):
        if current.status != "waiting":
            return
        from slcloud import metrics
        observed.append(metrics._prior_usage(env.store, task.id))
        if action == "cancel":
            other_engine.cancel("w1", task.id)
        else:
            env.eng.respond("w1", task.id, "approve")
            resumed = worker.run_task(env.eng.claim(), env.deps)
            assert resumed.status == "done", resumed.error

    env.eng.notify = notify
    result = worker.run_task(task, env.deps)
    assert result.status == "waiting"
    assert len(observed) == 1 and observed[0][0]["process_cost"] == 0.1
    row = env.store.query("SELECT outcome, tokens_in, tokens_out, cost_usd FROM run_metrics WHERE task=?",
                          (task.id,))[0]
    if action == "cancel":
        assert row == {"outcome": "cancelled", "tokens_in": 100, "tokens_out": 10, "cost_usd": 0.1}
    else:
        assert row == {"outcome": "done", "tokens_in": 200, "tokens_out": 20, "cost_usd": 0.2}
    assert len(env.store.query("SELECT id FROM run_usage WHERE task=?", (task.id,))) == (1 if action == "cancel" else 2)


def test_cancel_before_pause_records_usage_once(env, monkeypatch):
    claude = env.tmp / "bin" / "claude"
    claude.write_text(claude.read_text().replace(
        '"result": text, "is_error": False',
        '"result": text, "is_error": False, "total_cost_usd": 0.1, '
        '"usage": {"input_tokens": 100, "output_tokens": 10}'))
    task = submit(env, "plan the thing")
    gate = worker._gate
    other_engine = Engine(Store(str(env.tmp / "t.db")))

    def cancel_at_gate(*args):
        gate(*args)
        other_engine.cancel("w1", task.id)

    monkeypatch.setattr(worker, "_gate", cancel_at_gate)
    assert worker.run_task(task, env.deps).status == "cancelled"
    row = env.store.query("SELECT outcome, tokens_in, tokens_out, cost_usd FROM run_metrics WHERE task=?",
                          (task.id,))[0]
    assert row == {"outcome": "cancelled", "tokens_in": 100, "tokens_out": 10, "cost_usd": 0.1}
    assert not env.store.query("SELECT id FROM run_usage WHERE task=?", (task.id,))


def test_cancel_during_pause_waits_for_usage(env, monkeypatch):
    from slcloud import metrics

    claude = env.tmp / "bin" / "claude"
    claude.write_text(claude.read_text().replace(
        '"result": text, "is_error": False',
        '"result": text, "is_error": False, "total_cost_usd": 0.1, '
        '"usage": {"input_tokens": 100, "output_tokens": 10}'))
    task = submit(env, "plan the thing")
    saving, release, cancelling, cancelled = (threading.Event() for _ in range(4))
    save_usage = metrics.save_usage

    def blocked_save(*args, **kwargs):
        saving.set()
        assert release.wait(10)
        save_usage(*args, **kwargs)

    def cancel():
        cancelling.set()
        other_engine.cancel("w1", task.id)
        cancelled.set()

    monkeypatch.setattr(metrics, "save_usage", blocked_save)
    other_store = Store(str(env.tmp / "t.db"))
    other_engine = Engine(other_store)
    thread = threading.Thread(target=worker.run_task, args=(task, env.deps))
    thread.start()
    try:
        assert saving.wait(10)
        cancel_thread = threading.Thread(target=cancel)
        cancel_thread.start()
        assert cancelling.wait(10)
        assert not cancelled.wait(0.1)
    finally:
        release.set()
        thread.join(20)
    cancel_thread.join(20)
    assert not thread.is_alive() and not cancel_thread.is_alive() and cancelled.is_set()
    row = env.store.query("SELECT outcome, tokens_in, tokens_out, cost_usd FROM run_metrics WHERE task=?",
                          (task.id,))[0]
    assert row == {"outcome": "cancelled", "tokens_in": 100, "tokens_out": 10, "cost_usd": 0.1}
    assert len(env.store.query("SELECT id FROM run_usage WHERE task=?", (task.id,))) == 1


def test_two_runs_one_repo(env):
    a = submit(env, "Fix the login redirect")
    b = submit(env, "Dark mode for settings page")
    out = []
    ths = [threading.Thread(target=lambda t=t: out.append(worker.run_task(t, env.deps)))
           for t in (a, b)]
    [t.start() for t in ths]
    [t.join(60) for t in ths]
    assert sorted(r.status for r in out) == ["done", "done"], [r.error for r in out]
    assert {"superlite/sessions/login-fix", "superlite/sessions/dark-mode"} <= branches(env.origin)


def test_nudge_delivered(env):
    t = submit(env, "wait for it", name="nudge_me")
    box = []
    th = threading.Thread(target=lambda: box.append(worker.run_task(t, env.deps)))
    th.start()
    deadline = time.time() + 20
    while time.time() < deadline and not any(e["kind"] == "tool" for e in env.eng.events(t.id)):
        time.sleep(0.02)
    nid = env.eng.add_nudge(t.id, env.chris, "use v2")
    t0 = time.time()
    while time.time() - t0 < 0.5 and env.eng.pending_nudges(t.id):
        time.sleep(0.01)
    assert not env.eng.pending_nudges(t.id) and time.time() - t0 < 0.5
    th.join(30)
    nudges = [e["data"] for e in env.eng.events(t.id) if e["kind"] == "nudge"]
    assert nudges == [{"by": "chris", "text": "use v2"}]
    row = env.store.query("SELECT status FROM nudges WHERE id=?", (nid,))[0]
    assert row["status"] == "delivered"
    assert box[0].status == "done", box[0].error
    assert any(e["kind"] == "text" and e["data"]["text"] for e in env.eng.events(t.id))


def test_nudge_moves_long_tool_call_to_background(env):
    """Like Claude Code's own mid-turn messages: the long Bash call keeps running in the background, the
    agent reads the nudge at once, and the run ends only after the moved call finishes."""
    env.deps.settings.nudge_background_seconds = 0.2
    t = submit(env, "bgnudge please", name="bg_nudge")
    box = []
    th = threading.Thread(target=lambda: box.append(worker.run_task(t, env.deps)))
    th.start()
    deadline = time.time() + 20
    while time.time() < deadline and not any(e["kind"] == "tool" for e in env.eng.events(t.id)):
        time.sleep(0.02)
    nid = env.eng.add_nudge(t.id, env.chris, "read the logs instead")
    th.join(30)
    assert box[0].status == "done", box[0].error
    row = env.store.query("SELECT status FROM nudges WHERE id=?", (nid,))[0]
    assert row["status"] == "delivered"
    assert ("nudge", "read the logs instead") in texts(env, t.id)
    notices = [x for k, x in texts(env, t.id) if k == "notice"]
    assert any(n.startswith("a nudge moved a ") and n.endswith(" Bash call to the background") for n in notices)
    assert ("result", "tests passed") in texts(env, t.id)


def test_pump_does_not_hold_its_lock_while_handing_over(env):
    """review: Copilot - driver.nudge() can block on a full stdin pipe; the output reader calls
    on_resume() meanwhile, so the pump must not hold the lock on_resume needs."""
    t = submit(env, "x", name="pump_lock")
    nid = env.eng.add_nudge(t.id, env.chris, "big")
    stop, seen = threading.Event(), []

    class Driver:
        on_resume = None

        def nudge(self, text):
            done = threading.Event()
            threading.Thread(target=lambda: (self.on_resume(1), done.set()), daemon=True).start()
            seen.append(done.wait(2))  # the agent read it while nudge() was still "writing"
            stop.set()
            return "queued"

    worker._pump_nudges(t, env.deps, Driver(), stop, [])
    assert seen == [True]
    assert env.store.query("SELECT status FROM nudges WHERE id=?", (nid,))[0]["status"] == "delivered"


def test_unread_nudge_stays_queued(env):
    """`delivered` means the agent read it: a nudge claude never echoed back stays queued."""
    t = submit(env, "slow one", name="slow_unread")
    real = worker.get_driver

    def no_echo(*a, **kw):
        d = real(*a, **kw)
        d.argv = lambda prompt, _f=d.argv: [x for x in _f(prompt) if x != "--replay-user-messages"]
        return d

    worker.get_driver, saved = no_echo, worker.get_driver
    try:
        box = []
        th = threading.Thread(target=lambda: box.append(worker.run_task(t, env.deps)))
        th.start()
        deadline = time.time() + 20
        while time.time() < deadline and not any(e["kind"] == "tool" for e in env.eng.events(t.id)):
            time.sleep(0.02)
        nid = env.eng.add_nudge(t.id, env.chris, "late")
        th.join(30)
    finally:
        worker.get_driver = saved
    assert box[0].status == "done", box[0].error
    assert env.store.query("SELECT status FROM nudges WHERE id=?", (nid,))[0]["status"] == "queued"
    assert ("nudge", "late") not in texts(env, t.id)


def test_driver_fail_watch_only(env, monkeypatch):
    real = worker.get_driver

    def broken(agent, start, session=None, slug=None, workdir="/work"):
        d = real(agent, start, session, slug=slug, workdir=workdir)

        def boom(text):
            raise RuntimeError("no steer")

        d.nudge = boom
        return d

    monkeypatch.setattr(worker, "get_driver", broken)
    t = submit(env, "slow one", name="slow_one")
    nid = env.eng.add_nudge(t.id, env.chris, "x")
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    assert ("notice", "nudges are off") in texts(env, t.id)
    row = env.store.query("SELECT status FROM nudges WHERE id=?", (nid,))[0]
    assert row["status"] == "unsupported"


def test_no_git_in_run_dir(env, monkeypatch):
    real = subprocess.run
    seen = []

    def spy(argv, *a, **kw):
        if argv and argv[0] == "git":
            seen.append(kw.get("cwd"))
        return real(argv, *a, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    run_dir = os.path.join(env.deps.settings.work_dir, t.id)
    assert seen and run_dir not in seen


def test_no_key_fails(env):
    store = env.store
    store.exec("DELETE FROM keys")
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "failed" and r.error == "no key for anthropic"


def test_turn_end_shapes():
    assert worker._turn_end({"kind": "status", "status": "done"}) == "done"
    assert worker._turn_end({"kind": "status", "status": "error"}) == "error"
    assert worker._turn_end({"kind": "done"}) == "done"
    assert worker._turn_end({"kind": "error", "text": "x"}) == "error"
    assert worker._turn_end({"kind": "text"}) is None


def test_loop_once(env):
    assert worker.loop_once(env.deps) is False
    env.eng.submit("w1", env.remote, "Fix the login redirect", "claude", "main", owner=env.chris)
    assert worker.loop_once(env.deps) is True


def test_bad_base_fails_before_git(env):
    env.eng.submit("w1", env.remote, "Fix the login redirect", "claude", "--upload-pack=x", owner=env.chris)
    t = env.eng.claim()
    r = worker.run_task(t, env.deps)
    assert r.status == "failed" and r.error == "invalid base"


def test_commit_skips_secret_files(tmp_path):
    repo = tmp_path / "r"
    git("init", "-q", "-b", "main", str(repo))
    (repo / "sub").mkdir()
    for n in (".env", ".env.local", "sub/.env", "sub/id_rsa", "key.pem", ".npmrc", "ok.txt"):
        (repo / n).write_text("x\n")
    envv = {**os.environ, **worker._GIT_ENV, "SL_MSG": "m"}
    subprocess.run(["sh", "-c", worker._COMMIT], cwd=repo, env=envv, check=True)
    files = set(subprocess.run(["git", "ls-files"], cwd=repo, capture_output=True, text=True).stdout.split())
    assert files == {"ok.txt"}


def _events(env, task_id, kind):
    return [e["data"] for e in env.eng.events(task_id) if e["kind"] == kind]


def test_result_event_on_done_and_waiting(env):
    t = submit(env, "Fix the login redirect")
    assert worker.run_task(t, env.deps).status == "done"
    assert _events(env, t.id, "result") == [{"text": "all done"}]
    kinds = [e["kind"] for e in env.eng.events(t.id)]
    assert kinds.index("result") < len(kinds) - 1 and env.eng.events(t.id)[-1]["data"] == {"to": "done"}
    p = submit(env, "plan the thing")
    assert worker.run_task(p, env.deps).status == "waiting"
    assert _events(env, p.id, "result") == [{"text": "Plan ready. Reply approve to start"}]


def test_rename_event_when_branch_taken(env):
    git("push", "-q", env.origin, "main:refs/heads/superlite/sessions/login-fix", cwd=env.tmp / "seed")
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    new = r.name
    assert _events(env, t.id, "rename") == [
        {"from": "login_fix", "to": new, "why": "branch taken on origin"}]
    assert new != "login_fix"
    assert ("notice", f"renamed login_fix to {new}: branch taken on origin") in texts(env, t.id)


def test_handback_rename_avoids_other_live_run_name(env):
    from slcloud import names
    git("push", "-q", env.origin, "main:refs/heads/superlite/sessions/login-fix", cwd=env.tmp / "seed")
    other = submit(env, "unrelated work", name="login_fix_2")  # claimed: a live run holding the suffix
    assert other.name == "login_fix_2"
    t = submit(env, "Fix the login redirect")
    assert t.name == "login_fix"
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    assert r.name not in {"login_fix", "login_fix_2"}
    assert r.result["branch"] == "superlite/sessions/" + names.slug(r.name)
    assert r.result["branch"] in branches(env.origin)
    assert env.eng._load(other.id).name == "login_fix_2"


def _wait_for(pred, secs=20):
    end = time.time() + secs
    while time.time() < end and not pred():
        time.sleep(0.02)
    return pred()


def test_cancel_stops_run_without_handback(env):
    t = submit(env, "hang forever", name="cancel_me")
    box = []
    th = threading.Thread(target=lambda: box.append(worker.run_task(t, env.deps)))
    th.start()
    assert _wait_for(lambda: any(e["kind"] == "tool" for e in env.eng.events(t.id)))
    env.eng.cancel("w1", t.id)
    t0 = time.time()
    th.join(10)
    assert not th.is_alive() and time.time() - t0 < 5  # agent killed, not left to run 60s
    assert box[0].status == "cancelled"
    assert "superlite/sessions/cancel-me" not in branches(env.origin)
    assert not [b for b in branches(env.origin) if b != "main"]
    evs = env.eng.events(t.id)
    last = max(i for i, e in enumerate(evs) if e["kind"] == "status" and e["data"] == {"to": "cancelled"})
    assert last == len(evs) - 1, [e["kind"] for e in evs[last + 1:]]
    assert not any(e["kind"] in ("handback", "result") for e in evs)
    assert env.eng.get("w1", t.id).status == "cancelled"
    assert worker.loop_once(env.deps) is False  # slot free for the next run


def test_nudge_event_masks_secret(env):
    t = submit(env, "wait for it", name="nudge_me")
    th = threading.Thread(target=lambda: worker.run_task(t, env.deps))
    th.start()
    assert _wait_for(lambda: any(e["kind"] == "tool" for e in env.eng.events(t.id)))
    env.eng.add_nudge(t.id, env.chris, f"use {KEY} now")
    th.join(30)
    got = [e["data"] for e in env.eng.events(t.id) if e["kind"] == "nudge"]
    assert got and got[0]["by"] == "chris" and KEY not in got[0]["text"]


class _TurnProc:
    def __init__(self, gen):
        self.gen = gen
        self.killed = False

    def write(self, text):
        pass

    def lines(self):
        return self.gen()

    def close_stdin(self):
        pass

    def wait(self):
        return None

    def kill(self):
        self.killed = True


def _cursor_nudge_run(env, monkeypatch, stale_snapshot=False):
    """Run a cursor task whose turn 1 gets one nudge queued; a 3rd turn fails the run, loudly."""
    from slcloud.drivers.cursor import CursorDriver

    t = submit(env, "go cursor", name="cur_run")
    box = {"argvs": [], "seen": [], "polls": 0}
    driver = []
    snap_taken, stale = threading.Event(), threading.Event()

    def status(nid):
        return env.store.query("SELECT status FROM nudges WHERE id=?", (nid,))[0]["status"]

    real_pending = env.eng.pending_nudges

    def pending(task_id):
        rows = real_pending(task_id)
        box["polls"] += 1
        if stale_snapshot and rows and stale.is_set() and not snap_taken.is_set():
            # The pump read its snapshot before the resumed turn marked the nudge delivered.
            snap_taken.set()
            _wait_for(lambda: status(box["nid"]) == "delivered")
        return rows

    monkeypatch.setattr(env.eng, "pending_nudges", pending)

    def turn1():
        yield '{"type":"system","session_id":"c_1"}'
        box["nid"] = env.eng.add_nudge(t.id, env.chris, "use v2")
        assert _wait_for(lambda: driver[0].queue)
        base = box["polls"]
        assert _wait_for(lambda: box["polls"] >= base + 3)  # several pump polls while queued
        if stale_snapshot:
            stale.set()
            assert _wait_for(snap_taken.is_set)
        box["seen"].append((status(box["nid"]), list(driver[0].queue)))
        yield '{"type":"result","result":"one","session_id":"c_1"}'

    def turn2():
        box["seen"].append((status(box["nid"]), list(driver[0].queue)))
        if stale_snapshot:  # give the pump's stale poll the chance to land before this turn ends
            base = box["polls"]
            _wait_for(lambda: driver[0].queue or box["polls"] >= base + 3, secs=5)
        yield '{"type":"result","result":"two","session_id":"c_1"}'

    turns = [turn1, turn2]

    def start(argv):
        box["argvs"].append(argv)
        if len(box["argvs"]) > len(turns):
            raise AssertionError(f"unexpected turn {len(box['argvs'])}: nudge re-queued: {argv[-1]!r}")
        return _TurnProc(turns[len(box["argvs"]) - 1])

    def fake_get_driver(agent, _start, session=None, slug=None, workdir="/work"):
        driver.append(CursorDriver(start, session))
        return driver[0]

    monkeypatch.setattr(worker, "get_driver", fake_get_driver)
    r = worker.run_task(t, env.deps)
    return t, r, box, status


def test_cursor_queued_nudge_resumes_through_worker(env, monkeypatch):
    t, r, box, status = _cursor_nudge_run(env, monkeypatch)
    assert r.status == "done", r.error
    assert len(box["argvs"]) == 2 and box["argvs"][1][-1] == "use v2"
    assert box["argvs"][1][box["argvs"][1].index("--resume") + 1] == "c_1"
    assert box["seen"][0] == ("queued", ["use v2"])  # still pending until the resumed turn starts
    assert box["seen"][1] == ("delivered", [])
    assert status(box["nid"]) == "delivered"
    assert ("notice", "nudges are off") not in texts(env, t.id)
    assert ("nudge", "use v2") in texts(env, t.id)
    assert ("result", "two") in texts(env, t.id)


def test_cursor_nudge_not_requeued_after_stale_poll(env, monkeypatch):
    """A pump poll that read the nudge as pending before the resume delivered it must not queue it again."""
    t, r, box, status = _cursor_nudge_run(env, monkeypatch, stale_snapshot=True)
    assert r.status == "done", r.error
    assert len(box["argvs"]) == 2


def test_failed_handshake_kills_sandbox(env, monkeypatch):
    procs = []

    class Boom:
        proc = None
        stopped = False

        def start(self, prompt):
            self.proc = _TurnProc(lambda: iter(()))
            procs.append(self.proc)
            raise RuntimeError("initialize: no response")

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(worker, "get_driver", lambda agent, start, session=None, slug=None, workdir="/work": Boom())
    t = submit(env, "go")
    r = worker.run_task(t, env.deps)
    assert r.status == "failed" and "no response" in r.error
    assert procs[0].killed


def test_process_run_note_names_actual_workdir(env):
    """Regression: the headless note hard-coded /work, but the process runner runs Claude in the run dir."""
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    run_dir = os.path.join(env.deps.settings.work_dir, t.id)
    argv = json.loads(open(env.tmp / "claude.log").readline())
    note = argv[argv.index("--append-system-prompt") + 1]
    assert f"already open in {run_dir} on its branch" in note
    assert "in /work " not in note and "only /work " not in note


def test_sandbox_workdir_per_runner(env):
    from slcloud.sandbox import DockerRunner
    cache = SimpleNamespace(path="/c")
    sb = worker._Sandbox(None, env.deps, "/data/work/t1", cache, {})
    assert sb.workdir == "/data/work/t1"  # process runner
    sb.deps = SimpleNamespace(runner=DockerRunner(), settings=env.deps.settings)
    assert sb.workdir == "/work"


Q = "Which login page: web or mobile?"


def submit_as(env, prompt, orchestrator, name="login_fix"):
    env.eng.submit("w1", env.remote, prompt, "claude", "main", owner=env.chris, name=name,
                   orchestrator=orchestrator)
    return env.eng.claim()


def test_question_waits(env):
    t = submit_as(env, "ask fix the login bug", "human")
    r = worker.run_task(t, env.deps)
    assert (r.status, r.waiting_on) == ("waiting", "question")
    q = [e for e in env.eng.events(t.id) if e["kind"] == "question"]
    assert len(q) == 1 and q[0]["data"] == {"run": "login_fix", "text": Q}
    assert not r.plan


def test_question_ignored_for_ai(env):
    t = submit_as(env, "ask fix the login bug", "ai")
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    assert not [e for e in env.eng.events(t.id) if e["kind"] == "question"]


def test_answer_resumes(env):
    t = submit_as(env, "ask fix the login bug", "human")
    worker.run_task(t, env.deps)
    assert env.eng.respond("w1", t.id, "web").waiting_on is None
    r = worker.run_task(env.eng.claim(), env.deps)
    calls = [json.loads(x) for x in open(env.tmp / "claude.log")]
    assert calls[1][calls[1].index("--resume") + 1] == "s_abc"
    assert "web" in open(os.path.join(env.deps.settings.work_dir, t.id, "out.txt")).read().split()
    assert r.status == "waiting"


def test_plan_sets_waiting_on_plan(env):
    t = submit_as(env, "ask fix the login bug", "human")
    worker.run_task(t, env.deps)
    env.eng.respond("w1", t.id, "web")
    r = worker.run_task(env.eng.claim(), env.deps)
    assert (r.status, r.waiting_on) == ("waiting", "plan") and "Reply approve to start" in r.plan


def test_plan_wins_over_question_marker(env):
    t = submit_as(env, "both x", "human")
    r = worker.run_task(t, env.deps)
    assert (r.status, r.waiting_on) == ("waiting", "plan")
    assert not [e for e in env.eng.events(t.id) if e["kind"] == "question"]


def test_question_text_masks_secret(env):
    from slcloud import mcp_server
    from slcloud.auth import Principal

    t = submit_as(env, f"leakq {KEY}", "human")
    r = worker.run_task(t, env.deps)
    assert r.waiting_on == "question", r.error
    q = [e["data"]["text"] for e in env.eng.events(t.id) if e["kind"] == "question"]
    assert q and KEY not in q[0]
    who = {"p": Principal("w1", "member", env.chris, "chris")}
    tools = mcp_server.tools(env.eng, env.store, env.deps.settings, lambda: who["p"])
    assert tools["get_question"](task_id=t.id) == {"question": q[0]}
    who["p"] = Principal("w1", "member", "someone_else", "other")
    assert tools["get_question"](task_id=t.id) == {"error": "not found"}
    who["p"] = Principal("w1", "member", env.chris, "chris")
    tools["respond"](task_id=t.id, answer="web")
    assert tools["get_question"](task_id=t.id) == {"question": None}
