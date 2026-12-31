"""The bounds on the agent's own background work after a turn: the agent is reminded once, and at the limit the
work is stopped and one last turn asked for. When its stdin closes is the driver's to say (`end_input`)."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable

from slcloud.drivers.base import Driver

_WRITE_S = 2.0  # how long tick() waits for a stdin write before it goes on without it
_LEAST_S = 900.0  # what a process gets at least for its own background work, with no reminder time set
_REMIND = ("You have been waiting for your own background work for {took}. Still running: {what}. "
           "Stop anything that never exits (a server, a watcher). Otherwise just end your turn and keep waiting.")
_LAST = ("The time limit for background work is reached ({took}). It is being stopped: {what}. "
         "Do not start anything in the background. Finish now and give your final answer.")


def _took(seconds: float) -> str:
    return f"{seconds / 3600:g} h" if seconds >= 3600 else f"{seconds / 60:g} min"


def _what(running: list[tuple[str, str]]) -> str:
    return ", ".join(label for _, label in running)


class BackgroundWait:
    """The worker calls line() after each output line and tick() about every second from another thread. No
    stdin write happens under the lock or on the reader. `spent` is what the attempt's earlier processes waited:
    it counts towards the limit, but this process always gets the reminder time for its own work. A nudge the
    agent reads restarts the clock."""

    def __init__(self, driver: Driver, kill: Callable[[], None], say: Callable[[str], None], *, remind_s: float,
                 limit_s: float, grace_s: float = 60, clock: Callable[[], float] = time.monotonic,
                 spent: float = 0.0) -> None:
        self.driver, self._kill, self._say, self._clock = driver, kill, say, clock
        self.remind_s, self.limit_s, self.grace_s = remind_s, limit_s, grace_s  # 0 = off (remind, limit)
        self._least = min(remind_s or _LEAST_S, limit_s)
        self.gave_up = False  # the limit was reached: the work was stopped and a last turn asked for
        self.why: str | None = None  # why this killed the agent
        self._lock = threading.Lock()
        self._before = spent  # what the earlier processes waited
        self._waited = 0.0  # waiting time of the waits that ended
        self._since: float | None = None  # the current wait's start
        self._reminded = False
        self._read = driver.nudges_read
        self._quiet: float | None = None  # since when the agent has nothing left to do but exit, or its last turn

    @property
    def waiting(self) -> bool:
        return self._since is not None

    def spent(self) -> float:
        """What the attempt has waited, this process and the earlier ones."""
        with self._lock:
            return self._before + self._total(self._clock())

    def _total(self, now: float) -> float:
        return self._waited + (now - self._since if self._since is not None else 0)

    def line(self) -> None:
        with self._lock:
            self._follow(self._clock())

    def tick(self) -> None:
        with self._lock:
            now = self._clock()
            running = self._follow(now)
            action = None if self.why else self._due(now, running)
        if action is not None:
            # Apart: a write on a full pipe blocks until the kill, and only a later tick() kills.
            thread = threading.Thread(target=action, daemon=True)
            thread.start()
            thread.join(_WRITE_S)

    def _follow(self, now: float) -> list[tuple[str, str]]:
        """Note whether the agent waits between turns, and since when. Returns the work it waits for."""
        between = self.driver.between_turns
        running = self.driver.running_background() if between else []
        waiting = between and (bool(running) or self.gave_up)
        if waiting and self._since is None:
            self._since = now
        elif not waiting and self._since is not None:
            self._waited += now - self._since
            self._since = None
        if self.driver.in_turn and self.driver.nudges_read != self._read:
            self._read = self.driver.nudges_read
            self._before, self._waited, self.gave_up = 0.0, 0.0, False  # someone uses what runs: start afresh
        if not between or not (self.gave_up or self.driver.stopped and not running):
            self._quiet = None
        elif self._quiet is None:
            self._quiet = now
        return running

    def _due(self, now: float, running: list[tuple[str, str]]) -> Callable[[], None] | None:
        """What tick() has to do now, run outside the lock."""
        if self._quiet is not None:
            if now - self._quiet < self.grace_s:
                return None
            self.why = f"the agent did not exit within {_took(self.grace_s)} of its last turn"
            return self._kill
        if not running:
            return None
        total = self._total(now)
        if self.limit_s and self._before + total >= self.limit_s and total >= self._least:
            self.gave_up = True
            if self.driver.stopped:  # started by a turn after the close: nothing can be written
                self.why = f"stopped background work after {_took(self.limit_s)}: {_what(running)}"
                return lambda: self._end(self.why)
            self._quiet = now
            return lambda: self._give_up(running)
        if self.remind_s and not self._reminded and not self.driver.stopped and total >= self.remind_s:
            self._reminded = True
            return lambda: self._remind(running)
        return None

    def _remind(self, running: list[tuple[str, str]]) -> None:
        self._say(f"still waiting for background work: {_what(running)}")
        try:
            self.driver.server_message(_REMIND.format(took=_took(self.remind_s), what=_what(running)))
        except (OSError, ValueError):  # the pipe to the agent is gone: the limit still ends the wait
            pass

    def _give_up(self, running: list[tuple[str, str]]) -> None:
        for task_id, _ in running:
            try:
                self.driver.stop_task(task_id)
            except (OSError, ValueError):
                pass
        self._say(f"stopped background work after {_took(self.limit_s)}: {_what(running)}")
        try:
            self.driver.server_message(_LAST.format(took=_took(self.limit_s), what=_what(running)))
        except (OSError, ValueError):  # the pipe to the agent is gone: the grace ends it
            pass

    def _end(self, why: str) -> None:
        self._say(why)
        self._kill()
