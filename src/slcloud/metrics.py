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


def _minutes(a: str | None, b: str | None) -> float:
    try:
        return max(0.0, round((datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 60, 3))
    except (TypeError, ValueError):
        return 0.0


def _price(store: Store, model: str | None) -> dict | None:
    if not model:
        return None
    rows = store.query("SELECT in_per_mtok, out_per_mtok FROM model_prices WHERE model=?", (model,))
    return rows[0] if rows else None


def record_run(store: Store, task_id: str, usage: dict | None) -> dict:
    """Write (or update) the run's metrics row. Cost: reported by the agent, else tokens x price, else None."""
    rows = store.query("SELECT * FROM tasks WHERE id=?", (task_id,))
    if not rows:
        raise NotFound(f"task {task_id}")
    t = rows[0]
    u = usage if isinstance(usage, dict) else {}
    model = u.get("model") if isinstance(u.get("model"), str) and u.get("model") else None
    tin, tout = _tokens(u.get("input_tokens")), _tokens(u.get("output_tokens"))
    reported, price = _num(u.get("cost_usd")), _price(store, model)
    if reported is not None:
        cost, source = max(0.0, round(reported, 6)), "reported"
    elif price is not None:
        cost = max(0.0, round((tin * price["in_per_mtok"] + tout * price["out_per_mtok"]) / 1e6, 6))
        source = "price"
    else:
        cost, source = None, "none"
    one = lambda sql: store.query(sql, (task_id,))[0]["n"]  # noqa: E731
    tf = store.query("SELECT pushed, edits_files FROM task_files WHERE task_id=?", (task_id,))
    try:
        changed = len(json.loads(tf[0]["edits_files"] or "[]")) if tf else 0
    except ValueError:
        changed = 0
    total = _minutes(t["created"], t["updated"])
    vals = {"task": task_id, "workspace": t["workspace"], "started_by": t.get("started_by") or t["owner"],
            "owner": t["owner"], "agent": t["agent"], "repo": t["repo"], "outcome": t["status"],
            "created": t["created"], "ended": t["updated"], "queued_min": 0, "running_min": 0, "waiting_min": 0,
            "total_min": total, "human_wait_min": 0,
            "nudges": one("SELECT COUNT(*) n FROM nudges WHERE task=?"),
            "questions": one("SELECT COUNT(*) n FROM events WHERE kind='question' AND task=?"),
            "pushed": int(bool(tf and tf[0]["pushed"])), "files_changed": changed,
            "tokens_in": tin, "tokens_out": tout, "cost_usd": cost, "model": model,
            "cost_source": source, "duration_s": round(total * 60, 3)}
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
