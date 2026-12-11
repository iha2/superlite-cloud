"""Run views and delete for the web API: summaries for the team, detail by level, plan docs."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from . import files, filestore, migrate, repocache, runs
from .adapters import redact
from .errors import BadTransition, NotFound

if TYPE_CHECKING:
    from .auth import Principal
    from .engine import Task
    from .store import Store

PLAN_CAP = 256 * 1024
DEAD = ("done", "failed", "cancelled")
SCOPES = ("mine", "shared", "team")


class Conflict(BadTransition):
    """The run cannot be deleted while it is live (HTTP 409)."""


def plan_kind(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    if name.endswith(".review.md"):
        return "review"
    if name.endswith(".feature.md"):
        return "feature"
    if name.endswith(".proto.md"):
        return "other"
    return "machine"


def _handles(store: Store, ws: str) -> dict[str, str]:
    return {r["id"]: r["handle"] for r in store.query("SELECT id, handle FROM members WHERE workspace=?", (ws,))}


def _progress(store: Store, task_id: str) -> tuple[str, str]:
    """Step and doing text from the newest captured event that carries a step."""
    for ev in store.query("SELECT kind, data FROM events WHERE task=? ORDER BY id DESC LIMIT 30", (task_id,)):
        try:
            data = json.loads(ev["data"]) if ev["data"] else None
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get("step"), int):
            doing = runs._doing(ev["kind"], data)
            if ev["kind"] == "agent" and doing is None:
                continue
            return str(data["step"]), redact(doing or "")
    return "", ""


def _summary(store: Store, who: Principal, row: dict, handles: dict[str, str]) -> dict:
    task = runs._task(row)
    owner = handles.get(row["owner"], "")
    live = row["status"] not in DEAD
    step, doing = _progress(store, row["id"]) if live else ("", "")
    return {"id": row["id"], "name": row["name"], "ref": f"{owner}/{row['name']}", "owner_handle": owner,
            "started_by": handles.get(row.get("started_by") or row["owner"], ""),
            "repo": row["repo"] or "", "agent": row["agent"] or "", "status": row["status"],
            "step": step, "doing": doing, "created": row["created"] or "", "updated": row["updated"] or "",
            "access": runs.access(store, who, task)}


def team_runs(store: Store, who: Principal, scope: str) -> list[dict]:
    """Summaries of runs: mine (owner is me), shared (shared with me) or team (the workspace)."""
    if scope not in SCOPES:
        raise ValueError("scope must be mine, shared or team")
    rows = store.query("SELECT * FROM tasks WHERE workspace=? ORDER BY created DESC, rowid DESC", (who.workspace,))
    handles = _handles(store, who.workspace)
    if scope == "mine":
        rows = [r for r in rows if r["owner"] == who.member]
    elif scope == "shared":
        me = handles.get(who.member)
        rows = [r for r in rows if r["owner"] != who.member
                and any(s["handle"] == me for s in runs.shares_of(store, r["id"]))]
    return [_summary(store, who, r, handles) for r in rows]


def _find(store: Store, who: Principal, ref: str) -> dict:
    """The run in the caller's workspace, whatever the caller's level (summary-only for none)."""
    row = runs._resolve(store, who, ref)
    if row is None or row["workspace"] != who.workspace:
        raise NotFound("not found")
    return row


def _question(store: Store, row: dict) -> str | None:
    if row["status"] != "waiting" or row.get("waiting_on") != "question":
        return None
    ev = store.query("SELECT data FROM events WHERE task=? AND kind='question' ORDER BY id DESC LIMIT 1", (row["id"],))
    try:
        text = json.loads(ev[0]["data"]).get("text") if ev else None
    except (ValueError, AttributeError):
        text = None
    return redact(text) if isinstance(text, str) else None


def _clean_result(res: object) -> dict | None:
    if not isinstance(res, dict):
        return None
    return {k: redact(str(res[k])) for k in ("fetch", "author", "committer", "pr_note") if res.get(k) is not None}


def view_run(store: Store, who: Principal, ref: str) -> dict:
    """Summary for anyone in the workspace; prompt, plan, events-derived fields and shares need view or more."""
    row = _find(store, who, ref)
    out = _summary(store, who, row, _handles(store, who.workspace))
    if out["access"] == "none":
        return out
    task = runs._task(row)
    out.update(prompt=redact(row["prompt"] or ""), plan=redact(row["plan"]) if row["plan"] else None,
               result=_clean_result(task.result), error=redact(row["error"]) if row["error"] else None,
               orchestrator=row.get("orchestrator") or "ai", waiting_on=row.get("waiting_on"),
               question=_question(store, row))
    if out["access"] == "owner":
        out["shares"] = runs.shares_of(store, row["id"])
    return out


def plan_docs(store: Store, data_dir: str, who: Principal, ref: str) -> list[dict]:
    """Plan files at the edits-else-gate commit: secrets masked, each capped at 256 KB."""
    task: Task = runs.get_run(store, who, ref, need="view")
    row = filestore.get(store, task.id)
    if not row or not row["sha"] or not row["plans"]:
        return []
    sha = row["edits"]["sha"] if row["edits"] else row["sha"]
    cache = repocache.cache_for(data_dir, task.ws, task.repo)
    out = []
    for path in row["plans"]:
        if not isinstance(path, str):
            continue
        try:
            text = redact(files.read_file(cache, sha, path))
        except NotFound:
            continue
        raw = text.encode("utf-8")
        if len(raw) > PLAN_CAP:
            text = raw[:PLAN_CAP].decode("utf-8", errors="ignore")
        out.append({"path": path, "markdown": text, "kind": plan_kind(path)})
    return out


def delete_run(store: Store, who: Principal, ref: str) -> None:
    """Owner or admin deletes a finished run; its run_metrics row stays so stats survive."""
    task = runs.get_run(store, who, ref, need="owner")
    share_col = "task" if migrate.has_column(store, "run_shares", "task") else "task_id"
    with store._lock:
        db = store._db
        try:
            gone = db.execute(f"DELETE FROM tasks WHERE id=? AND status IN {DEAD!r}",
                              (task.id,)).rowcount
            if gone != 1:
                db.rollback()
                raise Conflict("run is still live")
            for sql in ("DELETE FROM events WHERE task=?", f"DELETE FROM run_shares WHERE {share_col}=?",
                        "DELETE FROM task_files WHERE task_id=?", "DELETE FROM nudges WHERE task=?",
                        "DELETE FROM notices WHERE task=?"):
                db.execute(sql, (task.id,))
            db.execute("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
                       (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), who.member, task.ws,
                        "run.delete", task.id, ""))
            db.commit()
        except Exception:
            db.rollback()
            raise
