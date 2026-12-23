"""Lock files that tell whether the worker owning a run is still alive."""
import fcntl
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path

from slcloud import ownership

SRC = str(Path(ownership.__file__).resolve().parents[1])
HOLD = ("import os, sys, time; sys.path.insert(0, sys.argv[1]); from slcloud import ownership\n"
        "w = ownership.hold(sys.argv[2])\n")


def _child(tmp_path, tail):
    return subprocess.Popen([sys.executable, "-c", HOLD + tail, SRC, str(tmp_path)],
                            stdout=subprocess.PIPE, text=True)


def _end(child):
    child.kill()
    child.wait(timeout=30)
    child.stdout.close()


def _dead_worker(tmp_path):
    child = _child(tmp_path, "print(w, flush=True); time.sleep(60)")
    try:
        worker = child.stdout.readline().strip()
    finally:
        _end(child)
    return worker


def test_live_worker_alive(tmp_path):
    worker = ownership.hold(str(tmp_path))
    assert ownership.alive(str(tmp_path), worker) is True
    assert (tmp_path / "workers" / worker).exists()


def test_dead_worker_not_alive(tmp_path):
    child = _child(tmp_path, "print(w, flush=True); time.sleep(60)")
    try:
        worker = child.stdout.readline().strip()
        assert ownership.alive(str(tmp_path), worker) is True
        os.kill(child.pid, signal.SIGKILL)
        child.wait(timeout=30)
        assert ownership.alive(str(tmp_path), worker) is False
    finally:
        _end(child)


def test_forked_child_does_not_keep_lock(tmp_path):
    child = _child(tmp_path, "f = os.fork()\n"
                             "if f == 0:\n    os.close(1); time.sleep(60); os._exit(0)\n"
                             "print(w, f, flush=True); time.sleep(60)")
    forked = None
    try:
        worker, pid = child.stdout.readline().split()
        forked = int(pid)
        _end(child)
        assert ownership.alive(str(tmp_path), worker) is False
    finally:
        _end(child)
        if forked:
            os.kill(forked, signal.SIGKILL)


def test_two_probes_agree(tmp_path):
    worker = _dead_worker(tmp_path)
    fd = os.open(tmp_path / "workers" / worker, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)  # another probe, mid-check
        assert ownership.alive(str(tmp_path), worker) is False
    finally:
        os.close(fd)


def test_missing_or_empty_is_dead(tmp_path):
    for worker in (None, "", "3f2a"):
        assert ownership.alive(str(tmp_path), worker) is False


def test_hold_deletes_only_dead_workers(tmp_path):
    mine = ownership.hold(str(tmp_path))
    dead = _dead_worker(tmp_path)
    new = ownership.hold(str(tmp_path))
    names = os.listdir(tmp_path / "workers")
    assert mine in names and new in names and dead not in names


def test_concurrent_holds_all_stay_alive(tmp_path):
    held, errors = [], []

    def work():
        try:
            for _ in range(20):
                held.append(ownership.hold(str(tmp_path)))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    assert all(ownership.alive(str(tmp_path), w) for w in held)


def test_hold_survives_a_file_it_cannot_clean_up(tmp_path):
    (tmp_path / "workers" / "stuck").mkdir(parents=True)  # looks dead, and unlink refuses it
    worker = ownership.hold(str(tmp_path))
    assert ownership.alive(str(tmp_path), worker) is True


def test_unopenable_lock_file_counts_as_alive(tmp_path, monkeypatch, caplog):
    worker = _dead_worker(tmp_path)
    path = str(tmp_path / "workers" / worker)
    real = os.open

    def deny(p, *a, **kw):  # not chmod: root opens a 0000 file anyway
        if p == path:
            raise PermissionError(13, "Permission denied", p)
        return real(p, *a, **kw)

    monkeypatch.setattr(os, "open", deny)
    assert ownership.alive(str(tmp_path), worker) is True
    assert worker in caplog.text
