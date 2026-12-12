"""Analytics over run_metrics: grouped totals or raw rows, scoped by role, as JSON or CSV."""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from typing import TYPE_CHECKING

from .repos import display_url
from .errors import BadRequest, Forbidden

if TYPE_CHECKING:
    from .auth import Principal
    from .store import Store

GROUPS = ("person", "agent", "repo", "model", "day", "week", "workspace")
RAW_FIELDS = ["run_id", "workspace", "started_by", "owner", "agent", "repo", "outcome", "created", "ended",
              "queued_min", "running_min", "waiting_min", "total_min", "human_wait_min", "nudges", "questions",
              "pushed", "files_changed", "tokens_in", "tokens_out", "cost_usd", "model"]
GROUP_FIELDS = ["key", "runs", "done", "failed", "cancelled", "done_rate", "total_min", "human_wait_min",
                "cost_usd", "tokens_in", "tokens_out", "pushed"]
MAX_LIMIT = 1000


def _is_operator(store: Store, member: str) -> bool:
    try:
        from . import operator
    except ImportError:
        return False
    return bool(operator.is_operator(store, member))


def _date(v: str | None, name: str) -> str | None:
    if v in (None, ""):
        return None
    try:
        return date.fromisoformat(v).isoformat() if isinstance(v, str) and len(v) == 10 else _bad(name)
    except ValueError:
        return _bad(name)


def _bad(name: str):
    raise BadRequest(f"{name} must be a date like 2026-11-01")


def _safe(v: object) -> object:
    """Spreadsheet formula guard: a text cell that starts with = + - @ (or tab/CR) gets a leading quote."""
    if v is None:
        return ""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def _csv(fields: list[str], rows: list[dict]) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(fields)
    for r in rows:
        w.writerow([_safe(r.get(f)) for f in fields])
    return out.getvalue()


def _handles(store: Store) -> dict[str, str]:
    return {r["id"]: r["handle"] for r in store.query("SELECT id, handle FROM members")}


def _group_key(by: str, r: dict) -> str:
    if by == "day":
        return (r["ended"] or r["created"] or "")[:10]
    if by == "week":
        d = (r["ended"] or r["created"] or "")[:10]
        try:
            return (date.fromisoformat(d) - timedelta(days=date.fromisoformat(d).weekday())).isoformat()
        except ValueError:
            return ""
    if by == "repo":
        return display_url(str(r["repo"] or ""))
    return str(r[{"person": "started_by", "agent": "agent", "repo": "repo", "model": "model",
                  "workspace": "workspace"}[by]] or "")


def _sum(vals: list, places: int = 6) -> float | None:
    """Sum of the known values; None when none is known (a NULL measure is unknown, not 0)."""
    vals = [v for v in vals if v is not None]
    return round(sum(vals), places) if vals else None


def query(store: Store, who: Principal, frm: str | None, to: str | None, group_by: str | None,
          fmt: str = "json", since: str | None = None, workspace: str | None = None,
          limit: int | None = None) -> dict | str:
    """Raw rows ({"rows", "next"}) or groups ({"groups"}) for the caller's scope; csv gives a string."""
    operator = _is_operator(store, who.member)
    if group_by is not None and (group_by not in GROUPS or (group_by == "workspace" and not operator)):
        raise BadRequest(f"group_by must be one of {', '.join(g for g in GROUPS if g != 'workspace' or operator)}")
    if fmt not in ("json", "csv"):
        raise BadRequest("format must be json or csv")
    frm, to = _date(frm, "from"), _date(to, "to")
    if frm and to and frm > to:
        raise BadRequest("from is after to")
    cursor = 0
    if since not in (None, ""):
        if not isinstance(since, str) or not since.isdigit() or len(since) > 18:
            raise BadRequest("bad since cursor")
        cursor = int(since)
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 1):
        raise BadRequest("limit must be a positive integer")
    csv_all = fmt == "csv" and limit is None
    limit = (limit or MAX_LIMIT) if fmt == "csv" else min(limit or MAX_LIMIT, MAX_LIMIT)

    where, args = ["rowid > ?"], [cursor]
    if operator:  # their own workspace by default; every workspace only with workspace=all
        if workspace != "all":
            where.append("workspace=?")
            args.append(workspace or who.workspace)
    else:
        if workspace and workspace != who.workspace:
            raise Forbidden("Forbidden")  # 403: all workspaces, or another one, is operator-only
        where.append("workspace=?")
        args.append(who.workspace)
        if who.role != "admin":
            where.append("started_by=?")
            args.append(who.member)
    day = "substr(COALESCE(ended, created), 1, 10)"
    if frm:
        where.append(f"{day} >= ?")
        args.append(frm)
    if to:
        where.append(f"{day} <= ?")
        args.append(to)
    rows = store.query("SELECT rowid AS rid, * FROM run_metrics WHERE " + " AND ".join(where) + " ORDER BY rowid",
                       tuple(args))
    handles = _handles(store)
    gone = {m["id"] for m in store.query("SELECT id FROM members WHERE COALESCE(removed,0)=1")}
    for r in rows:
        r["_removed"] = r["started_by"] in gone
        r["started_by"] = handles.get(r["started_by"], r["started_by"])
        r["owner"] = handles.get(r["owner"], r["owner"])

    if group_by:
        buckets: dict[str, list[dict]] = {}
        for r in rows:
            buckets.setdefault(_group_key(group_by, r), []).append(r)
        groups = []
        for key in sorted(buckets):
            b = buckets[key]
            n, done = len(b), sum(r["outcome"] == "done" for r in b)
            groups.append({"key": key, "runs": n, "done": done, "failed": sum(r["outcome"] == "failed" for r in b),
                           "cancelled": sum(r["outcome"] == "cancelled" for r in b),
                           "done_rate": round(done / n, 3), "total_min": _sum([r["total_min"] for r in b], 2),
                           "human_wait_min": _sum([r["human_wait_min"] for r in b], 2),
                           "cost_usd": _sum([r["cost_usd"] for r in b]),
                           "tokens_in": sum(r["tokens_in"] or 0 for r in b),
                           "tokens_out": sum(r["tokens_out"] or 0 for r in b),
                           "pushed": sum(1 for r in b if r["pushed"])})
            if group_by == "person":
                groups[-1]["removed"] = any(r["_removed"] for r in b)
        return _csv(GROUP_FIELDS, groups if csv_all else groups[:limit]) if fmt == "csv" else {"groups": groups}

    page = rows if csv_all else rows[:limit]
    out = []
    for r in page:
        o = {f: r.get(f) for f in RAW_FIELDS if f != "run_id"}
        o["run_id"] = r["task"]
        o["repo"] = display_url(o["repo"])
        o["pushed"] = bool(r["pushed"])
        for k in ("tokens_in", "tokens_out"):
            o[k] = o[k] or 0
        out.append({f: o[f] for f in RAW_FIELDS})
    if fmt == "csv":
        return _csv(RAW_FIELDS, out)
    return {"rows": out, "next": str(page[-1]["rid"]) if len(rows) > limit else None}
