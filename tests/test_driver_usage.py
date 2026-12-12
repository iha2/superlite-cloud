"""Usage capture per driver: one recorded line each, plus malformed input."""
import json

import pytest

from slcloud.drivers.base import usage_of
from slcloud.drivers.claude import ClaudeDriver
from slcloud.drivers.codex import CodexDriver
from slcloud.drivers.cursor import CursorDriver
from slcloud.drivers.gemini import GeminiDriver

CLAUDE = [{"type": "system", "subtype": "init", "model": "claude-sonnet-5-5"},
          {"type": "result", "result": "ok", "total_cost_usd": 0.0412,
           "usage": {"input_tokens": 1500, "output_tokens": 300}}]


def feed(d, msgs):
    for m in msgs:
        d.observe(m if isinstance(m, str) else json.dumps(m))
    return usage_of(d)


def feed_rpc(d, msgs):
    for m in msgs:
        d._note_usage(json.loads(m) if isinstance(m, str) else m)
        try:
            d.observe("x")
        except Exception:
            pass
    return usage_of(d)


def test_claude_cost_kept():
    assert feed(ClaudeDriver(None), CLAUDE) == {
        "model": "claude-sonnet-5-5", "input_tokens": 1500, "output_tokens": 300, "cost_usd": 0.0412}


def test_cursor_fixture():
    assert feed(CursorDriver(None), CLAUDE)["cost_usd"] == 0.0412


def test_codex_fixture_no_cost():
    d = CodexDriver(None)
    d._model = "gpt-5"
    breakdown = {"totalTokens": 1_020, "inputTokens": 900, "cachedInputTokens": 0,
                 "cacheWriteInputTokens": 0, "outputTokens": 120, "reasoningOutputTokens": 0}
    u = feed_rpc(d, [{"method": "turn/started", "params": {"threadId": "thread-1", "turn": {
                         "id": "turn-1", "status": "inProgress", "items": [], "error": None}}},
                     {"method": "thread/tokenUsage/updated", "params": {
                         "threadId": "thread-1", "turnId": "turn-1", "tokenUsage": {
                             "total": breakdown, "last": breakdown, "modelContextWindow": None}}}])
    assert u == {"model": "gpt-5", "input_tokens": 900, "output_tokens": 120, "cost_usd": None}


def test_gemini_fixture():
    u = feed_rpc(GeminiDriver(None), [{"id": 3, "result": {"stopReason": "end_turn", "_meta": {"quota": {
        "token_count": {"input_tokens": 40, "output_tokens": 7},
        "model_usage": [{"model": "gemini-3-pro"}]}}}}])
    assert u == {"model": "gemini-3-pro", "input_tokens": 40, "output_tokens": 7, "cost_usd": None}


def test_no_usage_is_none():
    d = ClaudeDriver(None)
    assert feed(d, [{"type": "result", "result": "ok"}]) is None
    assert usage_of(object()) is None


@pytest.mark.parametrize("bad", ['{"type": "result", "usage": {"input_t', "not json", "[1,2]", "", "null"])
def test_malformed_lines(bad):
    d = ClaudeDriver(None)
    assert feed(d, [bad] + CLAUDE + [bad])["input_tokens"] == 1500
    c = CodexDriver(None)
    c._note_usage(None)
    c._note_usage({"method": "thread/tokenUsage/updated", "params": "x"})
    assert usage_of(c) is None


def test_hostile_values_clamped():
    u = feed(ClaudeDriver(None), [{"type": "result", "total_cost_usd": -1, "usage": {
        "input_tokens": "9", "output_tokens": True}}, {"type": "result", "total_cost_usd": 0.5,
                                                       "usage": {"input_tokens": 2}}])
    assert u == {"model": None, "input_tokens": 2, "output_tokens": 0, "cost_usd": 0.5}


def test_claude_turns_keep_latest_cost_and_sum_tokens():
    # total_cost_usd is the process's running total; usage is per turn.
    second = {"type": "result", "total_cost_usd": 0.06,
              "usage": {"input_tokens": 2000, "output_tokens": 450}}
    assert feed(ClaudeDriver(None), CLAUDE + [second]) == {
        "model": "claude-sonnet-5-5", "input_tokens": 3500, "output_tokens": 750, "cost_usd": 0.06}


def test_cursor_turns_sum_across_processes():
    assert feed(CursorDriver(None), CLAUDE + CLAUDE[1:]) == {
        "model": "claude-sonnet-5-5", "input_tokens": 3000, "output_tokens": 600, "cost_usd": 0.0824}


def test_claude_missing_usage_preserves_previous_counts():
    assert feed(ClaudeDriver(None), CLAUDE + [{"type": "result", "total_cost_usd": 0.06}]) == {
        "model": "claude-sonnet-5-5", "input_tokens": 1500, "output_tokens": 300, "cost_usd": 0.06}
