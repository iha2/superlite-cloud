"""The brief a reopened run starts from when its old session is gone."""

from __future__ import annotations

import json

from slcloud.adapters import redact

INTRO = ("This run ended earlier and was reopened. Its workspace was rebuilt from its final commit; "
         "your earlier session memory is gone.")
INTRO_KEPT = ("This run was reopened, but your earlier session memory is gone. Its workspace is as the last "
              "attempt left it; here is what happened before.")
LINE_MAX = 300


def _line(e: dict) -> str:
    data = e.get("data") or {}
    text = data.get("text") if isinstance(data, dict) else None
    if not text:
        text = json.dumps(data, separators=(",", ":"), default=str)
    return f"{e.get('kind')}: {text}".replace("\n", " ")[:LINE_MAX]


def brief(task, events: list[dict], message: str, plans: list[str] | None = None,
          max_events: int = 20, max_chars: int = 4000, intro: str = INTRO) -> str:
    status = getattr(task, "status", "")
    why = getattr(task, "error", None)
    # Built after the claim, the row says running with its error cleared: the latest reopened event
    # holds the status and error the run ended with.
    last = next((e for e in reversed(events) if e.get("kind") == "reopened"), None)
    if last is not None and isinstance(last.get("data"), dict) and last["data"].get("from"):
        status, why = last["data"]["from"], last["data"].get("error")
    if not why and status == "failed":
        for e in reversed(events):
            if e.get("kind") == "error":
                d = e.get("data") or {}
                why = d.get("text") or json.dumps(d, separators=(",", ":"), default=str)
                break
    # What `message` says is not listed as history too: it ends with the latest reopen text, and any
    # still owed from attempts whose agent never took them.
    rest, said = redact(message).rstrip(), set()
    for e in reversed([e for e in events if e.get("kind") == "reopened"]):
        data = e.get("data")
        text = str(data.get("text") or "").rstrip() if isinstance(data, dict) else ""
        if not text or not rest.endswith(text):
            break
        rest = rest[:-len(text)].rstrip()
        said.add(id(e))
    lines = [_line(e) for e in events if e.get("kind") != "status" and id(e) not in said][-max_events:]
    while lines and len("\n".join(lines)) > max_chars:
        lines.pop(0)  # drop the oldest first
    parts = [intro, f"Original request:\n{task.prompt}", f"Final status: {status}"]
    if why:
        parts.append(f"Why it ended: {why}")
    for p in plans or []:
        parts.append(f"Plan: {p}")
    if lines:
        parts.append("Recent activity:\n" + "\n".join(lines))
    parts.append(f"Your instruction:\n{message}")
    return "\n\n".join(parts)
