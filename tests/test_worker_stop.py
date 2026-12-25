"""Stopping the worker: record every live run as failed, then kill its agent; start nothing new."""
import os
import shutil
import signal
import sqlite3
import threading
import time

import pytest

from slcloud import files, filestore, gitops, metrics, previews, repocache, sandbox, supervisor, worker
from slcloud.drivers import claude
from slcloud.engine import Engine
from test_worker import branches, env, git, submit  # noqa: F401 - the fixture and helpers of the worker tests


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


def another_worker(env, wid="w-other"):
    eng = Engine(env.store)
    eng.worker_id = wid
    return eng


def nudged_and_claimed_again(env, tid):
    """The run ends, is nudged and another worker takes it up."""
    if row(env, tid)["status"] == "running":
        env.eng.transition(tid, "failed", error="boom")
    env.eng.reopen(tid, env.chris, "again")
    assert another_worker(env).claim().id == tid


def test_stop_leaves_an_attempt_claimed_after_its_check(env, runs, monkeypatch):
    t, th = runs("hang", "red")
    agent_running(env, t)
    box = env.deps.attempts[t.id][1]
    real, main, moved = worker._cancelled, threading.current_thread(), []

    def cancelled(task, deps):  # stop_attempts is on its way to the write
        if threading.current_thread() is main and not moved:
            moved.append(True)
            nudged_and_claimed_again(env, t.id)
        return real(task, deps)

    monkeypatch.setattr(worker, "_cancelled", cancelled)
    try:
        assert worker.stop_attempts(env.deps) == []
        got = row(env, t.id)
        assert moved and (got["status"], got["error"], got["session"]) == ("running", None, "s_abc")
        assert env.store.query("SELECT 1 FROM run_usage WHERE task=?", (t.id,)) == []
    finally:
        box["kill"]()  # not the stop's to kill any more
    join(th)


@pytest.mark.parametrize("wid", ["w-other", None])  # another worker, or this one again
def test_stop_leaves_the_resumed_attempt_of_a_paused_run(env, runs, wid):
    paused, release = threading.Event(), threading.Event()

    def notify(task):
        if task.status == "waiting":
            paused.set()
            assert release.wait(30)

    env.eng.notify = notify
    t, th = runs("plan the thing", "red")
    assert paused.wait(30)  # the attempt that paused is still listed
    env.eng.respond("w1", t.id, "approve")  # no new reopen generation
    assert another_worker(env, wid).claim().id == t.id
    try:
        assert worker.stop_attempts(env.deps) == []
        assert (row(env, t.id)["status"], row(env, t.id)["error"]) == ("running", None)
    finally:
        release.set()
    join(th)


@pytest.fixture
def handed(monkeypatch):
    """Every pull request hand off."""
    calls = []
    monkeypatch.setattr(worker, "_hand_off", lambda *a: calls.append(a) or [])
    return calls


def cache_of(env, t):
    return repocache.cache_for(env.deps.settings.data_dir, t.ws, t.repo)


@pytest.mark.parametrize("how", ["stopped", "claimed-again"])
def test_attempt_over_while_it_waits_for_the_cache_writes_nothing(env, runs, handed, monkeypatch, how):
    entered, release, waiting = threading.Event(), threading.Event(), threading.Event()
    real_keep, real_lock = worker._keep_final, repocache.RepoCache.lock

    def keep_final(*a):
        entered.set()
        assert release.wait(30)
        return real_keep(*a)

    def lock(self):
        if release.is_set() and threading.current_thread() is not threading.main_thread():
            waiting.set()
        return real_lock(self)

    monkeypatch.setattr(worker, "_keep_final", keep_final)
    monkeypatch.setattr(repocache.RepoCache, "lock", lock)
    t, th = runs("Fix it", "red")
    assert entered.wait(30)
    cache = cache_of(env, t)
    with cache.lock():
        release.set()
        assert waiting.wait(30)
        assert worker.stop_attempts(env.deps) == ["red"]
        if how == "claimed-again":
            nudged_and_claimed_again(env, t.id)
        before = row(env, t.id), env.eng.events(t.id)
    join(th)
    assert handed == []
    assert filestore.get(env.store, t.id) is None and not files._has(cache, files.final_ref(t.id))
    assert (row(env, t.id), env.eng.events(t.id)) == before


def test_attempt_over_before_the_pull_request_opens_none(env, handed, monkeypatch):
    t = submit(env, "Fix it", name="red")
    real = worker._keep_final

    def keep_final(*a):
        real(*a)
        worker.stop_attempts(env.deps)

    monkeypatch.setattr(worker, "_keep_final", keep_final)
    r = worker.run_task(t, env.deps)
    assert (r.status, r.error, handed) == ("failed", worker.STOPPED, [])


@pytest.mark.parametrize("at", ["commit", "push"])
def test_attempt_claimed_again_during_the_hand_back_never_pushes(env, handed, monkeypatch, at):
    t = submit(env, "Fix it", name="red")
    hand_back, fetch_from = gitops.safe_hand_back, repocache.RepoCache.fetch_from

    def safe_hand_back(*a, **kw):  # before the commit
        nudged_and_claimed_again(env, t.id)
        return hand_back(*a, **kw)

    def fetched(self, src, branch, into):  # committed, not pushed yet
        sha = fetch_from(self, src, branch, into)
        if into.startswith("refs/runs/"):
            nudged_and_claimed_again(env, t.id)
        return sha

    if at == "commit":
        monkeypatch.setattr(gitops, "safe_hand_back", safe_hand_back)
    else:
        monkeypatch.setattr(repocache.RepoCache, "fetch_from", fetched)
    r = worker.run_task(t, env.deps)
    assert (r.status, r.error, handed) == ("running", None, [])
    assert "superlite/sessions/red" not in branches(env.origin)
    assert filestore.get(env.store, t.id) is None
    assert "handback" not in kinds(env, t.id)


def test_stale_git_locks_go_before_a_kept_checkout_is_resumed(env, runs):
    t, th = runs("hang", "red")
    agent_running(env, t)
    assert worker.stop_attempts(env.deps) == ["red"]
    join(th)
    git_dir = os.path.join(env.deps.settings.work_dir, t.id, ".git")
    target, elsewhere = env.tmp / "outside", env.tmp / "elsewhere"
    target.write_text("keep")
    elsewhere.mkdir()
    (elsewhere / "theirs.lock").write_text("keep")
    refs = os.path.join(git_dir, "refs", "heads", "superlite", "sessions")
    locks = [os.path.join(git_dir, n) for n in ("index.lock", "HEAD.lock", "config.lock", "packed-refs.lock")]
    for p in locks:
        open(p, "w").close()
    locks.append(os.path.join(refs, "red.lock"))
    os.symlink(target, locks[-1])
    os.symlink(elsewhere, os.path.join(git_dir, "refs", "linked"))
    nudge_and_run(env, t)
    assert not any(map(os.path.lexists, locks))
    assert target.read_text() == "keep" and (elsewhere / "theirs.lock").read_text() == "keep"


@pytest.mark.parametrize("how", ["link", "file", "linked-refs"])
def test_git_locks_are_never_removed_through_a_link(tmp_path, how):
    real, run = tmp_path / "real", tmp_path / "run"
    (real / "refs").mkdir(parents=True)
    for p in (real / "index.lock", real / "refs" / "x.lock"):
        p.write_text("keep")
    run.mkdir()
    if how == "link":
        os.symlink(real, run / ".git")
    elif how == "file":
        (run / ".git").write_text(f"gitdir: {real}\n")
    else:
        (run / ".git").mkdir()
        os.symlink(real / "refs", run / ".git" / "refs")
    worker._remove_git_locks(str(run))
    assert (real / "index.lock").exists() and (real / "refs" / "x.lock").exists()


def test_a_stopped_run_is_kept_12_hours_with_retention_off(env, runs):
    t, th = runs("hang", "red")
    env.deps.settings.retain_hours = 0
    agent_running(env, t)
    assert worker.stop_attempts(env.deps) == ["red"]
    join(th)
    run_dir = os.path.join(env.deps.settings.work_dir, t.id)
    now = [time.time()]
    env.deps.clock = lambda: now[0]
    for hours, there in ((11.9, True), (12.1, False)):
        now[0] = time.time() + hours * 3600
        env.deps.last_cleanup = None
        worker.upkeep(env.deps)
        assert os.path.isdir(run_dir) is there, hours


@pytest.mark.parametrize("arrives", ["already", "as-the-attempt-fails"])
def test_a_failure_after_a_stop_signal_is_the_stops_to_record(env, monkeypatch, arrives):
    """A terminal's Ctrl-C kills host git before the main thread closes the gate."""
    t = submit(env, "Fix it", name="red")
    signals, held, got = [], threading.Event(), []
    th = threading.Thread(target=lambda: got.append(worker.run_task(t, env.deps)), daemon=True)

    class Gate(threading.Event):
        def wait(self, timeout=None):
            if threading.current_thread() is th:
                if signals and timeout > 1:  # the attempt leaves the record to the stop
                    held.set()
                signals.append(2)  # the handler runs a moment after the child died
            return super().wait(timeout)

    def light_clone(self, *a, **kw):
        if arrives == "already":
            signals.append(2)
        raise RuntimeError("git clone failed: killed")

    monkeypatch.setattr(repocache.RepoCache, "light_clone", light_clone)
    env.deps.signalled, env.deps.closed = lambda: bool(signals), Gate()
    th.start()
    wait_for(lambda: held.is_set() or not th.is_alive())
    assert held.is_set() and row(env, t.id)["status"] == "running"  # nothing of its own written
    assert worker.stop_attempts(env.deps) == ["red"]
    join(th)
    assert (row(env, t.id)["status"], row(env, t.id)["error"]) == ("failed", worker.STOPPED)


def taken_on_origin(env):
    """Someone else's branch of the run's name, so that its hand back renames."""
    seed = env.tmp / "seed"
    (seed / "theirs.txt").write_text("theirs\n")
    git("add", "-A", cwd=seed)
    git("commit", "-q", "-m", "theirs", cwd=seed)
    git("push", "-q", env.origin, "HEAD:refs/heads/superlite/sessions/red", cwd=seed)


def assert_handed_back_renamed(env, t, r):
    assert (r.name, r.result["branch"], r.result["pushed"]) == ("red_2", "superlite/sessions/red-2", True)
    assert "superlite/sessions/red-2" in branches(env.origin)
    assert not os.path.exists(os.path.join(env.deps.settings.data_dir, "gitstate", t.id, "renaming"))


def test_stop_during_the_branch_rename_is_finished_by_the_nudge(env, runs):
    taken_on_origin(env)
    with pytest.MonkeyPatch.context() as block:  # not `monkeypatch`: undoing that drops env's fakes
        renaming, release, real = threading.Event(), threading.Event(), worker._Sandbox.sh

        def sh(self, command, extra=None):
            if "rename" in command:
                renaming.set()
                assert release.wait(30)
            return real(self, command, extra)

        block.setattr(worker._Sandbox, "sh", sh)
        t, th = runs("Fix it", "red")
        assert renaming.wait(30)
        worker.stop_attempts(env.deps)
        release.set()
        join(th)
    assert row(env, t.id)["name"] == "red_2"  # the database is ahead of the checkout
    assert_handed_back_renamed(env, t, nudge_and_run(env, t))


class Killed(BaseException):
    """The worker dies here: nothing of the attempt runs any more."""


@pytest.mark.parametrize("at", ["before the database", "before the branch", "before the record goes"])
def test_crash_during_the_branch_rename_is_recovered(env, at):
    env.deps.settings.retain_hours = 12
    taken_on_origin(env)
    t = submit(env, "Fix it", name="red")
    with pytest.MonkeyPatch.context() as block:
        def die(*a, **kw):
            env.deps.closed.set()  # a dead worker's finalizer writes nothing
            raise Killed

        real = worker._Sandbox.sh
        if at == "before the database":
            block.setattr(Engine, "rename", die)
        elif at == "before the branch":
            block.setattr(worker._Sandbox, "sh",
                          lambda self, c, e=None: die() if "rename" in c else real(self, c, e))
        else:
            block.setattr(worker, "_drop_renaming", die, raising=False)
        with pytest.raises(Killed):
            worker.run_task(t, env.deps)
    env.deps.closed.clear()
    assert env.eng.recover(t.id, None, None) == "queued"
    r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", r.error
    assert_handed_back_renamed(env, t, r)


def test_run_claimed_after_stop_has_one_metrics_row(env):
    assert worker.stop_attempts(env.deps) == []
    t = submit(env, "Fix it")
    recorded, real = [], metrics.record_run
    with pytest.MonkeyPatch.context() as spy:
        spy.setattr(metrics, "record_run", lambda store, tid, *a: recorded.append(tid) or real(store, tid, *a))
        worker.run_task(t, env.deps)
    assert recorded == [t.id]
    assert len(env.store.query("SELECT * FROM run_metrics WHERE task=?", (t.id,))) == 1


# Refuses as `superlite-cli session rename` does: a name whose remote-tracking ref the checkout has, and
# a slug its registry (kept in .git here) does not list.
STRICT_CLI = '''\
import subprocess, sys
a = sys.argv[1:]
def g(*x): subprocess.run(["git", *x], check=True)
def refuse(why): sys.exit(f"session: rename refused: {why}")
slug = a[a.index("--slug") + 1]
if a[1] == "create":
    g("checkout", "-q", "-b", "superlite/sessions/" + slug)
    open(".git/registry", "w").write(slug)
elif a[1] == "rename":
    to = a[a.index("--to") + 1]
    if open(".git/registry").read() != slug:
        refuse(f"no session {slug}")
    if not subprocess.run(["git", "rev-parse", "-q", "--verify",
                           "refs/remotes/origin/superlite/sessions/" + to]).returncode:
        refuse(f"{to} is taken")
    g("branch", "-m", "superlite/sessions/" + slug, "superlite/sessions/" + to)
    open(".git/registry", "w").write(to)
'''


@pytest.fixture
def strict(env):
    env.deps.settings.retain_hours = 12
    (env.tmp / "fakecli.py").write_text(STRICT_CLI)
    taken_on_origin(env)
    return env


def before_the_hand_back(block, act):
    real = gitops.safe_hand_back

    def hand_back(cache, run_dir, *a, **kw):
        act(run_dir)
        return real(cache, run_dir, *a, **kw)

    block.setattr(gitops, "safe_hand_back", hand_back)


def nudged(env, t):
    env.eng.reopen(t.id, env.chris, "more")
    r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", r.error
    return r


def assert_no_record(env, t):
    assert not os.path.exists(os.path.join(env.deps.settings.data_dir, "gitstate", t.id, "renaming"))


def test_a_name_the_cli_calls_taken_is_still_handed_back(strict):
    env = strict
    git("push", "-q", env.origin, "HEAD:refs/heads/superlite/sessions/red-2", cwd=env.tmp / "seed")
    t = submit(env, "Fix it", name="red")
    with pytest.MonkeyPatch.context() as block:  # deleted on origin after the clone: a stale tracking ref
        before_the_hand_back(block, lambda _: git("push", "-q", env.origin, ":refs/heads/superlite/sessions/red-2",
                                                  cwd=env.tmp / "seed"))
        r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    assert_handed_back_renamed(env, t, r)
    assert_handed_back_renamed(env, t, nudged(env, t))


@pytest.mark.parametrize("taken_meanwhile", [False, True])
def test_a_cli_killed_before_its_registry_write(strict, taken_meanwhile):
    env = strict
    t = submit(env, "Fix it", name="red")
    with pytest.MonkeyPatch.context() as block:
        real = worker._Sandbox.sh

        def sh(self, command, extra=None):
            if "rename" in command:
                git("branch", "-m", "superlite/sessions/red", "superlite/sessions/red-2", cwd=self.run_dir)
                env.deps.closed.set()
                raise Killed
            return real(self, command, extra)

        block.setattr(worker._Sandbox, "sh", sh)
        with pytest.raises(Killed):
            worker.run_task(t, env.deps)
    env.deps.closed.clear()
    if taken_meanwhile:  # a second rename, which the CLI's registry knows nothing about
        git("push", "-q", env.origin, "HEAD:refs/heads/superlite/sessions/red-2", cwd=env.tmp / "seed")
    assert env.eng.recover(t.id, None, None) == "queued"
    r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", r.error
    name = "red-3" if taken_meanwhile else "red-2"
    assert (r.result["branch"], r.result["pushed"]) == (f"superlite/sessions/{name}", True)
    assert_no_record(env, t)
    assert nudged(env, t).result["pushed"]


def test_a_rename_that_cannot_work_keeps_the_old_name(strict):
    env = strict
    t = submit(env, "Fix it", name="red")
    with pytest.MonkeyPatch.context() as block:  # a branch of the new name: neither CLI nor git renames
        before_the_hand_back(block, lambda d: git("branch", "-f", "superlite/sessions/red-2", "origin/main", cwd=d))
        r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    assert (r.name, r.result["branch"], r.result["pushed"]) == ("red", "superlite/sessions/red", False)
    assert_no_record(env, t)
    assert nudged(env, t).name == "red"


def test_a_resume_that_cannot_finish_the_rename_goes_on(env):
    env.deps.settings.retain_hours = 12
    taken_on_origin(env)
    t = submit(env, "Fix it", name="red")
    with pytest.MonkeyPatch.context() as block:
        real = worker._Sandbox.sh

        def broken(self, command, extra=None):
            if "rename" in command or command[:2] == ["git", "branch"]:
                raise RuntimeError("no")
            return real(self, command, extra)

        def die(self, command, extra=None):
            if "rename" in command:
                env.deps.closed.set()
                raise Killed
            return real(self, command, extra)

        block.setattr(worker._Sandbox, "sh", die)
        with pytest.raises(Killed):
            worker.run_task(t, env.deps)
        env.deps.closed.clear()
        assert env.eng.recover(t.id, None, None) == "queued"
        block.setattr(worker._Sandbox, "sh", broken)
        r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", r.error
    assert (r.name, r.result["branch"]) == ("red", "superlite/sessions/red")
    assert_no_record(env, t)


def names_sandboxes(env, monkeypatch):
    """The process runner, naming each sandbox before it starts it, as the container runners do."""
    real = env.deps.runner.start

    def start(job, *a, on_name=None, **kw):
        if on_name:
            on_name("slcloud-test")
        return real(job, *a, **kw)

    monkeypatch.setattr(env.deps.runner, "start", start)


def sandbox_rows(env):
    return env.store.query("SELECT * FROM sandboxes")


def test_a_slow_registration_holds_up_no_launch_and_no_stop(env, runs, monkeypatch):
    names_sandboxes(env, monkeypatch)
    registering, release, real = threading.Event(), threading.Event(), previews.record_sandbox
    busy = []

    def record_sandbox(*a, **kw):
        if not busy:  # the try under the gate, which does not wait
            busy.append(True)
            raise sqlite3.OperationalError("database is locked")
        registering.set()  # now waiting for the database's write lock
        assert release.wait(30)
        return real(*a, **kw)

    monkeypatch.setattr(previews, "record_sandbox", record_sandbox)
    t, th = runs("hang", "red")
    assert registering.wait(30)
    try:
        assert env.deps.gate.acquire(timeout=5), "the registration holds the gate"
        env.deps.gate.release()
        assert worker.stop_attempts(env.deps) == ["red"]
        wait_for(lambda: not env.deps.runner.labelled(), 10)  # the stop killed it all the same
    finally:
        release.set()
    join(th)
    assert sandbox_rows(env) == []  # registered too late: no row


def test_a_sandbox_is_registered_while_its_agent_runs(env, runs, monkeypatch):
    names_sandboxes(env, monkeypatch)
    t, th = runs("hang", "red")
    agent_running(env, t)
    assert [(r["task"], r["container"]) for r in sandbox_rows(env)] == [(t.id, "slcloud-test")]


def test_a_failed_registration_does_not_fail_the_run(env, monkeypatch):
    names_sandboxes(env, monkeypatch)

    def record_sandbox(*a, **kw):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(previews, "record_sandbox", record_sandbox)
    r = worker.run_task(submit(env, "Fix it"), env.deps)
    assert r.status == "done", r.error
    assert sandbox_rows(env) == []


def test_a_busy_database_does_not_hold_the_start_gate(env, runs, monkeypatch):
    launching, real = threading.Event(), env.deps.runner.start
    other = sqlite3.connect(env.store.path, check_same_thread=False)

    def start(job, *a, on_name=None, **kw):
        if on_name:
            other.execute("BEGIN IMMEDIATE")  # another process writes as the sandbox starts
            launching.set()
            on_name("slcloud-test")
        return real(job, *a, **kw)

    monkeypatch.setattr(env.deps.runner, "start", start)
    t, th = runs("hang", "red")
    assert launching.wait(30)
    try:
        assert env.deps.gate.acquire(timeout=5), "the registration holds the gate"
        env.deps.gate.release()
    finally:
        other.rollback()
    agent_running(env, t)
    wait_for(lambda: [r["container"] for r in sandbox_rows(env)] == ["slcloud-test"])  # recorded late


FAKE_GIT = """#!/bin/sh
# Slow for the armed subcommand only: it leaves a child, as git does, and waits.
if [ -f "{arm}" ]; then
  case " $* " in
    *" $(cat "{arm}") "*)
      for last; do :; done
      case " $* " in *" clone "*) mkdir -p "$last/.git";; esac
      sleep 300 &
      echo "$$ $!" > "{pids}.tmp"
      mv "{pids}.tmp" "{pids}"
      wait
      exit 1;;
  esac
fi
exec "{git}" "$@"
"""


@pytest.fixture
def slow_git(env):
    """A git on PATH that hangs, with a child, in the subcommand written to `arm`."""
    arm, pids = env.tmp / "arm", env.tmp / "pids"
    fake = env.tmp / "bin" / "git"
    fake.write_text(FAKE_GIT.format(arm=arm, pids=pids, git=shutil.which("git")))
    fake.chmod(0o755)

    class Slow:
        def arm(self, sub):
            arm.write_text(sub)

        def disarm(self):
            arm.unlink()

        def hanging(self):
            return pids.exists()

        def pids(self):
            return [int(p) for p in pids.read_text().split()]

    yield Slow()
    if pids.exists():  # only what this test started, and only if the stop left it
        for pid in [int(p) for p in pids.read_text().split()]:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def dead(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def serve_until_git_hangs(env, slow_git):
    end = time.monotonic() + 60

    def stop():
        assert time.monotonic() < end, "git never hung"
        return slow_git.hanging()

    supervisor.serve(env.deps, 0.05, stop)


def test_stop_ends_the_host_git_of_a_run(env, slow_git):
    env.deps.settings.retain_hours = 12
    slow_git.arm("clone")
    env.eng.submit("w1", env.remote, "Fix it", "claude", "main", owner=env.chris, name="red")
    tid = env.store.query("SELECT id FROM tasks")[0]["id"]
    serve_until_git_hangs(env, slow_git)
    assert [dead(p) for p in slow_git.pids()] == [True, True]
    assert (row(env, tid)["status"], row(env, tid)["error"]) == ("failed", worker.STOPPED)
    assert os.path.exists(worker._cloning_path(env.deps, tid))  # the half clone is known as one
    slow_git.disarm()
    env.deps.closed = threading.Event()  # the next worker
    env.eng.reopen(tid, env.chris, "go on")
    r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", r.error


@pytest.mark.parametrize("sub", ["fetch", "push"])
def test_stop_ends_the_host_git_of_publishing(env, slow_git, sub):
    env.deps.settings.retain_hours = 12
    t = submit(env, "plan it", name="red")
    env.store.exec("UPDATE tasks SET status='waiting', waiting_on='plan' WHERE id=?", (t.id,))
    cache = cache_of(env, t)
    cache.fetch()
    run_dir = os.path.join(env.deps.settings.work_dir, t.id)
    git("clone", "-q", env.origin, run_dir)
    git("checkout", "-q", "-b", "superlite/sessions/red", cwd=run_dir)
    sha = cache.fetch_from(run_dir, "superlite/sessions/red", into=files.gate_ref(t.id))
    filestore.set_gate_sha(env.store, t.id, sha, [])
    if sub == "fetch":  # no sha recorded: publishing fetches it from the checkout
        env.store.exec("UPDATE task_files SET sha=NULL WHERE task_id=?", (t.id,))
    assert filestore.request_publish(env.store, t.id) == "pending"
    slow_git.arm(sub)
    serve_until_git_hangs(env, slow_git)
    assert [dead(p) for p in slow_git.pids()] == [True, True]
    got = filestore.get(env.store, t.id)
    assert (got["state"], got["bundle"]) == ("pending", "")  # left for the next worker, no fallback
