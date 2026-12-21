"""Agent runs have no wall-clock limit by default: an inactivity limit, plus an optional run cap."""
import pytest

from slcloud import worker
from slcloud.config import load_settings
from test_worker import env, submit  # noqa: F401 - the fixture and helpers of the worker tests


def set_claude(env, body):
    claude = env.tmp / "bin" / "claude"
    head = claude.read_text().split("\n", 1)[0]
    claude.write_text(head + "\nimport json, sys, time\nsys.stdin.readline()\n" + body)


def jobs_seen(env, monkeypatch):
    seen = []
    real = env.deps.runner.start

    def start(job, *a, **k):
        seen.append(job)
        return real(job, *a, **k)

    monkeypatch.setattr(env.deps.runner, "start", start)
    return seen


def test_agent_job_has_no_wall_clock_limit(env, monkeypatch):
    seen = jobs_seen(env, monkeypatch)
    r = worker.run_task(submit(env, "Fix the login redirect"), env.deps)
    assert r.status == "done", r.error
    agent = [j for j in seen if j.command[0] == "claude"]
    assert agent and all(not j.timeout_s for j in agent)
    assert all(j.timeout_s == 3600 for j in seen if j.command[0] != "claude")  # short jobs keep theirs


def test_idle_limit_fails_the_run(env):
    env.deps.settings.run_idle_minutes = 0.02  # 1.2 s
    set_claude(env, "print(json.dumps({'type': 'system', 'session_id': 's_1'}), flush=True)\ntime.sleep(30)\n")
    r = worker.run_task(submit(env, "Fix the login redirect"), env.deps)
    assert r.status == "failed" and r.error == "no output for 0.02 min"


def test_output_resets_the_idle_limit(env):
    env.deps.settings.run_idle_minutes = 0.02  # 1.2 s, but a line every 0.4 s for 2.4 s
    set_claude(env, "for _ in range(6):\n"
                    "    print(json.dumps({'type': 'system', 'session_id': 's_1'}), flush=True)\n"
                    "    time.sleep(0.4)\n"
                    "print(json.dumps({'type': 'result', 'session_id': 's_1', 'result': 'ok', 'is_error': False}),"
                    " flush=True)\n")
    r = worker.run_task(submit(env, "Fix the login redirect"), env.deps)
    assert r.status == "done", r.error


def test_run_cap_fails_a_busy_run(env):
    env.deps.settings.run_max_hours = 0.0005  # 1.8 s
    set_claude(env, "while True:\n"
                    "    print(json.dumps({'type': 'system', 'session_id': 's_1'}), flush=True)\n"
                    "    time.sleep(0.2)\n")
    r = worker.run_task(submit(env, "Fix the login redirect"), env.deps)
    assert r.status == "failed" and r.error == "hit the 0.0005 h run cap"


def test_limit_settings():
    base = {"SLCLOUD_MASTER_KEY": "k"}
    s = load_settings(base)
    assert (s.run_idle_minutes, s.run_max_hours, s.nudge_background_seconds) == (60, 0, 30)
    assert load_settings({**base, "SLCLOUD_NUDGE_BACKGROUND_SECONDS": "0"}).nudge_background_seconds == 0
    s = load_settings({**base, "SLCLOUD_RUN_IDLE_MINUTES": "90", "SLCLOUD_RUN_MAX_HOURS": "8"})
    assert (s.run_idle_minutes, s.run_max_hours) == (90, 8)
    for k, v in (("SLCLOUD_RUN_IDLE_MINUTES", "-1"), ("SLCLOUD_RUN_MAX_HOURS", "x")):
        with pytest.raises(ValueError):
            load_settings({**base, k: v})


def test_limits_cover_teardown(env):
    """An agent that hangs after its result is still killed by the idle limit; its result stands."""
    import time as _t
    env.deps.settings.run_idle_minutes = 0.02  # 1.2 s
    set_claude(env, "print(json.dumps({'type': 'result', 'session_id': 's_1', 'result': 'ok',"
                    " 'is_error': False}), flush=True)\ntime.sleep(60)\n")
    t0 = _t.monotonic()
    r = worker.run_task(submit(env, "Fix the login redirect"), env.deps)
    assert _t.monotonic() - t0 < 30
    assert r.status == "done", r.error


def test_kill_kills_before_closing_a_blocked_stdin():
    """Closing stdin waits for a write blocked on a full pipe; only the kill unblocks it."""
    import threading
    killed, order = threading.Event(), []

    class Proc:
        def kill(self):
            order.append("kill")
            killed.set()

        def close_stdin(self):
            assert killed.wait(5), "close_stdin ran before the kill: it would block forever"
            order.append("close")

    class Driver:
        stopped = False
        proc = Proc()

        def stop(self):
            assert self.stopped
            self.proc.close_stdin()

    worker._kill(Driver())
    assert order == ["kill", "close"]


def _never_reads(env):
    claude = env.tmp / "bin" / "claude"
    head = claude.read_text().split("\n", 1)[0]
    claude.write_text(head + "\nimport time\ntime.sleep(60)\n")  # never reads stdin, prints nothing


def test_limits_hold_while_the_prompt_write_blocks(env):
    """A prompt bigger than the pipe buffer blocks start() when the agent never reads it."""
    import time as _t
    env.deps.settings.run_idle_minutes = 0.02  # 1.2 s
    _never_reads(env)
    t0 = _t.monotonic()
    r = worker.run_task(submit(env, "Fix the login redirect " + "x" * 300_000), env.deps)
    assert _t.monotonic() - t0 < 30
    assert r.status == "failed" and r.error == "no output for 0.02 min"


def test_cancel_holds_while_the_prompt_write_blocks(env):
    import threading
    import time as _t
    _never_reads(env)
    t = submit(env, "Fix the login redirect " + "x" * 300_000)
    threading.Timer(1.5, lambda: env.eng.cancel("w1", t.id)).start()
    t0 = _t.monotonic()
    r = worker.run_task(t, env.deps)
    assert _t.monotonic() - t0 < 30
    assert r.status == "cancelled"


def test_limits_hold_across_a_slow_launch(env, monkeypatch):
    """The limit passes before the job exists: the job is killed as it appears, before the write."""
    import time as _t
    env.deps.settings.run_idle_minutes = 0.02  # 1.2 s
    _never_reads(env)
    real = worker._Sandbox.start

    def slow(self, command):
        _t.sleep(2.5)
        return real(self, command)

    monkeypatch.setattr(worker._Sandbox, "start", slow)
    t0 = _t.monotonic()
    r = worker.run_task(submit(env, "Fix the login redirect " + "x" * 300_000), env.deps)
    assert _t.monotonic() - t0 < 30
    assert r.status == "failed" and r.error == "no output for 0.02 min"


def test_cancel_holds_while_a_nudge_write_blocks(env):
    """The agent keeps printing but never reads stdin; a big nudge blocks the pump's write."""
    import threading
    import time as _t
    set_claude(env, "for _ in range(400):\n"
                    "    print(json.dumps({'type': 'system', 'session_id': 's_1'}), flush=True)\n"
                    "    time.sleep(0.1)\n")
    t = submit(env, "Fix the login redirect")
    env.eng.add_nudge(t.id, env.chris, "y" * 300_000)
    threading.Timer(3, lambda: env.eng.cancel("w1", t.id)).start()
    t0 = _t.monotonic()
    r = worker.run_task(t, env.deps)
    assert _t.monotonic() - t0 < 30
    assert r.status == "cancelled"
