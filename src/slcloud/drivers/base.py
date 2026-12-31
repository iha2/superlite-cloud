"""Driver base class: one long-lived agent process per run."""
from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

from slcloud.adapters import AgentResult, _result

if TYPE_CHECKING:
    from slcloud.sandbox import Proc

# Every run gets this. The agent reads the override itself: not every agent loads the repo's files on its own.
STYLE_NOTE = (
    "Answering style for this run: be laconic. Answer in one to three sentences, the answer first; no headers, recaps "
    "or next steps for a simple question; details only when asked for or when leaving them out would mislead. Always "
    "say what failed, what was skipped and what needs a decision. This covers replies only: plans, specs, code, tests "
    "and docs stay complete, and a closing line you were told to use stays exact. Before your first reply, check the "
    "repository for AGENTS.md, CLAUDE.md, .claude/CLAUDE.md, GEMINI.md and .cursor/rules: an answering style set "
    "explicitly there, or in the run's request, replaces this one.")


def _json(line: str) -> dict | None:
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _count(v) -> int:
    """A token count from untrusted output: a non-negative int, else 0."""
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _cost(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def usage_of(result: object) -> dict | None:
    """Usage of a finished run: {"model", "input_tokens", "output_tokens", "cost_usd"}, or None.
    `result` is the driver (or anything carrying a `usage` dict)."""
    u = getattr(result, "usage", None)
    if not isinstance(u, dict) or not (u.get("input_tokens") or u.get("output_tokens")
                                       or u.get("cost_usd") is not None):
        return None
    model = u.get("model")
    return {"model": model if isinstance(model, str) and model else None,
            "input_tokens": _count(u.get("input_tokens")), "output_tokens": _count(u.get("output_tokens")),
            "cost_usd": _cost(u.get("cost_usd"))}


class Driver:
    name = ""
    supports_nudge = True
    # True when the process can start new turns after a turn ends (background work finishing, or a nudge),
    # the former even with its stdin closed: the worker then reads on to EOF, asks `in_turn` whether a new
    # turn started, and closes stdin once `end_input()`.
    lingers = False
    in_turn = False
    between_turns = False  # a turn ended and no other one started, also when its result was held back
    withheld = False  # the last turn's result was held back for a turn that never came: it is the outcome
    working = False  # background work runs now
    unread = False  # a nudge was handed over, or is being written, and the agent has not shown it read it
    nudges_read = 0  # how many nudges the agent has read
    unfinished = False  # background work still runs, or ended with no turn to report it yet
    handshake = False  # True when start() returns only after the agent answered (it has started)
    # True once the agent has shown it took the prompt: starting, or opening a session, shows nothing.
    # A driver that cannot tell leaves it False, and the text is sent again (a finished turn counts too).
    accepted = False
    # True when handing a nudge over shows nothing: it counts as had only once on_ack(lo, hi) names it,
    # as the lo'th to hi'th of the nudges this driver took (from 0, in order).
    acks = False
    on_ack: Callable[[int, int], None] | None = None

    @classmethod
    def has_session(cls, state_path, session: str) -> bool | None:
        """Whether the agent state still holds `session`, so a resume can work; None if unknown.
        `state_path(name)` maps a sandbox state dir name to its host path."""
        return None

    def __init__(self, start: Callable[[list[str]], Proc], session: str | None = None,
                 slug: str | None = None, workdir: str = "/work") -> None:
        self._start = start
        self.workdir = workdir  # where the agent runs: /work in a container, the run dir under `process`
        self.session = session
        self.slug = slug  # the superlite session the worker opened in /work for this run
        self.proc: Proc | None = None
        self.stopped = False
        self._text: str | None = None
        self._ok = True
        self.usage: dict | None = None  # model, tokens and cost seen so far; read it with usage_of()
        self.process_cost: float | None = None  # the agent process's raw running cost total, if it reports one
        self.resume_cost: float | None = None  # the last attempt's process_cost, set by the worker on resume
        self._cost_base: float | None = None
        self._resumed = bool(session)  # started with --resume; `session` changes once output arrives
        # The latest prompt while nothing shows it was taken: (key, text, lo, hi), nudges lo..hi in it.
        self._open: tuple | None = None
        self._open_lock = threading.Lock()  # never held while writing to the agent

    def _add_usage(self, model=None, inp=None, out=None, cost=None, *, replace: bool = False) -> None:
        """Fold one usage report in: summed per turn, or `replace` when the report is a running total."""
        u = self.usage or {"model": None, "input_tokens": 0, "output_tokens": 0, "cost_usd": None}
        if isinstance(model, str) and model:
            u["model"] = model
        i, o, c = _count(inp), _count(out), _cost(cost)
        if replace:
            u["input_tokens"], u["output_tokens"] = i, o
        else:
            u["input_tokens"] += i
            u["output_tokens"] += o
        if c is not None:
            u["cost_usd"] = c if replace else round((u["cost_usd"] or 0.0) + c, 10)
        self.usage = u

    def _stream_usage(self, e: dict, *, cumulative: bool = False) -> None:
        """Claude and cursor stream-json: the init event names the model, the result event carries usage.

        `cumulative` (Claude): `total_cost_usd` is the process's running total, so the latest one wins,
        minus any total a `--resume` restored from an earlier attempt (`resume_cost`, that attempt's
        last `process_cost`); `usage` tokens are per turn, so they are summed."""
        if e.get("type") == "system" and isinstance(e.get("model"), str):
            self._model = e["model"]
        elif e.get("type") == "result":
            u = e.get("usage") if isinstance(e.get("usage"), dict) else {}
            if not (u or e.get("total_cost_usd") is not None):
                return
            model = getattr(self, "_model", None)
            if not cumulative:
                self._add_usage(model, u.get("input_tokens"), u.get("output_tokens"), e.get("total_cost_usd"))
                return
            self._add_usage(model, u.get("input_tokens"), u.get("output_tokens"))
            total = _cost(e.get("total_cost_usd"))
            if total is None:
                return
            if getattr(self, "_cost_base", None) is None:
                prior = _cost(getattr(self, "resume_cost", None)) if self._resumed else None
                # A total below the earlier attempt's last total means nothing was restored.
                self._cost_base = prior if prior is not None and total >= prior else 0.0
            self.process_cost = total
            self.usage["cost_usd"] = round(max(0.0, total - self._cost_base), 10)

    def argv(self, prompt: str) -> list[str]:
        raise NotImplementedError

    def user_line(self, text: str) -> str:
        raise NotImplementedError

    def start(self, prompt: str) -> None:
        self.proc = self._start(self.argv(prompt))
        self.proc.write(self.user_line(prompt))

    def lines(self) -> Iterator[str]:
        if self.proc is None:
            return
        for line in self.proc.lines():
            self.observe(line)
            yield line

    def nudge(self, text: str) -> str:
        if self.proc is None or self.stopped or not self.supports_nudge:
            return "unsupported"
        self.proc.write(self.user_line(text))
        return "delivered"

    def running_background(self) -> list[tuple[str, str]]:
        """The agent's own background work still running: (task id, label)."""
        return []

    def server_message(self, text: str) -> None:
        """A message from the server itself, not a person's nudge."""
        if self.proc is not None and not self.stopped:
            self.proc.write(self.user_line(text))

    def stop_task(self, task_id: str) -> None:
        """Give one background task up and ask the agent to stop it: it no longer counts as running. Follow with
        `server_message`: the input stays open for that turn."""

    def input_over(self) -> bool:
        """For a lingering driver: a turn ended and nothing is left that keeps the agent going, so its stdin
        can be closed for it to exit."""
        return True

    def end_input(self) -> bool:
        """If the input is over, mark the driver stopped, as one step for `nudge`. True for the one caller that
        is then to close stdin."""
        if self.stopped or not self.input_over():
            return False
        self.stopped = True
        return True

    def stop(self) -> None:
        self.stopped = True
        if self.proc is not None:
            self.proc.close_stdin()

    def _close_open(self) -> tuple[str, int] | None:
        """The text no sign has shown taken and its first nudge, to put in front of the next prompt."""
        with self._open_lock:
            left, self._open = self._open, None
        return None if left is None else (left[1], left[2])

    def _take(self, key=None) -> None:
        """The agent has the open prompt (only if it is `key`, when given): ack the nudges in it."""
        with self._open_lock:
            got = self._open
            if got is None or (key is not None and got[0] != key):
                return
            self._open = None
        if got[3] > got[2] and self.on_ack is not None:
            self.on_ack(got[2], got[3])

    def observe(self, line: str) -> None:
        """Remember the final result and session from one output line."""

    def acknowledge(self, line: str) -> None:
        """Take from a line only which nudges the agent has read: for output after the run's outcome is set."""

    def events(self, line: str) -> list[dict]:
        return []

    def result(self) -> AgentResult:
        if self._text is None:
            return AgentResult("", self.session, None, False)
        return _result(self._text, self.session, self._ok)
