import json

import pytest

from slcloud.capture import Capture
from slcloud.drivers.claude import ClaudeDriver


def make(secrets=(), t=None):
    ev, now = [], t or [0.0]
    return Capture("t_1", lambda *a: ev.append(a), list(secrets), lambda: now[0]), ev, now


def test_tool_event():
    c, ev, _ = make()
    c.feed({"kind": "tool", "tool": "Edit", "target": "api.py"})
    assert ev == [("t_1", "tool", {"step": 1, "tool": "Edit", "target": "api.py"})]


def test_redacts_key():
    c, ev, _ = make()
    c.feed({"kind": "text", "text": "using sk-abcdefghijklmnop1234 now"})
    c.flush()
    assert ev[0][2] == {"step": 1, "text": "using [redacted] now"}


def test_fake_key_masked():
    c, ev, _ = make(["zzsecretvalue123"])
    c.feed({"kind": "text", "text": "key zzsecretvalue123 here"})
    c.feed({"kind": "tool", "tool": "Bash", "target": "echo zzsecretvalue123"})
    c.flush()
    assert all("zzsecretvalue123" not in str(e) for e in ev) and len(ev) == 2


def test_rapid_text_events_all_arrive_in_order():
    c, ev, now = make()
    c.feed({"kind": "text", "text": "first message"})
    now[0] = 0.01
    c.feed({"kind": "text", "text": "second message"})
    now[0] = 0.02
    c.feed({"kind": "text", "text": "z" * 500})
    c.flush()
    texts = [e[2]["text"] for e in ev]
    assert texts == ["first message", "second message", "z" * 500]
    assert [e[2]["step"] for e in ev] == [1, 2, 3]
    c.flush()
    assert len(ev) == 3


def test_lone_text_event_is_emitted_without_flush():
    c, ev, _ = make()
    c.feed({"kind": "text", "text": "hello"})
    assert [e[2]["text"] for e in ev] == ["hello"]


def test_long_message_arrives_whole():
    c, ev, _ = make()
    c.feed({"kind": "text", "text": "x" * 3000})
    c.flush()
    assert len(ev) == 1 and len(ev[0][2]["text"]) == 3000


def test_a_long_reply_is_never_cut():
    c, ev, _ = make()
    text = "x" * 50000 + " the end"
    c.feed({"kind": "text", "text": text})
    c.flush()
    assert [e[2]["text"] for e in ev] == [text]


def test_thinking_event_is_masked_capped_and_separate():
    c, ev, _ = make(["zzsecretvalue123"])
    c.feed({"kind": "thinking", "text": "pondering zzsecretvalue123 sk-abcdefghijklmnop1234 ok"})
    c.feed({"kind": "text", "text": "answer"})
    c.feed({"kind": "thinking", "text": "t" * 5000})
    c.flush()
    assert [e[1] for e in ev] == ["thinking", "text", "thinking"]
    assert ev[0][2]["step"] == 1 and ev[0][2]["text"].startswith("pondering ")
    assert "zzsecretvalue123" not in ev[0][2]["text"] and "sk-" not in ev[0][2]["text"]
    assert ev[1][2] == {"step": 2, "text": "answer"}
    assert len(ev[2][2]["text"]) == 4000


def test_split_secret_in_thinking_masked_and_kept_apart_from_text():
    c, ev, _ = make(["zzsecretvalue123"])
    c.feed({"kind": "thinking", "text": "key zzsecret"})
    c.feed({"kind": "thinking", "text": "value123 end"})
    c.feed({"kind": "text", "text": "hello"})
    c.flush()
    assert all("zzsecret" not in str(e) and "value123" not in str(e) for e in ev)
    assert [e[1] for e in ev] == ["thinking", "thinking", "text"]
    assert [e[2]["text"] for e in ev] == ["key ***", "*** end", "hello"]


def test_status_never_throttled():
    c, ev, _ = make()
    c.feed({"kind": "text", "text": "hi"})
    c.feed({"kind": "status", "status": "running"})
    c.feed({"kind": "file", "path": "a.py"})
    c.feed({"kind": "status", "status": "done"})
    assert [e[1] for e in ev] == ["text", "status", "file", "status"]
    assert [e[2]["step"] for e in ev] == [1, 2, 3, 4]


def test_strips_sandbox_prefix():
    c, ev, _ = make()
    c.feed({"kind": "tool", "tool": "Edit", "target": "/work/api2.py"})
    c.feed({"kind": "file", "path": "/work/src/a.py"})
    assert ev[0][2]["target"] == "api2.py" and ev[1][2]["path"] == "src/a.py"


def test_secret_split_across_two_chunks_masked_with_rapid_events():
    c, ev, now = make(["zzsecretvalue123"])
    c.feed({"kind": "text", "text": "key zzsecret"})
    now[0] = 0.01
    c.feed({"kind": "text", "text": "value123 here"})
    c.flush()
    out = " ".join(e[2]["text"] for e in ev)
    assert "zzsecret" not in out and "value123" not in out and "here" in out


@pytest.mark.parametrize("kind", ["text", "thinking"])
def test_secret_split_across_three_events_is_masked(kind):
    secret = "zzsecretvalue123"
    c, ev, _ = make([secret])
    c.feed({"kind": kind, "text": "key zzsecret"})
    c.feed({"kind": kind, "text": "value"})
    assert ev == []
    c.feed({"kind": kind, "text": "123 end"})
    c.flush()
    texts = [e[2]["text"] for e in ev]
    assert [e[1] for e in ev] == [kind, kind, kind]
    assert secret not in "".join(texts)
    assert all(secret not in text for text in texts)
    assert texts == ["key ***", "***", "*** end"]


@pytest.mark.parametrize("kinds", [("thinking", "text"), ("text", "thinking")])
def test_secret_split_across_kinds_is_masked(kinds):
    secret = "zzsecretvalue123"
    c, ev, _ = make([secret])
    c.feed({"kind": kinds[0], "text": "key zzsecret"})
    c.feed({"kind": kinds[1], "text": "value123 end"})
    c.flush()
    texts = [e[2]["text"] for e in ev]
    assert [e[1] for e in ev] == list(kinds)
    assert texts == ["key ***", "*** end"]
    assert secret not in "".join(texts)
    assert all(secret not in text for text in texts)


def test_provider_key_split_across_blocks_masks_each_piece():
    c, ev, _ = make()
    c.feed({"kind": "text", "text": "using sk-abcdefgh"})
    c.feed({"kind": "thinking", "text": "ijklmnop1234 now"})
    c.flush()
    assert [(e[1], e[2]["text"]) for e in ev] == [
        ("text", "using ***"), ("thinking", "*** now")]


@pytest.mark.parametrize("kind", ["text", "thinking"])
def test_three_block_false_alarm_preserves_blocks(kind):
    c, ev, _ = make()
    for text in ("Plan A", "I", "Next step"):
        c.feed({"kind": kind, "text": text})
    c.flush()
    assert [(e[1], e[2]["text"]) for e in ev] == [
        (kind, "Plan A"), (kind, "I"), (kind, "Next step")]


def test_flush_preserves_pending_blocks_and_masks_crossing_secret():
    c, ev, _ = make(["zzsecretvalue123"])
    for kind, text in (("text", "key zzsecret"), ("thinking", "value123 Plan A"), ("text", "I")):
        c.feed({"kind": kind, "text": text})
    assert ev == []
    c.flush()
    assert [(e[1], e[2]["text"]) for e in ev] == [
        ("text", "key ***"), ("thinking", "*** Plan A"), ("text", "I")]


def test_only_thinking_is_capped_among_pending_blocks():
    c, ev, _ = make()
    c.feed({"kind": "text", "text": "x" * 4000 + " A"})
    c.feed({"kind": "thinking", "text": "y" * 4000 + " I"})
    c.feed({"kind": "text", "text": "Next step"})
    assert [e[2]["text"] for e in ev] == ["x" * 4000 + " A", "y" * 4000, "Next step"]


def test_empty_block_in_crossing_secret_is_not_emitted():
    c, ev, _ = make(["zzsecretvalue123"])
    for text in ("key zzsecret", "", "value123 end"):
        c.feed({"kind": "text", "text": text})
    c.flush()
    assert [e[2]["text"] for e in ev] == ["key ***", "*** end"]


def test_overlapping_provider_and_configured_secret_are_masked():
    c, ev, _ = make(["abcdefgh"])
    c.feed({"kind": "text", "text": "sk-abcdefgh"})
    c.feed({"kind": "thinking", "text": "ijklmnop1234 end"})
    c.flush()
    assert [e[2]["text"] for e in ev] == ["***", "*** end"]


def test_overlapping_configured_secrets_are_masked_across_blocks():
    secrets = ["abcdef", "defghijklmnop"]
    c, ev, _ = make(secrets)
    c.feed({"kind": "text", "text": "abcdef"})
    c.feed({"kind": "thinking", "text": "ghijklmnop end"})
    c.flush()
    out = "".join(e[2]["text"] for e in ev)
    assert [e[1] for e in ev] == ["text", "thinking"]
    assert all(secret[i:i + 4] not in out
               for secret in secrets for i in range(len(secret) - 3))


@pytest.mark.parametrize("kind", ["text", "thinking"])
def test_resolved_blocks_flow_while_last_suspect_tail_is_held(kind):
    c, ev, _ = make()
    for text in ("Plan A", "Next step A", "Another plan A"):
        c.feed({"kind": kind, "text": text})
    assert [(e[1], e[2]["text"]) for e in ev] == [
        (kind, "Plan A"), (kind, "Next step A")]
    c.flush()
    assert [(e[1], e[2]["text"]) for e in ev] == [
        (kind, "Plan A"), (kind, "Next step A"), (kind, "Another plan A")]


def test_crossing_secret_prevents_early_prefix_emission():
    c, ev, _ = make()
    c.feed({"kind": "text", "text": "key sk-abc"})
    c.feed({"kind": "thinking", "text": "defghijklmnopqrstu A"})
    assert ev == []
    c.flush()
    assert [(e[1], e[2]["text"]) for e in ev] == [
        ("text", "key ***"), ("thinking", "*** A")]


def test_resolved_crossing_secret_is_masked_before_later_held_tail():
    c, ev, _ = make(["zzsecretvalue123"])
    c.feed({"kind": "text", "text": "key zzsecret"})
    c.feed({"kind": "thinking", "text": "value123 end A"})
    c.feed({"kind": "text", "text": "Next A"})
    assert [(e[1], e[2]["text"]) for e in ev] == [
        ("text", "key ***"), ("thinking", "*** end A")]
    c.flush()
    assert ev[-1][2]["text"] == "Next A"


def _stream(chunks, secrets=()):
    c, ev, now = make(secrets)
    for ch in chunks:
        now[0] += 1.0  # every chunk is past the throttle gap, so each one emits on its own
        c.feed({"kind": "text", "text": ch})
    c.flush()
    return " ".join(e[2]["text"] for e in ev)


def test_provider_key_split_across_chunks_is_redacted():
    out = _stream(["using sk-abcdefgh", "ijklmnop1234 now"])
    assert "sk-" not in out and "abcdefgh" not in out and "ijklmnop" not in out
    assert "now" in out


def test_key_split_inside_marker_and_flushed_tail():
    assert "sk" not in _stream(["token s", "k-abcdefghijklmnop1234"]).replace("task", "")
    out = _stream(["see key-abcdefghijklmnop", "12345"])
    assert "12345" not in out and "abcdefgh" not in out


def test_configured_secret_split_across_chunks_is_masked():
    out = _stream(["key zzsecret", "value123 here"], ["zzsecretvalue123"])
    assert "zzsecret" not in out and "value123" not in out and "here" in out


def test_plain_text_split_across_chunks_still_flows():
    assert "world" in _stream(["hello ", "world"])


def test_suspect_tail_block_not_glued_to_next_text_event():
    c, ev, _ = make()
    c.feed({"kind": "text", "text": "Plan A"})
    c.feed({"kind": "text", "text": "Next step"})
    c.flush()
    assert [e[2]["text"] for e in ev] == ["Plan A", "Next step"]


def test_suspect_tail_block_emitted_whole_before_tool_event():
    c, ev, _ = make()
    c.feed({"kind": "text", "text": "Plan A"})
    c.feed({"kind": "tool", "tool": "Edit", "target": "api.py"})
    assert [(e[1], e[2].get("text")) for e in ev] == [("text", "Plan A"), ("tool", None)]


def test_agent_kind_captured():
    c, ev, _ = make()
    c.feed({"kind": "agent", "id": "a1", "parent": None, "type": "implementer", "tier": "sonnet",
            "task": "T7 · panel", "state": "start", "tokens": 0})
    assert ev == [("t_1", "agent", {"step": 1, "id": "a1", "parent": None, "type": "implementer",
                                    "tier": "sonnet", "task": "T7 · panel", "state": "start", "tokens": 0})]


def test_agent_secret_masked():
    c, ev, _ = make(["zzsecretvalue123"])
    c.feed({"kind": "agent", "id": "a1", "parent": None, "type": "implementer", "tier": "sonnet",
            "task": "T7 zzsecretvalue123 panel", "state": "start", "tokens": 0})
    assert len(ev) == 1 and ev[0][1] == "agent"
    assert "zzsecretvalue123" not in str(ev)
    assert ev[0][2]["task"].startswith("T7 ") and ev[0][2]["task"].endswith(" panel")


def test_agent_keeps_ints_and_none():
    c, ev, _ = make()
    c.feed({"kind": "agent", "id": "a1", "parent": None, "type": "implementer", "tier": "haiku",
            "task": "T7", "state": "done", "tokens": 17875})
    assert ev[0][2]["tokens"] == 17875 and isinstance(ev[0][2]["tokens"], int)
    assert ev[0][2]["parent"] is None


@pytest.mark.parametrize("first_kind", ["thinking", "text"])
def test_claude_agent_update_does_not_expose_split_secret(first_kind):
    c, ev, _ = make(["zzsecretvalue123"])
    driver = ClaudeDriver(lambda _: None)
    start = {"type": "system", "subtype": "task_started", "tool_use_id": "agent1"}
    first = {"type": "assistant", "parent_tool_use_id": "agent1",
             "message": {"id": "msg1", "usage": {"input_tokens": 1},
                         "content": [{"type": first_kind, first_kind: "key zzsecret"}]}}
    second = {"type": "assistant", "parent_tool_use_id": "agent1",
              "message": {"id": "msg1", "usage": {"input_tokens": 1},
                          "content": [{"type": "text", "text": "value123 end"}]}}
    for event in driver.events(json.dumps(start)):
        c.feed(event)
    for event in driver.events(json.dumps(first)):
        c.feed(event)
    assert [e[1] for e in ev] == ["agent"]
    for event in driver.events(json.dumps(second)):
        c.feed(event)
    assert [(e[1], e[2].get("text")) for e in ev] == [
        ("agent", None), (first_kind, "key ***"), ("agent", None), ("text", "*** end")]
    assert [e[2]["step"] for e in ev] == [1, 2, 3, 4]
    c.flush()
    assert len(ev) == 4


def test_pending_agent_events_follow_resolved_prefix_and_flush_in_order():
    c, ev, _ = make(["zzsecretvalue123"])
    c.feed({"kind": "text", "text": "Plan A"})
    c.feed({"kind": "agent", "task": "zzsecretvalue123", "state": "update"})
    c.feed({"kind": "agent", "state": "done"})
    c.feed({"kind": "thinking", "text": "Next A"})
    assert [e[1] for e in ev] == ["text", "agent", "agent"]
    assert ev[1][2]["task"] == "***e123"
    c.flush()
    assert [e[1] for e in ev] == ["text", "agent", "agent", "thinking"]
    assert [e[2]["step"] for e in ev] == [1, 2, 3, 4]


def test_flush_emits_held_text_before_queued_agent():
    c, ev, _ = make()
    c.feed({"kind": "text", "text": "Plan A"})
    c.feed({"kind": "agent", "state": "update"})
    assert ev == []
    c.flush()
    assert [e[1] for e in ev] == ["text", "agent"]
    assert [e[2]["step"] for e in ev] == [1, 2]
    c.flush()
    assert len(ev) == 2


def test_crossing_secret_stays_masked_with_agent_before_held_tail():
    c, ev, _ = make(["zzsecretvalue123"])
    c.feed({"kind": "text", "text": "key zzsecret"})
    c.feed({"kind": "agent", "state": "update"})
    c.feed({"kind": "thinking", "text": "value123 end A"})
    assert ev == []
    c.feed({"kind": "text", "text": "Next A"})
    assert [(e[1], e[2].get("text")) for e in ev] == [
        ("text", "key ***"), ("agent", None), ("thinking", "*** end A")]
    c.flush()
    assert ev[-1][2]["text"] == "Next A"
    assert [e[2]["step"] for e in ev] == [1, 2, 3, 4]


@pytest.mark.parametrize("kind", ["tool", "file", "status"])
def test_non_agent_event_flushes_pending_agent_in_order(kind):
    c, ev, _ = make()
    c.feed({"kind": "thinking", "text": "Plan A"})
    c.feed({"kind": "agent", "state": "update"})
    assert ev == []
    c.feed({"kind": kind})
    assert [e[1] for e in ev] == ["thinking", "agent", kind]
    assert [e[2]["step"] for e in ev] == [1, 2, 3]
