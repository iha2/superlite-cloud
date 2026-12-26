import json

import pytest

from slcloud import engine, migrate, operator, repos, runs
from slcloud.config import Settings, load_settings
from slcloud.engine import Engine
from slcloud.store import Store


@pytest.fixture
def seen():
    return []


@pytest.fixture
def eng(seen):
    store = Store(":memory:")
    repos.add_repo(store, "w1", "https://g/r", "m_1")
    e = Engine(store, notify=lambda t: seen.append((t.status, t.phase)))
    e.worker_id = "wk"
    return e


def sub(eng):
    return eng.submit("w1", "https://g/r.git", "add x", "claude", "HEAD", owner="m_1")


def phase(eng, t):
    return eng.get("w1", t.id).public()["phase"]


def test_phase_life(eng, seen):
    t = sub(eng)
    assert (t.public()["phase"], t.public()["needs_you"]) == (None, 0)
    assert eng.claim().phase == "building"
    assert eng.set_phase(t.id, "complete", attempt=("wk", 0)) is True
    assert phase(eng, t) == "complete"
    assert eng.events(t.id)[-1]["data"] == {"to": "running", "phase": "complete"}
    assert seen[-1] == ("running", "complete")
    eng.transition(t.id, "done", needs_you=2)
    d = eng.get("w1", t.id).public()
    assert (d["status"], d["phase"], d["needs_you"]) == ("done", "done", 2)


def test_done_without_needs_you_keeps_it(eng):
    t = sub(eng)
    eng.claim()
    eng.store.exec("UPDATE tasks SET needs_you=3 WHERE id=?", (t.id,))
    assert eng.transition(t.id, "done").needs_you == 3


def test_set_phase_only_running_and_owned(eng):
    t = sub(eng)
    assert eng.set_phase(t.id, "complete") is False
    eng.claim()
    n = len(eng.events(t.id))
    assert eng.set_phase(t.id, "complete", attempt=("other", 0)) is False
    assert eng.set_phase(t.id, "complete", attempt=("wk", 1)) is False
    assert (phase(eng, t), len(eng.events(t.id))) == ("building", n)


def test_save_result_only_running_and_owned(eng):
    t = sub(eng)
    assert eng.save_result(t.id, {"pr": "u"}) is False
    eng.claim()
    assert eng.save_result(t.id, {"pr": "x"}, attempt=("other", 0)) is False
    assert eng.get("w1", t.id).result is None
    assert eng.save_result(t.id, {"pr": "u"}, attempt=("wk", 0)) is True
    assert eng.get("w1", t.id).result == {"pr": "u"}
    assert json.loads(eng.store.query("SELECT result FROM tasks")[0]["result"]) == {"pr": "u"}


@pytest.mark.parametrize("end", ["failed", "cancelled"])
def test_failed_and_cancelled_have_no_phase(eng, end):
    t = sub(eng)
    eng.claim()
    eng.set_phase(t.id, "complete")
    if end == "failed":
        eng.transition(t.id, "failed", error="boom")
    else:
        eng.cancel("w1", t.id)
    assert phase(eng, t) is None


def test_waiting_keeps_phase(eng):
    t = sub(eng)
    eng.claim()
    eng.set_phase(t.id, "complete")
    eng.transition(t.id, "waiting", waiting_on="question")
    assert phase(eng, t) == "complete"
    eng.respond("w1", t.id, "yes")
    assert eng.claim().phase == "complete"


def test_recover_keeps_complete(eng):
    t = sub(eng)
    eng.claim()
    eng.set_phase(t.id, "complete")
    assert eng.recover(t.id, "wk", None) == "queued"
    assert eng.claim().phase == "complete"


def test_recover_to_failed_has_no_phase(eng):
    t = sub(eng)
    eng.claim()
    eng.set_phase(t.id, "complete")
    eng.store.exec("UPDATE tasks SET recoveries=2 WHERE id=?", (t.id,))
    assert eng.recover(t.id, "wk", None) == "failed"
    assert phase(eng, t) is None


@pytest.mark.parametrize("given, claimed, needs", [("complete", "complete", 2), (None, "building", 0)])
def test_reopen_wake_vs_human(eng, given, claimed, needs):
    t = sub(eng)
    eng.claim()
    eng.transition(t.id, "done", needs_you=2)
    r = eng.reopen(t.id, "server", "comment by ada", phase=given)
    assert (r.status, r.phase) == ("queued", given)
    c = eng.claim()
    assert (c.phase, c.needs_you) == (claimed, needs)


def _marks(eng, t):
    return tuple(eng.store.query("SELECT auto_reopens, proof_since FROM tasks WHERE id=?", (t.id,))[0].values())


def test_auto_reopen_counts_once(eng):
    t = sub(eng)
    eng.claim()
    eng.store.exec("UPDATE tasks SET proof_since='s1' WHERE id=?", (t.id,))
    eng.transition(t.id, "failed", error="no proof")
    r = eng.reopen(t.id, "server", "proof missing", auto=True)
    assert (r.auto_reopens, r.proof_since) == (1, "s1")
    assert "auto_reopens" not in r.public() and "proof_since" not in r.public()
    eng.claim()
    eng.transition(t.id, "done")
    eng.reopen(t.id, "server", "comment", phase="complete")  # a wake leaves both
    assert _marks(eng, t) == (1, "s1")
    eng.claim()
    eng.transition(t.id, "done")
    r = eng.reopen(t.id, "m_1", "again")
    assert (r.auto_reopens, r.proof_since) == (0, None)


def test_old_done_row_reads_done(eng):
    t = sub(eng)
    eng.store.exec("UPDATE tasks SET status='done', phase=NULL WHERE id=?", (t.id,))
    assert phase(eng, t) == "done"
    eng.store.exec("UPDATE tasks SET status='running' WHERE id=?", (t.id,))
    assert phase(eng, t) == "building"


def test_migrate_adds_columns_and_table(tmp_path):
    for st in (Store(str(tmp_path / "s.db")), Store(":memory:")):
        for col in ("phase", "needs_you", "auto_reopens", "proof_since"):
            assert migrate.has_column(st, "tasks", col)
        assert migrate.has_column(st, "repos", "start_branch")
        st.exec("INSERT INTO pull_requests(task,host,number,url,state,head,opened,checked,synced_at,seen_checks,"
                "checklist) VALUES('t','h',1,'u','open','x','o','c',1.0,'s','l')")
        assert tuple(st.query("SELECT draft, wakes FROM pull_requests")[0].values()) == (0, 0)


def test_purge_drops_pull_requests(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    st.exec("INSERT INTO workspaces(id,name,created,deleted_at,purge_at) VALUES('w1','n','2000','2000','2000')")
    st.exec("INSERT INTO tasks(id,workspace,status,owner,name) VALUES('t_1','w1','done','m','x')")
    st.exec("INSERT INTO pull_requests(task) VALUES('t_1')")
    st.exec("INSERT INTO pull_requests(task) VALUES('t_other')")
    operator.purge_due(st, "2001", str(tmp_path))
    assert [r["task"] for r in st.query("SELECT task FROM pull_requests")] == ["t_other"]


def test_settings():
    s = Settings("d", "p", "w", "k")
    assert (s.require_pr, s.adversary, s.background_remind_minutes, s.background_max_hours) == (False, True, 15, 2)
    s = load_settings({"SLCLOUD_MASTER_KEY": "k"})
    assert (s.require_pr, s.adversary, s.background_remind_minutes, s.background_max_hours) == (True, True, 15, 2)
    for off in ("off", "0", "false", "no", "OFF"):
        assert load_settings({"SLCLOUD_MASTER_KEY": "k", "SLCLOUD_ADVERSARY": off}).adversary is False
    s = load_settings({"SLCLOUD_MASTER_KEY": "k", "SLCLOUD_BACKGROUND_REMIND_MINUTES": "0",
                       "SLCLOUD_BACKGROUND_MAX_HOURS": "0.5"})
    assert (s.background_remind_minutes, s.background_max_hours) == (0, 0.5)


def test_queued_never_reads_building(eng):
    t = sub(eng)
    eng.claim()
    eng.unclaim(t.id)
    assert phase(eng, t) is None
    eng.claim()
    assert eng.recover(t.id, "wk", None) == "queued"
    assert phase(eng, t) is None
    eng.claim()
    eng.transition(t.id, "waiting", waiting_on="question")
    eng.respond("w1", t.id, "yes")
    assert phase(eng, t) is None


def test_phase_of_rows():
    assert runs.phase_of is engine.phase_of
    assert runs.phase_of({"status": "running", "phase": "complete"}) == "complete"
    assert runs.phase_of({"status": "queued", "phase": "complete"}) == "complete"
    assert runs.phase_of({"status": "queued", "phase": "building"}) is None
    assert runs.phase_of({"status": "done", "phase": None}) == "done"
    assert runs.phase_of({"status": "failed"}) is None
