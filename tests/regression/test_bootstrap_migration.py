import io
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from slcloud import app, auth, cli, members, migrate
from slcloud.config import Settings
from slcloud.store import Store


def command(path, handle):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["operator", "bootstrap", handle], env={"SLCLOUD_DATA": str(path)}, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def existing(path):
    st = Store(str(path / "slcloud.db"))
    ws = auth.create_workspace(st, "existing")
    mid = members.create_member(st, ws, "admin", "admin@example.org", "admin")
    st.exec("UPDATE members SET password='enrolled' WHERE id=?", (mid,))
    return st, ws, mid


def test_bootstrap_existing_install_and_invalidate_invites(tmp_path):
    st, ws, mid = existing(tmp_path)
    st.exec("INSERT INTO invites(code_hash,workspace,member,expires) VALUES('hash',?,?,9999999999)", (ws, mid))
    assert command(tmp_path, "admin")[0] == 0
    assert st.query("SELECT member FROM operators") == [{"member": mid}]
    assert st.query("SELECT * FROM invites WHERE member=?", (mid,)) == []
    assert st.query("SELECT actor,action,target FROM audit") == [
        {"actor": mid, "action": "operator.bootstrap", "target": mid}]
    assert command(tmp_path, "admin")[0] == 2
    assert len(st.query("SELECT * FROM audit")) == 1


@pytest.mark.parametrize("change", [
    "UPDATE members SET role='member'",
    "UPDATE members SET password = NULL",
    "UPDATE members SET password=''",
    "UPDATE members SET locked=1",
    "UPDATE members SET removed=1",
    "UPDATE workspaces SET deleted_at='2026-01-01'",
    "DELETE FROM workspaces",
])
def test_bootstrap_refuses_ineligible_members(tmp_path, change):
    st, _, mid = existing(tmp_path)
    st.exec(change)
    assert command(tmp_path, "admin")[0] == 2
    assert command(tmp_path, "missing")[0] == 2
    assert not st.query("SELECT * FROM operators")
    assert not st.query("SELECT * FROM audit")


def test_bootstrap_is_atomic_across_connections(tmp_path):
    st, ws, _ = existing(tmp_path)
    other = members.create_member(st, ws, "other", "other@example.org", "admin")
    st.exec("UPDATE members SET password='enrolled' WHERE id=?", (other,))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda handle: command(tmp_path, handle)[0], ["admin", "other"]))
    assert sorted(results) == [0, 2]
    assert len(st.query("SELECT * FROM operators")) == 1
    assert len(st.query("SELECT * FROM audit")) == 1


def test_bootstrap_rolls_back_if_audit_fails(tmp_path):
    st, ws, mid = existing(tmp_path)
    st.exec("INSERT INTO invites(code_hash,workspace,member,expires) VALUES('hash',?,?,9999999999)", (ws, mid))
    st.exec("CREATE TRIGGER reject_audit BEFORE INSERT ON audit BEGIN SELECT RAISE(ABORT, 'no'); END")
    assert command(tmp_path, "admin")[0] == 1
    assert not st.query("SELECT * FROM operators")
    assert len(st.query("SELECT * FROM invites WHERE member=?", (mid,))) == 1


def test_init_on_existing_install_does_not_bootstrap(tmp_path):
    st, _, _ = existing(tmp_path)
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "slcloud.db"),
                        work_dir=str(tmp_path / "work"), master_key="k" * 44)
    app.init_workspace(settings, "new", member="new-admin")
    assert not st.query("SELECT * FROM operators")


@pytest.mark.parametrize("pending", ["column", "old_column", "table", "backfill"])
def test_same_version_pending_migration_backs_up_before_change(tmp_path, pending):
    path = tmp_path / "slcloud.db"
    st = Store(str(path))
    version = st.query("SELECT v FROM meta WHERE k='version'")[0]["v"]
    st.exec("INSERT INTO tasks(id,workspace,status,owner,name) VALUES('t','w','done','m','task')")
    if pending == "column":
        st.exec("ALTER TABLE webhooks DROP COLUMN events")
    elif pending == "old_column":
        st.exec("ALTER TABLE tasks DROP COLUMN orchestrator")
    elif pending == "table":
        st.exec("DROP TABLE run_usage")
    else:
        st.exec("DELETE FROM meta WHERE k='backfill.started_by'")
    st._db.close()
    st = Store(str(path), migrate=False)
    migrate.apply(st, str(tmp_path), version)
    backups = list((tmp_path / "backups").glob("*.db"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as db:
        if pending == "column":
            assert "events" not in [r[1] for r in db.execute("PRAGMA table_info(webhooks)")]
        elif pending == "old_column":
            assert "orchestrator" not in [r[1] for r in db.execute("PRAGMA table_info(tasks)")]
        elif pending == "table":
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='run_usage'").fetchone()
        else:
            assert not db.execute("SELECT 1 FROM meta WHERE k='backfill.started_by'").fetchone()
            assert db.execute("SELECT started_by FROM tasks WHERE id='t'").fetchone()[0] is None
    if pending == "backfill":
        assert st.query("SELECT started_by FROM tasks WHERE id='t'")[0]["started_by"] == "m"
    assert migrate.apply(st, str(tmp_path), version) == []
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1


def test_version_change_backs_up_even_without_schema_changes(tmp_path):
    st, _, _ = existing(tmp_path)
    st._db.close()
    st = Store(str(tmp_path / "slcloud.db"))
    version = st.query("SELECT v FROM meta WHERE k='version'")[0]["v"]
    assert migrate.apply(st, str(tmp_path), version) == []
    assert not (tmp_path / "backups").exists()
    assert migrate.apply(st, str(tmp_path), version + "-new") == []
    backups = list((tmp_path / "backups").glob("*.db"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as db:
        assert db.execute("SELECT v FROM meta WHERE k='version'").fetchone()[0] == version
    assert migrate.apply(st, str(tmp_path), version + "-new") == []
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1


@pytest.mark.parametrize("with_column", [False, True])
@pytest.mark.parametrize("table", ["events", "tasks"])
def test_store_backs_up_missing_base_table_before_schema_creation(tmp_path, with_column, table):
    st, _, _ = existing(tmp_path)
    st.exec(f"DROP TABLE {table}")
    if with_column:
        st.exec("ALTER TABLE webhooks DROP COLUMN events")
    st._db.close()
    st = Store(str(tmp_path / "slcloud.db"))
    backups = list((tmp_path / "backups").glob("*.db"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if with_column:
            assert "events" not in [r[1] for r in db.execute("PRAGMA table_info(webhooks)")]
    assert st.query("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,))
    st._db.close()
    Store(str(tmp_path / "slcloud.db"))._db.close()
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1


def test_failed_backup_leaves_base_schema_unchanged(tmp_path, monkeypatch):
    st, _, _ = existing(tmp_path)
    st.exec("DROP TABLE events")
    st._db.close()

    def fail(*args):
        raise OSError("backup failed")

    monkeypatch.setattr(migrate, "_backup", fail)
    with pytest.raises(OSError):
        Store(str(tmp_path / "slcloud.db"))
    with sqlite3.connect(tmp_path / "slcloud.db") as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone()


def test_concurrent_store_initialization_backs_up_once(tmp_path):
    st, _, _ = existing(tmp_path)
    st.exec("DROP TABLE events")
    st._db.close()

    def open_store(_):
        st = Store(str(tmp_path / "slcloud.db"))
        st._db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(open_store, range(2)))
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1


def test_missing_database_does_not_create_one(tmp_path):
    assert command(tmp_path, "admin")[0] == 2
    assert not (tmp_path / "slcloud.db").exists()
