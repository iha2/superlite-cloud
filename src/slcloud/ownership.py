"""Whether the worker that owns a run is still alive: each worker process holds a locked file."""

from __future__ import annotations

import fcntl
import logging
import os
import uuid

log = logging.getLogger(__name__)

_held: list[int] = []  # open for the life of the process; the kernel drops the lock when it dies


def _close_in_child() -> None:
    # A forked child shares the lock and would keep a dead worker "alive".
    for fd in _held:
        os.close(fd)
    _held.clear()


os.register_at_fork(after_in_child=_close_in_child)


def _dir(data_dir: str) -> str:
    return os.path.join(data_dir, "workers")


def hold(data_dir: str) -> str:
    """Take a new worker id for this process and delete the files of dead workers."""
    workers = _dir(data_dir)
    os.makedirs(workers, exist_ok=True)
    worker = uuid.uuid4().hex
    # Locked under a hidden name and then renamed, so no other worker ever sees it unlocked.
    new = os.path.join(workers, "." + worker)
    fd = os.open(new, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    _held.append(fd)
    os.rename(new, os.path.join(workers, worker))
    for name in os.listdir(workers):
        if name.startswith("."):
            continue
        try:
            if not alive(data_dir, name):
                os.unlink(os.path.join(workers, name))
        except OSError:  # swept by another worker, or not ours to delete: the start goes on
            pass
    return worker


def alive(data_dir: str, worker: str | None) -> bool:
    if not worker:
        return False
    path = os.path.join(_dir(data_dir), worker)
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
