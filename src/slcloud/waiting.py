"""The wait for the agent's own background work after a turn: stdin stays open while it runs, the agent is
reminded once, and at the limit the work is stopped and one last turn asked for."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable

from slcloud.drivers.base import Driver

_SETTLE_S = 5.0  # the work is over: the time claude gets to start its closing turn with stdin still open
_WRITE_S = 2.0  # how long tick() waits for a stdin write or close before it goes on without it
_REMIND = ("You have been waiting for your own background work for {took}. Still running: {what}. "
           "Stop anything that never exits (a server, a watcher). Otherwise just end your turn and keep waiting.")
_LAST = ("The time limit for background work is reached ({took}). It is being stopped: {what}. "
         "Do not start anything in the background. Finish now and give your final answer.")


def _took(seconds: float) -> str:
    return f"{seconds / 3600:g} h" if seconds >= 3600 else f"{seconds / 60:g} min"


def _what(running: list[tuple[str, str]]) -> str:
    return ", ".join(label for _, label in running)


class BackgroundWait:
    """The worker calls line() after each output line, turn_ended() when a turn ended well and tick() about
    every second from another thread. No stdin write or close happens under the lock or on the reader."""

    def __init__(self, driver: Driver, kill: Callable[[], None], say: Callable[[str], None], *, remind_s: float,
                 limit_s: float, grace_s: float = 60, clock: Callable[[], float] = time.monotonic) -> None:
        self.driver, self._kill, self._say, self._clock = driver, kill, say, clock
        self.remind_s, self.limit_s, self.grace_s = remind_s, limit_s, grace_s  # 0 = off (remind, limit)
        self.gave_up = False
        self._lock = threading.Lock()
        self._waited = 0.0  # waiting time of the waits that ended
        self._since: float | None = None  # the current wait's start
        self._in_turn = False
        self._reminded = self._closed = self._killed = False
        self._asked_at: float | None = None  # when the last turn was asked for
        self._answered = False  # that turn has started
        self._quiet: float | None = None  # since when there is nothing left to wait for

    @property
    def waiting(self) -> bool:
        return self._since is not None

    def line(self) -> None:
        with self._lock:
            self._follow(self._clock())

    def turn_ended(self) -> None:
        with self._lock:
            now = self._clock()
            self._follow(now)
            running = self.driver.running_background()
            if self._closed:
                self._set_waiting(bool(running) and not self.gave_up, now)
                return
            if running and self._asked_at is None:
                self._set_waiting(True, now)
                return
            self._close(now)
        threading.Thread(target=self.driver.stop, daemon=True).start()

    def tick(self) -> None:
        with self._lock:
            now = self._clock()
            self._follow(now)
            action = None if self._killed else self._due(now)
        if action is not None:
            # Apart: a write or close on a full pipe blocks until the kill, and only a later tick() kills.
            thread = threading.Thread(target=action, daemon=True)
            thread.start()
            thread.join(_WRITE_S)

    def _follow(self, now: float) -> None:
        """Note a turn that started or ended. A turn whose result the driver holds back ends here only."""
        in_turn = bool(self.driver.in_turn)
        if in_turn:
            self._set_waiting(False, now)
            self._quiet = None
            self._answered = self._asked_at is not None
        elif self._in_turn and not self._closed:
            self._set_waiting(True, now)
        self._in_turn = in_turn

    def _set_waiting(self, on: bool, now: float) -> None:
        if on and self._since is None:
            self._since = now
        elif not on and self._since is not None:
            self._waited += now - self._since
            self._since = None

    def _close(self, now: float) -> None:
        self._set_waiting(False, now)
        self._closed, self._quiet = True, None if self._in_turn else now
        self.driver.stopped = True  # at once: no nudge or queued turn starts on a closing stdin

    def _due(self, now: float) -> Callable[[], None] | None:
        """What tick() has to do now, run outside the lock."""
        if self._in_turn:
            return None
        running = self.driver.running_background()
        total = self._waited + (now - self._since if self._since is not None else 0)
        over = bool(self.limit_s) and total >= self.limit_s
        if self._closed:
            if running and not self.gave_up:  # started by a turn after the close: nothing can be written
                self._set_waiting(True, now)
                self._quiet = None
                if not over:
                    return None
                self.gave_up = self._killed = True
                return lambda: self._end(f"stopped background work after {_took(self.limit_s)}: {_what(running)}")
            self._set_waiting(False, now)
            return self._kill_after_grace(now)
        if self._asked_at is not None:
            if not self._answered:
                return self._kill_after_grace(now)
            return self._close_after_settle(now)
        if self._since is None:
            return None
        if not running:
            return self._close_after_settle(now)
        self._quiet = None
        if over:
            self.gave_up, self._asked_at, self._quiet = True, now, now
            return lambda: self._give_up(running)
        if self.remind_s and not self._reminded and total >= self.remind_s:
            self._reminded = True
            return lambda: self._remind(running)
        return None

    def _close_after_settle(self, now: float) -> Callable[[], None] | None:
        if self._quiet is None:
            self._quiet = now
        if now - self._quiet < min(_SETTLE_S, self.grace_s):
            return None
        self._close(now)
        return self.driver.stop

    def _kill_after_grace(self, now: float) -> Callable[[], None] | None:
        if self._quiet is None:
            self._quiet = now
        if now - self._quiet < self.grace_s:
            return None
        self._killed = True
        return self._kill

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
        except (OSError, ValueError):
            with self._lock:
                self._close(self._clock())
            self.driver.stop()

    def _end(self, why: str) -> None:
        self._say(why)
        self._kill()
