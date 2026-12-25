"""Gemini driver: `gemini --experimental-acp` (Agent Client Protocol) over stdio."""
from __future__ import annotations

from slcloud.drivers.codex import RpcDriver, RpcError, _parse

# session/update kinds only the model's work produces
_WORK = ("agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update", "plan")


class GeminiDriver(RpcDriver):
    """A nudge cancels the running prompt and sends a new one. Whether gemini keeps a cancelled prompt it
    showed no work on is not known, so for the worker such a prompt's text goes in front of the nudge in the
    new one."""

    cmd = ["gemini", "--experimental-acp"]
    cwd = "/work"
    acks = True

    def _prompt(self, text: str, lo: int = 0, hi: int = 0) -> int:
        # The id becomes current under the send lock, before the request is written, so the
        # reader can never see its response while an older prompt is still the current one.
        return self._send("session/prompt", {"sessionId": self.session,
                                             "prompt": [{"type": "text", "text": text}]},
                          track=False, on_id=lambda rid: self._set_prompt(rid, text, lo, hi))

    def __init__(self, start, session: str | None = None, slug: str | None = None,
                 workdir: str = "/work") -> None:
        super().__init__(start, session, slug, workdir)
        self._last_prompt = 0
        self._prompted = False  # a prompt was sent: updates before it are a loaded session's history
        self._cancelled_ids: set[int] = set()  # prompts a nudge cancelled that have not answered yet
        self._nudges = 0  # nudges sent so far

    def _set_prompt(self, rid: int, text: str, lo: int, hi: int) -> None:
        with self._open_lock:
            self._open = (rid, text, lo, hi)
        self._last_prompt, self._prompted = rid, True

    def _skip(self, msg) -> bool:
        # session/load replays the old conversation before it answers, and the first prompt is sent only
        # once the reader, this thread, has passed that answer on: none of the replay is this turn's.
        return not self._prompted and isinstance(msg, dict) and msg.get("method") == "session/update"

    def _note_accepted(self, msg) -> None:
        if not self._prompted or not isinstance(msg, dict):
            return
        if "method" not in msg:
            rid = msg.get("id")
            self._cancelled_ids.discard(rid)
            result = msg.get("result")
            if rid is not None and isinstance(result, dict) and result.get("stopReason") != "cancelled":
                self._take(rid)  # only the open prompt's: a cancelled one's late answer acks nothing
            return
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        update = params.get("update") if isinstance(params.get("update"), dict) else {}
        if msg["method"] == "session/update" and update.get("sessionUpdate") in _WORK:
            self.accepted = True
            if not self._cancelled_ids:  # until then it may be the cancelled prompt's work
                self._take()

    def start(self, prompt: str) -> None:
        self._last_prompt = 0
        self._launch()
        try:
            self._call("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
            params = {"cwd": self.cwd, "mcpServers": []}
            if self.session:
                self._call("session/load", {"sessionId": self.session, **params})
            else:
                self.session = self._call("session/new", params).get("sessionId")
            self._prompt(prompt)
        except BaseException:
            self.stop()  # the sandbox is already running; never leave it behind
            raise

    def nudge(self, text: str) -> str:
        if self.proc is None or self.stopped:
            return "unsupported"
        try:
            lo = self._nudges
            left = self._close_open()
            # Cancelled before any work on it: said again, ahead of the nudge, when a caller counts what
            # the agent took (the worker wires on_ack; a bare driver sends the nudge alone).
            if left is not None and self.on_ack is not None:
                text, lo = f"{left[0]}\n\n{text}", left[1]
            with self._lock:
                if self._last_prompt:
                    self._cancelled_ids.add(self._last_prompt)
                self._last_prompt = 0  # the cancelled prompt's response is no longer the end
            self._send("session/cancel", {"sessionId": self.session}, notify=True)
            self._prompt(text, lo, self._nudges + 1)
            self._nudges += 1
        except (OSError, ValueError):  # the pipe is gone: this says nothing about nudges
            return "failed"
        except Exception:
            return "unsupported"
        return "delivered"

    def _is_end(self, msg) -> bool:
        return (bool(msg) and "method" not in msg and msg.get("id") == self._last_prompt
                and msg.get("id") is not None)

    def _finished(self, msg) -> bool:
        return self._is_end(msg)

    def _note_usage(self, msg) -> None:
        # The session/prompt response carries _meta.quota.token_count (or usage) for the turn.
        if not isinstance(msg, dict) or "method" in msg or not isinstance(msg.get("result"), dict):
            return
        res = msg["result"]
        meta = res.get("_meta") if isinstance(res.get("_meta"), dict) else {}
        quota = meta.get("quota") if isinstance(meta.get("quota"), dict) else {}
        tc = quota.get("token_count") if isinstance(quota.get("token_count"), dict) else None
        if tc is None:
            tc = res.get("usage") if isinstance(res.get("usage"), dict) else None
        if tc is None:
            return
        mu = quota.get("model_usage")
        model = mu[0].get("model") if isinstance(mu, list) and mu and isinstance(mu[0], dict) else self._model
        self._add_usage(model, tc.get("input_tokens", tc.get("inputTokens")),
                        tc.get("output_tokens", tc.get("outputTokens")))

    def events(self, line: str) -> list[dict]:
        msg = _parse(line)
        if not msg:
            return []
        if "method" not in msg:
            if msg.get("id") == self._last_prompt:
                if "error" in msg:
                    self._ok = False
                    return [{"kind": "error", "text": str(msg["error"].get("message", ""))}]
                return [{"kind": "done"}]
            return []  # a cancelled earlier prompt
        if msg["method"] != "session/update":
            return []
        u = (msg.get("params") or {}).get("update") or {}
        kind = u.get("sessionUpdate")
        if kind == "agent_message_chunk":
            t = (u.get("content") or {}).get("text", "")
            self._add_text(t)
            return [{"kind": "text", "text": t}]
        if kind == "tool_call":
            loc = (u.get("locations") or [{}])[0].get("path") or u.get("title", "")
            return [{"kind": "tool", "tool": u.get("kind") or "tool", "target": loc}]
        return []
