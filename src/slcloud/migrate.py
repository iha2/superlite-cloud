"""Schema migrations: new tables, added columns, the started_by backfill and a pre-migration backup."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import Store

_log = logging.getLogger(__name__)

TABLES = {
    "meta": "meta(k TEXT PRIMARY KEY, v TEXT)",
    "run_shares": "run_shares(task TEXT NOT NULL, member TEXT NOT NULL, "
                  "level TEXT NOT NULL CHECK(level IN ('view','edit')), at TEXT, PRIMARY KEY(task, member))",
    "run_metrics": "run_metrics(task TEXT PRIMARY KEY, workspace TEXT, started_by TEXT, owner TEXT, agent TEXT, "
                   "repo TEXT, outcome TEXT, created TEXT, ended TEXT, queued_min REAL, running_min REAL, "
                   "waiting_min REAL, total_min REAL, human_wait_min REAL, nudges INTEGER, questions INTEGER, "
                   "pushed INTEGER, files_changed INTEGER, tokens_in INTEGER, tokens_out INTEGER, "
                   "cost_usd REAL, model TEXT)",
    "audit": "audit(id INTEGER PRIMARY KEY, at TEXT, actor TEXT, workspace TEXT, action TEXT, target TEXT, detail TEXT)",
    "repos": "repos(workspace TEXT NOT NULL, url TEXT NOT NULL, name TEXT, default_branch TEXT, read_ok INTEGER, "
             "push_ok INTEGER, error TEXT, checked_at TEXT, added_by TEXT, PRIMARY KEY(workspace, url))",
    "factory_tokens": "factory_tokens(agent TEXT PRIMARY KEY, ciphertext TEXT, last4 TEXT, set_by TEXT, tested_at TEXT)",
    "model_prices": "model_prices(model TEXT PRIMARY KEY, provider TEXT, in_per_mtok REAL, out_per_mtok REAL, "
                    "updated_by TEXT, updated_at TEXT)",
    "operators": "operators(member TEXT PRIMARY KEY, granted_by TEXT, at TEXT)",
    "run_usage": "run_usage(id INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT NOT NULL, usage TEXT NOT NULL, at TEXT)",
    "git_credentials": "git_credentials(member TEXT NOT NULL, host TEXT NOT NULL, ciphertext TEXT NOT NULL, "
                       "last4 TEXT, login TEXT, name TEXT, email TEXT, source TEXT, expires_at TEXT, set_at TEXT, "
                       "PRIMARY KEY(member, host))",
    "sandboxes": "sandboxes(task TEXT PRIMARY KEY, container TEXT NOT NULL, started TEXT NOT NULL)",
    "pull_requests": "pull_requests(task TEXT PRIMARY KEY, host TEXT, number INTEGER, url TEXT, state TEXT, "
                     "draft INTEGER NOT NULL DEFAULT 0, head TEXT, opened TEXT, checked TEXT, synced_at REAL, "
                     "seen_checks TEXT, wakes INTEGER NOT NULL DEFAULT 0, checklist TEXT)",
}

# name -> definition; created after the tables (reported with them as "tables")
INDEXES = {
    # announced_ports() (previews.py) runs on every preview request and websocket handshake
    "events_preview": "events_preview ON events(task, id) WHERE kind='preview'",
    # open_questions() (runviews.py) runs on every run list while a question is open
    "events_question": "events_question ON events(task, id) WHERE kind='question'",
    # the tier stats and the pushed branches (webapi/product.py)
    "events_agent": "events_agent ON events(task, id) WHERE kind='agent'",
    "events_handback": "events_handback ON events(task, id) WHERE kind='handback'",
    # session_live() (previews.py) runs on every preview request and websocket recheck
    "web_sessions_member": "web_sessions_member ON web_sessions(member, expires)",
}

# (table, column, type) in the order they are reported
COLUMNS = [
    ("tasks", "started_by", "TEXT"),
    ("workspaces", "deleted_at", "TEXT"),
    ("workspaces", "purge_at", "TEXT"),
    ("members", "removed", "INTEGER NOT NULL DEFAULT 0"),
    ("members", "removed_email", "TEXT"),  # not UNIQUE: a removed starter's address, kept for run credit
    ("invites", "created", "TEXT"),
    ("run_metrics", "cost_source", "TEXT"),
    ("run_metrics", "duration_s", "REAL"),
    ("keys", "set_at", "TEXT"),
    ("webhooks", "events", "TEXT"),
    ("webhooks", "last_status", "INTEGER"),
    ("webhooks", "last_at", "TEXT"),
    ("tasks", "retain_until", "TEXT"),
    ("tasks", "reopens", "INTEGER NOT NULL DEFAULT 0"),
]
# added without being reported
OLD_COLUMNS = [("tasks", "orchestrator", "TEXT"), ("tasks", "waiting_on", "TEXT"),
               ("tasks", "worker", "TEXT"), ("tasks", "recoveries", "INTEGER NOT NULL DEFAULT 0"),
               # 1 while `answer` has reached no agent; rows from before count as delivered
               ("tasks", "undelivered", "INTEGER NOT NULL DEFAULT 0"),
               # 1 while no agent has taken the request the run's current session was opened with
               ("tasks", "unprompted", "INTEGER NOT NULL DEFAULT 0"),
               # 1 while a nudge marked delivered has not been shown to have reached its agent
               ("nudges", "unacked", "INTEGER NOT NULL DEFAULT 0"),
               # set once a purge of the workspace has begun: it cannot be restored or given new runs
               ("workspaces", "purging", "TEXT"),
               ("tasks", "phase", "TEXT"), ("tasks", "needs_you", "INTEGER NOT NULL DEFAULT 0"),
               ("tasks", "auto_reopens", "INTEGER NOT NULL DEFAULT 0"), ("tasks", "proof_since", "TEXT"),
               # 1 while the watch cannot read the pull request and has said so
               ("pull_requests", "blind", "INTEGER NOT NULL DEFAULT 0"),
               ("repos", "start_branch", "TEXT")]
PENDING_MOVES = "cache_moves.pending"  # meta key: raw-URL caches still to carry to their canonical path


def has_column(store: Store, table: str, col: str) -> bool:
    return any(r["name"] == col for r in store.query(f"PRAGMA table_info({table})"))


def _meta(store: Store, k: str) -> str | None:
    if not store.query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"):
        return None
    rows = store.query("SELECT v FROM meta WHERE k=?", (k,))
    return rows[0]["v"] if rows else None


def _backup(store: Store, data_dir: str, version: str) -> None:
    os.makedirs(os.path.join(data_dir, "backups"), exist_ok=True)
    dest = os.path.join(data_dir, "backups", f"slcloud-{version}-{time.strftime('%Y%m%dT%H%M%S')}-{time.time_ns() % 10**6}.db")
    out = sqlite3.connect(dest)
    # A second connection reads the last committed state (WAL), so the backup can run while this
    # one holds the write lock of the migration: it is the schema as it was before any change.
    src = sqlite3.connect(store.path, timeout=30)
    try:
        src.backup(out)
    finally:
        src.close()
        out.close()


def apply(store: Store, data_dir: str, version: str, *, schema: str = "") -> list[str]:
    """Bring the schema up to date; return the steps done, [] when nothing was left to do.

    The whole step runs inside one BEGIN IMMEDIATE write transaction, so a second Store or process
    on the same file waits here, then inspects the schema that the first one left. The backup is
    taken inside that transaction: it is the state before any change, and only one process makes it.
    A failure rolls every step back."""
    done: list[str] = []
    with store._lock:
        db = store._db
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        try:
            have = {r["name"] for r in store.query("SELECT name FROM sqlite_master WHERE type='table'")}
            if schema:
                # Check existence under the same write lock that protects schema creation.
                store.existed = any(not name.startswith("sqlite_") for name in have)
            base_statements = [sql.strip() for sql in schema.split(";") if sql.strip()]
            missing_base = [sql for sql in base_statements if sql.split("(", 1)[0].split()[-1] not in have]
            missing_tables = [t for t in TABLES if t not in have]
            have_idx = {r["name"] for r in store.query("SELECT name FROM sqlite_master WHERE type='index'")}
            missing_idx = [i for i in INDEXES if i not in have_idx]
            missing_cols = [c for c in COLUMNS if not has_column(store, c[0], c[1])]
            old_missing = [c for c in OLD_COLUMNS if not has_column(store, c[0], c[1])]
            backfill = _meta(store, "backfill.started_by") != "done"
            backfill_repo = _meta(store, "backfill.repo_canonical") != "done"
            backfill_list = _meta(store, "backfill.repos") != "done"
            pending = (missing_base or missing_tables or missing_idx or missing_cols or old_missing or backfill or backfill_repo
                       or backfill_list)
            if getattr(store, "existed", False) and (pending or _meta(store, "version") != version) and data_dir \
                    and getattr(store, "path", "") != ":memory:":
                _backup(store, data_dir, version)
            for sql in missing_base:
                db.execute(sql)
            for t in missing_tables:
                db.execute(f"CREATE TABLE IF NOT EXISTS {TABLES[t]}")
            for t, col, typ in old_missing:  # after the tables: some belong to one
                db.execute(f"ALTER TABLE {t} ADD COLUMN {col} {typ}")
            for i in missing_idx:
                db.execute(f"CREATE INDEX IF NOT EXISTS {INDEXES[i]}")
            if missing_tables or missing_base or missing_idx:
                done.append("tables")
            for t, col, typ in missing_cols:
                db.execute(f"ALTER TABLE {t} ADD COLUMN {col} {typ}")
                done.append(f"{t}.{col}")
                if (t, col) == ("webhooks", "events"):
                    # hooks made before subscriptions existed keep receiving every event ('[]' = all)
                    db.execute("UPDATE webhooks SET events='[]' WHERE events IS NULL")
            if backfill:
                db.execute("UPDATE tasks SET started_by=owner WHERE started_by IS NULL")
                db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('backfill.started_by','done')")
                done.append("backfill.started_by")
            moves: list[tuple[str, str, str]] = []
            if backfill_repo:
                moves = _canonical_repos(store) if has_column(store, "tasks", "repo") else []
                if moves:  # recorded in the same commit as the rewrite; cleared only once each move succeeds
                    had = pending_cache_moves(store)
                    _set_pending(store, had + [m for m in moves if m not in had])
                db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('backfill.repo_canonical','done')")
                if moves:
                    done.append("backfill.repo_canonical")
            if backfill_list:
                listed = _list_task_repos(store) if has_column(store, "tasks", "repo") else 0
                db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('backfill.repos','done')")
                if listed:
                    done.append("backfill.repos")
            db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('version',?)", (version,))
            retry = bool(data_dir) and bool(pending_cache_moves(store))
            db.commit()
        except BaseException:
            db.rollback()
            raise
    if retry:
        retry_cache_moves(store, data_dir)  # every start, until each move has succeeded
    return done


def pending_cache_moves(store: Store) -> list[tuple[str, str, str]]:
    """(workspace, raw, canonical) per raw-URL cache not yet carried to its canonical path."""
    try:
        v = _meta(store, PENDING_MOVES)
        return [tuple(m) for m in json.loads(v)] if v else []
    except (ValueError, TypeError, sqlite3.Error):
        return []


def _set_pending(store: Store, moves: list[tuple[str, str, str]]) -> None:
    if moves:
        store._db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (PENDING_MOVES, json.dumps(moves)))
    else:
        store._db.execute("DELETE FROM meta WHERE k=?", (PENDING_MOVES,))


def retry_cache_moves(store: Store, data_dir: str) -> list[tuple[str, str, str]]:
    """Try each pending cache move; forget the ones that succeeded. Returns the moves still pending
    (their old caches must not be evicted)."""
    pending = pending_cache_moves(store)
    if not pending or not data_dir:
        return pending
    ok = _move_caches(data_dir, pending)
    if ok:
        with store._lock:
            db = store._db
            db.commit()
            db.execute("BEGIN IMMEDIATE")
            try:
                _set_pending(store, [m for m in pending_cache_moves(store) if m not in ok])
                db.commit()
            except BaseException:
                db.rollback()
                raise
    return [m for m in pending if m not in ok]


def _warn_credentials(workspace: str, repo: str) -> None:
    """A repo URL with https credentials is left exactly as stored (rows and cache remote): rewriting
    it would drop the run's auth. It is refused when the run starts, with a clear error."""
    from .repos import has_https_userinfo
    if has_https_userinfo(repo):
        _log.warning("workspace %s: a stored repo URL carries https credentials (%s); left untouched, "
                     "runs on it are refused until it is resubmitted without them", workspace,
                     re.sub(r"^(https://)[^/@]+@", r"\1***@", repo.strip()))


def _canonical_repos(store: Store) -> list[tuple[str, str, str]]:
    """Store tasks.repo in canonical form where canonical() accepts it (older runs kept the raw URL,
    e.g. ".../repo.git"); leave the rest alone. Returns (workspace, raw, canonical) per change."""
    rows = store.query("SELECT DISTINCT workspace, repo FROM tasks WHERE repo IS NOT NULL AND repo!=''")
    if not rows:
        return []
    from .errors import Rejected
    from .repos import canonical
    moves = []
    for r in rows:
        try:
            c = canonical(r["repo"])
        except Rejected:
            _warn_credentials(r["workspace"], r["repo"])
            continue
        if c != r["repo"]:
            store._db.execute("UPDATE tasks SET repo=? WHERE workspace=? AND repo=?", (c, r["workspace"], r["repo"]))
            moves.append((r["workspace"], r["repo"], c))
    return moves


def _list_task_repos(store: Store) -> int:
    """Put each workspace's run repos on its repo list, once, after the upgrade that added the list:
    without it the submit and run-time checks reject every existing repo. Only workspaces with an
    empty list are filled (a list someone curated is left alone), only with URLs canonical() accepts
    (the rest fail with the usual "no longer in the workspace repo list"). Branch, read access and
    error stay unknown (NULL), as for a repo added without a check, so a recheck fills them in."""
    curated = {r["workspace"] for r in store.query("SELECT DISTINCT workspace FROM repos")}
    rows = [r for r in store.query("SELECT DISTINCT workspace, repo FROM tasks WHERE workspace IS NOT NULL "
                                   "AND repo IS NOT NULL AND repo!='' ORDER BY workspace, repo")
            if r["workspace"] not in curated]
    if not rows:
        return 0
    from .errors import Rejected
    from .repos import _key, canonical
    seen: set[tuple[str, str]] = set()
    n = 0
    for r in rows:
        try:
            u = canonical(r["repo"])
        except Rejected:
            _warn_credentials(r["workspace"], r["repo"])
            continue
        k = (r["workspace"], _key(u))
        if k in seen:  # same repo; a path differing only in case is another repo
            continue
        seen.add(k)
        name = u.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        store._db.execute("INSERT OR IGNORE INTO repos(workspace,url,name,default_branch,read_ok,push_ok,error) "
                          "VALUES(?,?,?,NULL,NULL,NULL,NULL)", (r["workspace"], u, name))
        n += 1
    return n


def _move_caches(data_dir: str, moves: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """Carry each raw-URL repo cache over to its canonical path, so the runs' refs (gate, base pin,
    final, published) stay reachable: rename it, or copy its run refs when both caches exist (the
    old cache is then left to the idle cleanup). Returns the moves that succeeded; a failed one
    stays pending and is retried."""
    from . import repocache
    ok = []
    for move in moves:
        ws, raw, canon = move
        old = repocache.RepoCache(repocache.cache_path(data_dir, ws, raw), raw)
        new = repocache.RepoCache(repocache.cache_path(data_dir, ws, canon), canon)
        try:
            if os.path.isdir(old.path):
                with old.lock(), new.lock():
                    if os.path.isdir(old.path):
                        if not os.path.exists(new.path):
                            os.rename(old.path, new.path)
                            with repocache.late():  # finishes the move, even as the worker stops
                                repocache._git(["-C", new.path, "remote", "set-url", "origin", canon],
                                               check=False)
                        else:
                            repocache._git(["-C", new.path, "fetch", "-q", "--no-tags", old.path,
                                            *(f"+refs/{ns}/*:refs/{ns}/*"
                                              for ns in ("runs", "artifacts", "final", "published"))])
        except (OSError, RuntimeError):
            continue
        ok.append(move)
    return ok
