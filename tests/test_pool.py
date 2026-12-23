import logging
import threading
import time
from types import SimpleNamespace

import pytest

from slcloud import pool
from slcloud.errors import BadTransition


def task(i):
    return SimpleNamespace(id=f"t_{i}")


def test_empty_pool_is_free_and_drained():
    p = pool.Pool(1)
    assert p.wait_free(0.1) is True
    assert p.drain(5) is True
    assert len(p) == 0


def test_never_over_limit():
    p, lock, now, high = pool.Pool(3), threading.Lock(), [0], [0]
    full = threading.Barrier(3)

    def job(t):
        with lock:
            now[0] += 1
            high[0] = max(high[0], now[0])
        full.wait(30)
        with lock:
            now[0] -= 1

    for i in range(12):
        assert p.wait_free(30)
        p.run(task(i), job)
    assert p.drain(30)
    assert high[0] == 3


def test_full_pool_times_out():
    p, release = pool.Pool(1), threading.Event()
    p.run(task(1), lambda t: release.wait(30))
    try:
        assert len(p) == 1
        assert p.wait_free(0.05) is False
        assert p.drain(0.05) is False
    finally:
        release.set()
    assert p.drain(30)


def test_runs_on_named_daemon_thread():
    p, seen = pool.Pool(1), []

    def job(t):
        cur = threading.current_thread()
        seen.append((t.id, cur.name, cur.daemon))

    p.run(task(1), job)
    assert p.drain(30)
    assert seen == [("t_1", "run-t_1", True)]


def test_slot_freed_on_error(caplog):
    p = pool.Pool(1)

    def boom(t):
        raise RuntimeError("boom")

    p.run(task(1), boom)
    assert p.drain(30)
    assert len(p) == 0
    assert p.wait_free(0.1)
    [record] = caplog.records
    assert record.name == "slcloud.pool" and record.levelno == logging.ERROR
    assert "t_1" in record.getMessage() and "boom" in caplog.text


def test_bad_transition_is_silent(caplog, capsys):
    p = pool.Pool(1)

    def stopped(t):
        raise BadTransition("stopped")

    p.run(task(1), stopped)
    assert p.drain(30)
    out = capsys.readouterr()
    assert not caplog.records and out.out == "" and out.err == ""


def test_slot_freed_when_thread_cannot_start(monkeypatch):
    p = pool.Pool(1)

    def fail(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", fail)
    with pytest.raises(RuntimeError):
        p.run(task(1), lambda t: None)
    assert len(p) == 0
    assert p.wait_free(0.1)


def test_same_task_twice_holds_two_slots():
    p, first, second = pool.Pool(2), threading.Event(), threading.Event()
    p.run(task(1), lambda t: first.wait(30))
    p.run(task(1), lambda t: second.wait(30))
    try:
        assert len(p) == 2
        first.set()
        assert p.wait_free(30)
        assert len(p) == 1  # the second run still holds its slot
    finally:
        first.set()
        second.set()
    assert p.drain(30)


def test_wakes_when_slot_frees():
    p, release, ended = pool.Pool(1), threading.Event(), []

    def job(t):
        release.wait(30)
        ended.append(time.monotonic())

    p.run(task(1), job)
    timer = threading.Timer(0.2, release.set)
    timer.start()
    assert p.wait_free(30)
    assert time.monotonic() - ended[0] < 0.2
    timer.join(30)
