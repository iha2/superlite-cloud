"""Run metrics written when a run ends, and the per-model price table that costs them."""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from .errors import BadRequest, NotFound

if TYPE_CHECKING:
    from .store import Store

_COLS = ("task", "workspace", "started_by", "owner", "agent", "repo", "outcome", "created", "ended",
         "queued_min", "running_min", "waiting_min", "total_min", "human_wait_min", "nudges", "questions",
         "pushed", "files_changed", "tokens_in", "tokens_out", "cost_usd", "model", "cost_source", "duration_s")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _num(v: object) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def _tokens(v: object) -> int:
    n = _num(v)
    return max(0, int(n)) if n is not None else 0


def _minutes(a: str | None, b: str | None) -> float | None:
    """Minutes from a to b; None when either is missing or unreadable (unknown, never 0)."""
    try:
        return max(0.0, round((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 60, 3))
    except (TypeError, ValueError):
        return None


def _phases(store: Store, task_id: str, status: str) -> dict[str, float | None]:
    """Queued, running and waiting minutes from the run's status events.

    The history has to be whole (it starts queued and ends at the final status) or every phase is
    None: a run whose events are missing has unknown timing, not zero. Waiting is always for a
    person (a plan to approve or a question), so human wait equals waiting."""
    unknown = {"queued_min": None, "running_min": None, "waiting_min": None, "human_wait_min": None}
    marks = []
    for e in store.query("SELECT data, at FROM events WHERE task=? AND kind='status' ORDER BY id", (task_id,)):
        try:
            to = json.loads(e["data"] or "{}").get("to")
        except (ValueError, AttributeError):
            return unknown
        marks.append((to, e["at"]))
    if len(marks) < 2 or marks[0][0] != "queued" or marks[-1][0] != status:
        return unknown
    spent = {"queued": 0.0, "running": 0.0, "waiting": 0.0}
    for (state, at), (_, nxt) in zip(marks, marks[1:]):
        gap = _minutes(at, nxt)
        if gap is None:
            return unknown
        if state in spent:
            spent[state] += gap
    return {"queued_min": round(spent["queued"], 3), "running_min": round(spent["running"], 3),
            "waiting_min": round(spent["waiting"], 3), "human_wait_min": round(spent["waiting"], 3)}


def _price(store: Store, model: str | None) -> dict | None:
    if not model:
        return None
    rows = store.query("SELECT in_per_mtok, out_per_mtok FROM model_prices WHERE model=?", (model,))
    return rows[0] if rows else None


def save_usage(store: Store, task_id: str, usage: dict | None, *, db=None) -> None:
    """Keep one execution attempt's usage when the run pauses (plan gate, question): the next attempt
    starts a fresh driver, so without this the planning tokens and cost would be lost."""
    if not isinstance(usage, dict):
        return
    sql, args = "INSERT INTO run_usage(task, usage, at) VALUES(?,?,?)", (task_id, json.dumps(usage), _now())
    if db is None:
        store.exec(sql, args)
    else:
        db.execute(sql, args)


def _prior_usage(store: Store, task_id: str) -> list[dict]:
    try:
        rows = store.query("SELECT usage FROM run_usage WHERE task=? ORDER BY id", (task_id,))
    except Exception:  # noqa: BLE001 - an old database without the table: no earlier attempts
        return []
    out = []
    for r in rows:
        try:
            u = json.loads(r["usage"])
        except ValueError:
            continue
        if isinstance(u, dict):
            out.append(u)
    return out


def _attempt(store: Store, u: dict) -> tuple[str | None, int, int, float | None, str]:
    """(model, tokens in, tokens out, cost, source) of one attempt."""
    model = u.get("model") if isinstance(u.get("model"), str) and u.get("model") else None
    tin, tout = _tokens(u.get("input_tokens")), _tokens(u.get("output_tokens"))
    reported, price = _num(u.get("cost_usd")), _price(store, model)
    if reported is not None:
        return model, tin, tout, max(0.0, round(reported, 6)), "reported"
    if price is not None:
        return (model, tin, tout,
                max(0.0, round((tin * price["in_per_mtok"] + tout * price["out_per_mtok"]) / 1e6, 6)), "price")
    return model, tin, tout, None, "none"


def record_run(store: Store, task_id: str, usage: dict | None, files_changed: int | None = None) -> dict:
    """Write (or update) the run's metrics row. Cost: reported by the agent, else tokens x price, else None.

    `usage` is the last attempt; earlier attempts (saved by save_usage at each pause) are added to it.
    `files_changed` is the size of the handed-back commit's diff; a run with no hand-back changed 0
    files, and a hand-back whose diff could not be read is None (unknown)."""
    rows = store.query("SELECT * FROM tasks WHERE id=?", (task_id,))
    if not rows:
        raise NotFound(f"task {task_id}")
    t = rows[0]
    prior = _prior_usage(store, task_id)
    # No last attempt (None) when the worker already saved it with the terminal transition: an empty
    # stand-in would count as an unpriced attempt and turn every cost source into "mixed".
    last = [usage] if isinstance(usage, dict) else ([] if prior else [{}])
    attempts = [_attempt(store, u) for u in [*prior, *last]]
    model = next((a[0] for a in reversed(attempts) if a[0]), None)
    tin, tout = sum(a[1] for a in attempts), sum(a[2] for a in attempts)
    known = [a for a in attempts if a[3] is not None]
    sources = {a[4] for a in known}
    cost = round(sum(a[3] for a in known), 6) if known else None
    source = "none" if not known else sources.pop() if len(sources) == 1 and len(known) == len(attempts) else "mixed"
    one = lambda sql: store.query(sql, (task_id,))[0]["n"]  # noqa: E731
    try:
        res = json.loads(t["result"]) if t.get("result") else None
    except ValueError:
        res = None
    res = res if isinstance(res, dict) else None
    if res is None:
        changed: int | None = 0
    else:
        changed = files_changed if isinstance(files_changed, int) and files_changed >= 0 else None
    total = _minutes(t["created"], t["updated"])
    vals = {"task": task_id, "workspace": t["workspace"], "started_by": t.get("started_by") or t["owner"],
            "owner": t["owner"], "agent": t["agent"], "repo": t["repo"], "outcome": t["status"],
            "created": t["created"], "ended": t["updated"], **_phases(store, task_id, t["status"]),
            "total_min": total,
            "nudges": one("SELECT COUNT(*) n FROM nudges WHERE task=?"),
            "questions": one("SELECT COUNT(*) n FROM events WHERE kind='question' AND task=?"),
            "pushed": int(bool(res and res.get("pushed"))), "files_changed": changed,
            "tokens_in": tin, "tokens_out": tout, "cost_usd": cost, "model": model,
            "cost_source": source, "duration_s": None if total is None else round(total * 60, 3)}
    sets = ", ".join(f"{c}=excluded.{c}" for c in _COLS[1:])
    store.exec(f"INSERT INTO run_metrics({', '.join(_COLS)}) VALUES({', '.join('?' * len(_COLS))}) "
               f"ON CONFLICT(task) DO UPDATE SET {sets}", tuple(vals[c] for c in _COLS))
    return {"task": task_id, "model": model, "input_tokens": tin, "output_tokens": tout, "cost_usd": cost,
            "cost_source": source}


def list_prices(store: Store) -> list[dict]:
    return [{"model": r["model"], "input_per_mtok": r["in_per_mtok"], "output_per_mtok": r["out_per_mtok"],
             "updated_by": r["updated_by"], "updated_at": r["updated_at"]}
            for r in store.query("SELECT * FROM model_prices ORDER BY model")]


def set_price(store: Store, model: str, input_per_mtok: float, output_per_mtok: float, by: str) -> dict:
    """Set a model's price per million tokens. It applies to runs recorded afterwards only."""
    if not isinstance(model, str) or not model.strip() or len(model) > 100:
        raise BadRequest("model is required")
    ip, op = _num(input_per_mtok), _num(output_per_mtok)
    if ip is None or op is None or ip < 0 or op < 0:
        raise BadRequest("prices must be numbers of 0 or more")
    model, now = model.strip(), _now()
    store.exec("INSERT INTO model_prices(model, in_per_mtok, out_per_mtok, updated_by, updated_at) "
               "VALUES(?,?,?,?,?) ON CONFLICT(model) DO UPDATE SET in_per_mtok=excluded.in_per_mtok, "
               "out_per_mtok=excluded.out_per_mtok, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
               (model, ip, op, by, now))
    return {"model": model, "input_per_mtok": ip, "output_per_mtok": op, "updated_by": by, "updated_at": now}
