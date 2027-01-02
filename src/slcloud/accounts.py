"""Accounts: invites, passwords, sign-in and web sessions."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .errors import Forbidden

if TYPE_CHECKING:
    from slcloud.store import Store

N_LOG, R, P = 15, 8, 1
MAXMEM = 2**26
MIN_PW = 12
INVITE_TTL = 7 * 86400
SESSION_TTL = 12 * 3600
MAX_MISSES = 5
WAIT = 15 * 60
_LOCAL = {"localhost", "127.0.0.1", "::1"}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _scrypt(pw: str, salt: bytes, n_log: int = N_LOG, r: int = R, p: int = P) -> bytes:
    return hashlib.scrypt(pw.encode(), salt=salt, n=2**n_log, r=r, p=p, maxmem=MAXMEM, dklen=64)


def hash_password(pw: str) -> str:
    if len(pw) < MIN_PW:
        raise ValueError(f"password must be at least {MIN_PW} characters")
    salt = os.urandom(16)
    return f"scrypt${N_LOG}${R}${P}${salt.hex()}${_scrypt(pw, salt).hex()}"


def verify(pw: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, key = stored.split("$")
        got = _scrypt(pw, bytes.fromhex(salt), int(n), int(r), int(p))
        return hmac.compare_digest(got, bytes.fromhex(key))
    except (ValueError, TypeError):
        return False


DUMMY_HASH = "scrypt$15$8$1$" + "00" * 16 + "$" + "00" * 64


def create_invite(store: Store, member_id: str, now: float, *, actor: str | None = None) -> str:
    code = secrets.token_urlsafe(24)
    inserted = store.exec(
        "INSERT INTO invites(code_hash, workspace, member, expires, used) "
        "SELECT ?, m.workspace, m.id, ?, 0 FROM members m WHERE m.id=? AND COALESCE(m.removed,0)=0 AND "
        "(? IS NULL OR NOT EXISTS (SELECT 1 FROM operators WHERE member=m.id) "
        "OR EXISTS (SELECT 1 FROM operators WHERE member=?))",
        (_sha(code), now + INVITE_TTL, member_id, actor, actor),
    )
    if not inserted:
        if not store.query("SELECT 1 FROM members WHERE id=?", (member_id,)):
            raise ValueError("no such member")
        raise Forbidden("forbidden")
    return code


def invite_row(code: str) -> str:
    """The name list_invites gives the invite with this code; it cannot be redeemed."""
    return _sha(code)


def _live_invite(store: Store, code: str, now: float) -> dict | None:
    rows = store.query(
        "SELECT i.member FROM invites i JOIN members m ON m.id=i.member "
        "WHERE i.code_hash=? AND i.used=0 AND i.expires>=? AND COALESCE(m.removed,0)=0 AND "
        "NOT EXISTS (SELECT 1 FROM workspaces w WHERE w.id=m.workspace AND w.deleted_at IS NOT NULL)", (_sha(code), now)
    )
    return rows[0] if rows else None


def invite_info(store: Store, code: str, now: float) -> dict | None:
    inv = _live_invite(store, code, now)
    if not inv:
        return None
    rows = store.query("SELECT handle, email FROM members WHERE id=?", (inv["member"],))
    return {"handle": rows[0]["handle"], "email": rows[0]["email"]} if rows else None


def redeem(store: Store, code: str, password: str, now: float) -> str:
    hashed = hash_password(password)  # ValueError before the invite is spent
    with store._lock:
        db = store._db
        try:
            db.execute("BEGIN IMMEDIATE")
            inv = _live_invite(store, code, now)
            if not inv:
                raise ValueError("invalid or expired invite")
            n = db.execute(
                "UPDATE invites SET used=1 WHERE code_hash=? AND used=0 AND expires>=?",
                (_sha(code), now)).rowcount
            if n != 1:
                db.rollback()
                raise ValueError("invalid or expired invite")
            db.execute("UPDATE members SET password=?, locked=0 WHERE id=?", (hashed, inv["member"]))
            db.commit()
        except Exception:
            db.rollback()
            raise
    return inv["member"]


def sign_in(store: Store, handle: str, password: str, now: float) -> str | None:
    handle = handle.strip().lower()
    rows = store.query(
        "SELECT m.id, m.password, m.locked FROM members m WHERE m.handle=? AND COALESCE(m.removed,0)=0 AND "
        "NOT EXISTS (SELECT 1 FROM workspaces w WHERE w.id=m.workspace AND w.deleted_at IS NOT NULL)", (handle,))  # a deleted workspace looks like no such handle
    m = rows[0] if rows else None
    usable = bool(m and not m["locked"] and m["password"])
    ok = verify(password, m["password"] if usable else DUMMY_HASH)
    with store._lock:  # the slow scrypt above ran unlocked; recheck, lockout and session are one write
        db = store._db  # transaction, so another Store connection (a password change) cannot interleave
        try:
            db.execute("BEGIN IMMEDIATE")
            if usable:
                current = store.query("SELECT password, locked, removed FROM members WHERE id=?", (m["id"],))
                usable = bool(current and not current[0]["locked"] and not current[0]["removed"]
                              and current[0]["password"] == m["password"])
            sid = _finish_sign_in(store, handle, m, ok and usable, now)
            db.commit()
            return sid
        except BaseException:
            db.rollback()
            raise


def _misses(store: Store, handle: str, now: float) -> tuple[int, bool]:
    """The handle's wrong-password count and whether it is waiting out a lockout (MAX_MISSES, then WAIT)."""
    miss = store.query("SELECT count, until FROM sign_in_misses WHERE handle=?", (handle,))
    count, until = (miss[0]["count"], miss[0]["until"] or 0.0) if miss else (0, 0.0)
    if until > now:
        return count, True
    return (0 if count >= MAX_MISSES else count), False  # a finished wait starts a fresh count


def _record_miss(store: Store, handle: str, count: int, now: float) -> None:
    count += 1
    store._db.execute(  # inside sign_in's transaction: no commit here
        "INSERT INTO sign_in_misses(handle, count, until) VALUES(?,?,?) "
        "ON CONFLICT(handle) DO UPDATE SET count=excluded.count, until=excluded.until",
        (handle, count, now + WAIT if count >= MAX_MISSES else 0.0),
    )


def _finish_sign_in(store: Store, handle: str, m: dict | None, good: bool, now: float) -> str | None:
    count, waiting = _misses(store, handle, now)
    if waiting:
        return None  # waiting: even the right password gets nothing
    if not good:
        _record_miss(store, handle, count, now)
        return None
    store._db.execute("DELETE FROM sign_in_misses WHERE handle=?", (handle,))
    sid = secrets.token_urlsafe(32)
    added = store._db.execute(  # a purge in another process may have taken the member since the check
        "INSERT INTO web_sessions(sid_hash, member, expires) SELECT ?,?,? "
        "WHERE EXISTS (SELECT 1 FROM members WHERE id=?)",
        (_sha(sid), m["id"], now + SESSION_TTL, m["id"]),
    )
    return sid if added.rowcount else None


def change_password(store: Store, member_id: str, current: str, new: str, sid: str,
                    now: float | None, workspace: str | None = None) -> tuple[str, str | None]:
    """Change a signed-in member's password. Returns (outcome, sid).

    outcome is "ok" (sid is the caller's new session id), "wrong" (current password wrong, counted),
    "wait" (locked out, nothing checked) or "stale" (not counted: the caller's session `sid` is gone, because
    another change won the race, it signed out or it expired meanwhile, or the member was locked or removed,
    or their workspace was deleted).
    Wrong current passwords count against the same per-handle limit as sign-in (sign_in_misses), so the two
    routes share one budget of MAX_MISSES tries per WAIT. On success every web session of the member is
    deleted (which also ends preview access bound to them and closes their cookie event streams) and one new
    session is made for the caller, so the browser stays signed in but a copy of its old cookie stops working.
    The member's unused invites are deleted too: redeeming one would set a password without the current one.
    The `member.password` audit row (target the member, never a password) is written in the same
    transaction, so the change and its record land together or not at all.
    ValueError when `new` is too short, before anything is checked or counted.
    """
    if len(new) < MIN_PW:
        raise ValueError(f"password must be at least {MIN_PW} characters")
    if now is None:  # the caller's clock: taken here, so time spent queued for a worker counts too
        now = time.time()
    t0 = time.monotonic()  # `now` plus the time scrypt takes: a session expiring meanwhile does not count
    rows = store.query("SELECT handle, password, locked, removed FROM members WHERE id=?", (member_id,))
    m = rows[0] if rows else None
    if not m or m["locked"] or m["removed"] or not m["password"]:
        return "stale", None  # no password check at all: the answer does not depend on it
    handle = m["handle"].strip().lower()
    if _misses(store, handle, now)[1]:
        return "wait", None  # no scrypt while waiting: the answer must not depend on the password
    ok = verify(current, m["password"])
    # Hash on every try, right or wrong: work done only for a right password would let the timing of an
    # uncounted answer (a "wait" from a request in flight at the lockout, or "stale") reveal the guess.
    hashed = hash_password(new)
    with store._lock:  # the slow work above ran unlocked; the checks and the change are one transaction
        db = store._db
        try:
            db.execute("BEGIN IMMEDIATE")
            if not store.query("SELECT 1 FROM web_sessions WHERE sid_hash=? AND member=? AND expires>=?",
                               (_sha(sid or ""), member_id, now + time.monotonic() - t0)):  # as of commit
                db.rollback()  # signed out, or another change rotated it, while scrypt ran: not a wrong try
                return "stale", None
            count, waiting = _misses(store, handle, now)
            if waiting:
                db.rollback()
                return "wait", None
            cur = store.query(
                "SELECT m.password, m.locked, m.removed, m.handle FROM members m WHERE m.id=? AND NOT EXISTS "
                "(SELECT 1 FROM workspaces w WHERE w.id=m.workspace AND w.deleted_at IS NOT NULL)", (member_id,))
            still = bool(cur and not cur[0]["locked"] and not cur[0]["removed"]
                         and cur[0]["password"] == m["password"]
                         and cur[0]["handle"].strip().lower() == handle)  # a rename: the budget is not this one
            if not still:  # the password, handle or account changed while scrypt ran: a stale check, never a miss
                db.rollback()
                return "stale", None
            if not ok:
                count += 1
                db.execute(
                    "INSERT INTO sign_in_misses(handle, count, until) VALUES(?,?,?) "
                    "ON CONFLICT(handle) DO UPDATE SET count=excluded.count, until=excluded.until",
                    (handle, count, now + WAIT if count >= MAX_MISSES else 0.0))
                db.commit()
                return "wrong", None
            sid = secrets.token_urlsafe(32)
            db.execute("UPDATE members SET password=? WHERE id=?", (hashed, member_id))
            db.execute("DELETE FROM web_sessions WHERE member=?", (member_id,))
            db.execute("DELETE FROM invites WHERE member=? AND used=0", (member_id,))
            db.execute("INSERT INTO web_sessions(sid_hash, member, expires) VALUES(?,?,?)",
                       (_sha(sid), member_id, now + SESSION_TTL))
            db.execute("DELETE FROM sign_in_misses WHERE handle=?", (handle,))
            db.execute("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
                       (datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        member_id, workspace, "member.password", member_id, ""))
            db.commit()
        except BaseException:
            db.rollback()
            raise
    return "ok", sid


def session_member(store: Store, sid: str, now: float) -> str | None:
    rows = store.query("SELECT member, expires FROM web_sessions WHERE sid_hash=?", (_sha(sid),))
    if not rows:
        return None
    if rows[0]["expires"] < now:
        store.exec("DELETE FROM web_sessions WHERE sid_hash=?", (_sha(sid),))
        return None
    return rows[0]["member"]


def sign_out(store: Store, sid: str) -> None:
    store.exec("DELETE FROM web_sessions WHERE sid_hash=?", (_sha(sid),))


def _origin(url: str) -> tuple[str, str, int | None] | None:
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        return None
    if not u.scheme or not u.hostname:
        return None
    if port is None:
        port = {"http": 80, "https": 443}.get(u.scheme)
    return u.scheme, u.hostname.lower(), port


def origin_ok(origin: str | None, public_url: str) -> bool:
    if not origin:
        return False
    a, b = _origin(origin), _origin(public_url)
    return a is not None and a == b


def check_public_url(url: str, host: str) -> str | None:
    u = urlsplit(url)
    if u.scheme == "http" and (u.hostname or "").lower() not in _LOCAL:
        return "refused: plain http"
    if (u.netloc or "").lower() != host.strip().lower():
        return f"Open {url} instead"
    return None


def list_invites(store: Store, workspace: str, now: float) -> list[dict]:
    """Live invites of a workspace. `code` is the stored hash: the real code is shown once, at creation."""
    rows = store.query(
        "SELECT i.code_hash, i.expires, m.handle FROM invites i JOIN members m ON m.id=i.member "
        "WHERE i.workspace=? AND i.used=0 AND i.expires>=? ORDER BY i.expires, i.code_hash", (workspace, now))
    from datetime import datetime, timezone
    return [{"code": r["code_hash"], "handle": r["handle"],
             "created": datetime.fromtimestamp(r["expires"] - INVITE_TTL, timezone.utc).isoformat()}
            for r in rows]


def cancel_invite(store: Store, workspace: str, code: str) -> bool:
    """Cancel by the listed hash or by the real code. False when nothing matched in this workspace."""
    n = store.exec("DELETE FROM invites WHERE workspace=? AND used=0 AND code_hash IN (?,?)",
                   (workspace, code, _sha(code)))
    return n > 0
