"""Codex driver: `codex app-server` JSON-RPC over stdio, plus the shared RPC plumbing."""
from __future__ import annotations

import json
import queue
import threading
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

from slcloud.drivers.base import Driver

if TYPE_CHECKING:
    from slcloud.sandbox import Proc

TIMEOUT_S = 30.0


class RpcError(Exception):
    pass


class RpcDriver(Driver):
    handshake = True
    """Line-delimited JSON-RPC client. A reader thread resolves responses to our
    requests and queues everything else for lines()."""

    cmd: list[str] = []
    timeout_s = TIMEOUT_S

    def __init__(self, start: Callable[[list[str]], Proc], session: str | None = None,
                 slug: str | None = None, workdir: str = "/work") -> None:
        super().__init__(start, session, slug, workdir)
        self._q: queue.Queue[str | None] = queue.Queue()
        self._waiters: dict[int, tuple[threading.Event, list]] = {}
        self._lock = threading.Lock()
        self._id = 0
        self._model: str | None = None

    # -- plumbing
    def _send(self, method: str, params: dict | None = None, *, notify: bool = False,
              track: bool = True, on_id: Callable[[int], None] | None = None) -> int:
        with self._lock:
            msg: dict = {"jsonrpc": "2.0", "method": method, "params": params or {}}
            rid = 0
            if not notify:
                self._id += 1
                rid = msg["id"] = self._id
                if track:
                    self._waiters[rid] = (threading.Event(), [])
                if on_id is not None:
                    on_id(rid)  # registered before the request can be answered
            self.proc.write(json.dumps(msg) + "\n")
        return rid

    def _call(self, method: str, params: dict | None = None) -> dict:
        rid = self._send(method, params)
        ev, box = self._waiters[rid]
        if not ev.wait(self.timeout_s) or not box:
            self._waiters.pop(rid, None)
            raise RpcError(f"{method}: no response")
        self._waiters.pop(rid, None)
        msg = box[0]
        if "error" in msg:
            raise RpcError(f"{method}: {msg['error']}")
        return msg.get("result") or {}

    def _read(self) -> None:
        try:
            for line in self.proc.lines():
                try:
                    msg = json.loads(line)
                except ValueError:
                    msg = None
                if isinstance(msg, dict) and msg.get("id") in self._waiters and "method" not in msg:
                    ev, box = self._waiters[msg["id"]]
                    box.append(msg)
                    ev.set()
                    continue
                if self._skip(msg):
                    continue
                self._note_usage(msg)
                self._note_accepted(msg)
                self._q.put(line)
                if self._finished(msg):
                    break
        except Exception:
            self._ok = False
        finally:
            for ev, _ in list(self._waiters.values()):
                ev.set()
            self._q.put(None)

    def _finished(self, msg) -> bool:
        return False

    def _skip(self, msg) -> bool:
        """Hook, on the reader thread: a message that is no part of this run, so nothing sees it."""
        return False

    def _note_usage(self, msg) -> None:
        """Hook: read token usage off one message from the agent. Never raises."""

    def _note_accepted(self, msg) -> None:
        """Hook, on the reader thread and in order: set `accepted` once the agent has the prompt."""

    def _launch(self) -> None:
        self.proc = self._start(list(self.cmd))
        threading.Thread(target=self._read, daemon=True).start()

    # -- Driver API
    def lines(self) -> Iterator[str]:
        while True:
            line = self._q.get()
            if line is None:
                return
            yield line

    def stop(self) -> None:
        super().stop()
        if self.proc is not None:
            self.proc.kill()

    def _add_text(self, t: str) -> None:
        self._text = (self._text or "") + t


def _parse(line: str):
    try:
        msg = json.loads(line)
    except ValueError:
        return None
    return msg if isinstance(msg, dict) else None


def _token_count(value) -> int:
    """Convert untrusted protocol token counts into a safe non-negative integer."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


class CodexDriver(RpcDriver):
    cmd = ["codex", "app-server"]

    def __init__(self, start: Callable[[list[str]], Proc], session: str | None = None,
                 slug: str | None = None, workdir: str = "/work") -> None:
        super().__init__(start, session, slug, workdir)
        self._turn_usage: dict[str, dict] = {}
        self._prompted = False  # turn/start was sent; its items, not the thread's, show it was taken

    def _sent_prompt(self, rid: int) -> None:
        self._prompted = True

    def _note_accepted(self, msg) -> None:
        # turn/start's answer and turn/started say a turn opened; an item says its input is in it.
        if self._prompted and isinstance(msg, dict) and str(msg.get("method", "")).startswith("item/"):
            self.accepted = True

    def start(self, prompt: str) -> None:
        self._launch()
        try:
            self._call("initialize", {"clientInfo": {"name": "slcloud", "version": "1"}})
            self._send("initialized", notify=True)
            if self.session:
                res = self._call("thread/resume", {"threadId": self.session})
            else:
                res = self._call("thread/start", {})
            self.session = (res.get("thread") or {}).get("id") or self.session
            if isinstance(res.get("model"), str):
                self._model = res["model"]
            self._send("turn/start", {"threadId": self.session,
                                      "input": [{"type": "text", "text": prompt}]}, track=False,
                       on_id=self._sent_prompt)
        except BaseException:
            self.stop()  # the sandbox is already running; never leave it behind
            raise

    def nudge(self, text: str) -> str:
        if self.proc is None or self.stopped:
            return "unsupported"
        try:
            self._call("turn/steer", {"threadId": self.session,
                                      "input": [{"type": "text", "text": text}]})
        except RpcError as e:
            return "unsupported" if "no response" not in str(e) else "failed"
        except Exception:
            return "failed"
        return "delivered"

    def _finished(self, msg) -> bool:
        return bool(msg) and msg.get("method") == "turn/completed"

    def _note_usage(self, msg) -> None:
        if not isinstance(msg, dict):
            return
        method = msg.get("method")
        p = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if method == "turn/started":
            turn = p.get("turn") if isinstance(p.get("turn"), dict) else {}
            turn_id = turn.get("id")
            if isinstance(turn_id, str) and turn_id:
                self._turn_usage.setdefault(turn_id, {
                    "input": 0, "output": 0, "total_input": None, "total_output": None, "seen_totals": set()})
            return
        if method != "thread/tokenUsage/updated":
            return
        turn_id = p.get("turnId")
        if not isinstance(turn_id, str) or turn_id not in self._turn_usage:
            return
        tu = p.get("tokenUsage") if isinstance(p.get("tokenUsage"), dict) else {}
        last = tu.get("last")
        total = tu.get("total")
        if not isinstance(last, dict) or not isinstance(total, dict):
            return
        model = p.get("model") or tu.get("model") or self._model
        # total is cumulative for the thread, while last is the latest increment. Use last
        # for the first active-turn event, then total deltas so duplicate snapshots add zero.
        usage = self._turn_usage[turn_id]
        total_in, total_out = _token_count(total.get("inputTokens")), _token_count(total.get("outputTokens"))
        snapshot = (total_in, total_out)
        if snapshot in usage["seen_totals"]:
            return
        usage["seen_totals"].add(snapshot)
        for key, current, previous, increment in (
                ("input", total_in, usage["total_input"], _token_count(last.get("inputTokens"))),
                ("output", total_out, usage["total_output"], _token_count(last.get("outputTokens")))):
            if previous is not None and current >= previous:
                increment = current - previous
            usage[key] += increment
            usage[f"total_{key}"] = current
        inp = sum(turn_usage["input"] for turn_usage in self._turn_usage.values())
        out = sum(turn_usage["output"] for turn_usage in self._turn_usage.values())
        self._add_usage(model, inp, out, replace=True)

    def events(self, line: str) -> list[dict]:
        msg = _parse(line)
        if not msg:
            return []
        method, p = msg.get("method"), msg.get("params") or {}
        item = p.get("item") or {}
        kind = item.get("type")
        if method == "item/started":
            if kind == "commandExecution":
                return [{"kind": "tool", "tool": "Bash", "target": item.get("command", "")}]
            if kind == "fileChange":
                ch = item.get("changes") or [{}]
                return [{"kind": "tool", "tool": "Edit", "target": ch[0].get("path", "")}]
        elif method == "item/completed" and kind == "agentMessage":
            self._add_text(item.get("text", ""))
            return [{"kind": "text", "text": item.get("text", "")}]
        elif method == "turn/completed":
            turn = p.get("turn") or {}
            if turn.get("status") in ("failed", "interrupted"):
                self._ok = False  # partial work from a failed turn must not be committed
                err = turn.get("error") or {}
                msg = err.get("message") if isinstance(err, dict) else err
                return [{"kind": "error", "text": str(msg or f"turn {turn['status']}")}]
            return [{"kind": "done"}]
        return []
