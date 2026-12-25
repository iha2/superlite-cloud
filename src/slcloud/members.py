"""Member rows: handles, emails, roles, lock."""
from __future__ import annotations

import re
import secrets
import sqlite3
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from slcloud.errors import HandleTaken, NotFound, Rejected
from slcloud import names
from slcloud.store import unpurged

if TYPE_CHECKING:
    from slcloud.store import Store

ROLES = ("admin", "member")
_HANDLE = re.compile(r"[a-z0-9-]+")
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_COLS = "id, workspace, handle, email, role, locked"


def _handle(h: str) -> str:
    if not isinstance(h, str) or not _HANDLE.fullmatch(h):
        raise ValueError("handle must be a-z, 0-9 and -")
    return h


def check_handle(h: str) -> str:
    return _handle(h)


def _email(e: str) -> str:
    e = (e or "").strip().lower()
    if not _EMAIL.fullmatch(e):
        raise ValueError("invalid email")
    return e


def _role(r: str) -> str:
    if r not in ROLES:
        raise ValueError(f"role must be one of {ROLES}")
    return r


def _get(store: Store, member_id: str) -> dict:
    rows = store.query(f"SELECT {_COLS} FROM members WHERE id=?", (member_id,))
    if not rows:
        raise ValueError(f"no such member: {member_id}")
    return rows[0]


def handle_taken(store: Store, handle: str) -> bool:
    return bool(store.query("SELECT 1 FROM members WHERE handle=?", (handle,)))


def create_member(store: Store, workspace: str, handle: str, email: str | None, role: str) -> str:
    _handle(handle)
    _role(role)
    email = _email(email) if email is not None else None
    if handle_taken(store, handle):
        raise HandleTaken(handle)
    mid = "m_" + secrets.token_hex(4)
    open_, params = unpurged(workspace)
    try:
        added = store.exec(f"INSERT INTO members(id,workspace,handle,email,role,created) SELECT ?,?,?,?,?,? "
                           f"WHERE {open_}",
                           (mid, workspace, handle, email, role, datetime.now(timezone.utc).isoformat(), *params))
    except sqlite3.IntegrityError as e:
        if handle_taken(store, handle):
            raise HandleTaken(handle) from e
        raise ValueError("email already in use") from e
    if not added:
        raise NotFound("workspace not found")
    return mid


def member_by_email(store: Store, email: str) -> dict | None:
    rows = store.query(f"SELECT {_COLS} FROM members WHERE email=?", ((email or "").strip().lower(),))
    return rows[0] if rows else None


def member_by_handle(store: Store, workspace: str, handle: str) -> dict | None:
    rows = store.query(f"SELECT {_COLS}, removed FROM members WHERE workspace=? AND handle=?", (workspace, handle))
    return rows[0] if rows else None


def list_members(store: Store, workspace: str) -> list[dict]:
    return store.query("SELECT id, handle, email, role, locked FROM members WHERE workspace=? ORDER BY handle",
                       (workspace,))


def rename(store: Store, member_id: str, handle: str) -> None:
    _handle(handle)
    _get(store, member_id)
    try:
        store.exec("UPDATE members SET handle=? WHERE id=?", (handle, member_id))
    except sqlite3.IntegrityError as e:
        raise HandleTaken(handle) from e


def set_email(store: Store, member_id: str, email: str) -> None:
    email = _email(email)
    _get(store, member_id)
    try:
        store.exec("UPDATE members SET email=? WHERE id=?", (email, member_id))
    except sqlite3.IntegrityError as e:
        raise ValueError("email already in use") from e


NO_EMAIL_MSG = "add your email in Settings first (or an admin runs: slcloud member email <handle> <email>)"


def require_email(store: Store, workspace: str, member_id: str) -> None:
    rows = store.query("SELECT email FROM members WHERE id=? AND workspace=?", (member_id, workspace))
    if not rows or not (rows[0]["email"] or "").strip():
        raise Rejected(NO_EMAIL_MSG)


_OTHER_ADMIN = ("SELECT 1 FROM members WHERE workspace=? AND role='admin' AND id<>? "
                "AND locked=0 AND COALESCE(removed,0)=0")


def _write_guarded(store: Store, member_id: str, writes: list[tuple[str, tuple]], leaves_admin: bool,
                   message: str) -> None:
    """Run `writes` in one BEGIN IMMEDIATE transaction under store._lock. When `leaves_admin` is false and the
    member is the workspace's last active admin, raise PermissionError(message) before any write: the check and
    the write can't interleave with another demotion or lock."""
    with store._lock:
        db = store._db
        db.execute("BEGIN IMMEDIATE")
        try:
            rows = db.execute("SELECT workspace, role, locked, COALESCE(removed,0) AS removed FROM members "
                              "WHERE id=?", (member_id,)).fetchall()
            if not rows:
                raise ValueError(f"no such member: {member_id}")
            m = rows[0]
            if (not leaves_admin and m["role"] == "admin" and not m["locked"] and not m["removed"]
                    and not db.execute(_OTHER_ADMIN, (m["workspace"], member_id)).fetchall()):
                raise PermissionError(message)
            for sql, params in writes:
                db.execute(sql, params)
            db.commit()
        except BaseException:
            db.rollback()
            raise


def set_role(store: Store, member_id: str, role: str, *, keep_admin: bool = False) -> None:
    """Set a member's role. With `keep_admin`, refuse (PermissionError) to demote the workspace's last active
    admin; the check and the write happen under one lock and transaction."""
    _role(role)
    _get(store, member_id)
    _write_guarded(store, member_id, [("UPDATE members SET role=? WHERE id=?", (role, member_id)),
                                      ("UPDATE tokens SET role=? WHERE member=?", (role, member_id))],
                   leaves_admin=not keep_admin or role == "admin", message="you can't demote the last admin")


def lock(store: Store, member_id: str, *, keep_admin: bool = False) -> None:
    """Lock a member out. With `keep_admin`, refuse (PermissionError) to lock the workspace's last active admin."""
    _get(store, member_id)
    _write_guarded(store, member_id, [
        ("DELETE FROM tokens WHERE member=?", (member_id,)),
        ("DELETE FROM web_sessions WHERE member=?", (member_id,)),
        ("DELETE FROM invites WHERE member=?", (member_id,)),  # else /register would unlock them
        ("UPDATE members SET password=NULL, locked=1 WHERE id=?", (member_id,))],
        leaves_admin=not keep_admin, message="you can't lock the last admin")


def _has_col(store: Store, table: str, col: str) -> bool:
    return any(r["name"] == col for r in store.query(f"PRAGMA table_info({table})"))


def unlock(store: Store, member_id: str) -> None:
    """Allow sign-in again. The password stays cleared: the member needs a fresh invite."""
    m = _get(store, member_id)
    if _has_col(store, "members", "removed") and store.query(
            "SELECT 1 FROM members WHERE id=? AND removed=1", (member_id,)):
        raise ValueError(f"no such member: {member_id}")
    store.exec("UPDATE members SET locked=0 WHERE id=?", (m["id"],))


def admin_list(store: Store, workspace: str) -> list[dict]:
    """Members for the admin page: like list_members, plus a `removed` flag."""
    return store.query(
        "SELECT id, handle, email, role, locked, removed FROM members WHERE workspace=? ORDER BY handle",
        (workspace,))


def is_removed(store: Store, member_id: str) -> bool:
    return bool(store.query("SELECT 1 FROM members WHERE id=? AND removed=1", (member_id,)))


def _heir(store: Store, m: dict, by: str) -> str:
    """Who takes a removed member's runs: `by` when in the same workspace, else one of its admins.

    A run's owner must belong to the run's workspace (an operator removing someone elsewhere is
    only the audit actor), so a cross-workspace removal picks the workspace's first active admin."""
    rows = store.query("SELECT workspace FROM members WHERE id=?", (by,))
    if rows and rows[0]["workspace"] == m["workspace"]:
        return by
    heirs = store.query(
        "SELECT id FROM members WHERE workspace=? AND role='admin' AND id<>? AND locked=0 AND removed=0 "
        "ORDER BY handle LIMIT 1", (m["workspace"], m["id"]))
    if not heirs:
        raise PermissionError("no active admin in that workspace to take the runs")
    return heirs[0]["id"]


def remove(store: Store, member_id: str, by: str) -> None:
    """Remove a member: cut access, hand their runs to `by`, or to an admin of the member's workspace
    when `by` is outside it (started_by keeps the old owner)."""
    m = _get(store, member_id)
    if member_id == by:
        raise PermissionError("you can't remove yourself")
    with store._lock:
        db = store._db
        # one write transaction across the check and every update: another connection (a second Store or
        # process) can't remove the other admin in between
        db.execute("BEGIN IMMEDIATE")
        try:
            m = _get(store, member_id)
            if m["role"] == "admin" and not db.execute(
                    "SELECT 1 FROM members WHERE workspace=? AND role='admin' AND id<>? AND locked=0 "
                    "AND COALESCE(removed,0)=0", (m["workspace"], member_id)).fetchall():
                raise PermissionError("you can't remove the last admin")
            heir = _heir(store, m, by)
            if _has_col(store, "tasks", "started_by"):
                db.execute("UPDATE tasks SET started_by=owner WHERE owner=? AND started_by IS NULL", (member_id,))
            for task in store.query("SELECT id,workspace,repo,name FROM tasks WHERE owner=? ORDER BY rowid",
                                    (member_id,)):
                live = store.query(
                    "SELECT name FROM tasks WHERE workspace=? AND repo IS ? AND id<>? "
                    "AND status NOT IN ('done','failed','cancelled')",
                    (task["workspace"], task["repo"], task["id"]))
                name = names.free_name(task["name"], {r["name"] for r in live})
                db.execute("UPDATE tasks SET owner=?,name=? WHERE id=?", (heir, name, task["id"]))
            db.execute("DELETE FROM tokens WHERE member=?", (member_id,))
            db.execute("DELETE FROM web_sessions WHERE member=?", (member_id,))
            db.execute("DELETE FROM invites WHERE member=?", (member_id,))
            db.execute("DELETE FROM git_credentials WHERE member=?", (member_id,))  # GitCreds.delete_all, same txn
            if _has_col(store, "run_shares", "member"):
                db.execute("DELETE FROM run_shares WHERE member=?", (member_id,))
            # email=NULL frees the UNIQUE address for a re-invite; the handle stays, so history still names them.
            # removed_email (not UNIQUE) keeps the address so their queued/waiting runs still credit them.
            keep = ", removed_email=COALESCE(email, removed_email)" if _has_col(store, "members", "removed_email") else ""
            db.execute(f"UPDATE members SET password=NULL{keep}, email=NULL, locked=1, removed=1 WHERE id=?",
                       (member_id,))
            db.commit()
        except BaseException:
            db.rollback()
            raise
