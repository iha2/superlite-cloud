"""Schema migrations: new tables, added columns, the started_by backfill and a pre-migration backup."""

from __future__ import annotations

import os
import sqlite3
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import Store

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
}

# (table, column, type) in the order they are reported
COLUMNS = [
    ("tasks", "started_by", "TEXT"),
    ("workspaces", "deleted_at", "TEXT"),
    ("workspaces", "purge_at", "TEXT"),
    ("members", "removed", "INTEGER NOT NULL DEFAULT 0"),
    ("invites", "created", "TEXT"),
    ("run_metrics", "cost_source", "TEXT"),
    ("run_metrics", "duration_s", "REAL"),
    ("keys", "set_at", "TEXT"),
    ("webhooks", "events", "TEXT"),
]
OLD_COLUMNS = [("tasks", "orchestrator", "TEXT"), ("tasks", "waiting_on", "TEXT")]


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
            missing_cols = [c for c in COLUMNS if not has_column(store, c[0], c[1])]
            old_missing = [c for c in OLD_COLUMNS if not has_column(store, c[0], c[1])]
            backfill = _meta(store, "backfill.started_by") != "done"
            pending = missing_base or missing_tables or missing_cols or old_missing or backfill
            if getattr(store, "existed", False) and (pending or _meta(store, "version") != version) and data_dir \
                    and getattr(store, "path", "") != ":memory:":
                _backup(store, data_dir, version)
            for sql in missing_base:
                db.execute(sql)
            for t, col, typ in old_missing:
                db.execute(f"ALTER TABLE {t} ADD COLUMN {col} {typ}")
            for t in missing_tables:
                db.execute(f"CREATE TABLE IF NOT EXISTS {TABLES[t]}")
            if missing_tables or missing_base:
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
            db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('version',?)", (version,))
            db.commit()
        except BaseException:
            db.rollback()
            raise
    return done
