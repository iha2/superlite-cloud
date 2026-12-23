"""SQLite store."""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces(id TEXT PRIMARY KEY, name TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS members(id TEXT PRIMARY KEY, workspace TEXT NOT NULL, handle TEXT NOT NULL UNIQUE, email TEXT UNIQUE, role TEXT NOT NULL, locked INTEGER NOT NULL DEFAULT 0, password TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS tokens(id TEXT PRIMARY KEY, hash TEXT NOT NULL UNIQUE, workspace TEXT NOT NULL, role TEXT NOT NULL, member TEXT NOT NULL, name TEXT, created TEXT NOT NULL, last_used TEXT);
CREATE TABLE IF NOT EXISTS keys(workspace TEXT NOT NULL, provider TEXT NOT NULL, ciphertext TEXT NOT NULL, last4 TEXT NOT NULL, PRIMARY KEY(workspace, provider));
CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, workspace TEXT NOT NULL, repo TEXT, prompt TEXT, agent TEXT, base TEXT, status TEXT NOT NULL, session TEXT, plan TEXT, answer TEXT, result TEXT, error TEXT, created TEXT, updated TEXT, owner TEXT NOT NULL, name TEXT NOT NULL, dir TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT NOT NULL, kind TEXT NOT NULL, data TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS learn_rows(workspace TEXT NOT NULL, member TEXT NOT NULL, rid TEXT NOT NULL, signal TEXT, row TEXT, at TEXT, UNIQUE(workspace, member, rid));
CREATE TABLE IF NOT EXISTS lessons(id TEXT PRIMARY KEY, workspace TEXT NOT NULL, text TEXT NOT NULL, proposed_by TEXT, status TEXT, approved_by TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS webhooks(id TEXT PRIMARY KEY, workspace TEXT NOT NULL, url TEXT NOT NULL, secret TEXT);
CREATE TABLE IF NOT EXISTS invites(code_hash TEXT PRIMARY KEY, workspace TEXT, member TEXT NOT NULL, expires REAL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS web_sessions(sid_hash TEXT PRIMARY KEY, member TEXT NOT NULL, expires REAL);
CREATE TABLE IF NOT EXISTS sign_in_misses(handle TEXT PRIMARY KEY, count INTEGER NOT NULL DEFAULT 0, until REAL);
CREATE TABLE IF NOT EXISTS notices(id INTEGER PRIMARY KEY AUTOINCREMENT, member TEXT NOT NULL, task TEXT, by_member TEXT, text TEXT, seen INTEGER NOT NULL DEFAULT 0, at TEXT);
CREATE TABLE IF NOT EXISTS nudges(id INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT NOT NULL, sender TEXT NOT NULL, text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued', at TEXT, delivered_at TEXT);
CREATE TABLE IF NOT EXISTS task_files(task_id TEXT PRIMARY KEY, state TEXT NOT NULL, branch TEXT, sha TEXT, pushed INTEGER, bundle TEXT, plans TEXT, edits_sha TEXT, edits_files TEXT, updated TEXT);
"""


def _version() -> str:
    try:
        from . import __version__
        return __version__
    except ImportError:
        try:
            from importlib.metadata import version
            return version("slcloud")
        except Exception:
            return "0.0.0"


def purged_as(workspace: str) -> str:
    """The name a purge records a workspace under in the audit, which outlives its row and is not its id."""
    return "ws_" + hashlib.sha256(workspace.encode()).hexdigest()[:8]


def unpurged(workspace: str) -> tuple[str, tuple]:
    """(SQL condition, its parameters): false once a purge of `workspace` has begun, in any process. Put it
    in the statement or transaction that adds a row, so no purge comes between. A workspace with no row
    passes unless a purge of it is on record."""
    return ("NOT EXISTS (SELECT 1 FROM workspaces WHERE id=? AND purging IS NOT NULL) AND "
            "(EXISTS (SELECT 1 FROM workspaces WHERE id=?) OR NOT EXISTS "
            "(SELECT 1 FROM audit WHERE action='workspace.purge' AND workspace=?))",
            (workspace, workspace, purged_as(workspace)))


class Store:
    def __init__(self, path: str, migrate: bool = True):
        self._lock = threading.RLock()
        self._local = threading.local()  # .after: see unlocked()
        self.path = path
        self._db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        if migrate:
            from . import migrate as _m
            _m.apply(self, os.path.dirname(path) if path != ":memory:" else "", _version(), schema=SCHEMA)
        else:
            with self._lock:
                self.existed = bool(self._db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'").fetchone())
                self._db.executescript(SCHEMA)
                self._db.commit()

    def unlocked(self, fn) -> None:
        """Call `fn` now, or, inside `briefly`, once this thread has let the lock go: for slow work that
        must not keep the other threads waiting."""
        after = getattr(self._local, "after", None)
        if after is None:
            fn()
        else:
            after.append(fn)

    @contextlib.contextmanager
    def briefly(self, seconds: float):
        """For a caller that must not be kept waiting: inside the block, wait at most `seconds` for this
        process's lock and then for the database's write lock, raising sqlite3.OperationalError
        ("database is locked"). The usual timeout is back before the lock is free for other threads."""
        outer = getattr(self._local, "after", None) is None
        if outer:
            self._local.after = []
        try:
            with self._held(seconds):
                yield
        finally:
            if outer:
                after, self._local.after = self._local.after, None
                for fn in after:
                    fn()

    @contextlib.contextmanager
    def _held(self, seconds: float):
        if not self._lock.acquire(timeout=seconds):
            raise sqlite3.OperationalError("database is locked: another thread is using the store")
        try:
            usual = self._db.execute("PRAGMA busy_timeout").fetchone()[0]
            self._db.execute(f"PRAGMA busy_timeout={int(seconds * 1000)}")
            try:
                yield
            finally:
                self._db.execute(f"PRAGMA busy_timeout={int(usual)}")
        finally:
            self._lock.release()

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, params).fetchall()]

    def exec(self, sql: str, params: tuple = ()) -> int:
        with self._lock:
            try:
                cur = self._db.execute(sql, params)
                self._db.commit()
            except Exception:
                self._db.rollback()
                raise
            return cur.rowcount
