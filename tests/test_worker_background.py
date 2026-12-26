"""claude -p with its stdin closed keeps running while background work (a subagent, Bash, Monitor) is
going, and starts new turns as it finishes: the worker reads on to EOF, and the last turn counts."""
import json
import threading
import time
from pathlib import Path

import pytest

from slcloud import worker
from slcloud.drivers.claude import ClaudeDriver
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
def task(sub, **kw):
    say({'type': 'system', 'subtype': sub, 'task_id': 'a1', 'session_id': 's_1', **kw})
text('waiting for the audit')
"""
AUDIT = "task('task_started', tool_use_id='toolu_1', is_backgrounded=True)\n"
WAIT = "result('waiting for the audit')\n"
SECOND = "text('audit finished')\nresult('all good')\n"


def run(env, body, before=AUDIT):
    set_claude(env, FIRST + before + WAIT + body)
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
    set_claude(env, FIRST + AUDIT + WAIT + "task('task_notification', status='completed')\n" + SECOND
                            + "while sys.stdin.readline():\n    pass\n"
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


@pytest.mark.parametrize("ending, code", [("sys.exit(1)", 1), ("os.kill(os.getpid(), signal.SIGTERM)", -15)])
def test_unexpected_exit_between_turns_fails(env, ending, code):
    _, r = run(env, f"print('lost the API', file=sys.stderr, flush=True)\ntime.sleep(0.3)\n{ending}\n")
    assert r.status == "failed"
    assert r.error == f"agent failed (exit {code}): lost the API"


def test_a_nudge_stuck_in_the_pipe_does_not_stop_the_reader(env):
    env.deps.settings.run_idle_minutes = 0.03  # 1.8 s
    up = env.tmp / "up"
    set_claude(env, f"open({str(up)!r}, 'w').close()\ntime.sleep(1)\n" + FIRST + AUDIT + WAIT  # never reads stdin again
               + "for _ in range(8):\n"
                 "    time.sleep(0.4)\n"
                 "    say({'type': 'system', 'subtype': 'task_progress', 'session_id': 's_1'})\n" + SECOND)
    t = submit(env, "Fix the login redirect")

    def nudge():
        end = time.monotonic() + 20
        while time.monotonic() < end and not up.exists():
            time.sleep(0.02)
        for _ in range(60):
            env.eng.add_nudge(t.id, env.chris, "x" * 3900)

    adder = threading.Thread(target=nudge)
    adder.start()
    r = worker.run_task(t, env.deps)
    adder.join()
    assert r.status == "done", r.error
    assert ("result", "all good") in texts(env, t.id)


@pytest.mark.parametrize("before", ["", AUDIT + "task('task_notification', status='completed')\n"
                                            "result('interim')\ntext('it is done')\n"])
@pytest.mark.parametrize("ending", ["sys.exit(1)", "os.kill(os.getpid(), signal.SIGKILL)"])
def test_a_bad_exit_with_no_work_left_keeps_the_result(env, before, ending):
    t, r = run(env, f"time.sleep(0.3)\n{ending}\n", before)
    assert r.status == "done", r.error
    assert ("result", "waiting for the audit") in texts(env, t.id)


def test_killed_before_the_turn_that_reports_finished_work_fails(env):
    _, r = run(env, "task('task_notification', status='completed')\nos.kill(os.getpid(), signal.SIGKILL)\n")
    assert r.status == "failed" and r.error.startswith("agent was killed (exit -9)")


def test_a_later_turn_that_dies_reports_stderr_not_the_interim_text(env):
    _, r = run(env, "text('reading')\nprint('lost the API', file=sys.stderr, flush=True)\nsys.exit(1)\n")
    assert r.status == "failed" and r.error == "agent failed (exit 1): lost the API"


def test_death_after_a_moved_call_reports_stderr_not_the_interim_text(env, monkeypatch):
    real = ClaudeDriver._line_events
    monkeypatch.setattr(ClaudeDriver, "_line_events",  # as while a call that a nudge moved still runs
                        lambda self, e: [] if e.get("type") == "result" else real(self, e))
    _, r = run(env, "print('lost the API', file=sys.stderr, flush=True)\nsys.exit(1)\n")
    assert r.status == "failed" and r.error == "agent failed (exit 1): lost the API"


def test_an_error_result_in_a_later_turn_fails(env):
    _, r = run(env, "text('reading')\nsay({'type': 'result', 'session_id': 's_1', 'result': 'boom', 'is_error': True})\n")
    assert r.status == "failed" and "boom" in r.error


def test_run_cap_in_a_later_turn_fails(env):
    env.deps.settings.run_max_hours = 0.0005  # 1.8 s
    _, r = run(env, "text('reading')\ntime.sleep(30)\n")
    assert r.status == "failed" and r.error == "hit the 0.0005 h run cap"


def test_a_limit_between_turns_keeps_the_result_and_says_so(env):
    env.deps.settings.run_max_hours = 0.0005  # 1.8 s; waiting is not idle, so only the run cap hits
    t, r = run(env, "time.sleep(30)\n")
    assert r.status == "done", r.error
    why = "background work was stopped: hit the 0.0005 h run cap"
    assert ("notice", why) in texts(env, t.id)


def test_subagent_output_between_turns_is_not_a_new_turn(env):
    t, r = run(env, "say({'type': 'assistant', 'session_id': 's_1', 'parent_tool_use_id': 'toolu_1',"
                    " 'message': {'content': [{'type': 'text', 'text': 'auditing'}]}})\n"
                    "task('task_notification', status='completed')\n")
    assert r.status == "done", r.error
    assert ("result", "waiting for the audit") in texts(env, t.id)


def test_cancel_while_lingering_stops_at_once(env):
    up = env.tmp / "up"
    set_claude(env, FIRST + AUDIT + WAIT + f"open({str(up)!r}, 'w').close()\ntime.sleep(30)\n")
    t = submit(env, "Fix the login redirect")

    def cancel():
        end = time.monotonic() + 20
        while time.monotonic() < end and not up.exists():
            time.sleep(0.02)
        env.eng.cancel("w1", t.id)

    canceller = threading.Thread(target=cancel)
    began = time.monotonic()
    canceller.start()
    worker.run_task(t, env.deps)
    canceller.join()
    assert time.monotonic() - began < 20
    assert env.store.query("SELECT status FROM tasks WHERE id=?", (t.id,))[0]["status"] == "cancelled"


def test_worker_stop_while_lingering_hands_nothing_back(env):
    up = env.tmp / "up"
    set_claude(env, FIRST + AUDIT + WAIT + f"open({str(up)!r}, 'w').close()\ntime.sleep(30)\n")
    t = submit(env, "Fix the login redirect")
    th = threading.Thread(target=worker.run_task, args=(t, env.deps))
    th.start()
    end = time.monotonic() + 20
    while time.monotonic() < end and not up.exists():
        time.sleep(0.02)
    worker.stop_attempts(env.deps)
    th.join(20)
    assert not th.is_alive()
    got = env.store.query("SELECT status, error FROM tasks WHERE id=?", (t.id,))[0]
    assert (got["status"], got["error"]) == ("failed", worker.STOPPED)
    assert not {"result", "handback"} & {k for k, _ in texts(env, t.id)}


def track(*events):
    d = ClaudeDriver(lambda argv: None)
    for e in events:
        d.observe(e if isinstance(e, str) else json.dumps(e))
    return d


def task(sub, **kw):
    return {"type": "system", "subtype": sub, "task_id": "a1", **kw}


START = task("task_started", tool_use_id="toolu_1", is_backgrounded=True)
FRONT = task("task_started", tool_use_id="toolu_1", is_backgrounded=False)
ENDED = task("task_notification", status="completed")
MOVED = task("task_updated", patch={"is_backgrounded": True})
TURN = {"type": "system", "subtype": "init"}
RESULT = {"type": "result", "result": "ok", "is_error": False}


@pytest.mark.parametrize("events, unfinished", [
    ([TURN, START, RESULT], True),
    ([TURN, START, RESULT, ENDED], True),
    ([TURN, START, RESULT, ENDED, TURN, RESULT], False),
    ([TURN, START, RESULT, ENDED, {**RESULT, "origin": {"kind": "task-notification"}}], False),  # no turn start seen
    ([TURN, FRONT, ENDED, RESULT], False),
    ([TURN, FRONT, MOVED, RESULT], True),  # moved to the background later
    ([TURN, task("task_started", tool_use_id="toolu_1", task_type="monitor"), RESULT], True),  # no flag
    # ended during the turn: claude may still start one to report it, so it stays unfinished
    ([TURN, START, ENDED, RESULT], True),
    # resumed under the same id, in front and then moved
    ([TURN, START, RESULT, ENDED, TURN, FRONT, MOVED, RESULT], True),
    # resumed and ended again inside the turn that reports its first end
    ([TURN, START, RESULT, ENDED, TURN, START, ENDED, RESULT], True),
    # a subagent's own shell: it reports to that subagent, not in a turn of the main session
    ([TURN, {"type": "assistant", "parent_tool_use_id": "toolu_0", "message": {"content": [
        {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}]}}, START, RESULT], True),
    ([TURN, {"type": "assistant", "parent_tool_use_id": "toolu_0", "message": {"content": [
        {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}]}}, START, ENDED, RESULT], False),
])
def test_what_counts_as_unfinished_background_work(events, unfinished):
    assert track(*events).unfinished is unfinished


@pytest.mark.parametrize("depth", [{}, {"spawn_depth": 2}])
@pytest.mark.parametrize("answered_first", [False, True])
def test_a_subagents_task_resumed_by_the_main_session_is_reported_there(depth, answered_first):
    nested = {"type": "assistant", "parent_tool_use_id": "toolu_0", "message": {"content": [
        {"type": "tool_use", "id": "toolu_1", "name": "Agent", "input": {}}]}}
    top = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "toolu_2", "name": "SendMessage", "input": {}}]}}
    told = [{"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_2"}]}}]
    again = task("task_started", tool_use_id="toolu_2", is_backgrounded=True, **depth)
    events = [TURN, nested, {**START, **depth}, ENDED, top, *(told if answered_first else []), again, RESULT, ENDED]
    assert track(*events).unfinished is True


@pytest.mark.parametrize("tool", [{"tool_use_id": "toolu_2"}, {}])
def test_a_subagents_task_it_resumes_itself_stays_its_own(tool):
    calls = [{"type": "assistant", "parent_tool_use_id": "toolu_0", "message": {"content": [
        {"type": "tool_use", "id": i, "name": "Agent", "input": {}}]}} for i in ("toolu_1", "toolu_2")]
    again = task("task_started", is_backgrounded=True, **tool)
    assert track(TURN, *calls, START, ENDED, again, ENDED, RESULT).unfinished is False


def test_a_resumed_task_in_the_background_list_has_its_new_owner():
    nested = {"type": "assistant", "parent_tool_use_id": "toolu_0", "message": {"content": [
        {"type": "tool_use", "id": "toolu_1", "name": "Agent", "input": {}}]}}
    listed = {"type": "system", "subtype": "background_tasks_changed", "tasks": [{"task_id": "a1"}]}
    empty = {**listed, "tasks": []}
    again = task("task_started", tool_use_id="toolu_2", is_backgrounded=True)
    d = track(TURN, nested, START, listed, empty)
    assert d.running_background() == [] and not d.unfinished  # the subagent's own
    for e in (again, listed):
        d.observe(json.dumps(e))
    assert [t for t, _ in d.running_background()] == ["a1"]
    for e in (RESULT, empty):  # only the list says it ended
        d.observe(json.dumps(e))
    assert d.running_background() == [] and d.unfinished  # the main session is still owed its turn


def test_a_late_answer_about_an_ended_call_does_not_hold_its_resumed_task():
    use = {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}]}}
    d = track(TURN, use, FRONT)
    d._asked["r1"] = "toolu_1"
    for e in (ENDED, task("task_started", tool_use_id="toolu_2", is_backgrounded=True),
              {"type": "control_response", "response": {"request_id": "r1", "subtype": "success",
                                                        "response": {"backgrounded": True}}}):
        d.observe(json.dumps(e))
    assert d.events(json.dumps(RESULT)) == [{"kind": "status", "status": "done"}]


USE = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}]}}
USE_2 = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "toolu_2", "name": "Bash", "input": {}}]}}
AGAIN = task("task_started", tool_use_id="toolu_2", is_backgrounded=False)


def answer(rid, moved):
    return {"type": "control_response", "response": {"request_id": rid, "subtype": "success",
                                                     "response": {"backgrounded": moved}}}


def moving(*events):
    """A driver that asked claude to move toolu_1 (r1) and toolu_2 (r2), fed `events` after the first start."""
    d = track(TURN, USE, FRONT)
    d._asked.update(r1="toolu_1", r2="toolu_2")
    for e in events:
        d.observe(json.dumps(e))
    return d


def test_a_late_refusal_about_an_ended_call_frees_the_resumed_task():
    d = moving(MOVED, ENDED, USE_2, AGAIN, answer("r1", False))
    assert d.events(json.dumps(RESULT)) == [{"kind": "status", "status": "done"}]


def test_a_late_refusal_about_an_ended_call_keeps_the_resumed_tasks_own_hold():
    d = moving(ENDED, USE_2, AGAIN, answer("r2", True), answer("r1", False))
    assert d.events(json.dumps(RESULT)) == []  # toolu_2 was moved and still runs


def test_a_late_refusal_about_an_ended_call_keeps_the_turn_the_resumed_task_is_owed():
    d = moving(ENDED, USE_2, AGAIN, answer("r2", True), ENDED, answer("r1", False))
    assert d.events(json.dumps(RESULT)) == []  # claude still owes the turn that reports toolu_2


@pytest.mark.parametrize("nested", [True, False])
def test_a_second_start_of_a_running_task_keeps_its_owner(nested):
    sub = {"type": "assistant", "parent_tool_use_id": "toolu_0", "message": {"content": [
        {"type": "tool_use", "id": "toolu_1" if nested else "toolu_2", "name": "Agent", "input": {}}]}}
    top = USE_2 if nested else USE
    again = task("task_started", tool_use_id="toolu_2", is_backgrounded=True)
    assert track(TURN, sub, top, START, again, RESULT, ENDED).unfinished is not nested


def test_a_refusal_frees_the_call_it_names_after_a_second_start():
    d = moving(MOVED, USE_2, AGAIN, ENDED, answer("r1", False))
    assert d.events(json.dumps(RESULT)) == [{"kind": "status", "status": "done"}]


def test_a_refusal_keeps_the_turn_an_earlier_call_of_the_task_is_owed():
    d = moving(answer("r1", True), ENDED, USE_2, AGAIN, MOVED, ENDED, answer("r2", False))
    assert d.events(json.dumps(RESULT)) == []  # claude still owes the turn that reports toolu_1


@pytest.mark.parametrize("tool", [{"tool_use_id": "toolu_2"}, {}, {"tool_use_id": ["x"]}])
def test_a_second_start_of_a_call_still_running_keeps_its_hold(tool):
    d = moving(task("task_started", is_backgrounded=True, **tool), answer("r1", True))
    assert d.events(json.dumps(RESULT)) == []


def test_a_limit_while_a_moved_call_runs_fails(env):
    env.deps.settings.run_idle_minutes = 0.03  # 1.8 s
    env.deps.settings.nudge_background_seconds = 0.01
    up = env.tmp / "up"
    set_claude(env, FIRST +
               "say({'type': 'assistant', 'session_id': 's_1', 'message': {'content': [{'type': 'tool_use',"
               " 'id': 'toolu_1', 'name': 'Bash', 'input': {'command': 'make'}}]}})\n"
               "task('task_started', tool_use_id='toolu_1', is_backgrounded=False)\n"
               f"open({str(up)!r}, 'w').close()\n"
               "while True:\n"
               "    m = json.loads(sys.stdin.readline())\n"
               "    if m['type'] == 'control_request':\n"
               "        break\n"
               "say({'type': 'control_response', 'response': {'subtype': 'success',"
               " 'request_id': m['request_id'], 'response': {'backgrounded': True}}})\n" + WAIT + "time.sleep(30)\n")
    t = submit(env, "Fix the login redirect")

    def nudge():
        end = time.monotonic() + 20
        while time.monotonic() < end and not up.exists():
            time.sleep(0.02)
        env.eng.add_nudge(t.id, env.chris, "use v2")

    adder = threading.Thread(target=nudge)
    adder.start()
    r = worker.run_task(t, env.deps)
    adder.join()
    assert r.status == "failed" and r.error == "no output for 0.03 min"
    assert any(k == "notice" and "moved a" in str(v) for k, v in texts(env, t.id))


def test_nested_subagents_leave_nothing_unfinished():
    lines = (Path(__file__).parent / "fixtures" / "claude_stream_nested.jsonl").read_text().splitlines()
    assert track(*lines).unfinished is False


DONE_TASK = "task('task_notification', status='completed')\n"


def test_stdin_stays_open_while_background_work_runs(env):
    t, r = run(env, "import select\n"
                    "time.sleep(0.5)\n"
                    "assert not select.select([sys.stdin], [], [], 0)[0], 'stdin was closed'\n"
               + DONE_TASK + SECOND)
    assert r.status == "done", r.error
    assert ("result", "all good") in texts(env, t.id)


def test_waiting_is_not_idle(env):
    env.deps.settings.run_idle_minutes = 0.02  # 1.2 s
    t, r = run(env, "time.sleep(3)\n" + DONE_TASK + SECOND)
    assert r.status == "done", r.error
    assert ("result", "all good") in texts(env, t.id)


@pytest.mark.parametrize("setting, told", [("background_remind_minutes", "still waiting for background work"),
                                          ("background_max_hours", "stopped background work after")])
def test_a_long_wait_tells_the_agent(env, setting, told):
    setattr(env.deps.settings, setting, 0.02 if setting.endswith("minutes") else 0.0003)  # about 1 s
    t, r = run(env, "while True:\n"
                    "    got = json.loads(sys.stdin.readline())\n"
                    "    if got['type'] == 'user':\n"
                    "        break\n" + DONE_TASK + SECOND)
    assert r.status == "done", r.error
    assert ("result", "all good") in texts(env, t.id)
    assert any(kind == "notice" and text.startswith(told) for kind, text in texts(env, t.id))


@pytest.mark.parametrize("answer, waiting_on", [("Plan ready. Reply approve to start", "plan"),
                                               ("Web or mobile?\\nReply to answer", "question")])
def test_a_plan_or_question_pauses_at_once_with_work_still_running(env, monkeypatch, answer, waiting_on):
    monkeypatch.setattr(worker, "_PAUSE_GRACE", 0.5)
    set_claude(env, FIRST + AUDIT + f"result('{answer}')\n" + "time.sleep(60)\n")
    env.eng.submit("w1", env.remote, "plan it", "claude", "main", owner=env.chris, orchestrator="human")
    began = time.monotonic()
    r = worker.run_task(env.eng.claim(), env.deps)
    assert time.monotonic() - began < 30
    assert (r.status, r.waiting_on) == ("waiting", waiting_on), r.error


def test_an_error_turn_with_work_still_running_does_not_wait_for_it(env, monkeypatch):
    monkeypatch.setattr(worker, "_PAUSE_GRACE", 0.5)
    set_claude(env, FIRST + AUDIT +
               "say({'type': 'result', 'session_id': 's_1', 'result': 'API Error: overloaded', 'is_error': True})\n"
               "time.sleep(90)\n")
    t = submit(env, "Fix the login redirect")
    began = time.monotonic()
    r = worker.run_task(t, env.deps)
    assert time.monotonic() - began < 60
    assert r.status == "failed" and "overloaded" in r.error
