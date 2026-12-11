"""Operators: the cross-workspace role, soft delete with a 30-day undo window, and the purge."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from .errors import Conflict, Forbidden, NotFound

GRACE_DAYS = 30
_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.strftime(_FMT)


def _audit(store, actor, ws, action, target, detail="") -> None:
    store.exec("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
               (_iso(_now()), actor, ws, action, target, detail))


def is_operator(store, member_id: str) -> bool:
    return bool(store.query("SELECT 1 FROM operators WHERE member=?", (member_id,)))


def _need_op(store, by: str) -> None:
    if not is_operator(store, by):
        raise Forbidden("operator only")


def bootstrap(store, member_id: str) -> bool:
    """Make the first admin created by setup an operator; a no-op once any operator exists."""
    with store._lock:
        if store.query("SELECT 1 FROM operators LIMIT 1"):
            return False
        store.exec("INSERT INTO operators(member,granted_by,at) VALUES(?,?,?)", (member_id, member_id, _iso(_now())))
        _audit(store, member_id, None, "operator.bootstrap", member_id)
        return True


def grant(store, member_id: str, by: str) -> None:
    with store._lock:
        _need_op(store, by)
        if not store.query("SELECT 1 FROM members WHERE id=?", (member_id,)):
            raise NotFound("no such member")
        store.exec("INSERT OR IGNORE INTO operators(member,granted_by,at) VALUES(?,?,?)",
                   (member_id, by, _iso(_now())))
        _audit(store, by, None, "operator.grant", member_id)


def revoke(store, member_id: str, by: str) -> None:
    with store._lock:
        _need_op(store, by)
        if not is_operator(store, member_id):
            raise NotFound("not an operator")
        # count only operators who can still sign in: a removed or locked member's row is no operator
        if not store.query(
                "SELECT 1 FROM operators o JOIN members m ON m.id=o.member WHERE o.member<>? AND m.locked=0 "
                "AND COALESCE(m.removed,0)=0", (member_id,)):
            raise Conflict("cannot revoke the last operator")
        store.exec("DELETE FROM operators WHERE member=?", (member_id,))
        _audit(store, by, None, "operator.revoke", member_id)


def list_workspaces(store) -> list[dict]:
    return store.query(
        "SELECT w.name, "
        "(SELECT COUNT(*) FROM members m WHERE m.workspace=w.id AND COALESCE(m.removed,0)=0) AS members, "
        "(SELECT COUNT(*) FROM tasks t WHERE t.workspace=w.id) AS runs, w.deleted_at, w.purge_at "
        "FROM workspaces w ORDER BY w.name")


def _ws(store, name: str) -> dict:
    rows = store.query("SELECT * FROM workspaces WHERE name=?", (name,))
    if not rows:
        raise NotFound("workspace not found")
    return rows[0]


def delete_workspace(store, name: str, by: str) -> dict:
    """Soft delete: sign-in and tokens stop working at once; data is purged after 30 days."""
    with store._lock:
        _need_op(store, by)
        ws = _ws(store, name)
        if ws["deleted_at"]:
            raise Conflict("workspace already deleted")
        if not store.query(
                "SELECT 1 FROM operators o JOIN members m ON m.id=o.member JOIN workspaces w ON w.id=m.workspace "
                "WHERE m.workspace<>? AND m.locked=0 AND COALESCE(m.removed,0)=0 AND w.deleted_at IS NULL",
                (ws["id"],)):
            raise Conflict("this workspace holds the last operator: grant operator to someone in another "
                           "workspace first")
        now = _now()
        out = {"name": name, "deleted_at": _iso(now), "purge_at": _iso(now + timedelta(days=GRACE_DAYS))}
        store.exec("UPDATE workspaces SET deleted_at=?, purge_at=? WHERE id=?",
                   (out["deleted_at"], out["purge_at"], ws["id"]))
        _audit(store, by, ws["id"], "workspace.delete", name)
        return out


def undo_delete(store, name: str, by: str) -> dict:
    with store._lock:
        _need_op(store, by)
        ws = _ws(store, name)
        if not ws["deleted_at"]:
            raise Conflict("workspace is not deleted")
        if ws["purge_at"] <= _iso(_now()):
            raise Conflict("the undo window has passed")
        store.exec("UPDATE workspaces SET deleted_at=NULL, purge_at=NULL WHERE id=?", (ws["id"],))
        _audit(store, by, ws["id"], "workspace.restore", name)
        return {"name": name, "deleted_at": None, "purge_at": None}


def purge_due(store, now: str) -> list[str]:
    """Remove workspaces whose purge_at has passed; run_metrics rows stay, anonymised."""
    done = []
    with store._lock:
        rows = store.query("SELECT * FROM workspaces WHERE deleted_at IS NOT NULL AND purge_at<=?", (now,))
        for ws in rows:
            w = ws["id"]
            anon = "ws_" + hashlib.sha256(w.encode()).hexdigest()[:8]
            mem = "(SELECT id FROM members WHERE workspace=?)"
            tsk = "(SELECT id FROM tasks WHERE workspace=?)"
            store.exec("UPDATE run_metrics SET workspace=?, started_by=NULL, owner=NULL, repo=NULL WHERE workspace=?",
                       (anon, w))
            for t in ("events", "nudges", "run_shares", "task_files", "notices"):
                col = "task_id" if t == "task_files" else "task" if t != "nudges" else "task"
                store.exec(f"DELETE FROM {t} WHERE {col} IN {tsk}", (w,))
            store.exec(f"DELETE FROM notices WHERE member IN {mem}", (w,))
            store.exec(f"DELETE FROM run_shares WHERE member IN {mem}", (w,))
            store.exec(f"DELETE FROM web_sessions WHERE member IN {mem}", (w,))
            store.exec(f"DELETE FROM learn_rows WHERE member IN {mem}", (w,))
            store.exec(f"DELETE FROM operators WHERE member IN {mem}", (w,))
            for t in ("tasks", "tokens", "invites", "keys", "webhooks", "lessons", "repos", "learn_rows", "members"):
                store.exec(f"DELETE FROM {t} WHERE workspace=?", (w,))
            store.exec("DELETE FROM workspaces WHERE id=?", (w,))
            _audit(store, "system", anon, "workspace.purge", ws["name"])
            done.append(ws["name"])
    return done
