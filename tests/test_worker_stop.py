"""Stopping the worker: record every live run as failed, then kill its agent; start nothing new."""
import os
import threading
import time

import pytest

from slcloud import gitops, repocache, sandbox, worker
from slcloud.drivers import claude
from test_worker import env, submit  # noqa: F401 - the fixture and helpers of the worker tests


def wait_for(pred, secs=30):
    end = time.monotonic() + secs
    while not pred():
        assert time.monotonic() < end, "condition not met in time"
        time.sleep(0.02)


def row(env, tid):
    return env.store.query("SELECT * FROM tasks WHERE id=?", (tid,))[0]


def kinds(env, tid):
    return [e["kind"] for e in env.eng.events(tid)]


@pytest.fixture
def runs(env):
    """Start runs on their own threads; anything still going is stopped at teardown."""
    env.deps.settings.retain_hours = 12
    threads = []

    def start(prompt, name):
        t = submit(env, prompt, name=name)
        box = []
        th = threading.Thread(target=lambda: box.append(worker.run_task(t, env.deps)), daemon=True)
        th.start()
        threads.append(th)
        return t, th

    yield start
    if any(th.is_alive() for th in threads):
        worker.stop_attempts(env.deps)
    for th in threads:
        th.join(30)


@pytest.fixture
def jobs(env, monkeypatch):
    """Every job handed to the runner."""
    seen, real = [], env.deps.runner.start

    def start(job, *a, **kw):
        seen.append(job)
        return real(job, *a, **kw)

    monkeypatch.setattr(env.deps.runner, "start", start)
    return seen


def agent_running(env, t):
    wait_for(lambda: "tool" in kinds(env, t.id))


def join(th):
    th.join(30)
    assert not th.is_alive()


def test_all_recorded_before_any_kill(env, runs, monkeypatch):
    a, ta = runs("hang one", "red")
    b, tb = runs("hang two", "blue")
    agent_running(env, a)
    agent_running(env, b)
    at_kill, real = [], sandbox.Proc.kill

    def kill(self):
        at_kill.append([row(env, x.id)["status"] for x in (a, b)])
        real(self)

    monkeypatch.setattr(sandbox.Proc, "kill", kill)
    assert worker.stop_attempts(env.deps) == ["red", "blue"]
    assert at_kill and all(s == ["failed", "failed"] for s in at_kill)
    join(ta)
    join(tb)
    assert [row(env, x.id)["error"] for x in (a, b)] == [worker.STOPPED] * 2
    assert worker.STOPPED == "the worker was stopped; nudge this run to continue"


def test_no_agent_starts_after_stop(env, runs, jobs, monkeypatch):
    cloning, release = threading.Event(), threading.Event()
    real = repocache.RepoCache.light_clone

    def light_clone(self, *a, **kw):
        cloning.set()
        assert release.wait(30)
        return real(self, *a, **kw)

    monkeypatch.setattr(repocache.RepoCache, "light_clone", light_clone)
    t, th = runs("Fix it", "red")
    assert cloning.wait(30)
    assert worker.stop_attempts(env.deps) == ["red"]
    seen = env.eng.events(t.id)
    release.set()
    join(th)
    assert jobs == []
    assert env.eng.events(t.id) == seen
    assert (row(env, t.id)["status"], row(env, t.id)["error"]) == ("failed", worker.STOPPED)


def test_run_claimed_after_stop_starts_nothing(env, jobs):
    assert worker.stop_attempts(env.deps) == []
    t = submit(env, "Fix it")
    r = worker.run_task(t, env.deps)
    assert (r.status, r.error, jobs) == ("failed", worker.STOPPED, [])


def test_session_saved_as_soon_as_reported(env, runs):
    t, th = runs("hang", "red")
    wait_for(lambda: row(env, t.id)["session"] == "s_abc")
    assert row(env, t.id)["status"] == "running"


def test_session_save_error_does_not_fail_the_run(env, monkeypatch):
    real = env.store.exec

    def exec_(sql, args=()):
        if sql.startswith("UPDATE tasks SET session=?"):
            raise OSError("disk")
        return real(sql, args)

    monkeypatch.setattr(env.store, "exec", exec_)
    r = worker.run_task(submit(env, "Fix it"), env.deps)
    assert r.status == "done", r.error


def block_hand_back(monkeypatch):
    """Hold a run between its hand back and the `done` write."""
    handing, release = threading.Event(), threading.Event()
    real = gitops.safe_hand_back

    def safe_hand_back(*a, **kw):
        hb = real(*a, **kw)
        handing.set()
        assert release.wait(30)
        return hb

    monkeypatch.setattr(gitops, "safe_hand_back", safe_hand_back)
    return handing, release


def test_stop_keeps_session_usage_and_checkout(env, runs, monkeypatch):
    claude = env.tmp / "bin" / "claude"
    claude.write_text(claude.read_text().replace(
        '"result": text, "is_error": False', '"result": text, "is_error": False, "total_cost_usd": 0.5'))
    handing, release = block_hand_back(monkeypatch)
    t, th = runs("Fix it", "red")
    assert handing.wait(30)
    assert worker.stop_attempts(env.deps) == ["red"]
    seen = env.eng.events(t.id)
    release.set()
    join(th)
    got = row(env, t.id)
    assert (got["status"], got["error"], got["session"]) == ("failed", worker.STOPPED, "s_abc")
    assert got["retain_until"]
    assert os.path.isdir(os.path.join(env.deps.settings.work_dir, t.id, ".git"))
    assert len(env.store.query("SELECT 1 FROM run_usage WHERE task=?", (t.id,))) == 1
    assert env.eng.events(t.id) == seen  # no handback or result after the record


def test_stop_during_hand_back_leaves_done_alone(env, runs):
    done, release = threading.Event(), threading.Event()

    def notify(task):
        if task.status == "done":
            done.set()
            assert release.wait(30)

    env.eng.notify = notify
    t, th = runs("Fix it", "red")
    assert done.wait(30)
    assert worker.stop_attempts(env.deps) == []
    release.set()
    join(th)
    assert (row(env, t.id)["status"], row(env, t.id)["error"]) == ("done", None)
    assert os.path.isdir(os.path.join(env.deps.settings.work_dir, t.id))  # retained as usual


def test_cancelled_run_stays_cancelled(env, runs):
    env.deps.poll = 20  # neither watcher sees the cancel before the stop does
    t, th = runs("hang", "red")
    agent_running(env, t)
    env.eng.cancel("w1", t.id)
    assert worker.stop_attempts(env.deps) == []
    join(th)
    assert (row(env, t.id)["status"], row(env, t.id)["error"]) == ("cancelled", None)


@pytest.mark.parametrize("wid", ["", "w-1"])
def test_every_job_is_labelled(env, jobs, wid):
    env.deps.worker_id = wid
    t = submit(env, "Fix it")
    assert worker.run_task(t, env.deps).status == "done"
    want = {"slcloud.run": t.id, **({"slcloud.worker": wid} if wid else {})}
    assert len(jobs) > 1 and all(j.labels == want for j in jobs)


def test_an_old_attempt_ending_leaves_the_new_one_stoppable(env, runs):
    done, release = threading.Event(), threading.Event()

    def notify(task):
        if task.status == "done" and not done.is_set():
            done.set()
            assert release.wait(30)

    env.eng.notify = notify
    t, old = runs("Fix it", "red")
    assert done.wait(30)
    env.eng.reopen(t.id, env.chris, "hang")
    again = env.eng.claim()
    seen = len(env.eng.events(t.id))
    env.deps.poll = 0.1
    claude = env.tmp / "bin" / "claude"
    claude.write_text(claude.read_text().replace('prompt.startswith("hang")', '"hang" in prompt'))
    new = threading.Thread(target=lambda: worker.run_task(again, env.deps), daemon=True)
    new.start()
    wait_for(lambda: "tool" in kinds(env, t.id)[seen:])
    release.set()
    join(old)
    assert worker.stop_attempts(env.deps) == ["red"]
    join(new)
    assert (row(env, t.id)["status"], row(env, t.id)["error"]) == ("failed", worker.STOPPED)


def nudge_and_run(env, t, text="more"):
    """Nudge a stopped run and run it on a restarted worker."""
    env.deps.closed.clear()
    env.eng.reopen(t.id, env.chris, text)
    r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", r.error
    return r


def test_stop_before_first_line_keeps_the_resumed_session(env, runs, monkeypatch):
    env.deps.settings.retain_hours = 12
    t = submit(env, "Fix it", name="red")
    assert worker.run_task(t, env.deps).status == "done"
    env.eng.reopen(t.id, env.chris, "more")
    again = env.eng.claim()
    launched, release = threading.Event(), threading.Event()
    real = claude.ClaudeDriver.start

    def start(self, prompt):
        real(self, prompt)
        launched.set()
        assert release.wait(30)

    monkeypatch.setattr(claude.ClaudeDriver, "start", start)
    th = threading.Thread(target=lambda: worker.run_task(again, env.deps), daemon=True)
    th.start()
    assert launched.wait(30)
    assert worker.stop_attempts(env.deps) == ["red"]
    release.set()
    join(th)
    assert row(env, t.id)["session"] == "s_abc"
    monkeypatch.setattr(claude.ClaudeDriver, "start", real)
    nudge_and_run(env, t)
    assert "--resume" in (env.tmp / "claude.log").read_text().splitlines()[-1]


def test_a_command_is_killable_as_soon_as_the_gate_is_free(env, monkeypatch):
    """A stop takes the gate and then kills: a command launched before it must already be listed."""
    live, unlisted, boxes = [], [], []
    real_start, real_init = env.deps.runner.start, worker._Sandbox.__init__

    def init(self, *a, **kw):
        real_init(self, *a, **kw)
        boxes.append(self)

    def start(job, *a, **kw):
        p = real_start(job, *a, **kw)
        if "session" in job.command:  # an sh command, not the agent
            live.append(p)
        return p

    class Gate:
        lock = threading.Lock()

        def __enter__(self):
            self.lock.acquire()

        def __exit__(self, *exc):
            if live:
                p = live.pop()
                unlisted.append(all(p not in b.procs for b in boxes))
            self.lock.release()

    monkeypatch.setattr(worker._Sandbox, "__init__", init)
    monkeypatch.setattr(env.deps.runner, "start", start)
    env.deps.gate = Gate()
    assert worker.run_task(submit(env, "Fix it"), env.deps).status == "done"
    assert unlisted and not any(unlisted)


def test_branch_pushed_before_the_stop_stays_the_runs_own(env, runs):
    with pytest.MonkeyPatch.context() as block:  # not `monkeypatch`: undoing that drops env's fakes
        handing, release = block_hand_back(block)
        t, th = runs("Fix it", "red")
        assert handing.wait(30)
        worker.stop_attempts(env.deps)
        release.set()
        join(th)
    r = nudge_and_run(env, t)
    assert (r.name, r.result["branch"], r.result["pushed"]) == ("red", "superlite/sessions/red", True)
