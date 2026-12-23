import sqlite3
import threading

import pytest

from slcloud import engine as engine_mod
from slcloud import migrate, repos
from slcloud.engine import Engine, Task
from slcloud.store import Store

CRASHED = "the worker crashed 3 times during this run; nudge it to continue"
CONTINUE = "the worker crashed during this run; continue where you left off"


@pytest.fixture
def eng(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    repos.add_repo(store, "w1", "https://g/r", "m_1")
    e = Engine(store)
    e.worker_id = "3f2a"
    return e


def sub(eng):
    return eng.submit("w1", "https://g/r.git", "add x", "claude", "HEAD", owner="m_1")


def row(eng, tid):
    return eng.store.query("SELECT * FROM tasks WHERE id=?", (tid,))[0]


def test_claim_records_worker(eng):
    t = sub(eng)
    eng.claim()
    assert row(eng, t.id)["worker"] == "3f2a" and row(eng, t.id)["recoveries"] == 0
    assert "worker" not in t.public() and "recoveries" not in t.public()


def test_claim_without_worker_id(eng):
    eng.worker_id = None
    t = sub(eng)
    assert eng.claim().status == "running" and row(eng, t.id)["worker"] is None
    assert eng.recover(t.id, None, None) == "queued"


def test_claim_error_that_is_not_the_row_does_not_strand(eng, monkeypatch):
    t = sub(eng)
    before = eng.events(t.id)

    def boom(r):
        raise RuntimeError("not the row's fault")

    monkeypatch.setattr(Task, "from_row", boom)
    with pytest.raises(RuntimeError):
        eng.claim()
    assert row(eng, t.id)["status"] == "queued" and eng.events(t.id) == before


@pytest.mark.parametrize("column,value", [
    ("result", "'{not json'"), ("result", "CAST(x'ff' AS TEXT)"),
    ("prompt", "CAST(x'ff' AS TEXT)")])
def test_unreadable_queued_run_is_failed_and_passed_over(eng, column, value):
    bad, good = sub(eng), sub(eng)
    eng.store.exec(f"UPDATE tasks SET {column}={value} WHERE id=?", (bad.id,))
    seen = []
    eng.notify = lambda task: seen.append((task.id, task.status))
    assert eng.claim().id == good.id
    r = eng.store.query("SELECT status, error FROM tasks WHERE id=?", (bad.id,))[0]
    assert r["status"] == "failed" and r["error"].startswith("this run's saved data could not be read")
    assert [e["data"] for e in eng.events(bad.id)] == [{"to": "queued"}, {"to": "failed"}]
    assert seen[-1] == (good.id, "running")
    if column == "result":  # cleared, so the run can be read, listed and nudged again
        assert seen[0] == (bad.id, "failed") and len(eng.list("w1")) == 2
        assert eng.store.query("SELECT outcome FROM run_metrics WHERE task=?", (bad.id,))[0]["outcome"] == "failed"
    assert eng.claim() is None


@pytest.mark.parametrize("crashes,status", [(0, "queued"), (2, "failed")])
def test_recover_moves_an_unreadable_run(eng, crashes, status):
    t = sub(eng)
    eng.claim()
    eng.store.exec("UPDATE tasks SET result='{bad', recoveries=? WHERE id=?", (crashes, t.id))
    assert eng.recover(t.id, "3f2a", None) == status
    assert row(eng, t.id)["status"] == status


def test_unclaim_moves_an_unreadable_run(eng):
    t = sub(eng)
    eng.claim()
    eng.store.exec("UPDATE tasks SET result='{bad' WHERE id=?", (t.id,))
    assert eng.unclaim(t.id) is True and row(eng, t.id)["status"] == "queued"


def test_run_failed_by_recovery_is_in_the_metrics(eng):
    t = sub(eng)
    eng.claim()
    eng.store.exec("UPDATE tasks SET recoveries=2 WHERE id=?", (t.id,))
    eng.recover(t.id, "3f2a", None)
    m = eng.store.query("SELECT outcome, running_min FROM run_metrics WHERE task=?", (t.id,))[0]
    assert m["outcome"] == "failed" and m["running_min"] is not None


def test_two_connections_claim_and_recover_each_run_once(eng):
    other = Engine(Store(eng.store.path))
    other.worker_id = "b"
    ids = [sub(eng).id for _ in range(30)]
    got, moved, errors = [], [], []

    def together(fn):
        threads = [threading.Thread(target=fn, args=(e,)) for e in (eng, other) * 6]
        for th in threads:
            th.start()
        for th in threads:
            th.join(60)

    def claim(e):
        try:
            while task := e.claim():
                got.append(task.id)
        except Exception as ex:  # noqa: BLE001
            errors.append(ex)

    def recover(e):
        try:
            for r in e.store.query("SELECT id, worker FROM tasks WHERE status='running'"):
                if e.recover(r["id"], r["worker"], None):
                    moved.append(r["id"])
        except Exception as ex:  # noqa: BLE001
            errors.append(ex)

    together(claim)
    assert not errors and sorted(got) == sorted(ids)
    together(recover)
    assert not errors and sorted(moved) == sorted(ids)
    for tid in ids:
        assert [e["data"]["to"] for e in eng.events(tid) if e["kind"] == "status"] == ["queued", "running", "queued"]


def test_unclaim(eng):
    seen = []
    t = sub(eng)
    eng.claim()
    eng.notify = lambda task: seen.append(task.status)
    eng.worker_id = "other"
    assert eng.unclaim(t.id) is False
    eng.worker_id = "3f2a"
    assert eng.unclaim(t.id) is True
    assert row(eng, t.id)["status"] == "queued" and seen == ["queued"]
    assert eng.events(t.id)[-1]["data"] == {"to": "queued"}
    assert eng.unclaim(t.id) is False and eng.unclaim("t_gone") is False


def test_recover_queues(eng):
    seen = []
    t = sub(eng)
    eng.claim()
    eng.store.exec("UPDATE tasks SET answer='use pytest', error='e', waiting_on='x' WHERE id=?", (t.id,))
    eng.notify = lambda task: seen.append(task.status)
    assert eng.recover(t.id, "3f2a", None) == "queued"
    r = row(eng, t.id)
    assert (r["status"], r["answer"], r["recoveries"], r["reopens"], r["error"], r["waiting_on"]) == \
        ("queued", f"{CONTINUE}\n\nuse pytest", 1, 1, None, None)
    assert seen == ["queued"]
    assert [(e["kind"], e["data"]) for e in eng.events(t.id)[-2:]] == [
        ("status", {"to": "queued"}),
        ("notice", {"text": "the worker crashed during this run; it is queued to continue"})]
    eng.claim()
    eng.recover(t.id, "3f2a", None)
    assert row(eng, t.id)["answer"].count(CONTINUE) == 1
    assert eng.recover("t_gone", "3f2a", None) is None


def test_third_crash_fails(eng):
    assert engine_mod.CRASHED == CRASHED and engine_mod.MAX_CONTINUES == 2
    t = sub(eng)
    for _ in range(2):
        eng.claim()
        assert eng.recover(t.id, "3f2a", "2030-01-01T00:00:00+00:00") == "queued"
    eng.claim()
    seen = []
    eng.notify = lambda task: seen.append(task.status)
    assert eng.recover(t.id, "3f2a", "2030-01-01T00:00:00+00:00") == "failed"
    r = row(eng, t.id)
    assert (r["status"], r["error"], r["retain_until"], r["waiting_on"], r["recoveries"]) == \
        ("failed", CRASHED, "2030-01-01T00:00:00+00:00", None, 2)
    assert seen == ["failed"]
    assert [(e["kind"], e["data"]) for e in eng.events(t.id)[-2:]] == [
        ("status", {"to": "failed"}), ("notice", {"text": CRASHED})]


def test_reopen_and_answer_reset_count(eng):
    t = sub(eng)
    eng.claim()
    eng.recover(t.id, "3f2a", None)
    eng.claim()
    eng.transition(t.id, "waiting")
    eng.respond("w1", t.id, "yes")
    assert row(eng, t.id)["recoveries"] == 0
    eng.claim()
    eng.recover(t.id, "3f2a", None)
    eng.claim()
    eng.transition(t.id, "failed", error="boom")
    eng.reopen(t.id, "m_1", "again")
    assert row(eng, t.id)["recoveries"] == 0


def test_recover_is_compare_and_set(eng):
    t = sub(eng)
    eng.claim()
    before = eng.events(t.id)
    assert eng.recover(t.id, "dead", None) is None
    assert eng.recover(t.id, None, None) is None
    assert eng.events(t.id) == before and row(eng, t.id)["status"] == "running"
    eng.cancel("w1", t.id)
    before = eng.events(t.id)
    assert eng.recover(t.id, "3f2a", None) is None
    assert eng.events(t.id) == before and row(eng, t.id)["status"] == "cancelled"


def test_upgrade_adds_columns(tmp_path):
    path = str(tmp_path / "old.db")
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE tasks(id TEXT PRIMARY KEY, workspace TEXT NOT NULL, status TEXT NOT NULL,"
               " owner TEXT NOT NULL, name TEXT NOT NULL)")
    db.execute("INSERT INTO tasks VALUES('t_1','w','running','m','x')")
    db.commit()
    db.close()
    st = Store(path)
    assert migrate.has_column(st, "tasks", "worker") and migrate.has_column(st, "tasks", "recoveries")
    r = st.query("SELECT worker, recoveries FROM tasks")[0]
    assert r["worker"] is None and r["recoveries"] == 0


def test_claim_gives_up_on_a_busy_database_only_when_asked(eng):
    t = sub(eng)
    other = sqlite3.connect(eng.store.path, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        with eng.store.briefly(0.05):
            eng.claim()
    assert eng.store.query("PRAGMA busy_timeout")[0]["timeout"] == 30000
    threading.Timer(0.3, other.rollback).start()
    assert eng.claim().id == t.id  # on its own it still waits for the lock
    other.close()
