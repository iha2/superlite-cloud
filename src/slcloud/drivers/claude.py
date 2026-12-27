"""Claude driver: stream-json in and out over one long-lived process."""
from __future__ import annotations

import glob
import json
import math
import os
import re
import threading
import time
from collections.abc import Callable

from slcloud.adapters import CLAUDE_ISOLATION
from slcloud.drivers.agents import AgentTracker
from slcloud.drivers.base import STYLE_NOTE, Driver, _count, _json

_TARGETS = ("file_path", "path", "command", "pattern", "url", "query")
NO_WORKTREE_TOOLS = ("EnterWorktree", "ExitWorktree")


HUMAN_NOTE = (
    "A human answers questions in this run, between turns: when you need a decision, end your turn with the question "
    "as plain text and make the very last line exactly `Reply to answer`; never use AskUserQuestion. "
    "The human owns the orchestration of this run (`superlite-cli orchestrator set human`); do not change it. "
    "Plans still end with `Reply approve to start`.")


def headless_note(slug: str | None, workdir: str = "/work", orchestrator: str = "ai") -> str:
    """System-prompt note: keep superlite in the run's working directory, where the worker opened its
    session and hands back from (/work in a container, the run directory under the process runner)."""
    opening = ("This is a headless superlite-cloud run inside a sandbox; "
               + ("a human can answer questions between turns. " if orchestrator == "human"
                  else "nobody can answer questions mid-run. "))
    note = _ai_note(slug, workdir, opening)
    return " ".join([note, *([HUMAN_NOTE] if orchestrator == "human" else []), STYLE_NOTE])


def _ai_note(slug: str | None, workdir: str, opening: str) -> str:
    session = f"`{slug}`" if slug else f"the one already open in {workdir}"
    return (opening +
            f"The superlite session for this run is already open in {workdir} on its branch: its slug is {session}. "
            f"Build everything in {workdir} on that branch. Never create, enter or switch to a git worktree or "
            f"another session (no `session create`, no `--worktree`), because only {workdir} is handed back. "
            f"Whenever superlite asks you to ensure or create a session, run `session ensure --slug {slug or '<that slug>'}`"
            f" in {workdir} instead. Leave your changes in {workdir}; the run commits and hands them back.")


def _took(seconds: float) -> str:
    return f"{int(seconds)} s" if seconds < 60 else f"{int(seconds // 60)} min"


def _replayed_text(e: dict) -> str | None:
    """The text of a user message claude echoed back (--replay-user-messages) as it took it in."""
    if e.get("type") != "user" or not e.get("isReplay") or e.get("parent_tool_use_id"):
        return None
    msg = e.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text"]
        return "\n\n".join(t for t in parts if isinstance(t, str)) or None
    return None


def _reports(e: dict) -> bool:
    """A result of a turn that claude started for ended background work. A resumed session opens with one,
    before it reads the prompt, when its last process was killed with such work running."""
    origin = e.get("origin") if isinstance(e.get("origin"), dict) else {}
    return origin.get("kind") == "task-notification"


class ClaudeDriver(Driver):
    """Nudges work like Claude Code's own mid-turn messages. A nudge is written to stdin and stays
    `queued` until claude echoes it back (`--replay-user-messages`): only then has the agent read it.
    If a top-level tool call that claude runs as a task (Bash, a subagent) has been running for
    `background_after` seconds or more while a nudge waits, the driver moves that call to the
    background (`background_tasks` control request): it keeps running and the agent reads the nudge
    at once. A turn that ends while such a call still runs is not the end of the run: claude starts a
    new turn when the call finishes.

    Between turns a message on stdin starts a new turn, so stdin stays open while background work runs (a
    server may never end). With stdin open claude never exits by itself: `input_over` says when to close it."""

    name = "claude"
    lingers = True
    orchestrator = "ai"  # the worker sets it from the task
    background_after: float = 30  # the worker sets it from SLCLOUD_NUDGE_BACKGROUND_SECONDS; 0 = never
    # Claude starts the turn for ended background work, or for a message, at once. The stream does not say
    # whether it will (it may have used the result in the turn before), so stdin stays open this long for it.
    report_grace: float = 5

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self._clock: Callable[[], float] = time.monotonic
        self._lock = threading.Lock()  # tracking state; never held while writing to claude's stdin
        self._wlock = threading.Lock()  # one stdin write at a time
        self._sent: list[tuple[str, bool]] = []  # user messages not yet echoed back: (text, is a nudge)
        self._task_of: dict[str, str] = {}  # tool_use id -> its task id
        self._tools: dict[str, tuple[str, float]] = {}  # running top-level tool_use id -> (name, started)
        self._tasks: dict[str, str] = {}  # foreground task id -> its tool_use id
        self._asked: dict[str, str] = {}  # background request id -> tool_use id
        self._moved: dict[str, tuple[str, float]] = {}  # background request id -> (tool name, started)
        self._refused: set[str] = set()  # tool_use ids whose background request claude refused
        self._held: set[str] = set()  # calls (tool_use ids) a nudge moved to the background, still running
        self._past_calls: set[str] = set()  # tool_use ids whose task was resumed since: a late answer never holds it
        self._owed: set[str] = set()  # moved calls that ended; claude still owes the turn reporting it
        self._started: set[str] = set()  # task ids seen to start
        self._done: set[str] = set()  # task ids that ended
        self._turn_owed: set[str] = set()  # what was owed when the current turn started
        self._in_turn = False
        self._background: set[str] = set()  # background task ids still running, however they got there
        # Background tasks that ended, until a turn that started later ends. One that ends during a turn
        # stays here even if that turn used its result: the stream does not tell, and claude may still
        # start a turn for it.
        self._unreported: set[str] = set()
        self._own_tools: set[str] = set()  # tool_use ids of the main session's calls, answered ones too
        self._nested_tools: set[str] = set()  # tool_use ids of subagents' own calls
        self._nested: set[str] = set()  # their task ids: they report to the subagent, in no turn of ours
        self._reporting: set[str] = set()  # what was unreported when the current turn started
        self._withheld = False  # the last result gave no event: a turn was to follow
        self._writing = 0  # messages being written now
        self._told = 0.0  # seconds the input stays open, after the last sign, for the turn of a server message
        self._given_up: set[str] = set()  # background tasks claude was told to stop: nothing waits for them
        self._reported = False  # the last turn only reported background work: an unread prompt comes next
        self._read_early = False  # claude echoed a message between turns: its turn is about to start
        self._quiet_since: float | None = None  # the last result, or what may start a turn since
        self._req = 0
        self._labels: dict[str, str] = {}  # task id -> claude's description of it
        self._listed: set[str] = set()  # the last background_tasks_changed list
        self.on_resume: Callable[[int], None] | None = None  # nudges the agent read, oldest first
        self.on_notice: Callable[[str], None] | None = None

    @property
    def in_turn(self) -> bool:
        """A turn started (claude's init or its own message) and its result has not arrived."""
        return self._in_turn

    @property
    def working(self) -> bool:
        with self._lock:
            return bool(self._background or self._held)

    @property
    def writing(self) -> bool:
        """A message is being written to stdin, which closing it would wait for."""
        with self._lock:
            return bool(self._writing)

    @property
    def unread(self) -> bool:
        with self._lock:
            return any(n for _, n in self._sent)

    @property
    def unfinished(self) -> bool:
        with self._lock:
            return bool(self._background or self._unreported)

    def running_background(self) -> list[tuple[str, str]]:
        with self._lock:
            return [(t, self._labels.get(t, t)) for t in sorted(self._background - self._given_up)]

    def server_message(self, text: str) -> None:
        if self.proc is None or self.stopped:
            return
        entry = (text, False)
        with self._lock:
            if self.stopped:  # the close was decided meanwhile
                return
            self._sent.append(entry)  # before the write, so its echo always finds it
            self._writing += 1
            if not self._in_turn:
                self._told = max(self._told, self.report_grace)
        try:
            with self._wlock:
                self.proc.write(self.user_line(text))
        except BaseException:
            with self._lock:
                self._told = 0.0
                if entry in self._sent:
                    self._sent.remove(entry)
            raise
        finally:
            with self._lock:
                self._writing -= 1
                if self._quiet_since is not None:
                    self._quiet_since = self._clock()

    def stop_task(self, task_id: str) -> None:
        if self.proc is None or self.stopped:
            return
        with self._lock:
            self._req += 1
            rid = f"slcloud_stop_{self._req}"
            self._given_up.add(task_id)
            # A call that a nudge moved is given up as well: the closing turn's result is not held back for it.
            self._held -= {t for t in self._held if self._task_of.get(t) == task_id}
            if not self._in_turn:
                self._told = math.inf  # until the closing turn starts; the caller kills if it never does
        line = json.dumps({"type": "control_request", "request_id": rid, "request": {
            "subtype": "stop_task", "task_id": task_id}}, separators=(",", ":")) + "\n"
        with self._wlock:
            self.proc.write(line)

    def _label(self, task: dict) -> None:
        tid, text = task.get("task_id"), task.get("description")
        if isinstance(tid, str) and isinstance(text, str) and text.strip():
            self._labels[tid] = " ".join(text.split())[:80]

    def _changed(self, tasks) -> None:
        """claude's list of what runs in the background: add what it names, end what it dropped."""
        listed = set()
        for t in tasks if isinstance(tasks, list) else []:
            if isinstance(t, dict) and isinstance(t.get("task_id"), str):
                listed.add(t["task_id"])
                self._label(t)
        for tid in self._listed - listed:
            if tid in self._background:
                self._ended(tid)
        self._background |= listed - self._done
        self._listed = listed

    def input_over(self) -> bool:
        with self._lock:
            return self._input_over()

    def _input_over(self) -> bool:
        if self._quiet_since is None or self._in_turn or self._held or self._writing \
                or self._background - self._given_up:
            return False
        if self._clock() - self._quiet_since < self._told:
            return False
        if self._unreported or self._owed or self._read_early or any(n for _, n in self._sent) \
                or (self._reported and self._sent):
            return self._clock() - self._quiet_since >= self.report_grace
        return True

    def end_input(self) -> bool:
        with self._lock:
            if self._owed and not (self._in_turn or self._held or self._writing) and self._quiet_since is not None \
                    and self._clock() - self._quiet_since >= self.report_grace:
                self._owed.clear()  # no turn came for it, also while other work such as a server runs on
            if self.stopped or not self._input_over():
                return False
            self.stopped = True
            return True

    @property
    def between_turns(self) -> bool:
        with self._lock:
            return self._quiet_since is not None and not self._in_turn

    @property
    def withheld(self) -> bool:
        with self._lock:
            return self._withheld and not (self._in_turn or self._held)

    def start(self, prompt: str) -> None:
        with self._lock:
            self._sent.append((prompt, False))
        super().start(prompt)

    def nudge(self, text: str) -> str:
        if self.proc is None or self.stopped:
            return "unsupported"
        entry = (text, True)
        with self._lock:
            if self.stopped:  # the close was decided meanwhile
                return "unsupported"
            self._sent.append(entry)  # before the write, so its echo always finds it
            self._writing += 1
        try:
            with self._wlock:
                self.proc.write(self.user_line(text))
        except BaseException:
            with self._lock:
                if entry in self._sent:
                    self._sent.remove(entry)
            raise
        finally:
            with self._lock:
                self._writing -= 1
                if self._quiet_since is not None:
                    self._quiet_since = self._clock()
        try:
            self.tick()
        except Exception:  # noqa: BLE001 - the nudge is sent; the pump's next tick tries the move again
            pass
        return "queued"

    def tick(self) -> None:
        """Move long foreground tool calls to the background while a nudge waits unread."""
        after = self.background_after
        if not after or after <= 0:
            return
        lines = []
        with self._lock:
            if not any(n for _, n in self._sent) or self.proc is None or self.stopped:
                return
            now, asked = self._clock(), set(self._asked.values())
            for task_id, tool_id in list(self._tasks.items()):
                tool = self._tools.get(tool_id)
                if tool is None or tool_id in asked or now - tool[1] < after:
                    continue
                self._req += 1
                rid = f"slcloud_bg_{self._req}"
                self._asked[rid] = tool_id
                self._moved[rid] = tool
                lines.append((rid, json.dumps({"type": "control_request", "request_id": rid, "request": {
                    "subtype": "background_tasks", "tool_use_id": tool_id}}, separators=(",", ":")) + "\n"))
        with self._wlock:  # outside the tracking lock: the output reader must keep draining stdout
            for i, (rid, line) in enumerate(lines):
                try:
                    self.proc.write(line)
                except BaseException:
                    with self._lock:  # not sent: a later tick asks again
                        for r, _ in lines[i:]:
                            tool_id = self._asked.pop(r, None)
                            self._moved.pop(r, None)
                            self._held.discard(tool_id)  # a hold claude's update added meanwhile
                            self._owed.discard(tool_id)
                    raise

    def _track(self, e: dict) -> None:
        kind, sub = e.get("type"), e.get("subtype")
        resumed = notice = None
        with self._lock:
            top = not e.get("parent_tool_use_id")
            # A turn starts with claude's init or its own (top-level) message; a subagent's messages
            # can arrive between turns.
            if not self._in_turn and ((kind == "assistant" and top) or (kind == "system" and sub == "init")):
                self._in_turn, self._turn_owed = True, set(self._owed)  # a turn starts
                self._withheld = self._read_early = False
                self._told = 0.0
                self._reporting = set(self._unreported)
            if kind == "system" and sub == "task_started":
                self._label(e)
            msg = e.get("message") if isinstance(e.get("message"), dict) else {}
            blocks = msg.get("content") if isinstance(msg.get("content"), list) else []
            # Its own message, or a turn that ended well, shows the prompt was taken even by a claude
            # that echoes nothing; a "<synthetic>" message is claude's, not the model's.
            if (kind == "assistant" and top and msg.get("model") != "<synthetic>") \
                    or (kind == "result" and not e.get("is_error") and not _reports(e)):
                self.accepted = True
            if kind == "assistant" and top:
                for b in blocks:
                    if isinstance(b, dict) and b.get("type") == "tool_use" and isinstance(b.get("id"), str):
                        self._tools[b["id"]] = (str(b.get("name") or "tool"), self._clock())
                        self._own_tools.add(b["id"])
            elif kind == "assistant":
                self._nested_tools.update(b["id"] for b in blocks if isinstance(b, dict)
                                          and b.get("type") == "tool_use" and isinstance(b.get("id"), str))
            elif kind == "user":
                text = _replayed_text(e)
                if text is not None:
                    unread = len(self._sent)
                    resumed = self._echoed(text) or None
                    if len(self._sent) < unread and not self._in_turn and self._quiet_since is not None:
                        self._read_early, self._quiet_since = True, self._clock()
                if top:
                    for b in blocks:
                        if isinstance(b, dict) and b.get("type") == "tool_result":
                            self._drop_tool(b.get("tool_use_id"))
            elif kind == "system" and sub == "task_started":
                tid, tool = e.get("task_id"), e.get("tool_use_id")
                tool = tool if isinstance(tool, str) else None
                new = tid in self._done or tid not in self._started  # not a second start of a running task
                if tid in self._done:  # a resumed task keeps its id, but not the call that started it before
                    self._done.discard(tid)
                    self._past_calls.update(t for t, x in self._task_of.items() if x == tid and t != tool)
                    self._past_calls.discard(tool)
                if new and tool is not None:  # else nothing says that its owner changed
                    self._nested.discard(tid)
                if new and isinstance(tid, str) and tool not in self._own_tools \
                        and (tool in self._nested_tools or _count(e.get("spawn_depth")) > 1):
                    self._nested.add(tid)
                if new:
                    self._given_up.discard(tid)
                self._started.add(tid)
                # Claude sets the flag for shells and subagents; a monitor or workflow has none.
                if isinstance(tid, str) and e.get("is_backgrounded") is not False:
                    self._background.add(tid)
                if isinstance(tid, str) and isinstance(tool, str) and not e.get("is_backgrounded") \
                        and tool in self._tools:
                    self._tasks[tid] = tool
                    self._task_of[tool] = tid
            elif kind == "system" and sub == "task_updated":
                patch = e.get("patch") if isinstance(e.get("patch"), dict) else {}
                tid = e.get("task_id")
                if patch.get("is_backgrounded") and isinstance(tid, str) and tid not in self._done:
                    self._background.add(tid)
                if patch.get("is_backgrounded"):
                    tool = self._tasks.pop(tid, None)
                    if tool is not None and tool in self._asked.values() and tool not in self._refused \
                            and tid not in self._done:
                        self._held.add(tool)  # claude may say so before its control_response
                if patch.get("status") in ("completed", "failed", "killed", "stopped"):
                    self._ended(tid)
            elif kind == "system" and sub == "background_tasks_changed":
                self._changed(e.get("tasks"))
            elif kind == "system" and sub == "task_notification":
                self._ended(e.get("task_id"))
            elif kind == "control_response":
                resp = e.get("response") if isinstance(e.get("response"), dict) else {}
                tool_id = self._asked.get(resp.get("request_id"))
                body = resp.get("response") if isinstance(resp.get("response"), dict) else {}
                if tool_id and not (resp.get("subtype") == "success" and body.get("backgrounded")):
                    # Refused or failed: drop a hold an earlier task_updated added for this request,
                    # and never add one from a later update.
                    self._refused.add(tool_id)
                    self._held.discard(tool_id)
                    self._owed.discard(tool_id)
                elif tool_id:
                    task = self._task_of.get(tool_id)
                    if task and task not in self._done and tool_id not in self._past_calls:
                        self._tasks.pop(task, None)
                        self._held.add(tool_id)
                    name, started = self._moved.get(resp.get("request_id"), ("tool", self._clock()))
                    notice = f"a nudge moved a {_took(self._clock() - started)} {name} call to the background"
            elif kind == "result":
                self._tools.clear()
                self._tasks.clear()
                origin = e.get("origin") if isinstance(e.get("origin"), dict) else {}
                if not self._in_turn:  # no turn start seen: the turn covers all that is owed
                    self._turn_owed = set(self._owed)
                if not self._in_turn and origin.get("kind") == "task-notification":
                    self._reporting = set(self._unreported)
                if origin.get("kind") == "task-notification":
                    # The turn claude started to report what had ended by then; anything that ended
                    # during it still gets its own turn.
                    self._owed -= self._turn_owed
                self._unreported -= self._reporting
                self._in_turn, self._turn_owed, self._reporting = False, set(), set()
                self._withheld = self._read_early = False
                self._told = 0.0
                self._reported = _reports(e)
                self._quiet_since = self._clock()
        if resumed and self.on_resume is not None:
            self.on_resume(resumed)
        if notice and self.on_notice is not None:
            self.on_notice(notice)

    def acknowledge(self, line: str) -> None:
        try:
            e = json.loads(line)
        except ValueError:
            return
        text = _replayed_text(e) if isinstance(e, dict) else None
        if text is None:
            return
        with self._lock:
            read = self._echoed(text)
        if read and self.on_resume is not None:
            self.on_resume(read)

    def _echoed(self, text: str) -> int:
        """Match one replayed user message against the messages sent, oldest first, as whole messages
        (claude may echo several queued ones as one, joined by blank lines). Returns the nudges read."""
        texts = [t for t, _ in self._sent]
        # Claude takes queued messages in order: messages before the matched ones were taken already.
        k = next((j for i in range(len(texts)) for j in range(i + 1, len(texts) + 1)
                  if "\n\n".join(texts[i:j]) == text), 0)
        read = sum(1 for _, n in self._sent[:k] if n)
        if read < k:  # the prompt is among them, or was taken before them
            self.accepted = True
        del self._sent[:k]
        self.nudges_read += read
        return read

    def _ended(self, task_id) -> None:
        self._done.add(task_id)
        if self._quiet_since is not None:
            self._quiet_since = self._clock()
        self._tasks.pop(task_id, None)
        if task_id in self._background:
            self._background.discard(task_id)
            if task_id not in self._nested:
                self._unreported.add(task_id)
                self._reporting.discard(task_id)  # it ran again: the current turn reports its first end
        ended = {t for t in self._held if self._task_of.get(t) == task_id}
        self._held -= ended
        self._owed |= ended

    def _drop_tool(self, tool_id) -> None:
        self._tools.pop(tool_id, None)
        for t, u in list(self._tasks.items()):
            if u == tool_id:
                del self._tasks[t]

    @classmethod
    def has_session(cls, state_path, session: str) -> bool | None:
        """--resume reads ~/.claude/projects/<project>/<session>.jsonl; without it claude exits at once."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session or ""):
            return False
        return bool(glob.glob(os.path.join(glob.escape(state_path("claude")), "projects", "*",
                                           session + ".jsonl")))

    def argv(self, prompt: str) -> list[str]:
        # Same isolation as ClaudeAdapter (see adapters.CLAUDE_ISOLATION and SECURITY.md).
        argv = ["claude", "-p", *CLAUDE_ISOLATION,
                "--input-format", "stream-json", "--output-format", "stream-json",
                "--verbose", "--replay-user-messages", "--permission-mode", "bypassPermissions",
                # Hand-back commits the run's working directory only: work done in a worktree would be lost.
                "--disallowedTools", *NO_WORKTREE_TOOLS, "AskUserQuestion",
                "--append-system-prompt", headless_note(self.slug, self.workdir, self.orchestrator)]
        if self.session:
            argv += ["--resume", self.session]
        return argv

    def user_line(self, text: str) -> str:
        msg = {"type": "user", "message": {"role": "user", "content": text}}
        return json.dumps(msg, separators=(",", ":")) + "\n"

    def observe(self, line: str) -> None:
        e = _json(line)
        if not e:
            return
        try:
            self._track(e)
        except Exception:  # noqa: BLE001 - nudge bookkeeping must never break the stream
            pass
        self._stream_usage(e, cumulative=True)
        if isinstance(e.get("session_id"), str):
            self.session = e["session_id"]
        if e.get("type") == "result" and isinstance(e.get("result"), str):
            self._text, self._ok = e["result"], not e.get("is_error", False)
        elif e.get("type") == "result" and e.get("is_error"):
            errs = [x for x in e.get("errors") or [] if isinstance(x, str) and x.strip()]
            self._text, self._ok = "; ".join(errs)[:500], False

    def events(self, line: str) -> list[dict]:
        e = _json(line)
        if not isinstance(e, dict) or not e:
            return []
        if getattr(self, "_agents", None) is None:
            self._agents = AgentTracker()
        return self._line_events(e) + self._agents.feed(e)

    def _line_events(self, e: dict) -> list[dict]:
        if e.get("type") == "result":
            with self._lock:
                # A call a nudge moved still runs, or claude still owes the turn that reports its end:
                # that turn follows, so this one is not the end. Errors are never deferred.
                if (self._held or self._owed) and not e.get("is_error"):
                    self._withheld = True
                    return []
            return [{"kind": "status", "status": "error" if e.get("is_error") else "done"}]
        msg = e.get("message")
        if e.get("type") != "assistant" or not isinstance(msg, dict):
            return []
        out: list[dict] = []
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                out.append({"kind": "text", "text": block["text"]})
            elif block.get("type") == "thinking" and isinstance(block.get("thinking"), str) and block["thinking"]:
                out.append({"kind": "thinking", "text": block["thinking"]})
            elif block.get("type") == "tool_use":
                inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                target = next((str(inp[k]) for k in _TARGETS if k in inp), "")
                out.append({"kind": "tool", "tool": str(block.get("name", "")), "target": target})
        return out
