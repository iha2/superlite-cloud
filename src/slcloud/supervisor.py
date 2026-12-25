"""The worker: claim queued runs while a slot is free, run them side by side, and stop cleanly."""

from __future__ import annotations

import collections
import copy
import logging
import signal
import sqlite3
import threading
import time

from . import capacity, ownership, pool, recovery, repocache, worker
from .errors import BadTransition, NotFound

FAILED = "the worker could not finish this run; nudge it to continue"
RECOVER_EVERY = 60.0
# Deadlines of the four stop steps; together they stay within 28 s of the 30 the container gets to stop.
STOP_WAIT, REMOVE_WAIT, DRAIN_WAIT, NOTIFY_WAIT = 10.5, 10.5, 3.5, 3.0
_SLICE = 0.05  # how long a wait can go on before it sees a signal
OUTBOX_MAX = 1000  # notifications that may wait to be sent; beyond that the oldest is dropped
CLAIM_WAIT = 0.25  # how long one claim waits for each database lock, so a stop is seen in between
STARTUP_ASK = 1.0  # how long a startup step may take before stop() is asked, and how often after that
_log = logging.getLogger(__name__)


def _say(line: str) -> None:
    try:
        print(line, flush=True)
    except OSError:  # a hung up terminal: the line is lost, the stop goes on
        pass


class _Outbox:
    """Send notifications from one background thread, in order, so a slow receiver holds up nothing.
    At most OUTBOX_MAX wait; a newer one then pushes out the oldest."""

    def __init__(self, send):
        self._send = send
        self._queue: collections.deque = collections.deque()  # waiting, oldest first
        self._sending = False
        self._dropped = 0  # since the queue was last empty
        self._cv = threading.Condition()
        self._reporting = threading.Lock()  # held while the dropped total is logged
        self._closed = False
        threading.Thread(target=self._loop, name="notify", daemon=True).start()

    def put(self, task) -> None:
        snapshot = copy.deepcopy(task)  # the caller may change its task afterwards
        first = None
        with self._cv:
            if self._closed:
                _log.warning("notification for %s not sent: the worker is stopping", snapshot.id)
                return
            if len(self._queue) >= OUTBOX_MAX:
                oldest = self._queue.popleft()
                if not self._dropped:
                    first = oldest
                self._dropped += 1
            self._queue.append(snapshot)
            self._cv.notify_all()
        if first is not None:
            _log.warning("notifications are behind: dropping the oldest, starting with %s", first.id)

    def _report(self) -> None:
        """Once caught up, log how many were dropped, once. close() comes here too, so it cannot
        return, and let the process exit, while the other thread still has the line to write."""
        with self._reporting:
            with self._cv:
                dropped = 0
                if not self._queue:
                    dropped, self._dropped = self._dropped, 0
            if dropped:
                _log.warning("dropped %d notifications that could not be sent in time", dropped)

    def _loop(self) -> None:
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._queue or self._closed)
                if not self._queue:
                    return
                task = self._queue.popleft()
                self._sending = True
            try:
                self._send(task)
            except Exception:  # noqa: BLE001 - the next one still goes out
                _log.warning("notify failed for %s", task.id, exc_info=True)
            with self._cv:
                self._sending = False
                self._cv.notify_all()
            self._report()

    def close(self, timeout: float) -> None:
        """Wait at most `timeout` for the queue to empty, then give up on the rest."""
        with self._cv:
            if not self._cv.wait_for(lambda: not self._queue and not self._sending, timeout):
                _log.warning("%d notifications not sent", len(self._queue) + self._sending)
                self._queue.clear()
            self._closed = True
            self._cv.notify_all()
        self._report()


def _recover(deps) -> None:
    for name, status in recovery.recover(deps):
        _say(f"recovered {name}: {status}")


def _bounded(label: str, fn, seconds: float, give_up=lambda: False) -> dict:
    """Run `fn` in its own thread and wait at most `seconds`, or until `give_up()`, which the result
    then records as "gave_up"."""
    out: dict = {}

    def call():
        try:
            out["value"] = fn()
        except Exception as e:  # noqa: BLE001 - never ends the worker
            out["error"] = e
            _log.warning("%s failed: %s", label, e, exc_info=True)

    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    end = time.monotonic() + seconds
    while thread.is_alive():
        if give_up():
            out["gave_up"] = True
            break
        left = end - time.monotonic()
        if left <= 0:
            _log.warning("%s did not finish in %.1f s", label, seconds)
            break
        thread.join(min(left, _SLICE))
    return out


def _pause(seconds: float, signals: list) -> None:
    end = time.monotonic() + seconds
    while not signals and (left := end - time.monotonic()) > 0:
        time.sleep(min(left, _SLICE))


def _stop_asked(stop, signals: list):
    """When to give up on a startup step: on a signal at once; on stop() only once the step has taken
    STARTUP_ASK, so a quick start asks it no more often than before."""
    due = time.monotonic() + STARTUP_ASK

    def give_up() -> bool:
        nonlocal due
        if signals:
            return True
        if time.monotonic() < due:
            return False
        due = time.monotonic() + STARTUP_ASK
        return bool(stop())

    return give_up


def _every(label: str, seconds: float, fn, halt: threading.Event, first: float = 0) -> None:
    def loop():
        halt.wait(first)
        while not halt.is_set():
            try:
                fn()
            except Exception as e:  # noqa: BLE001 - never ends the worker
                _log.warning("%s failed: %s", label, e, exc_info=True)
            halt.wait(seconds)

    threading.Thread(target=loop, name=label, daemon=True).start()


def _fail_run(deps, task) -> bool:
    """Fail a run nobody is working on any more, if this attempt is still the one to fail.
    False if that could not be written, so it has to be tried again."""
    try:
        fields = {"error": worker.STOPPED if worker.stop_arrived(deps) else FAILED,
                  "retain_until": recovery.nudge_until(deps)}  # keep the checkout for the nudge
        # Checked inside the write: a stop, nudge and new claim in between leave the newer attempt alone.
        deps.engine.transition(task.id, "failed",
                               attempt=(deps.worker_id, getattr(task, "reopens", 0) or 0), **fields)
        deps.engine._record_end(task.id)  # no worker attempt will; it logs its own errors
    except (BadTransition, NotFound):  # it ended or moved on by itself, or was deleted
        pass
    except Exception:  # noqa: BLE001 - e.g. a busy database
        _log.warning("Unable to fail run %s", task.id, exc_info=True)
        return False
    return True


def _fail_unstarted(deps, task) -> bool:
    """_fail_run on the main thread, which a stop is waiting for: a busy database holds it only briefly."""
    try:
        with deps.engine.store.briefly(CLAIM_WAIT):
            return _fail_run(deps, task)
    except sqlite3.OperationalError:
        return False


def _attempt(task, deps, stranded: list) -> None:
    try:
        worker.run_task(task, deps)
        return
    except BadTransition:  # expected once a stop or a cancel has ended the run
        pass
    except Exception:  # noqa: BLE001
        _log.warning("Run %s broke", task.name, exc_info=True)
    if not _fail_run(deps, task):
        stranded.append(task)


def _retry_stranded(deps, stranded: list) -> None:
    for task in list(stranded):
        if _fail_run(deps, task):
            stranded.remove(task)


def _busy(e: Exception) -> bool:
    return isinstance(e, sqlite3.OperationalError) and ("locked" in str(e) or "busy" in str(e))


def _claim_loop(deps, runs, size: int, poll: float, stop, signals: list, stranded: list,
                attempt=_attempt) -> None:
    waiting = False  # the last claim found the database busy, and that was logged
    while not signals and not stop():
        end = time.monotonic() + poll
        free = False
        while not signals and not free:
            left = end - time.monotonic()
            free = runs.wait_free(max(0.0, min(left, _SLICE)))
            if left <= 0:
                break
        if signals or not free:
            continue
        try:
            with deps.engine.store.briefly(CLAIM_WAIT):  # a long wait here would hold up a stop
                task = deps.engine.claim()
        except Exception as e:  # noqa: BLE001 - live runs carry on
            if _busy(e):
                if not waiting:
                    _log.warning("claim put off: %s", e)
                waiting = True
                _pause(max(end - time.monotonic(), _SLICE), signals)
            else:
                _log.warning("claim failed: %s", e, exc_info=True)
                _pause(poll, signals)
            continue
        waiting = False
        if task is None:
            _pause(end - time.monotonic(), signals)
            continue
        if signals:  # told to stop while claiming: the run never started
            try:
                with deps.engine.store.briefly(CLAIM_WAIT):  # the grace period is for the live runs
                    deps.engine.unclaim(task.id)
            except Exception:  # noqa: BLE001 - recovered at the next start
                _log.warning("Unable to unclaim %s", task.name, exc_info=True)
                recovery.mark_unstarted(deps, task)
            return
        count = len(runs) + 1  # before run: a short run may be gone right after
        try:
            runs.run(task, lambda t: attempt(t, deps, stranded))
        except Exception as e:  # noqa: BLE001 - e.g. no more threads
            _log.warning("could not start %s: %s", task.name, e, exc_info=True)
            if not _fail_unstarted(deps, task):
                stranded.append(task)
                recovery.mark_unstarted(deps, task)  # should a stop come before the next try
            continue
        _say(f"start {task.name} ({count} of {size})")


def _shut_down(deps, runs, gits) -> None:
    out = _bounded("stopping runs", lambda: worker.stop_attempts(deps), STOP_WAIT)
    names = (", ".join(out["value"]) or "no live runs") if "value" in out else "live runs not confirmed"
    _say(f"stopping: {names}")
    deps.closed.set()  # also when stopping the runs failed or hung
    # Host git after the runs are recorded, so that ending one changes no run; beside the next two
    # steps, so that it adds nothing to the stop's budget.
    ender = threading.Thread(target=gits.end, daemon=True)
    ender.start()
    _bounded("removing sandboxes", lambda: recovery.remove_own(deps, 10), REMOVE_WAIT)
    _bounded("waiting for runs", lambda: runs.drain(3), DRAIN_WAIT)
    ender.join()  # it limits itself to a couple of seconds
    if not gits.end():  # at once unless one was started late, while the runs drained
        _log.warning("a git process did not end")


def _serve(deps, size: int, poll: float, stop, signals: list) -> None:
    def recover_first() -> set:
        _recover(deps)
        return recovery.gitting(deps)  # still writing where publish and upkeep would

    # Nothing is claimed, published or tidied until dead workers' runs and host git have been dealt with.
    while True:
        first = _bounded("recover", recover_first, float("inf"), _stop_asked(stop, signals))
        if signals or "gave_up" in first:
            return
        if "error" not in first and not first["value"]:
            break
        if stop():
            return
        _pause(poll, signals)
        if signals:
            return
    runs = pool.Pool(size)
    halt = threading.Event()
    stranded: list = []  # runs that broke and could not be marked failed yet
    gits = repocache.Gits(deps.closed, lambda: ownership.GitLock(deps.settings.data_dir, deps.worker_id))

    def tracked(fn):
        def call(*args):
            with repocache.tracking(gits):
                return fn(*args)

        return call

    def recover_again():
        _retry_stranded(deps, stranded)
        _recover(deps)

    try:
        _every("publish", poll, tracked(lambda: worker.publish_pending(deps)), halt)
        _every("upkeep", poll, tracked(lambda: worker.upkeep(deps)), halt)
        _every("recover", RECOVER_EVERY, tracked(recover_again), halt, first=RECOVER_EVERY)
        _claim_loop(deps, runs, size, poll, stop, signals, stranded, tracked(_attempt))
    finally:
        halt.set()
        _shut_down(deps, runs, gits)


def serve(deps, poll: float, stop) -> None:
    """Run queued tasks until `stop()` is true or SIGTERM, SIGINT or SIGHUP arrives."""
    signals: list = []  # a flag, not an Event: setting an Event from a handler can deadlock its waiter
    old = {}
    try:
        # First of all: as PID 1 in a container, a signal with no handler is simply ignored.
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                if sig == signal.SIGHUP and signal.getsignal(sig) == signal.SIG_IGN:  # nohup
                    continue
                old[sig] = signal.signal(sig, lambda signum, _frame: signals.append(signum))
            deps.signalled = lambda: bool(signals)  # reading the list takes no lock
        probe = getattr(deps.runner, "machine", None)
        probed = _bounded("reading the machine size", probe, float("inf"),
                          _stop_asked(stop, signals)) if probe else {}
        machine = probed.get("value")
        if signals or "gave_up" in probed:
            return
        size, reason = capacity.limit(getattr(deps.settings, "max_runs", None), machine)
        deps.worker_id = deps.engine.worker_id = ownership.hold(deps.settings.data_dir)
        _say(f"worker {deps.worker_id[:8]} started: up to {size} runs at once ({reason})")
        notify = getattr(deps.engine, "notify", None)
        outbox = _Outbox(notify) if notify is not None else None
        if outbox:
            deps.engine.notify = outbox.put
        try:
            _serve(deps, size, poll, stop, signals)
        finally:
            if outbox:  # after _serve: the runs are recorded and their sandboxes removed
                outbox.close(NOTIFY_WAIT)
                deps.engine.notify = notify
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)
