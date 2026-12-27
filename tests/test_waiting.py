"""The wait for the agent's own background work, driven with the event shapes claude 2.1.325 printed."""
import json
import threading

import pytest

from slcloud.drivers import get_driver
from slcloud.drivers.base import Driver
from slcloud.waiting import BackgroundWait
from slcloud.worker import _close_input


class FakeProc:
    def __init__(self):
        self.written, self.closed, self.fail = [], threading.Event(), None

    def write(self, text):
        if self.fail and self.fail in text:
            raise BrokenPipeError
        self.written.append(json.loads(text))

    def lines(self):
        return iter(())

    def close_stdin(self):
        self.closed.set()


class Run:
    def __init__(self, remind_s=900, limit_s=7200, grace_s=60, **kw):
        self.t, self.kills, self.said = 1000.0, 0, []
        self.proc = FakeProc()
        self.driver = get_driver("claude", lambda argv: self.proc)
        self.driver._clock = lambda: self.t
        self.driver.start("go")
        self.wait = BackgroundWait(self.driver, self.kill, self.said.append, remind_s=remind_s, limit_s=limit_s,
                                   grace_s=grace_s, clock=lambda: self.t, **kw)

    def kill(self):
        self.kills += 1

    def feed(self, **e):
        line = json.dumps(e)
        self.driver.observe(line)
        if any(ev.get("kind") == "status" and ev.get("status") == "done" for ev in self.driver.events(line)):
            _close_input(self.driver)  # as the worker's reader does
        self.wait.line()

    def init(self):
        self.feed(type="system", subtype="init")

    def result(self):
        self.feed(type="result", result="ok", is_error=False)

    def background(self, tid="b1", label="npm run dev"):
        self.feed(type="system", subtype="task_started", task_id=tid, is_backgrounded=True, description=label)

    def ends(self, tid="b1"):
        self.feed(type="system", subtype="task_notification", task_id=tid, status="completed")

    def after(self, seconds):
        self.t += seconds
        _close_input(self.driver)  # as the nudge pump does on every poll
        self.wait.tick()
        _close_input(self.driver)

    def messages(self):
        return [m["message"]["content"] for m in self.proc.written[1:] if m["type"] == "user"]

    def stops(self):
        return [m["request"]["task_id"] for m in self.proc.written
                if m["type"] == "control_request" and m["request"]["subtype"] == "stop_task"]

    def closed(self):
        return self.proc.closed.wait(2)


def waiting_run(**kw):
    run = Run(**kw)
    run.init()
    run.background()
    run.result()
    return run


def test_no_background_closes_stdin_at_turn_end():
    run = Run()
    run.init()
    run.result()
    assert run.closed() and run.driver.stopped and not run.wait.waiting


def test_open_while_background_runs():
    run = waiting_run()
    run.after(10)
    assert run.wait.waiting and not run.proc.closed.is_set()
    assert run.driver.nudge("how is it going?") == "queued"
    assert run.messages() == ["how is it going?"]
    run.init()
    assert not run.wait.waiting


def test_background_over_without_a_turn_closes_stdin():
    run = waiting_run()
    run.ends()
    assert not run.proc.closed.is_set()
    run.after(1)
    run.after(10)
    assert run.closed() and not run.wait.waiting


def test_closing_turn_starts_with_stdin_open():
    run = waiting_run()
    run.ends()
    run.after(1)
    run.init()
    run.after(100)
    assert not run.proc.closed.is_set() and run.kills == 0
    run.result()
    assert run.closed()


def test_reminder_once_names_what_runs():
    run = waiting_run()
    run.after(899)
    assert run.messages() == []
    run.after(2)
    run.after(100)
    [message] = run.messages()
    assert "npm run dev" in message
    assert len(run.said) == 1 and "npm run dev" in run.said[0]
    assert not run.wait.gave_up


def test_limit_stops_tasks_then_asks_for_a_last_turn():
    run = waiting_run(remind_s=0)
    run.after(7199)
    assert run.stops() == []
    run.after(2)
    assert run.stops() == ["b1"] and run.wait.gave_up and "npm run dev" in run.said[-1]
    assert run.proc.written[-1]["type"] == "user" and not run.proc.closed.is_set()
    run.feed(type="system", subtype="background_tasks_changed", tasks=[])
    run.after(10)
    assert not run.proc.closed.is_set()
    run.init()
    run.result()
    assert run.closed() and run.kills == 0


def test_no_last_turn_is_killed():
    run = waiting_run(remind_s=0)
    run.after(7200)
    run.after(61)
    run.after(61)
    assert run.kills == 1


def test_waiting_time_adds_up_over_turns():
    run = waiting_run()
    run.after(500)
    run.init()
    run.after(5000)  # a turn is not waiting
    run.result()
    run.after(399)
    assert run.messages() == []
    run.after(2)
    assert len(run.messages()) == 1


def test_zero_limits_are_off():
    run = waiting_run(remind_s=0, limit_s=0)
    run.after(10 ** 6)
    assert run.messages() == [] and run.stops() == [] and run.kills == 0 and run.wait.waiting


def test_teardown_grace_kills():
    run = Run()
    run.init()
    run.result()
    run.after(59)
    assert run.kills == 0
    run.after(2)
    run.after(100)
    assert run.kills == 1


def test_turn_after_close_is_not_teardown():
    run = Run()
    run.init()
    run.result()
    run.init()
    run.after(600)
    assert run.kills == 0
    run.result()
    run.after(1)
    run.after(61)
    assert run.kills == 1


def test_background_after_close_runs_up_to_the_limit():
    run = Run()
    run.init()
    run.result()
    run.init()
    run.background()
    run.result()
    run.after(600)
    assert run.kills == 0 and run.wait.waiting
    run.after(7200)
    assert run.kills == 1 and run.wait.gave_up


def test_stop_task_failure_still_ends():
    run = waiting_run(remind_s=0)
    run.proc.fail = "stop_task"
    run.after(7200)
    assert run.proc.written[-1]["type"] == "user"
    run.init()
    run.result()
    assert run.closed()
    run.after(61)
    assert run.kills == 1  # the task never stopped


def test_unsendable_last_message_still_ends():
    run = waiting_run(remind_s=0)
    run.proc.fail = "content"
    run.after(7200)
    assert run.closed()
    run.after(61)
    assert run.kills == 1


def test_server_message_is_not_a_nudge():
    run = Run()
    read = []
    run.driver.on_resume = read.append
    run.driver.server_message("still waiting")
    run.feed(type="user", isReplay=True, message={"role": "user", "content": "go"})
    run.driver.nudge("hi")
    run.feed(type="user", isReplay=True, message={"role": "user", "content": "still waiting"})
    assert read == []
    run.feed(type="user", isReplay=True, message={"role": "user", "content": "hi"})
    assert read == [1]


def test_running_background_labels_and_changed_list():
    run = Run()
    run.init()
    run.background("b1", "pytest")
    run.feed(type="system", subtype="background_tasks_changed",
             tasks=[{"task_id": "b1", "description": "pytest"}, {"task_id": "m1", "description": "watch log"}])
    assert run.driver.running_background() == [("b1", "pytest"), ("m1", "watch log")]
    run.feed(type="system", subtype="background_tasks_changed", tasks=[])
    assert run.driver.running_background() == []


def test_base_driver_stops_at_turn_end():
    proc = FakeProc()
    driver = Driver(lambda argv: proc)
    driver.proc = proc
    _close_input(driver)
    assert proc.closed.wait(2) and driver.running_background() == []


def test_blocked_write_does_not_hold_the_tick(monkeypatch):
    monkeypatch.setattr("slcloud.waiting._WRITE_S", 0.05)
    run = waiting_run()
    release = threading.Event()
    run.proc.write = lambda text: release.wait(5)
    ticks = threading.Thread(target=lambda: (run.after(900), run.after(6300), run.after(61)), daemon=True)
    ticks.start()
    ticks.join(2)
    release.set()
    assert not ticks.is_alive() and run.kills == 1


def test_blocked_close_does_not_hold_the_tick(monkeypatch):
    monkeypatch.setattr("slcloud.waiting._WRITE_S", 0.05)
    run = waiting_run()
    release = threading.Event()
    run.proc.close_stdin = lambda: release.wait(5)
    run.ends()
    ticks = threading.Thread(target=lambda: (run.after(1), run.after(10), run.after(61)), daemon=True)
    ticks.start()
    ticks.join(2)
    release.set()
    assert not ticks.is_alive() and run.kills == 1


def echo(run, text):
    run.feed(type="user", isReplay=True, message={"role": "user", "content": text})


def test_a_nudge_that_starts_a_turn_restarts_the_clock():
    run = waiting_run(remind_s=0)
    for _ in range(3):  # 5 h 30 in all, with a 2 h limit
        run.after(6600)
        run.driver.nudge("use v2")
        run.init()
        echo(run, "use v2")
        run.result()
    assert run.stops() == [] and not run.wait.gave_up
    run.after(7199)
    assert run.stops() == []
    run.after(2)  # nobody nudges any more: the limit still ends it
    assert run.stops() == ["b1"] and run.wait.gave_up


def test_a_nudge_read_before_its_turn_starts_restarts_the_clock():
    run = waiting_run(remind_s=0)
    run.after(7000)
    run.driver.nudge("use v2")
    echo(run, "use v2")
    run.init()
    run.result()
    run.after(7000)
    assert run.stops() == []


def test_the_servers_own_message_and_an_unread_nudge_do_not_restart_the_clock():
    run = waiting_run()
    run.after(900)
    [reminder] = run.messages()
    run.init()
    echo(run, reminder)
    run.result()
    run.driver.nudge("nobody reads this")
    run.after(6300)
    assert run.stops() == ["b1"]


def test_a_nudge_in_the_closing_turn_gives_new_work_its_own_limit():
    run = waiting_run(remind_s=0)
    run.after(7200)
    run.init()
    run.driver.nudge("start it again")
    echo(run, "start it again")
    run.background("b2", "npm run dev")
    run.result()
    run.after(7000)
    assert run.kills == 0 and not run.proc.closed.is_set() and run.wait.waiting
    run.after(200)
    assert run.stops() == ["b1", "b2"]
    run.after(61)
    assert run.kills == 1


def test_work_started_in_the_closing_turn_is_killed_after_the_grace():
    run = waiting_run(remind_s=0)
    run.after(7200)
    run.init()
    run.background("b2", "npm run dev")
    run.result()
    run.after(59)
    assert run.kills == 0
    run.after(2)
    assert run.kills == 1 and run.wait.why


def test_the_input_stays_open_between_the_stop_and_the_closing_message():
    run = waiting_run(remind_s=0)
    run.driver.stop_task("b1")
    run.ends()
    run.t += 30
    assert run.driver.end_input() is False
    run.driver.server_message("finish now")
    run.t += 30
    assert run.driver.end_input() is False
    run.init()
    run.result()
    assert run.closed()


def test_the_closing_turn_of_a_stopped_moved_call_counts():
    run = Run(remind_s=0)
    run.init()
    run.feed(type="assistant", message={"content": [{"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}}]})
    run.feed(type="system", subtype="task_started", task_id="b1", tool_use_id="toolu_1", is_backgrounded=False)
    run.driver._asked["r1"] = "toolu_1"
    run.feed(type="system", subtype="task_updated", task_id="b1", patch={"is_backgrounded": True})
    run.result()
    assert run.driver.withheld is False and not run.proc.closed.is_set()  # held: that call's turn is to come
    run.after(7200)
    assert run.stops() == ["b1"]
    run.ends()
    run.init()
    run.result()
    assert run.driver.withheld is False and run.closed()  # the closing answer is a result, not held back


def test_the_reminder_keeps_the_input_open_for_its_turn():
    run = waiting_run()
    run.after(900)
    run.ends()
    run.t += 4
    assert run.driver.end_input() is False
    run.t += 2
    assert run.driver.end_input() is True  # no turn came


def test_the_limit_counts_what_earlier_processes_waited():
    first = waiting_run()
    first.after(5000)
    assert first.wait.spent() == 5000
    later = waiting_run(spent=first.wait.spent())
    later.after(2199)
    assert later.said == ["still waiting for background work: npm run dev"]  # reminded by its own wait
    later.after(1)
    assert later.said[-1] == "stopped background work after 2 h: npm run dev"


@pytest.mark.parametrize("remind, least", [(900, 900), (0, 900), (9000, 7200)])
def test_a_process_after_the_limit_still_gets_time_for_its_own_work(remind, least):
    late = waiting_run(spent=7200, remind_s=remind)
    late.after(least - 1)
    assert late.said == [] and late.stops() == []
    late.after(1)
    assert late.said == ["stopped background work after 2 h: npm run dev"] and late.stops() == ["b1"]
