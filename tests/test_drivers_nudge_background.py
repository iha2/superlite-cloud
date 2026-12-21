"""Claude nudges work like Claude Code's own mid-turn messages: a nudge that arrives during a long
foreground tool call moves that call to the background (it keeps running), the agent reads the nudge
at once, and the nudge counts as delivered only when claude echoes it back (--replay-user-messages).
Event shapes are the ones claude 2.1.325 printed in a live probe."""
import json

from slcloud.drivers import get_driver


class FakeProc:
    def __init__(self):
        self.written = []

    def write(self, text):
        self.written.append(text)

    def lines(self):
        return iter(())

    def close_stdin(self):
        pass


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(after=30):
    proc, clock = FakeProc(), Clock()
    d = get_driver("claude", lambda argv: proc)
    d._clock = clock
    d.background_after = after
    resumed, notices = [], []
    d.on_resume = resumed.append
    d.on_notice = notices.append
    d.start("go")
    return d, proc, clock, resumed, notices


def feed(d, obj):
    line = json.dumps(obj)
    d.observe(line)
    return d.events(line)


def tool_use(tid="toolu_1", name="Bash", parent=None):
    return {"type": "assistant", "parent_tool_use_id": parent, "session_id": "s",
            "message": {"content": [{"type": "tool_use", "id": tid, "name": name,
                                     "input": {"command": "sleep 540"}}]}}


def task_started(tid="toolu_1", task="b1"):
    return {"type": "system", "subtype": "task_started", "task_id": task, "tool_use_id": tid,
            "is_backgrounded": False, "task_type": "local_bash"}


def tool_result(tid="toolu_1"):
    return {"type": "user", "parent_tool_use_id": None,
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}}


def replay(text):
    return {"type": "user", "isReplay": True, "parent_tool_use_id": None,
            "message": {"role": "user", "content": text}}


def controls(proc):
    return [json.loads(w) for w in proc.written if json.loads(w).get("type") == "control_request"]


def backgrounded(req_id, ok=True):
    return {"type": "control_response",
            "response": {"subtype": "success", "request_id": req_id, "response": {"backgrounded": ok}}}


def result(text="done", origin=None):
    e = {"type": "result", "subtype": "success", "result": text, "is_error": False, "session_id": "s"}
    if origin:  # claude 2.1.325 marks the turn it starts for a finished background task
        e["origin"] = {"kind": origin, "producer": "session-task"}
    return e


DONE = [{"kind": "status", "status": "done"}]


def test_argv_replays_user_messages():
    d, proc, *_ = make()
    assert "--replay-user-messages" in d.argv("x")


def test_nudge_is_queued_until_claude_echoes_it():
    d, proc, clock, resumed, _ = make()
    assert d.nudge("use v2") == "queued"
    assert json.loads(proc.written[-1])["message"]["content"] == "use v2"
    feed(d, replay("go"))  # the prompt's own echo is not a nudge
    assert resumed == []
    feed(d, replay("use v2"))
    assert resumed == [1]


def test_two_nudges_echoed_together_count_both():
    d, proc, clock, resumed, _ = make()
    d.nudge("one")
    d.nudge("two")
    feed(d, replay("one\n\ntwo"))
    assert resumed == [2]


def test_long_tool_is_backgrounded_when_a_nudge_arrives():
    d, proc, clock, resumed, notices = make()
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 31
    d.nudge("stop and read this")
    [req] = controls(proc)
    assert req["request"] == {"subtype": "background_tasks", "tool_use_id": "toolu_1"}
    feed(d, backgrounded(req["request_id"]))
    assert notices == ["a nudge moved a 31 s Bash call to the background"]
    feed(d, tool_result())
    feed(d, replay("stop and read this"))
    assert resumed == [1]


def test_young_tool_waits_then_is_backgrounded_once_it_passes_the_threshold():
    d, proc, clock, resumed, notices = make()
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 5
    d.nudge("hi")
    assert controls(proc) == []
    clock.t += 20
    d.tick()
    assert controls(proc) == []
    clock.t += 300
    d.tick()
    d.tick()
    [req] = controls(proc)  # asked once, not on every tick
    feed(d, backgrounded(req["request_id"]))
    assert notices == ["a nudge moved a 5 min Bash call to the background"]


def test_no_background_after_the_nudge_was_seen():
    d, proc, clock, *_ = make()
    feed(d, tool_use())
    feed(d, task_started())
    d.nudge("hi")
    feed(d, replay("hi"))
    clock.t += 100
    d.tick()
    assert controls(proc) == []


def test_finished_tool_is_not_backgrounded():
    d, proc, clock, *_ = make()
    feed(d, tool_use())
    feed(d, task_started())
    feed(d, tool_result())
    clock.t += 100
    d.nudge("hi")
    assert controls(proc) == []


def test_tool_without_a_task_waits_as_before():
    """Only tools claude runs as a task (Bash, subagents) can move to the background."""
    d, proc, clock, *_ = make()
    feed(d, tool_use(name="WebFetch"))
    clock.t += 100
    d.nudge("hi")
    assert controls(proc) == []


def test_subagent_tool_calls_are_not_backgrounded_directly():
    d, proc, clock, *_ = make()
    feed(d, tool_use("toolu_sub", parent="toolu_agent"))
    feed(d, task_started("toolu_sub", "b9"))
    clock.t += 100
    d.nudge("hi")
    assert controls(proc) == []


def test_zero_threshold_never_backgrounds():
    d, proc, clock, *_ = make(after=0)
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 1000
    d.nudge("hi")
    d.tick()
    assert controls(proc) == []


def test_refused_background_is_quiet():
    d, proc, clock, resumed, notices = make()
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 40
    d.nudge("hi")
    [req] = controls(proc)
    assert feed(d, backgrounded(req["request_id"], ok=False)) == []
    assert notices == []
    assert feed(d, result()) == [{"kind": "status", "status": "done"}]


def _backgrounded_run():
    d, proc, clock, resumed, notices = make()
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 60
    d.nudge("hi")
    [req] = controls(proc)
    feed(d, backgrounded(req["request_id"]))
    feed(d, {"type": "system", "subtype": "task_updated", "task_id": "b1", "patch": {"is_backgrounded": True}})
    feed(d, tool_result())
    feed(d, replay("hi"))
    return d


def test_turn_end_waits_for_the_call_the_nudge_backgrounded():
    """The agent may end its turn while the moved call still runs; claude starts a new turn when it
    finishes, so that turn end is not the end of the run."""
    d = _backgrounded_run()
    assert feed(d, result("PONG")) == []
    feed(d, {"type": "system", "subtype": "task_notification", "task_id": "b1", "tool_use_id": "toolu_1",
             "status": "completed"})
    assert feed(d, result("tests passed", origin="task-notification")) == DONE
    assert d.result().text == "tests passed"


def test_turn_end_waits_until_a_status_patch_ends_the_call():
    d = _backgrounded_run()
    feed(d, {"type": "system", "subtype": "task_updated", "task_id": "b1", "patch": {"status": "killed"}})
    assert feed(d, result()) == []  # claude still owes the turn that reports the end
    assert feed(d, result(origin="task-notification")) == DONE


def test_agent_backgrounded_tasks_do_not_hold_the_run():
    d, proc, clock, *_ = make()
    feed(d, {"type": "system", "subtype": "task_started", "task_id": "b5", "tool_use_id": "toolu_5",
             "is_backgrounded": True, "task_type": "local_bash"})
    feed(d, {"type": "system", "subtype": "background_tasks_changed", "tasks": [{"task_id": "b5"}]})
    assert feed(d, result()) == [{"kind": "status", "status": "done"}]


def test_control_lines_and_replays_emit_no_feed_events():
    d, proc, clock, *_ = make()
    assert feed(d, replay("go")) == []
    assert feed(d, backgrounded("nope")) == []


def test_hold_survives_claudes_real_event_order():
    """claude 2.1.325 prints background_tasks_changed and task_updated {is_backgrounded} before the
    control_response; the run must still wait for the moved call."""
    d, proc, clock, resumed, notices = make()
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 60
    d.nudge("hi")
    [req] = controls(proc)
    feed(d, {"type": "system", "subtype": "background_tasks_changed", "tasks": [{"task_id": "b1"}]})
    feed(d, {"type": "system", "subtype": "task_updated", "task_id": "b1", "patch": {"is_backgrounded": True}})
    feed(d, backgrounded(req["request_id"]))
    feed(d, tool_result())
    feed(d, replay("hi"))
    assert notices == ["a nudge moved a 1 min Bash call to the background"]
    assert feed(d, result("PONG")) == []
    feed(d, {"type": "system", "subtype": "task_notification", "task_id": "b1", "status": "completed"})
    assert feed(d, result("done", origin="task-notification")) == DONE


def test_opening_prompt_replay_does_not_deliver_a_nudge_it_contains():
    """review: Copilot - substring matching let the prompt's replay mark a short nudge read."""
    proc, clock = FakeProc(), Clock()
    d = get_driver("claude", lambda argv: proc)
    d._clock, resumed = clock, []
    d.on_resume = resumed.append
    d.start("please fix the tests")
    d.nudge("tests")
    feed(d, replay("please fix the tests"))
    assert resumed == []
    feed(d, replay("tests"))
    assert resumed == [1]


def test_replay_matches_whole_messages_in_order():
    d, proc, clock, resumed, _ = make()
    d.nudge("one")
    d.nudge("two")
    feed(d, replay("on"))  # part of a message is not that message
    assert resumed == []
    feed(d, replay("one"))
    assert resumed == [1]
    d.nudge("three")
    feed(d, replay("three"))  # claude takes messages in order: "two" was taken before "three"
    assert resumed == [1, 2]


def test_refused_request_drops_the_provisional_hold():
    """review: Copilot - claude marked the call backgrounded, then refused our request."""
    d, proc, clock, resumed, notices = make()
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 60
    d.nudge("hi")
    [req] = controls(proc)
    feed(d, {"type": "system", "subtype": "task_updated", "task_id": "b1", "patch": {"is_backgrounded": True}})
    feed(d, backgrounded(req["request_id"], ok=False))
    assert notices == []
    assert feed(d, result()) == [{"kind": "status", "status": "done"}]


def test_error_response_drops_the_provisional_hold():
    d, proc, clock, *_ = make()
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 60
    d.nudge("hi")
    [req] = controls(proc)
    feed(d, {"type": "system", "subtype": "task_updated", "task_id": "b1", "patch": {"is_backgrounded": True}})
    feed(d, {"type": "control_response", "response": {"subtype": "error", "request_id": req["request_id"],
                                                      "error": "no such task"}})
    assert feed(d, result()) == [{"kind": "status", "status": "done"}]


def test_notice_keeps_name_and_age_when_the_tool_result_comes_first():
    d, proc, clock, resumed, notices = make()
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 125
    d.nudge("hi")
    [req] = controls(proc)
    feed(d, tool_result())
    feed(d, backgrounded(req["request_id"]))
    assert notices == ["a nudge moved a 2 min Bash call to the background"]
    assert feed(d, result("ack")) == []  # review: Copilot - the call still runs, so the run goes on
    feed(d, {"type": "system", "subtype": "task_notification", "task_id": "b1", "status": "completed"})
    assert feed(d, result("done", origin="task-notification")) == DONE


def test_call_that_finishes_mid_turn_still_waits_for_the_completion_turn():
    """review: Copilot - claude can report the end before the current turn's result and still start
    another turn for it (tests/fixtures/claude_stream_agents.jsonl lines 14-18)."""
    d = _backgrounded_run()
    feed(d, {"type": "system", "subtype": "task_updated", "task_id": "b1", "patch": {"status": "completed"}})
    feed(d, {"type": "system", "subtype": "task_notification", "task_id": "b1", "status": "completed"})
    assert feed(d, result("still waiting")) == []
    assert feed(d, result("all done", origin="task-notification")) == DONE
    assert d.result().text == "all done"


def test_error_result_ends_the_run_even_while_a_moved_call_runs():
    """review: Copilot - errors are never deferred."""
    d = _backgrounded_run()
    err = {"type": "result", "subtype": "error_during_execution", "is_error": True, "errors": ["boom"]}
    assert feed(d, err) == [{"kind": "status", "status": "error"}]
    assert not d.result().ok


def test_late_success_response_does_not_hold_a_finished_call():
    """review: Copilot - a terminal patch before the control_response must not be undone by it."""
    d, proc, clock, resumed, notices = make()
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 60
    d.nudge("hi")
    [req] = controls(proc)
    feed(d, {"type": "system", "subtype": "task_updated", "task_id": "b1", "patch": {"status": "completed"}})
    feed(d, backgrounded(req["request_id"]))
    feed(d, tool_result())
    assert feed(d, result()) == DONE


def test_completion_arriving_during_another_completion_turn_is_kept():
    """review: Copilot - B ends during the turn that reports A; B still needs its own turn."""
    d, proc, clock, resumed, notices = make()
    for tid, task in (("toolu_1", "b1"), ("toolu_2", "b2")):
        feed(d, tool_use(tid))
        feed(d, task_started(tid, task))
    clock.t += 60
    d.nudge("hi")
    reqs = controls(proc)
    assert len(reqs) == 2
    for r in reqs:
        feed(d, backgrounded(r["request_id"]))
    feed(d, replay("hi"))
    assert feed(d, result("ack")) == []
    feed(d, {"type": "system", "subtype": "task_notification", "task_id": "b1", "status": "completed"})
    feed(d, {"type": "system", "subtype": "init", "session_id": "s"})  # claude starts A's report turn
    feed(d, {"type": "system", "subtype": "task_notification", "task_id": "b2", "status": "completed"})
    assert feed(d, result("A done", origin="task-notification")) == []
    feed(d, {"type": "system", "subtype": "init", "session_id": "s"})
    assert feed(d, result("B done", origin="task-notification")) == DONE


def test_subagent_messages_between_turns_do_not_start_a_turn():
    """Live probe on 2.1.325: a moved subagent's own messages arrive between turns, before its task
    ends; they must not start the turn that reports it (the run never ended)."""
    d, proc, clock, resumed, notices = make()
    feed(d, tool_use("toolu_a", name="Agent"))
    feed(d, task_started("toolu_a", "a1"))
    clock.t += 60
    d.nudge("hi")
    [req] = controls(proc)
    feed(d, {"type": "system", "subtype": "task_updated", "task_id": "a1", "patch": {"is_backgrounded": True}})
    feed(d, backgrounded(req["request_id"]))
    feed(d, replay("hi"))
    assert feed(d, result("PONG")) == []
    feed(d, {"type": "assistant", "parent_tool_use_id": "toolu_a",
             "message": {"content": [{"type": "text", "text": "subagent says slept"}]}})
    feed(d, {"type": "system", "subtype": "task_updated", "task_id": "a1", "patch": {"status": "completed"}})
    feed(d, {"type": "system", "subtype": "task_notification", "task_id": "a1", "status": "completed"})
    feed(d, {"type": "assistant", "message": {"content": [{"type": "text", "text": "it reported slept"}]}})
    assert feed(d, result("it reported slept", origin="task-notification")) == DONE


class LockCheckingProc(FakeProc):
    """review: Copilot - a blocking stdin write must not hold the lock the output reader needs."""
    driver = None

    def write(self, text):
        assert not self.driver._lock.locked(), "stdin written while holding the tracking lock"
        super().write(text)


def test_stdin_writes_do_not_hold_the_tracking_lock():
    proc, clock = LockCheckingProc(), Clock()
    d = get_driver("claude", lambda argv: proc)
    proc.driver, d._clock = d, clock
    d.start("go")
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 60
    d.nudge("x" * 100_000)
    assert len(controls(proc)) == 1


def test_failed_nudge_write_is_not_left_pending():
    class Broken(FakeProc):
        def write(self, text):
            if '"user"' in text and "late" in text:
                raise BrokenPipeError
            super().write(text)

    proc = Broken()
    d = get_driver("claude", lambda argv: proc)
    d.start("go")
    try:
        d.nudge("late")
    except BrokenPipeError:
        pass
    assert all(t != "late" for t, _ in d._sent)


def test_backgrounded_update_after_a_refusal_does_not_hold():
    """review: Copilot - a refusal that arrives before the is_backgrounded update: the nudge did not
    move the call, so it must not hold the run."""
    d, proc, clock, *_ = make()
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 60
    d.nudge("hi")
    [req] = controls(proc)
    feed(d, backgrounded(req["request_id"], ok=False))
    feed(d, {"type": "system", "subtype": "task_updated", "task_id": "b1", "patch": {"is_backgrounded": True}})
    assert feed(d, result()) == DONE


def test_failed_background_request_does_not_fail_the_sent_nudge():
    """review: Copilot - the nudge was written; a failing background request must not turn it into
    'unsupported' (which switches nudges off for the run)."""
    class Flaky(FakeProc):
        def write(self, text):
            if "control_request" in text:
                raise BrokenPipeError
            super().write(text)

    proc, clock = Flaky(), Clock()
    d = get_driver("claude", lambda argv: proc)
    d._clock = clock
    d.background_after = 30
    d.start("go")
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 60
    assert d.nudge("hi") == "queued"
    assert json.loads(proc.written[-1])["message"]["content"] == "hi"


def test_background_request_is_retried_after_a_failed_write():
    class FlakyOnce(FakeProc):
        failed = False

        def write(self, text):
            if "control_request" in text and not self.failed:
                self.failed = True
                raise BrokenPipeError
            super().write(text)

    proc, clock = FlakyOnce(), Clock()
    d = get_driver("claude", lambda argv: proc)
    d._clock = clock
    d.start("go")
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 60
    d.nudge("hi")
    assert controls(proc) == []
    d.tick()
    assert len(controls(proc)) == 1


def test_rolled_back_request_drops_a_hold_added_during_the_write():
    """review: Copilot - claude reported the call backgrounded while our write was in flight, then
    the write failed: the nudge never moved it, so no hold."""
    class Racy(FakeProc):
        driver = None

        def write(self, text):
            if "control_request" in text:
                feed(self.driver, {"type": "system", "subtype": "task_updated", "task_id": "b1",
                                   "patch": {"is_backgrounded": True}})
                raise BrokenPipeError
            super().write(text)

    proc, clock = Racy(), Clock()
    d = get_driver("claude", lambda argv: proc)
    proc.driver, d._clock = d, clock
    d.start("go")
    feed(d, tool_use())
    feed(d, task_started())
    clock.t += 60
    assert d.nudge("hi") == "queued"
    assert feed(d, result()) == DONE
