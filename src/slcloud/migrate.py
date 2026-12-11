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
    try:
        store._db.backup(out)
    finally:
        out.close()


def apply(store: Store, data_dir: str, version: str) -> list[str]:
    """Bring the schema up to date; return the steps done, [] when nothing was left to do."""
    done: list[str] = []
    with store._lock:
        have = {r["name"] for r in store.query("SELECT name FROM sqlite_master WHERE type='table'")}
        missing_tables = [t for t in TABLES if t not in have]
        missing_cols = [c for c in COLUMNS if not has_column(store, c[0], c[1])]
        old_missing = [c for c in OLD_COLUMNS if not has_column(store, c[0], c[1])]
        backfill = _meta(store, "backfill.started_by") != "done"
        if getattr(store, "existed", False) and _meta(store, "version") != version and data_dir:
            _backup(store, data_dir, version)
        db = store._db
        for t, col, typ in old_missing:
            db.execute(f"ALTER TABLE {t} ADD COLUMN {col} {typ}")
        for t in missing_tables:
            db.execute(f"CREATE TABLE IF NOT EXISTS {TABLES[t]}")
        if missing_tables:
            done.append("tables")
        for t, col, typ in missing_cols:
            db.execute(f"ALTER TABLE {t} ADD COLUMN {col} {typ}")
            done.append(f"{t}.{col}")
        if backfill:
            db.execute("UPDATE tasks SET started_by=owner WHERE started_by IS NULL")
            db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('backfill.started_by','done')")
            done.append("backfill.started_by")
        db.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('version',?)", (version,))
        db.commit()
    return done
