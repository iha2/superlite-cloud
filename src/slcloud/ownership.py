"""Whether the worker that owns a run is still alive: each worker process holds a locked file.

It holds a second one, `<id>.launch`, that the container CLI clients starting its sandboxes inherit:
such a client outlives a killed worker and may still create its container, so that lock lasts as long as
the worker or any launch of it.

Each host git of a worker holds one too, `<id>.git-<n>`, inherited likewise and naming its process: git
leads its own session and outlives a killed worker."""

from __future__ import annotations

import fcntl
import logging
import os
import subprocess
import uuid

log = logging.getLogger(__name__)

_held: list[int] = []  # open for the life of the process; the kernel drops the lock when it dies
_launch: list[int] = []  # the launch locks among them
_LAUNCH = ".launch"
_GIT = ".git-"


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


class GitLock:
    """The lock and record of one host git: pass `fd` to it, then tell `started` its pid."""

    def __init__(self, data_dir: str, worker: str):
        workers = _dir(data_dir)
        os.makedirs(workers, exist_ok=True)
        name = f"{worker}{_GIT}{uuid.uuid4().hex}"
        self.path = os.path.join(workers, name)
        self.fd = _take(workers, name)

    def started(self, pid: int) -> None:
        """Record the git, which leads the process group `pid`. Without it recovery can only wait."""
        try:
            start = _start_of(pid)
            if start:
                os.pwrite(self.fd, f"{pid} {start}\n".encode(), 0)
        except OSError:
            log.warning("could not record host git %d", pid, exc_info=True)

    def release(self) -> None:
        """The git has ended. Unlocked, not only closed: a detached auto-gc of it holds the file too."""
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        try:
            os.unlink(self.path)
        except OSError:  # swept already
            pass
        if self.fd in _held:  # not in a child forked since
            _held.remove(self.fd)
            os.close(self.fd)


def _start_of(pid: int) -> str | None:
    """When process `pid` started, which tells it from a later one given the same pid. None if there is
    no such process or it cannot be told."""
    try:
        if os.path.isdir("/proc/self"):
            with open(f"/proc/{pid}/stat", "rb") as fh:
                return fh.read().rsplit(b")", 1)[1].split()[19].decode()
        ps = subprocess.run(["/bin/ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                            env={"LC_ALL": "C", "TZ": "UTC0"}, timeout=10)
        return ps.stdout.strip() or None
    except (OSError, IndexError, subprocess.SubprocessError):
        return None


def _group_lives(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except OSError:  # there, but not ours to signal
        pass
    return True


def git_owners(data_dir: str) -> set[str]:
    """The workers, dead or alive, that have a host git record."""
    try:
        names = os.listdir(_dir(data_dir))
    except FileNotFoundError:
        return set()
    return {n.split(_GIT)[0] for n in names if _GIT in n and not n.startswith(".")}


def gits(data_dir: str, worker: str | None) -> list[tuple[str, int | None]]:
    """(record, process group) of each host git of `worker` that may still run. The group is given only
    when it is proven to be that git: its lock is held and the process with its pid started when it did.
    A lock held after git and its whole group ended is a detached helper's, such as auto-gc: left out."""
    if not worker:
        return []
    workers, found = _dir(data_dir), []
    try:
        names = os.listdir(workers)
    except FileNotFoundError:
        return []
    for name in names:
        path = os.path.join(workers, name)
        if not name.startswith(worker + _GIT) or not _locked(path):
            continue
        try:
            with open(path) as fh:
                pid, start = fh.read().strip().split(" ", 1)
            pid = int(pid)
        except (OSError, ValueError):  # not recorded (yet, or ever)
            found.append((path, None))
            continue
        if pid > 1 and _start_of(pid) == start:
            found.append((path, pid))
        elif pid <= 1 or _group_lives(pid):
            found.append((path, None))
    return found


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
