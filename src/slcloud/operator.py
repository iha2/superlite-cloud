"""Operators: the cross-workspace role, soft delete with a 30-day undo window, and the purge."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from .errors import Conflict, Forbidden, NotFound
from .store import purged_as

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
        db = store._db
        db.execute("BEGIN IMMEDIATE")
        try:
            _need_op(store, by)
            rows = store.query(
                "SELECT m.password, m.locked, COALESCE(m.removed,0) AS removed, w.deleted_at FROM members m "
                "LEFT JOIN workspaces w ON w.id=m.workspace WHERE m.id=?", (member_id,))
            if not rows or rows[0]["removed"]:
                raise NotFound("no such member")
            m = rows[0]
            if not m["password"] or m["locked"] or m["deleted_at"]:
                raise Conflict("that member has not finished signing up")
            db.execute("DELETE FROM invites WHERE member=?", (member_id,))
            db.execute("INSERT OR IGNORE INTO operators(member,granted_by,at) VALUES(?,?,?)",
                       (member_id, by, _iso(_now())))
            db.execute("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
                       (_iso(_now()), by, None, "operator.grant", member_id, ""))
            db.commit()
        except BaseException:
            db.rollback()
            raise


# operators who can sign in: enrolled (non-empty password), not locked or removed, workspace live
_USABLE_OP = ("SELECT 1 FROM operators o JOIN members m ON m.id=o.member JOIN workspaces w ON w.id=m.workspace "
              "WHERE m.password IS NOT NULL AND m.password<>'' AND m.locked=0 AND COALESCE(m.removed,0)=0 "
              "AND w.deleted_at IS NULL AND ")


def revoke(store, member_id: str, by: str) -> None:
    with store._lock:
        _need_op(store, by)
        if not is_operator(store, member_id):
            raise NotFound("not an operator")
        # count only operators who can still sign in: a removed, locked or password-less member (an unlock
        # clears the password), or one whose workspace is soft-deleted, is no operator
        if not store.query(_USABLE_OP + "o.member<>?", (member_id,)):
            raise Conflict("cannot revoke the last operator")
        store.exec("DELETE FROM operators WHERE member=?", (member_id,))
        _audit(store, by, None, "operator.revoke", member_id)


def list_workspaces(store) -> list[dict]:
    return store.query(
        "SELECT w.id, w.name, "
        "(SELECT COUNT(*) FROM members m WHERE m.workspace=w.id AND COALESCE(m.removed,0)=0) AS members, "
        "(SELECT COUNT(*) FROM tasks t WHERE t.workspace=w.id) AS runs, w.deleted_at, w.purge_at "
        "FROM workspaces w ORDER BY w.name")


def check_new_workspace_name(store, name: str) -> None:
    """A name for a workspace created through the web: no `/`, and not already taken (any case, deleted ones
    included). Workspaces are addressed by id; the name is only for display, so it stays unambiguous.
    Call under store._lock together with the insert."""
    if "/" in name:
        raise ValueError("a workspace name can't contain /")
    if store.query("SELECT 1 FROM workspaces WHERE lower(name)=lower(?)", (name,)):
        raise Conflict("workspace exists")


def _ws(store, wid: str) -> dict:
    rows = store.query("SELECT * FROM workspaces WHERE id=?", (wid,))
    if not rows:
        raise NotFound("workspace not found")
    return rows[0]


def delete_workspace(store, wid: str, by: str) -> dict:
    """Soft delete the workspace with id `wid`: sign-in and tokens stop working at once; data is purged
    after 30 days."""
    with store._lock:
        _need_op(store, by)
        ws = _ws(store, wid)
        name = ws["name"]
        if ws["deleted_at"]:
            raise Conflict("workspace already deleted")
        if store.query("SELECT 1 FROM members WHERE id=? AND workspace=?", (by, ws["id"])):
            raise Conflict("You can't delete your own workspace")
        if not store.query(_USABLE_OP + "m.workspace<>?", (ws["id"],)):
            raise Conflict("this workspace holds the last operator: grant operator to someone in another "
                           "workspace first")
        if store.query("SELECT 1 FROM tasks WHERE workspace=? AND status NOT IN ('done','failed','cancelled') "
                       "LIMIT 1", (ws["id"],)):
            raise Conflict("this workspace has live runs: cancel them first")
        now = _now()
        out = {"id": ws["id"], "name": name, "deleted_at": _iso(now), "purge_at": _iso(now + timedelta(days=GRACE_DAYS))}
        store.exec("UPDATE workspaces SET deleted_at=?, purge_at=? WHERE id=?",
                   (out["deleted_at"], out["purge_at"], ws["id"]))
        _audit(store, by, ws["id"], "workspace.delete", name)
        return out


def undo_delete(store, wid: str, by: str) -> dict:
    with store._lock:
        _need_op(store, by)
        ws = _ws(store, wid)
        name = ws["name"]
        if ws["purging"]:  # its artifacts are going: as once it is gone
            raise NotFound("workspace not found")
        if not ws["deleted_at"]:
            raise Conflict("workspace is not deleted")
        if ws["purge_at"] <= _iso(_now()):
            raise Conflict("the undo window has passed")
        # Checked again in the write: a purge in another process may have marked it since.
        if not store.exec("UPDATE workspaces SET deleted_at=NULL, purge_at=NULL WHERE id=? AND purging IS NULL",
                          (ws["id"],)):
            raise NotFound("workspace not found")
        _audit(store, by, ws["id"], "workspace.restore", name)
        return {"id": ws["id"], "name": name, "deleted_at": None, "purge_at": None}


def purge_due(store, now: str, data_dir: str | None = None) -> list[str]:
    """Remove workspaces whose purge_at has passed; run_metrics rows stay, anonymised.

    Also drops the run_usage rows, run bundle files and run refs of the purged runs. `data_dir` locates the
    repo caches; it defaults to the folder of the database file.

    The git and file work runs outside the store lock, which the whole worker waits on. A workspace is
    first marked, so nothing restores it or starts a run in it from then on; a purge cut short keeps the
    mark and is finished by a later call."""
    if data_dir is None:
        data_dir = "" if store.path == ":memory:" else os.path.dirname(store.path)
    done = []
    from . import runviews
    candidates = store.query("SELECT id FROM workspaces WHERE deleted_at IS NOT NULL AND purge_at<=?", (now,))
    for candidate in candidates:
        w = candidate["id"]
        # One statement: still due, and marked, or neither.
        if not store.exec("UPDATE workspaces SET purging=COALESCE(purging,?) "
                          "WHERE id=? AND deleted_at IS NOT NULL AND purge_at<=?", (now, w, now)):
            continue
        cleaned: set = set()
        name, more = None, True
        while more:
            for r in store.query("SELECT id, repo FROM tasks WHERE workspace=?", (w,)):
                if data_dir and (r["id"], r["repo"]) not in cleaned:
                    runviews._drop_run_artifacts(data_dir, w, r["repo"] or "", r["id"])
                cleaned.add((r["id"], r["repo"]))
            name, more = _purge_rows(store, w, cleaned)
        if name is not None:
            done.append(name)
    return done


def _purge_rows(store, w: str, cleaned: set) -> tuple[str | None, bool]:
    """Delete the rows of a marked workspace in one transaction: (its name, False). (None, True) if it
    has a run whose artifacts are not `cleaned`; (None, False) if it is gone already."""
    with store._lock:
        db = store._db
        db.execute("BEGIN IMMEDIATE")
        try:
            ws = db.execute("SELECT name FROM workspaces WHERE id=? AND purging IS NOT NULL", (w,)).fetchone()
            runs = db.execute("SELECT id, repo FROM tasks WHERE workspace=?", (w,)).fetchall()
            more = ws is not None and any((r["id"], r["repo"]) not in cleaned for r in runs)
            if ws is None or more:
                db.rollback()
                return None, more
            name = ws["name"]
            anon = purged_as(w)
            mem = "(SELECT id FROM members WHERE workspace=?)"
            tsk = "(SELECT id FROM tasks WHERE workspace=?)"
            db.execute("UPDATE run_metrics SET workspace=?, started_by=NULL, owner=NULL, repo=NULL WHERE workspace=?",
                       (anon, w))
            for t in ("events", "nudges", "run_shares", "task_files", "notices"):
                col = "task_id" if t == "task_files" else "task"
                db.execute(f"DELETE FROM {t} WHERE {col} IN {tsk}", (w,))
            db.execute(f"DELETE FROM run_usage WHERE task IN {tsk}", (w,))
            db.execute(f"DELETE FROM pull_requests WHERE task IN {tsk}", (w,))
            db.execute(f"DELETE FROM notices WHERE member IN {mem}", (w,))
            db.execute(f"DELETE FROM run_shares WHERE member IN {mem}", (w,))
            db.execute(f"DELETE FROM web_sessions WHERE member IN {mem}", (w,))
            db.execute(f"DELETE FROM learn_rows WHERE member IN {mem}", (w,))
            db.execute(f"DELETE FROM operators WHERE member IN {mem}", (w,))
            db.execute(f"DELETE FROM git_credentials WHERE member IN {mem}", (w,))  # sealed tokens
            for t in ("tasks", "tokens", "invites", "keys", "webhooks", "lessons", "repos",
                      "learn_rows", "members"):
                db.execute(f"DELETE FROM {t} WHERE workspace=?", (w,))
            db.execute("DELETE FROM workspaces WHERE id=?", (w,))
            db.execute("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
                       (_iso(_now()), "system", anon, "workspace.purge", name, ""))
            db.commit()
        except BaseException:
            db.rollback()
            raise
    return name, False
