"""A purge runs git and deletes files: none of it under the store lock, and nothing may race it."""
import threading

import pytest

from slcloud import auth, errors, members, operator, runviews
from slcloud.engine import Engine
from slcloud.store import Store

REPO = "https://x.io/a/b"
LATER = "9999-01-01T00:00:00Z"


@pytest.fixture
def env(tmp_path):
    """Workspace `gone` is deleted and due at LATER, with one done run; `kept` has one queued run."""
    st = Store(str(tmp_path / "s.db"))
    eng = Engine(st)
    kept = auth.create_workspace(st, "kept")
    op = members.create_member(st, kept, "boss", "b@x.io", "admin")
    operator.bootstrap(st, op)
    gone = auth.create_workspace(st, "gone")
    old = eng.submit(gone, REPO, "old", "claude", "main", owner="m")
    st.exec("UPDATE tasks SET status='done' WHERE id=?", (old.id,))
    live = eng.submit(kept, REPO, "live", "claude", "main", owner=op)
    # still inside the window by this clock, so restore is refused only for the purge itself
    st.exec("UPDATE workspaces SET deleted_at='2020-01-01T00:00:00Z', purge_at='2999-01-01T00:00:00Z' "
            "WHERE id=?", (gone,))
    return st, eng, op, gone, old.id, live.id


def in_thread(fn):
    """Run fn aside; (finished event, [result or exception])."""
    done, out = threading.Event(), []

    def call():
        try:
            out.append(fn())
        except Exception as e:  # noqa: BLE001 - asserted by the caller
            out.append(e)
        done.set()

    threading.Thread(target=call, daemon=True).start()
    return done, out


@pytest.fixture
def slow_cleanup(monkeypatch):
    """The first artifact cleanup stops until released."""
    entered, release = threading.Event(), threading.Event()

    def cleanup(*args, **kw):
        entered.set()
        release.wait(20)

    monkeypatch.setattr(runviews, "_drop_run_artifacts_locked", cleanup)
    yield entered, release
    release.set()


def test_a_slow_purge_blocks_no_claim_event_or_stop_record(env, slow_cleanup):
    st, eng, op, gone, old, live = env
    entered, release = slow_cleanup
    purged, result = in_thread(lambda: operator.purge_due(st, LATER))
    assert entered.wait(10)

    def work():
        task = eng.claim()
        eng.add_live_event(task.id, "text", {"text": "hello"})
        eng.transition(task.id, "failed", error="the worker was stopped")
        return task.id

    done, out = in_thread(work)
    assert done.wait(5) and out == [live]
    release.set()
    assert purged.wait(10) and result == [["gone"]]


def test_a_purge_under_way_refuses_restore_and_new_runs(env, slow_cleanup):
    st, eng, op, gone, old, live = env
    entered, release = slow_cleanup
    purged, result = in_thread(lambda: operator.purge_due(st, LATER))
    assert entered.wait(10)
    for refused in (lambda: operator.undo_delete(st, gone, op),
                    lambda: eng.submit(gone, REPO, "new", "claude", "main", owner="m"),
                    lambda: eng.reopen(old, "m", "again")):
        done, out = in_thread(refused)
        assert done.wait(5) and isinstance(out[0], errors.NotFound), out
    release.set()
    assert purged.wait(10) and result == [["gone"]]
    assert not st.query("SELECT 1 FROM tasks WHERE workspace=?", (gone,))


def test_a_restore_that_lands_first_wins(env, monkeypatch):
    st, eng, op, gone, old, live = env
    cleaned, real, restored = [], st.query, []
    monkeypatch.setattr(runviews, "_drop_run_artifacts_locked", lambda *a, **k: cleaned.append(a))

    def query(sql, params=()):
        rows = real(sql, params)
        if "purge_at<=?" in sql and not restored:  # the purge has just listed what is due
            restored.append(True)
            operator.undo_delete(st, gone, op)
        return rows

    monkeypatch.setattr(st, "query", query)
    assert operator.purge_due(st, LATER) == [] and restored and not cleaned
    assert real("SELECT 1 FROM tasks WHERE id=?", (old,))


def test_a_purge_cut_after_the_mark_is_resumed(env, monkeypatch):
    st, eng, op, gone, old, live = env

    def cut(*a, **k):
        raise OSError("disk trouble")

    monkeypatch.setattr(runviews, "_drop_run_artifacts_locked", cut)
    with pytest.raises(OSError):
        operator.purge_due(st, LATER)
    with pytest.raises(errors.NotFound, match="workspace not found"):
        operator.undo_delete(st, gone, op)
    assert st.query("SELECT 1 FROM tasks WHERE id=?", (old,))
    monkeypatch.setattr(runviews, "_drop_run_artifacts_locked", lambda *a, **k: None)
    assert operator.purge_due(st, LATER) == ["gone"]
    assert not st.query("SELECT 1 FROM workspaces WHERE id=?", (gone,))


def test_a_run_that_slips_in_during_cleanup_is_cleaned_too(env, monkeypatch):
    st, eng, op, gone, old, live = env
    cleaned = []

    def cleanup(data_dir, ws, repo, task_id, cache=None):
        cleaned.append(task_id)
        if task_id == old:  # as another process that checked before the purge began
            done, _ = in_thread(lambda: st.exec(
                "INSERT INTO tasks(id,workspace,repo,status,name,owner) VALUES('late',?,?,'done','l','m')",
                (gone, REPO)))
            assert done.wait(5)

    monkeypatch.setattr(runviews, "_drop_run_artifacts_locked", cleanup)
    assert operator.purge_due(st, LATER) == ["gone"]
    assert cleaned == [old, "late"] and not st.query("SELECT 1 FROM tasks WHERE workspace=?", (gone,))


def test_a_webhook_is_not_sent_under_the_claims_store_lock(env):
    st, eng, op, gone, old, live = env
    entered, release = threading.Event(), threading.Event()

    def notify(task):
        entered.set()
        release.wait(20)

    def claim():
        with st.briefly(1):  # as the claim loop does
            return Engine(st, notify=notify).claim()

    done, out = in_thread(claim)
    try:
        assert entered.wait(10)
        read, _ = in_thread(lambda: st.query("SELECT 1 FROM tasks"))
        assert read.wait(5)
    finally:
        release.set()
    assert done.wait(10) and out[0].id == live
