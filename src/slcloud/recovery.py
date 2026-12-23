"""Remove the sandboxes of dead workers and put their running runs back; on stop, remove our own."""
from __future__ import annotations

import logging
import os
import signal
import threading
import time
from datetime import datetime, timedelta, timezone

from slcloud import ownership, previews
from slcloud.config import Settings
from slcloud.engine import MAX_CONTINUES

_log = logging.getLogger(__name__)

_ENDED = ("done", "failed", "cancelled")
_LAUNCH_WAIT = 3.0  # one pass waits this long for a dead worker's launches to end
# A launch lock held longer is taken for a long-lived helper that inherited it (podman's pause
# process), not for a launch still to come: the run is moved, so none is stuck for ever.
_LAUNCH_BOUND = 60.0
_GIT_GRACE = 1.0  # seconds a dead worker's git has to end after SIGTERM, before SIGKILL
# (data dir, dead worker), or a git record -> when a pass first saw its lock held
_held_since: dict[tuple | str, float] = {}


def _unstarted_path(deps, tid: str) -> str:
    return os.path.join(deps.settings.data_dir, "gitstate", tid, "unstarted")


def mark_unstarted(deps, task) -> None:
    """Note, without the database, that this worker claimed `tid` and never started it: recover() then
    queues it again as if unclaimed, not as a run a crash cut off."""
    try:
        os.makedirs(os.path.dirname(_unstarted_path(deps, task.id)), mode=0o700, exist_ok=True)
        with open(_unstarted_path(deps, task.id), "w") as f:
            f.write(f"{deps.worker_id} {task.reopens}")
    except OSError:  # it is then continued with the crash notice
        _log.warning("could not note that %s never started", task.id, exc_info=True)


def _never_started(deps, row: dict) -> bool:
    """True for the very claim that was noted: the same worker, and no reopen since."""
    try:
        with open(_unstarted_path(deps, row["id"])) as f:
            return bool(row["worker"]) and f.read() == f"{row['worker']} {row['reopens']}"
    except OSError:
        return False


def nudge_until(deps) -> str:
    """When the checkout of a run that ended promising a nudge expires: after the retention time, or
    after the default one when retention is off, so that a sweep still removes it."""
    hours = getattr(deps.settings, "retain_hours", Settings.retain_hours)
    if not hours or hours <= 0:
        hours = Settings.retain_hours
    return (datetime.fromtimestamp(deps.clock(), timezone.utc) + timedelta(hours=hours)).isoformat()


def _retain_until(deps) -> str | None:
    hours = getattr(deps.settings, "retain_hours", Settings.retain_hours)
    return nudge_until(deps) if hours and hours > 0 else None


def _remove(deps, name: str, tid: str) -> bool:
    """Remove one sandbox and its row. No database lock is held during the removal."""
    try:
        if not deps.runner.remove(name):
            return False
        previews.clear_sandbox(deps.engine.store, tid, name)
    except Exception:  # noqa: BLE001 - one sandbox must not stop the others
        _log.warning("could not remove sandbox %s of %s", name, tid, exc_info=True)
        return False
    return True


def _launching(deps, worker) -> bool:
    """True while a launch of a dead worker may still create a sandbox."""
    key = (deps.settings.data_dir, worker)
    if not ownership.launching(*key):
        _held_since.pop(key, None)
        return False
    if time.monotonic() - _held_since.setdefault(key, time.monotonic()) < _LAUNCH_BOUND:
        return True
    _log.warning("the launch lock of dead worker %s is still held after %d s; going on as if it were free",
                 worker, _LAUNCH_BOUND)
    return False


def _gitting(deps, worker) -> bool:
    """True while host git of a dead worker may still write. One proven to be that git is ended: a long
    clone would not end by itself. SIGTERM first, so that it removes its lock files."""
    busy = False
    for record, group in ownership.gits(deps.settings.data_dir, worker):
        held = time.monotonic() - _held_since.setdefault(record, time.monotonic())
        if held >= _LAUNCH_BOUND:
            _log.warning("host git of dead worker %s is still held after %d s; going on without it",
                         worker, _LAUNCH_BOUND)
            continue
        busy = True
        if group:
            try:
                os.killpg(group, signal.SIGTERM if held < _GIT_GRACE else signal.SIGKILL)
            except OSError:  # it ended just now, or is not ours
                pass
    return busy


def gitting(deps) -> set:
    """The dead workers whose host git may still write, a proven one being ended meanwhile. Found by the
    git records, not by their runs: a publish or housekeeping leaves no run `running`."""
    data_dir = deps.settings.data_dir
    return {w for w in ownership.git_owners(data_dir)
            if not ownership.alive(data_dir, w) and _gitting(deps, w)}


def _sweep(deps, dead) -> set:
    """Remove the sandboxes of dead workers and ended runs; the runs with one that would not go."""
    store = deps.engine.store
    kept = set()  # runs with a sandbox that could not be removed
    listing = getattr(deps.runner, "labelled", None)
    if listing is not None:
        rows = store.query("SELECT s.task, s.container, t.status, t.worker FROM sandboxes s "
                           "JOIN tasks t ON t.id=s.task")  # read before listing, like the runs
        boxes = listing()
        for name, tid, worker in boxes:
            # A run this database never had is another installation's: its worker's lock file is
            # not in our data folder, so it only looks dead.
            if not store.query("SELECT 1 FROM tasks WHERE id=?", (tid,)):
                continue
            if dead(worker) and not _remove(deps, name, tid):
                kept.add(tid)
        labelled = {name for name, _, _ in boxes}
        for r in rows:  # sandboxes started before labels existed
            name = r["container"]
            if name in labelled or not name.startswith("slcloud-"):
                continue
            stale = r["status"] in _ENDED or (r["status"] == "running" and dead(r["worker"]))
            if stale and not _remove(deps, name, r["task"]):
                kept.add(r["task"])
    return kept


def recover(deps: object) -> list:
    """(name, status) of each run moved off a dead worker. A run stays `running` while one of its
    sandboxes remains, a launch of its worker may still make one, or its worker's host git may still
    write (gitting). RuntimeError from the runner passes through."""
    store, data_dir = deps.engine.store, deps.settings.data_dir

    def dead(worker) -> bool:
        return not ownership.alive(data_dir, worker)

    orphans = [r for r in store.query(
        "SELECT id, name, worker, recoveries, COALESCE(reopens,0) AS reopens FROM tasks "
        "WHERE status='running' ORDER BY created, rowid")
        if dead(r["worker"])]
    out, end = [], time.monotonic() + _LAUNCH_WAIT
    while True:
        # A dead worker launches nothing new, but on a bare host a `docker run` client of it lives on
        # and may create its container late. Read before listing: once its launch lock is free, the
        # listing holds every sandbox there will be. Removing a running one ends its client.
        # Likewise its host git, which would write into what the next attempt rebuilds.
        writing = gitting(deps)
        late = writing | {w for w in {r["worker"] for r in orphans} if _launching(deps, w)}
        kept = _sweep(deps, dead)
        out += _move_on(deps, [r for r in orphans if r["worker"] not in late and r["id"] not in kept])
        orphans = [r for r in orphans if r["worker"] in late]
        if not (orphans or writing) or time.monotonic() >= end:
            return out
        time.sleep(0.2)


def _move_on(deps, orphans: list) -> list:
    """Queue or fail each of these runs of dead workers; (name, status) of those it moved."""
    out = []
    until = _retain_until(deps)
    for r in orphans:
        try:
            if _never_started(deps, r):
                if deps.engine.unclaim(r["id"], of=r["worker"]):
                    out.append((r["name"], "queued"))
                os.remove(_unstarted_path(deps, r["id"]))
                continue
            last = r["recoveries"] >= MAX_CONTINUES  # it fails now, keeping its checkout for a nudge
            status = deps.engine.recover(r["id"], r["worker"], nudge_until(deps) if last else until)
        except Exception:  # noqa: BLE001 - the row stays running for the next pass
            _log.warning("could not recover %s", r["id"], exc_info=True)
            continue
        if status:
            out.append((r["name"], status))
    return out


def _own(deps, timeout: float) -> list | None:
    """This worker's sandboxes, or None if the runtime did not list them within `timeout`."""
    found: list = []

    def ask():
        try:
            found.append([(n, tid) for n, tid, w in deps.runner.labelled() if w == deps.worker_id])
        except RuntimeError:
            _log.warning("could not list sandboxes", exc_info=True)

    thread = threading.Thread(target=ask, daemon=True)
    thread.start()
    thread.join(timeout)
    return found[0] if found else None


def remove_own(deps: object, timeout: float) -> bool:
    """Remove this worker's sandboxes in parallel, listing again until none is left. False if some
    may remain after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while True:
        mine = _own(deps, max(0.0, deadline - time.monotonic()))
        if mine is not None:
            if not mine:
                return True
            threads = [threading.Thread(target=_remove, args=(deps, n, tid), daemon=True)
                       for n, tid in mine]
            for t in threads:
                t.start()
            for t in threads:
                t.join(max(0.0, deadline - time.monotonic()))
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(0.2, left))  # back off before asking a runtime that just failed again
