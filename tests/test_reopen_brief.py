from types import SimpleNamespace

from slcloud import reopen


def T(status="failed", error="pytest failed", prompt="add login"):
    return SimpleNamespace(prompt=prompt, status=status, error=error)


def ev(i, kind="tool", text=None, data=None):
    return {"id": i, "kind": kind, "data": data if data is not None else {"text": text or f"e{i}"}}


def test_brief_sections():
    out = reopen.brief(T(), [ev(1)], "try again", plans=["docs/plans/x.md"])
    assert out.startswith("This run ended earlier and was reopened. Its workspace was rebuilt from its final commit; your earlier session memory is gone.")
    for s in ("Original request:\nadd login", "Final status: failed", "Why it ended: pytest failed",
              "Recent activity:\ntool: e1", "Plan: docs/plans/x.md", "Your instruction:\ntry again"):
        assert s in out


def test_brief_trims_events():
    events = [ev(i, text=f"{i:02d}" + "x" * 498) for i in range(30)]
    out = reopen.brief(T(), events, "go")
    sect = out.split("Recent activity:\n")[1].split("\n\nYour instruction:")[0]
    assert len(sect) <= 4000
    assert "tool: 29x" in sect and "tool: 00x" not in sect
    assert all(len(line) <= 300 for line in sect.splitlines())


def test_brief_why_from_event():
    out = reopen.brief(T(error=None), [ev(1, "error", "exit 2")], "go")
    assert "Why it ended: exit 2" in out


def test_brief_done_no_error():
    out = reopen.brief(T(status="done", error=None), [ev(1)], "go")
    assert "Why it ended" not in out


def test_brief_skips_status_noise():
    out = reopen.brief(T(), [ev(1, "status", data={"to": "failed"}), ev(2)], "go")
    assert "status:" not in out.split("Recent activity:")[1]


def test_brief_json_fallback():
    out = reopen.brief(T(), [ev(1, data={"step": 3})], "go")
    assert 'tool: {"step":3}' in out
