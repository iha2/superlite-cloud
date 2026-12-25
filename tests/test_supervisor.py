"""supervisor.serve: claim while a slot is free, one thread per run, stop cleanly.

The other tasks' modules are faked; SUPERLITE_REAL=1 runs the same tests against the real ones."""
import os
import signal
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from slcloud import capacity, ownership, pool, recovery, supervisor, worker
from slcloud.engine import Engine
from slcloud.errors import BadTransition
from slcloud.store import Store

REAL = os.environ.get("SUPERLITE_REAL") == "1"
FAILED = "the worker could not finish this run; nudge it to continue"


class FakePool:
    def __init__(self, size):
        self.size, self.live, self.cond = size, 0, threading.Condition()

    def __len__(self):
        return self.live

    def wait_free(self, timeout):
        with self.cond:
            return self.cond.wait_for(lambda: self.live < self.size, timeout)

    def run(self, task, fn):
        def target():
            try:
                fn(task)
            finally:
                with self.cond:
                    self.live -= 1
                    self.cond.notify_all()

        with self.cond:
            self.live += 1
        threading.Thread(target=target, daemon=True).start()

    def drain(self, timeout):
        with self.cond:
            return self.cond.wait_for(lambda: not self.live, timeout)


class OwningEngine(Engine):
    """Engine with the T11 columns behaviour."""

    worker_id = None

    def claim(self):
        task = super().claim()
        if task:
            self.store.exec("UPDATE tasks SET worker=? WHERE id=?", (self.worker_id, task.id))
        return task


def _unclaim(self, tid):
    return bool(self.store.exec("UPDATE tasks SET status='queued' WHERE id=? AND status='running' "
                                "AND worker=?", (tid, self.worker_id)))


class Rig:
    def __init__(self, monkeypatch, tmp_path):
        self.monkeypatch = monkeypatch
        self.calls, self.ran, self.done = [], [], threading.Event()
        self.hang = threading.Event()  # released at teardown
        self.deadline = time.monotonic() + 30
        store = Store(str(tmp_path / "db.sqlite"))
        if "worker" not in [r["name"] for r in store.query("PRAGMA table_info(tasks)")]:
            store.exec("ALTER TABLE tasks ADD COLUMN worker TEXT")
        cls = Engine if REAL else OwningEngine
        if not REAL:
            monkeypatch.setattr(Engine, "unclaim", _unclaim, raising=False)
            monkeypatch.setattr(capacity, "limit", lambda n, m: (n or 10, "SLCLOUD_MAX_RUNS"))
            monkeypatch.setattr(pool, "Pool", FakePool)
            self.fake(worker, "stop_attempts", lambda deps: self.calls.append("stop_attempts") or [])
            self.fake(worker, "upkeep", lambda deps: None)
            self.fake(recovery, "recover", lambda deps: self.calls.append("recover") or [])
            self.fake(recovery, "remove_own", lambda deps, t: self.calls.append("remove_own") or True)
        self.fake(worker, "publish_pending", lambda deps: False)
        self.fake(worker, "run_task", lambda task, deps: self.ran.append(task.name))
        self.engine = cls(store)
        self.deps = worker.Deps(self.engine, None, SimpleNamespace(machine=lambda: None, labelled=lambda: [],
                                                                remove=lambda name: True),
                                SimpleNamespace(data_dir=str(tmp_path), max_runs=2, retain_hours=12))
        claim = self.engine.claim

        def counted():
            self.calls.append("claim")
            return claim()

        self.engine.claim = counted

    def fake(self, mod, name, fn):
        self.monkeypatch.setattr(mod, name, fn, raising=False)

    def submit(self, n=1):
        return [self.engine.submit("ws", "https://example.com/a/b", f"run {i}", "claude", "main",
                                   owner="me").id for i in range(n)]

    def row(self, tid):
        return self.engine.store.query("SELECT * FROM tasks WHERE id=?", (tid,))[0]

    def stop(self):
        assert time.monotonic() < self.deadline, "test deadline"
        return self.done.is_set()

    def serve(self, poll=0.01):
        supervisor.serve(self.deps, poll, self.stop)

    def finish_when(self, cond):
        """Stop the worker (from a helper thread) once `cond` holds."""
        def watch():
            while not cond() and time.monotonic() < self.deadline:
                time.sleep(0.01)
            self.done.set()

        threading.Thread(target=watch, daemon=True).start()


@pytest.fixture
def rig(monkeypatch, tmp_path):
    r = Rig(monkeypatch, tmp_path)
    yield r
    r.hang.set()


def test_runs_claimed_tasks(rig, capsys):
    rig.submit(3)
    rig.finish_when(lambda: len(rig.ran) == 3)
    rig.serve()
    assert sorted(rig.ran) == sorted(rig.row(t)["name"] for t in [r["id"] for r in
                                     rig.engine.store.query("SELECT id FROM tasks")])
    assert rig.deps.worker_id == rig.engine.worker_id
    assert ownership.alive(rig.deps.settings.data_dir, rig.deps.worker_id)
    out = capsys.readouterr().out
    assert "up to 2 runs at once (SLCLOUD_MAX_RUNS)" in out and "start " in out and "stopping" in out


def test_stop_called_once_per_pass(rig):
    n = []
    supervisor.serve(rig.deps, 0.01, lambda: n.append(1) or len(n) > 2)
    assert len(n) == 3 and rig.calls.count("claim") == 2


def test_claims_only_with_a_slot(rig):
    rig.submit(3)
    release = threading.Event()
    rig.fake(worker, "run_task", lambda t, d: (rig.ran.append(t.id), release.wait(30)))
    passes = []

    def stop():
        if len(rig.ran) == 2:
            passes.append(1)
            if len(passes) == 5:  # five passes with the pool full claimed nothing
                assert rig.calls.count("claim") == 2
                release.set()
        assert time.monotonic() < rig.deadline
        return len(rig.ran) == 3

    supervisor.serve(rig.deps, 0.01, stop)
    assert len(rig.ran) == 3


def test_no_claim_before_recovery_succeeds(rig, caplog):
    tries = []

    def recover(deps):
        tries.append(1)
        rig.calls.append("recover")
        if len(tries) < 3:
            raise RuntimeError("runtime down")
        return [("red", "queued")]

    rig.fake(recovery, "recover", recover)
    rig.finish_when(lambda: "claim" in rig.calls)
    rig.serve()
    assert rig.calls[:4] == ["recover", "recover", "recover", "claim"]
    assert "runtime down" in caplog.text


def test_stop_during_failing_recovery(rig):
    def recover(deps):
        rig.done.set()
        raise RuntimeError("runtime down")

    rig.fake(recovery, "recover", recover)
    rig.serve()
    assert "claim" not in rig.calls


def test_slow_publish_and_upkeep_do_not_block_claims(rig):
    stuck = [threading.Event(), threading.Event()]

    def slow(event):
        def fn(deps):
            event.set()
            rig.hang.wait(30)

        return fn

    rig.fake(worker, "publish_pending", slow(stuck[0]))
    rig.fake(worker, "upkeep", slow(stuck[1]))

    def submit_once_stuck():
        assert all(e.wait(30) for e in stuck)
        rig.submit()

    threading.Thread(target=submit_once_stuck, daemon=True).start()
    rig.finish_when(lambda: rig.ran)
    rig.serve()
    assert rig.ran


def test_recover_repeats_despite_slow_upkeep(rig, monkeypatch):
    monkeypatch.setattr(supervisor, "RECOVER_EVERY", 0.01)
    rig.fake(worker, "upkeep", lambda deps: rig.hang.wait(30))
    rig.fake(recovery, "recover", lambda deps: rig.calls.append("recover") or [])
    rig.finish_when(lambda: rig.calls.count("recover") >= 3)
    rig.serve()
    assert rig.calls.count("recover") >= 3


def test_thread_errors_are_logged_and_retried(rig, caplog):
    seen = {"publish": 0, "upkeep": 0}

    def boom(name):
        def fn(deps):
            seen[name] += 1
            raise RuntimeError(f"{name} boom")

        return fn

    rig.fake(worker, "publish_pending", boom("publish"))
    rig.fake(worker, "upkeep", boom("upkeep"))
    rig.finish_when(lambda: min(seen.values()) >= 2)
    rig.serve()
    assert "publish boom" in caplog.text and "upkeep boom" in caplog.text


def test_claim_error_retries(rig, caplog):
    claim, failed = rig.engine.claim, []

    def flaky():
        if not failed:
            failed.append(1)
            raise RuntimeError("database is locked")
        return claim()

    rig.engine.claim = flaky
    rig.submit()
    rig.finish_when(lambda: rig.ran)
    rig.serve()
    assert rig.ran and "database is locked" in caplog.text


def test_claimed_during_stop_is_unclaimed(rig):
    claim = rig.engine.claim

    def claim_then_signal():
        task = claim()
        assert signal.getsignal(signal.SIGTERM) is not signal.SIG_DFL
        signal.raise_signal(signal.SIGTERM)
        return task

    rig.engine.claim = claim_then_signal
    tid, = rig.submit()
    rig.serve()
    assert rig.ran == [] and rig.row(tid)["status"] == "queued"


def test_sigterm_stops_cleanly(rig, capsys):
    before = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    release = threading.Event()

    def run_task(task, deps):
        # only signal once serve's handler is there, or pytest itself would die
        assert signal.getsignal(signal.SIGTERM) != before[0]
        os.kill(os.getpid(), signal.SIGTERM)
        release.wait(30)

    def stop_attempts(deps):
        rig.calls.append("stop_attempts")
        release.set()
        return ["red", "blue"]

    rig.fake(worker, "run_task", run_task)
    rig.fake(worker, "stop_attempts", stop_attempts)
    rig.fake(recovery, "remove_own", lambda d, t: rig.calls.append(f"remove_own {t}") or True)
    rig.submit()
    rig.serve()
    assert rig.calls[-2:] == ["stop_attempts", "remove_own 10"]
    assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)) == before
    assert "stopping: red, blue" in capsys.readouterr().out


@pytest.mark.parametrize("where", ["idle", "full", "recovery"])
def test_signal_wakes_any_wait(rig, where):
    before = signal.getsignal(signal.SIGTERM)
    ready = threading.Event()
    if where == "full":
        rig.deps.settings.max_runs = 1
        rig.submit()
        rig.fake(worker, "run_task", lambda t, d: (ready.set(), rig.hang.wait(30)))
    elif where == "recovery":
        rig.fake(recovery, "recover", lambda d: (ready.set(), rig.hang.wait(30)))
    else:
        rig.fake(worker, "upkeep", lambda d: ready.set())
    sent = []

    def send():
        assert ready.wait(30)
        time.sleep(0.2)  # lets the main thread settle into its wait
        assert signal.getsignal(signal.SIGTERM) != before
        sent.append(time.monotonic())
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=send, daemon=True).start()
    rig.fake(pool.Pool, "drain", lambda self, t: True)
    rig.serve(poll=20)
    assert time.monotonic() - sent[0] < 5


def test_stop_fits_grace(rig, monkeypatch):
    assert (supervisor.STOP_WAIT + supervisor.REMOVE_WAIT + supervisor.DRAIN_WAIT
            + supervisor.NOTIFY_WAIT) <= 28
    for name in ("STOP_WAIT", "REMOVE_WAIT", "DRAIN_WAIT"):
        monkeypatch.setattr(supervisor, name, 0.2)
    hung = lambda *a: (rig.calls.append("hung"), rig.hang.wait(30))  # noqa: E731
    rig.fake(worker, "stop_attempts", hung)
    rig.fake(recovery, "remove_own", hung)
    rig.fake(pool.Pool, "drain", hung)
    rig.done.set()
    started = time.monotonic()
    rig.serve()
    assert time.monotonic() - started < 10 and rig.calls.count("hung") == 3


def test_stop_step_errors_do_not_skip_the_rest(rig, caplog):
    def boom(deps):
        raise RuntimeError("stop boom")

    rig.fake(worker, "stop_attempts", boom)
    rig.fake(recovery, "remove_own", lambda d, t: rig.calls.append("remove_own"))
    rig.done.set()
    rig.serve()
    assert "remove_own" in rig.calls and "stop boom" in caplog.text


@pytest.mark.parametrize("error", [RuntimeError("database is locked"), BadTransition("x")])
def test_thread_failure_fails_the_run(rig, error):
    def broken(task, deps):
        raise error

    rig.fake(worker, "run_task", broken)
    tid, = rig.submit()
    rig.finish_when(lambda: rig.row(tid)["status"] == "failed")
    rig.serve()
    row = rig.row(tid)
    assert (row["status"], row["error"]) == ("failed", FAILED) and row["retain_until"]


def test_thread_that_cannot_start_fails_the_run(rig, caplog):
    def no_threads(self, task, fn):
        raise RuntimeError("can't start new thread")

    rig.fake(pool.Pool, "run", no_threads)
    tid, = rig.submit()
    rig.finish_when(lambda: rig.row(tid)["status"] == "failed")
    rig.serve()
    assert rig.row(tid)["error"] == FAILED and "can't start new thread" in caplog.text


def test_run_not_owned_is_left_alone(rig):
    def lost(task, deps):
        deps.engine.store.exec("UPDATE tasks SET worker='other' WHERE id=?", (task.id,))
        rig.ran.append(task.id)
        raise RuntimeError("x")

    rig.fake(worker, "run_task", lost)
    tid, = rig.submit()
    rig.finish_when(lambda: rig.ran)
    rig.serve()
    assert rig.row(tid)["status"] == "running"


def test_bad_limit_raises_before_anything(rig, monkeypatch):
    def bad(n, m):
        raise ValueError("SLCLOUD_MAX_RUNS")

    monkeypatch.setattr(capacity, "limit", bad)
    monkeypatch.setattr(ownership, "hold", lambda d: rig.calls.append("hold"))
    with pytest.raises(ValueError):
        rig.serve()
    assert rig.calls == []


def test_failed_run_gets_a_metrics_row(rig):
    def broken(task, deps):
        raise RuntimeError("x")

    rig.fake(worker, "run_task", broken)
    tid, = rig.submit()
    metrics = lambda: rig.engine.store.query("SELECT * FROM run_metrics WHERE task=?", (tid,))  # noqa: E731
    rig.finish_when(lambda: rig.row(tid)["status"] == "failed")
    rig.serve()
    assert len(metrics()) == 1


def test_sigterm_during_startup_claims_nothing(rig):
    before = signal.getsignal(signal.SIGTERM)
    handled = []

    def machine():
        handled.append(signal.getsignal(signal.SIGTERM) != before)
        if handled[0]:  # without serve's handler the signal would end pytest
            signal.raise_signal(signal.SIGTERM)

    rig.deps.runner.machine = machine
    rig.submit()
    rig.done.set()
    rig.serve()
    assert handled == [True]
    assert rig.calls == [] and signal.getsignal(signal.SIGTERM) == before


def test_old_thread_does_not_fail_a_newer_attempt(rig):
    def reopened_then_broke(task, deps):
        deps.engine.store.exec("UPDATE tasks SET reopens=COALESCE(reopens,0)+1 WHERE id=?", (task.id,))
        rig.ran.append(task.id)
        raise RuntimeError("late clean-up error of the older attempt")

    rig.fake(worker, "run_task", reopened_then_broke)
    tid, = rig.submit()
    rig.finish_when(lambda: rig.ran)
    rig.serve()
    assert rig.row(tid)["status"] == "running"


def test_thread_failing_during_stop_is_recorded_as_stopped(rig):
    def broken(task, deps):
        deps.closed.set()
        raise RuntimeError("x")

    rig.fake(worker, "run_task", broken)
    tid, = rig.submit()
    rig.finish_when(lambda: rig.row(tid)["status"] == "failed")
    rig.serve()
    assert rig.row(tid)["error"] == worker.STOPPED


def test_run_that_could_not_be_failed_is_retried(rig, monkeypatch):
    monkeypatch.setattr(supervisor, "RECOVER_EVERY", 0.01)
    transition, tries = rig.engine.transition, []

    def busy_once(*a, **kw):
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("database is locked")
        return transition(*a, **kw)

    rig.engine.transition = busy_once

    def broken(task, deps):
        raise RuntimeError("x")

    rig.fake(worker, "run_task", broken)
    tid, = rig.submit()
    rig.finish_when(lambda: rig.row(tid)["status"] == "failed")
    rig.serve()
    assert rig.row(tid)["error"] == FAILED


def test_hung_stop_is_not_reported_as_no_live_runs(rig, monkeypatch, capsys):
    monkeypatch.setattr(supervisor, "STOP_WAIT", 0.1)
    rig.fake(worker, "stop_attempts", lambda deps: rig.hang.wait(30))
    rig.done.set()
    rig.serve()
    out = capsys.readouterr().out
    assert "no live runs" not in out and "stopping: live runs not confirmed" in out


def test_blocked_notifier_does_not_delay_the_next_claim(rig, monkeypatch):
    monkeypatch.setattr(supervisor, "NOTIFY_WAIT", 0.1)
    rig.submit(2)
    rig.engine.notify = lambda task: rig.hang.wait(5)
    rig.finish_when(lambda: len(rig.ran) == 2)
    started = time.monotonic()
    rig.serve()
    assert len(rig.ran) == 2 and time.monotonic() - started < 4


def test_notifications_keep_order_and_snapshot_despite_errors(rig, caplog):
    ids = rig.submit(3)
    release, sent = threading.Event(), []

    def notify(task):
        release.wait(30)
        sent.append((task.id, task.status))
        if len(sent) == 1:
            raise RuntimeError("receiver down")

    def run_task(task, deps):
        task.status = "changed later"
        rig.ran.append(task.id)
        if len(rig.ran) == 3:
            release.set()

    rig.engine.notify = notify
    rig.deps.settings.max_runs = 1
    rig.fake(worker, "run_task", run_task)
    rig.finish_when(lambda: len(rig.ran) == 3)
    rig.serve()
    assert rig.ran == ids and sent == [(t, "running") for t in ids]
    assert "receiver down" in caplog.text and rig.engine.notify is notify


def test_stop_with_blocked_notifier_ends_in_time(rig, monkeypatch, caplog):
    monkeypatch.setattr(supervisor, "NOTIFY_WAIT", 0.2)
    rig.submit(2)

    def notify(task):
        rig.hang.wait(30)

    rig.engine.notify = notify
    rig.finish_when(lambda: len(rig.ran) == 2)
    started = time.monotonic()
    rig.serve()
    assert time.monotonic() - started < 10 and rig.engine.notify is notify
    assert "2 notifications not sent" in caplog.text


def test_stop_delivers_the_stopped_notifications(rig):
    ids = rig.submit(2)
    sent, release = [], threading.Event()

    def notify(task):
        time.sleep(0.05)
        sent.append((task.id, task.status))

    def stop_attempts(deps):
        for tid in ids:
            deps.engine.transition(tid, "failed", error=worker.STOPPED)
        release.set()
        return []

    rig.engine.notify = notify
    rig.fake(worker, "run_task", lambda t, d: (rig.ran.append(t.id), release.wait(30)))
    rig.fake(worker, "stop_attempts", stop_attempts)
    rig.finish_when(lambda: len(rig.ran) == 2)
    rig.serve()
    assert [s for s in sent if s[1] == "failed"] == [(t, "failed") for t in ids]


def test_slow_receiver_drops_the_oldest_waiting_notification(monkeypatch, caplog):
    monkeypatch.setattr(supervisor, "OUTBOX_MAX", 3, raising=False)
    started, release, sent = threading.Event(), threading.Event(), []

    def send(task):
        started.set()
        release.wait(30)
        sent.append(task.id)

    box = supervisor._Outbox(send)
    box.put(SimpleNamespace(id=0))
    assert started.wait(30)  # in flight, so not one of the waiting ones
    for i in range(1, 10):
        box.put(SimpleNamespace(id=i))
    release.set()
    box.close(30)
    assert sent == [0, 7, 8, 9]
    said, deadline = [], time.monotonic() + 30
    while len(said) < 2 and time.monotonic() < deadline:
        said = [r.getMessage() for r in caplog.records if "dropp" in r.getMessage()]
        time.sleep(0.01)
    assert len(said) == 2 and "6 notifications" in said[1]  # the start of the burst, then its size


def test_close_returns_only_once_the_dropped_total_is_logged(monkeypatch):
    monkeypatch.setattr(supervisor, "OUTBOX_MAX", 1)
    started, release, said = threading.Event(), threading.Event(), []

    def warning(message, *args, **kw):
        if message.startswith("dropped"):
            time.sleep(0.3)  # the process may exit as soon as close() is back
        said.append(message % args)

    monkeypatch.setattr(supervisor._log, "warning", warning)
    box = supervisor._Outbox(lambda task: (started.set(), release.wait(30)))
    box.put(SimpleNamespace(id=0))
    assert started.wait(30)
    box.put(SimpleNamespace(id=1))
    box.put(SimpleNamespace(id=2))
    release.set()
    box.close(30)
    assert [m for m in said if m.startswith("dropped ")] == [
        "dropped 1 notifications that could not be sent in time"]


@pytest.mark.parametrize("holder", ["another process", "another thread"])
def test_a_held_write_lock_does_not_hold_up_a_stop(rig, caplog, holder):
    rig.submit()
    held, release = threading.Event(), threading.Event()

    def hold():
        if holder == "another process":
            db = sqlite3.connect(rig.engine.store.path)
            db.execute("BEGIN IMMEDIATE")
            held.set()
            release.wait(8)
            db.close()
        else:  # e.g. a write that itself waits for the database, under the store's lock
            with rig.engine.store._lock:
                held.set()
                release.wait(8)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    assert held.wait(30)
    started = time.monotonic()
    rig.finish_when(lambda: time.monotonic() - started > 1.5)  # long enough for several tries
    try:
        rig.serve()
        assert time.monotonic() - started < 4 and rig.ran == []
    finally:
        release.set()
        thread.join(30)
    busy = [r for r in caplog.records if "claim" in r.getMessage()]
    assert len(busy) == 1 and not busy[0].exc_info


def test_claiming_resumes_after_a_busy_database(rig):
    tid, = rig.submit()
    other = sqlite3.connect(rig.engine.store.path, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    claim = rig.engine.claim

    def claim_then_let_go():
        try:
            return claim()
        finally:
            other.rollback()

    rig.engine.claim = claim_then_let_go
    rig.finish_when(lambda: rig.ran)
    rig.serve()
    other.close()
    assert rig.ran == [rig.row(tid)["name"]]
    assert rig.engine.store.query("PRAGMA busy_timeout")[0]["timeout"] == 30000


@pytest.mark.parametrize("step", ["recovery", "probe"])
def test_stop_callable_ends_a_hung_startup(rig, monkeypatch, step):
    monkeypatch.setattr(supervisor, "STARTUP_ASK", 0.05, raising=False)
    if step == "recovery":
        rig.fake(recovery, "recover", lambda d: rig.hang.wait(8))
    else:
        rig.deps.runner.machine = lambda: rig.hang.wait(8)
    rig.submit()
    rig.done.set()
    started = time.monotonic()
    rig.serve()
    assert time.monotonic() - started < 4 and "claim" not in rig.calls


def test_run_claimed_again_while_being_failed_is_left_alone(rig):
    rig.deps.worker_id = rig.engine.worker_id = "me"
    rig.submit()
    task = rig.engine.claim()
    newer = []

    def clock():  # read on the way to the write: the run is stopped, nudged and claimed again here
        if not newer:
            newer.append(True)
            rig.engine.transition(task.id, "failed", error=worker.STOPPED)
            rig.engine.reopen(task.id, "me", "again")
            assert rig.engine.claim().id == task.id
        return time.time()

    rig.deps.clock = clock
    assert supervisor._fail_run(rig.deps, task) is True
    assert newer and (rig.row(task.id)["status"], rig.row(task.id)["error"]) == ("running", None)


@pytest.mark.parametrize("signalled,error", [(False, FAILED), (True, worker.STOPPED)])
def test_broken_run_keeps_its_checkout_with_retention_off(rig, signalled, error):
    rig.deps.worker_id = rig.engine.worker_id = "me"
    rig.deps.settings.retain_hours = 0
    rig.deps.signalled = lambda: signalled
    rig.submit()
    task = rig.engine.claim()
    assert supervisor._fail_run(rig.deps, task) is True
    assert rig.row(task.id)["error"] == error and rig.row(task.id)["retain_until"]


def test_ignored_sighup_stays_ignored(rig):
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN)  # what nohup leaves
    try:
        seen = []

        def run_task(task, deps):
            seen.append(signal.getsignal(signal.SIGHUP))
            signal.raise_signal(signal.SIGHUP)
            rig.ran.append(task.name)

        rig.fake(worker, "run_task", run_task)
        rig.submit()
        rig.finish_when(lambda: rig.ran)
        rig.serve()
        assert seen == [signal.SIG_IGN] and signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, before)


def test_a_closed_terminal_does_not_cut_the_stop_short(rig, monkeypatch):
    def gone(*a, **kw):
        raise OSError(5, "Input/output error")  # what writing to a hung up terminal gives

    monkeypatch.setattr(supervisor, "print", gone, raising=False)
    rig.submit()
    rig.finish_when(lambda: rig.ran)
    rig.serve()
    assert rig.calls[-2:] == ["stop_attempts", "remove_own"]
