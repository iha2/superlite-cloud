import glob
import sqlite3

from slcloud import migrate
from slcloud.store import Store

FRESH = ["tables", "tasks.started_by", "workspaces.deleted_at", "workspaces.purge_at",
         "members.removed", "members.removed_email", "invites.created", "run_metrics.cost_source", "run_metrics.duration_s",
         "keys.set_at", "webhooks.events", "webhooks.last_status", "webhooks.last_at", "tasks.retain_until", "tasks.reopens",
         "backfill.started_by"]


def bare(tmp_path):
    return Store(str(tmp_path / "s.db"), migrate=False)


def test_fresh_then_rerun_noop(tmp_path):
    st = bare(tmp_path)
    assert migrate.apply(st, str(tmp_path), "0.2.0") == FRESH
    assert migrate.apply(st, str(tmp_path), "0.2.0") == []
    names = {r["name"] for r in st.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"meta", "run_shares", "run_metrics", "audit", "repos", "factory_tokens",
            "model_prices", "operators"} <= names
    assert migrate.has_column(st, "tasks", "started_by") and not migrate.has_column(st, "tasks", "nope")


def test_store_init_applies(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    assert migrate.has_column(st, "members", "removed")
    assert migrate.apply(st, str(tmp_path), st.query("SELECT v FROM meta WHERE k='version'")[0]["v"]) == []


def test_backfill_started_by(tmp_path):
    st = bare(tmp_path)
    st.exec("INSERT INTO tasks(id,workspace,status,owner,name) VALUES('t_1','w','done','m_1','x')")
    migrate.apply(st, str(tmp_path), "0.2.0")
    assert st.query("SELECT started_by FROM tasks")[0]["started_by"] == "m_1"
    assert st.query("SELECT v FROM meta WHERE k='backfill.started_by'")[0]["v"] == "done"
    st.exec("INSERT INTO tasks(id,workspace,status,owner,name) VALUES('t_2','w','done','m_2','y')")
    assert "backfill.started_by" not in migrate.apply(st, str(tmp_path), "0.2.0")
    assert st.query("SELECT started_by FROM tasks WHERE id='t_2'")[0]["started_by"] is None


def test_backup_before_migrate(tmp_path):
    path = str(tmp_path / "s.db")
    fresh = Store(path)
    assert glob.glob(str(tmp_path / "backups" / "*.db")) == []  # a fresh db makes no backup
    fresh.exec("INSERT INTO tasks(id,workspace,status,owner,name) VALUES('t_1','w','done','m_1','x')")
    fresh._db.close()
    # an old db: no new columns or tables yet
    old = tmp_path / "old"
    old.mkdir()
    db = sqlite3.connect(str(old / "o.db"))
    db.executescript("CREATE TABLE tasks(id TEXT PRIMARY KEY, workspace TEXT NOT NULL, status TEXT NOT NULL,"
                     " owner TEXT NOT NULL, name TEXT NOT NULL);"
                     "INSERT INTO tasks VALUES('t_1','w','done','m_1','x');")
    db.commit()
    db.close()
    st = Store(str(old / "o.db"))
    files = glob.glob(str(old / "backups" / "slcloud-*-*.db"))
    assert len(files) == 1
    b = sqlite3.connect(files[0])
    cols = [r[1] for r in b.execute("PRAGMA table_info(tasks)")]
    b.close()
    assert "started_by" not in cols  # copied before any ALTER
    assert st.query("SELECT started_by FROM tasks")[0]["started_by"] == "m_1"


def test_old_columns_kept(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    assert migrate.has_column(st, "tasks", "orchestrator") and migrate.has_column(st, "tasks", "waiting_on")
    db = sqlite3.connect(str(tmp_path / "o.db"))
    db.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY, workspace TEXT NOT NULL, status TEXT NOT NULL,"
               " owner TEXT NOT NULL, name TEXT NOT NULL)")
    db.commit()
    db.close()
    st2 = Store(str(tmp_path / "o.db"))
    assert migrate.has_column(st2, "tasks", "orchestrator") and migrate.has_column(st2, "tasks", "waiting_on")


def _plan(st):
    # the exact query text of previews.announced_ports
    return " ".join(r["detail"] for r in st.query(
        "EXPLAIN QUERY PLAN SELECT data FROM events WHERE task=? AND kind='preview'", ("t_1",)))


def test_events_preview_index_fresh(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    assert st.query("SELECT 1 FROM sqlite_master WHERE type='index' AND name='events_preview'")
    plan = _plan(st)
    assert "SEARCH events USING INDEX events_preview" in plan and "SCAN" not in plan


def test_events_preview_index_on_upgrade(tmp_path):
    st = bare(tmp_path)  # an older DB: events table, no index
    assert not st.query("SELECT 1 FROM sqlite_master WHERE type='index' AND name='events_preview'")
    assert "SCAN events" in _plan(st)
    migrate.apply(st, str(tmp_path), "0.2.0")
    assert "events_preview" in _plan(st)
    st.exec("INSERT OR REPLACE INTO meta(k,v) VALUES('version','0.2.0')")
    st._db.execute("DROP INDEX events_preview")
    assert migrate.apply(st, str(tmp_path), "0.2.0") == ["tables"]
    assert "events_preview" in _plan(st)


def _session_plan(st):
    # the exact query text of previews.session_live
    return " ".join(r["detail"] for r in st.query(
        "EXPLAIN QUERY PLAN SELECT sid_hash FROM web_sessions WHERE member=? AND expires>=?", ("m_1", 0.0)))


def test_web_sessions_member_index_fresh(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    assert "USING INDEX web_sessions_member" in _session_plan(st) and "SCAN" not in _session_plan(st)


def test_web_sessions_member_index_on_upgrade(tmp_path):
    st = bare(tmp_path)  # an older DB: web_sessions, no index
    assert "SCAN web_sessions" in _session_plan(st)
    migrate.apply(st, str(tmp_path), "0.2.0")
    assert "USING INDEX web_sessions_member" in _session_plan(st)
