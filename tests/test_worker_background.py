"""claude -p with its stdin closed keeps running while background work (a subagent, Bash, Monitor) is
going, and starts new turns as it finishes: the worker reads on to EOF, and the last turn counts."""
import threading
import time

from slcloud import worker
from test_worker import env, submit, texts  # noqa: F401 - the fixture and helpers of the worker tests
from test_worker_limits import set_claude

FIRST = """
import os, signal
def say(o):
    print(json.dumps(o), flush=True)
def text(t):
    say({'type': 'assistant', 'session_id': 's_1', 'message': {'content': [{'type': 'text', 'text': t}]}})
def result(t):
    say({'type': 'result', 'session_id': 's_1', 'result': t, 'is_error': False})
text('waiting for the audit')
result('waiting for the audit')
"""
SECOND = "text('audit finished')\nresult('all good')\n"


def run(env, body):
    set_claude(env, FIRST + body)
    t = submit(env, "Fix the login redirect")
    return t, worker.run_task(t, env.deps)


def test_later_turns_are_read_and_the_last_result_counts(env):
    t, r = run(env, "time.sleep(0.3)\n" + SECOND)
    assert r.status == "done", r.error
    assert ("result", "all good") in texts(env, t.id)
    assert ("text", "audit finished") in texts(env, t.id)


def test_output_while_lingering_resets_the_idle_limit(env):
    env.deps.settings.run_idle_minutes = 0.02  # 1.2 s, but a line every 0.4 s for 2.4 s
    t, r = run(env, "for _ in range(6):\n"
                    "    time.sleep(0.4)\n"
                    "    say({'type': 'system', 'subtype': 'task_progress', 'session_id': 's_1'})\n" + SECOND)
    assert r.status == "done", r.error
    assert ("result", "all good") in texts(env, t.id)


def test_killed_mid_later_turn_fails(env):
    _, r = run(env, "text('reading the report')\nos.kill(os.getpid(), signal.SIGKILL)\n")
    assert r.status == "failed"
    assert r.error == "agent was killed (exit -9), probably because the machine ran out of memory"


def test_killed_between_turns_fails(env):
    _, r = run(env, "time.sleep(0.3)\nos.kill(os.getpid(), signal.SIGKILL)\n")
    assert r.status == "failed"
    assert r.error == "agent was killed (exit -9), probably because the machine ran out of memory"


def test_nudge_while_lingering_stays_queued(env):
    closed = env.tmp / "stdin-closed"
    set_claude(env, FIRST + "while sys.stdin.readline():\n    pass\n"
                            f"open({str(closed)!r}, 'w').close()\n"
                            "time.sleep(1.5)\n" + SECOND)
    t = submit(env, "Fix the login redirect")
    added = []

    def nudge():
        end = time.monotonic() + 20
        while time.monotonic() < end and not closed.exists():
            time.sleep(0.02)
        added.append(env.eng.add_nudge(t.id, env.chris, "use v2"))

    adder = threading.Thread(target=nudge)
    adder.start()
    r = worker.run_task(t, env.deps)
    adder.join()
    assert r.status == "done", r.error
    assert ("result", "all good") in texts(env, t.id)
    assert env.store.query("SELECT status FROM nudges WHERE id=?", (added[0],))[0]["status"] == "queued"
    assert ("notice", "nudges are off") not in texts(env, t.id)


def test_idle_limit_mid_later_turn_fails(env):
    env.deps.settings.run_idle_minutes = 0.02  # 1.2 s
    _, r = run(env, "text('reading the report')\ntime.sleep(30)\n")
    assert r.status == "failed" and r.error == "no output for 0.02 min"
