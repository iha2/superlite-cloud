"""Whether the worker that owns a run is still alive: each worker process holds a locked file.

It holds a second one, `<id>.launch`, that the container CLI clients starting its sandboxes inherit:
such a client outlives a killed worker and may still create its container, so that lock lasts as long as
the worker or any launch of it."""

from __future__ import annotations

import fcntl
import logging
import os
import uuid

log = logging.getLogger(__name__)

_held: list[int] = []  # open for the life of the process; the kernel drops the lock when it dies
_launch: list[int] = []  # the launch locks among them
_LAUNCH = ".launch"


def _close_in_child() -> None:
    # A forked child shares the lock and would keep a dead worker "alive".
    for fd in _held:
        os.close(fd)
    _held.clear()
    _launch.clear()


os.register_at_fork(after_in_child=_close_in_child)


def _dir(data_dir: str) -> str:
    return os.path.join(data_dir, "workers")


def hold(data_dir: str) -> str:
    """Take a new worker id for this process and delete the files of dead workers."""
    workers = _dir(data_dir)
    os.makedirs(workers, exist_ok=True)
    worker = uuid.uuid4().hex
    _launch.append(_take(workers, worker + _LAUNCH))  # first: a worker seen at all has its launch file
    _take(workers, worker)
    for name in os.listdir(workers):
        if name.startswith("."):
            continue
        try:
            if not _locked(os.path.join(workers, name)):  # a launch file may outlast its worker
                os.unlink(os.path.join(workers, name))
        except OSError:  # swept by another worker, or not ours to delete: the start goes on
            pass
    return worker


def _take(workers: str, name: str) -> int:
    # Locked under a hidden name and then renamed, so no other worker ever sees it unlocked.
    new = os.path.join(workers, "." + name)
    fd = os.open(new, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    _held.append(fd)
    os.rename(new, os.path.join(workers, name))
    return fd


def inherit() -> dict:
    """Popen arguments that hand this worker's launch lock to a child that starts a container."""
    return {"pass_fds": (_launch[-1],)} if _launch else {}


def alive(data_dir: str, worker: str | None) -> bool:
    return bool(worker) and _locked(os.path.join(_dir(data_dir), worker))


def launching(data_dir: str, worker: str | None) -> bool:
    """True while the worker, or a client it started to launch a sandbox, holds its launch lock. A
    worker from before there was one has no such file."""
    return bool(worker) and _locked(os.path.join(_dir(data_dir), worker + _LAUNCH))


def _locked(path: str) -> bool:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    except OSError as e:  # e.g. another uid's 0600 file: never remove a sandbox on a guess
        log.warning("cannot open worker lock %s, counting its owner as alive: %s", path, e)
        return True
    try:
        # Shared, so two probes of a dead worker do not mistake each other for its owner.
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False
