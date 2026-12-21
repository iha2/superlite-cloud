import os

import pytest
from datetime import datetime, timedelta, timezone

from slcloud import worker
from test_worker import env, submit  # noqa: F401 - the fixture and helper of the worker tests


@pytest.fixture(autouse=True)
def retaining(env):
    env.deps.settings.retain_hours = 12


def run_dir(env, tid):
    return os.path.join(env.deps.settings.work_dir, tid)


def row(env, tid):
    return env.store.query("SELECT status, session, retain_until FROM tasks WHERE id=?", (tid,))[0]


def fail_agent(env):
    claude = env.tmp / "bin" / "claude"
    claude.write_text(claude.read_text().replace("prompt = user()\n", "prompt = user()\nsys.exit(3)\n", 1))


def at(env, hours):
    env.deps.clock = lambda: (datetime.now(timezone.utc) + timedelta(hours=hours)).timestamp()


def test_done_keeps_dir_and_session(env):
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    assert os.path.isdir(run_dir(env, t.id))
    got = row(env, t.id)
    assert got["session"] == "s_abc"
    until = datetime.fromisoformat(got["retain_until"])
    assert abs((until - datetime.now(timezone.utc)) - timedelta(hours=12)) < timedelta(minutes=1)


def test_failed_keeps_dir(env):
    fail_agent(env)
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "failed"
    assert os.path.isdir(run_dir(env, t.id))
    assert row(env, t.id)["retain_until"]


def test_retain_zero_removes(env):
    env.deps.settings.retain_hours = 0
    t = submit(env, "Fix the login redirect")
    assert worker.run_task(t, env.deps).status == "done"
    assert not os.path.exists(run_dir(env, t.id))
    assert row(env, t.id)["retain_until"] is None


def test_waiting_unchanged(env):
    t = submit(env, "plan the thing")
    assert worker.run_task(t, env.deps).status == "waiting"
    assert os.path.isdir(run_dir(env, t.id))
    assert row(env, t.id)["retain_until"] is None


def test_cancelled_removes_dir(env):
    t = submit(env, "slow thing")
    env.eng.cancel("w1", t.id)
    assert worker.run_task(t, env.deps).status == "cancelled"
    assert not os.path.exists(run_dir(env, t.id))
    assert row(env, t.id)["retain_until"] is None


def test_sweep_expired_only(env):
    a = submit(env, "first thing")
    worker.run_task(a, env.deps)
    b = submit(env, "second thing")
    worker.run_task(b, env.deps)
    c = submit(env, "third thing")  # running: claimed, never finished
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    env.store.exec("UPDATE tasks SET retain_until=? WHERE id=?", (past, a.id))
    os.makedirs(run_dir(env, c.id))
    assert worker._expire_retained(env.deps) == 1
    assert not os.path.exists(run_dir(env, a.id))
    assert row(env, a.id)["session"] is None and row(env, a.id)["retain_until"] is None
    assert os.path.isdir(run_dir(env, b.id)) and os.path.isdir(run_dir(env, c.id))
    assert row(env, b.id)["session"] == "s_abc"


def test_sweep_skips_reopened(env):
    t = submit(env, "first thing")
    worker.run_task(t, env.deps)
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    env.store.exec("UPDATE tasks SET retain_until=?, status='queued' WHERE id=?", (past, t.id))
    assert worker._expire_retained(env.deps) == 0
    assert os.path.isdir(run_dir(env, t.id)) and row(env, t.id)["session"] == "s_abc"


def test_sweep_orphan_dir(env):
    os.makedirs(run_dir(env, "t_0123456789ab"))
    os.makedirs(run_dir(env, "keepme"))
    os.makedirs(run_dir(env, "t_0123456789AB"))
    assert worker._expire_retained(env.deps) == 1
    assert not os.path.exists(run_dir(env, "t_0123456789ab"))
    assert os.path.isdir(run_dir(env, "keepme")) and os.path.isdir(run_dir(env, "t_0123456789AB"))


def test_terminal_usage_saved(env):
    from slcloud import metrics
    claude = env.tmp / "bin" / "claude"
    claude.write_text(claude.read_text().replace(
        '"result": text, "is_error": False',
        '"result": text, "is_error": False, "total_cost_usd": 0.1, '
        '"usage": {"input_tokens": 100, "output_tokens": 10}'))
    t = submit(env, "Fix the login redirect")
    assert worker.run_task(t, env.deps).status == "done"
    prior = metrics._prior_usage(env.store, t.id)
    assert len(prior) == 1 and prior[0]["input_tokens"] == 100
    m = env.store.query("SELECT tokens_in FROM run_metrics WHERE task=?", (t.id,))[0]
    assert m["tokens_in"] == 100


def test_loop_once_sweeps(env):
    t = submit(env, "first thing")
    worker.run_task(t, env.deps)
    at(env, 13)
    worker.loop_once(env.deps)
    assert not os.path.exists(run_dir(env, t.id))


def test_reopen_before_retain_keeps_dir(env, monkeypatch):
    env.deps.settings.retain_hours = 0
    t = submit(env, "Fix the login redirect")
    real = worker._record_metrics

    def reopen_first(task, deps, status, box):
        real(task, deps, status, box)
        env.deps.engine.reopen(task.id, "u", "again")  # lands between the end and the retain

    monkeypatch.setattr(worker, "_record_metrics", reopen_first)
    assert worker.run_task(t, env.deps).status == "done"
    assert os.path.isdir(run_dir(env, t.id))


def _victim(env, name="victim"):
    d = os.path.join(os.path.dirname(env.deps.settings.work_dir), name)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "keep.txt"), "w") as f:
        f.write("x")
    return d


def test_sweep_unsafe_ids_touch_nothing_outside(env):
    victim = _victim(env)
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    for bad in ("../victim", "a/b", "t_0123456789ab/../../victim", "t_0123456789ab\n"):
        env.store.exec("INSERT INTO tasks (id, workspace, status, owner, name, retain_until) "
                       "VALUES (?, 'w', 'done', 'o', 'n', ?)", (bad, past))
    worker._expire_retained(env.deps)
    assert os.path.isfile(os.path.join(victim, "keep.txt"))


def test_sweep_symlink_run_dir_keeps_target(env):
    victim = _victim(env)
    os.makedirs(env.deps.settings.work_dir, exist_ok=True)
    os.symlink(victim, run_dir(env, "t_0123456789ab"))
    worker._expire_retained(env.deps)
    assert os.path.isfile(os.path.join(victim, "keep.txt"))


def test_sweep_symlink_for_expired_row_keeps_target(env):
    victim = _victim(env)
    t = submit(env, "first thing")
    worker.run_task(t, env.deps)
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    env.store.exec("UPDATE tasks SET retain_until=? WHERE id=?", (past, t.id))
    shutil_rm = __import__("shutil").rmtree
    shutil_rm(run_dir(env, t.id))
    os.symlink(victim, run_dir(env, t.id))
    worker._expire_retained(env.deps)
    assert os.path.isfile(os.path.join(victim, "keep.txt"))


def test_sweep_reopen_between_select_and_update_keeps_dir(env, monkeypatch):
    t = submit(env, "first thing")
    worker.run_task(t, env.deps)
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    env.store.exec("UPDATE tasks SET retain_until=? WHERE id=?", (past, t.id))
    store = env.deps.engine.store
    real = store.query

    def query_then_reopen(sql, params=()):
        rows = real(sql, params)
        if sql.lstrip().startswith("SELECT id FROM tasks WHERE status IN"):
            env.store.exec("UPDATE tasks SET status='queued' WHERE id=?", (t.id,))  # reopen lands now
        return rows

    monkeypatch.setattr(store, "query", query_then_reopen)
    assert worker._expire_retained(env.deps) == 0
    assert os.path.isdir(run_dir(env, t.id)) and row(env, t.id)["session"] == "s_abc"


@pytest.mark.parametrize("bad", ["../victim", "a/b", "/abs", "..", "", "t_0123456789ab/.."])
def test_run_task_never_rmtrees_outside_run_dir(env, monkeypatch, bad):
    from types import SimpleNamespace
    victim = _victim(env)
    monkeypatch.setattr(worker, "_run_task", lambda task, deps, run_dir, box: SimpleNamespace(status="cancelled"))
    removed = []
    real = worker.shutil.rmtree
    monkeypatch.setattr(worker.shutil, "rmtree", lambda p, *a, **k: (removed.append(p), real(p, *a, **k)))
    task = SimpleNamespace(id=bad)
    worker.run_task(task, env.deps)
    assert os.path.isfile(os.path.join(victim, "keep.txt"))
    wd = env.deps.settings.work_dir
    assert all(os.path.dirname(os.path.normpath(p)) == os.path.normpath(wd) and p == os.path.join(wd, os.path.basename(p))
               and worker._RUN_DIR.fullmatch(os.path.basename(p)) for p in removed)


def _claim_lands_during_delete(env, t, monkeypatch):
    """Between the cleanup's decision and its delete, a reopen is claimed and starts a new checkout."""
    real = worker._drop_detached

    def reopen_then_drop(paths):
        if paths and not env.store.query(  # once: the first real detach
                "SELECT 1 FROM tasks WHERE id=? AND status='running'", (t.id,)):
            env.eng.reopen(t.id, env.chris, "again")
            env.eng.claim()
            os.makedirs(run_dir(env, t.id), exist_ok=True)
            open(os.path.join(run_dir(env, t.id), "new.txt"), "w").close()
        real(paths)

    monkeypatch.setattr(worker, "_drop_detached", reopen_then_drop)


def test_sweep_never_deletes_a_newly_claimed_checkout(env, monkeypatch):
    t = submit(env, "first thing")
    worker.run_task(t, env.deps)
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    env.store.exec("UPDATE tasks SET retain_until=? WHERE id=?", (past, t.id))
    _claim_lands_during_delete(env, t, monkeypatch)
    assert worker._expire_retained(env.deps) == 1
    assert os.path.isfile(os.path.join(run_dir(env, t.id), "new.txt"))
    assert not [n for n in os.listdir(env.deps.settings.work_dir) if n.startswith(".trash")]


def test_final_cleanup_never_deletes_a_newly_claimed_checkout(env, monkeypatch):
    env.deps.settings.retain_hours = 0
    t = submit(env, "first thing")
    _claim_lands_during_delete(env, t, monkeypatch)
    worker.run_task(t, env.deps)
    assert os.path.isfile(os.path.join(run_dir(env, t.id), "new.txt"))


def test_sweep_drops_branch_state_of_deleted_runs(env):
    gs = os.path.join(env.deps.settings.data_dir, "gitstate")
    os.makedirs(os.path.join(gs, "t_0123456789ab"))
    t = submit(env, "first thing")
    os.makedirs(os.path.join(gs, t.id))
    worker._expire_retained(env.deps)
    assert not os.path.exists(os.path.join(gs, "t_0123456789ab")) and os.path.isdir(os.path.join(gs, t.id))


def test_terminal_transition_saves_session_retention_and_usage(env, monkeypatch):
    """A reopen claimed right after done must already see the session, retention and attempt usage."""
    seen = {}
    real = env.eng._fire

    def fire(task):
        if task.status == "done":
            seen["row"] = dict(env.store.query("SELECT session, retain_until FROM tasks WHERE id=?",
                                               (task.id,))[0])
            seen["usage"] = env.store.query("SELECT COUNT(*) n FROM run_usage WHERE task=?", (task.id,))[0]["n"]
        real(task)

    monkeypatch.setattr(env.eng, "_fire", fire)
    claude = env.tmp / "bin" / "claude"
    claude.write_text(claude.read_text().replace(
        '"result": text, "is_error": False',
        '"result": text, "is_error": False, "total_cost_usd": 0.1, '
        '"usage": {"input_tokens": 100, "output_tokens": 10}'))
    t = submit(env, "Fix the login redirect")
    assert worker.run_task(t, env.deps).status == "done"
    m = env.store.query("SELECT tokens_in, cost_source FROM run_metrics WHERE task=?", (t.id,))[0]
    assert m["tokens_in"] == 100 and m["cost_source"] == "reported"  # the saved attempt, once
    assert seen["row"]["session"] == "s_abc" and seen["row"]["retain_until"]
    assert seen["usage"] == 1
    assert env.store.query("SELECT COUNT(*) n FROM run_usage WHERE task=?", (t.id,))[0]["n"] == 1


def test_sweep_drops_stale_agent_state_trash(env):
    agent = os.path.join(env.deps.settings.work_dir, ".slcloud-agent")
    os.makedirs(os.path.join(agent, ".trash-t_0123456789ab-deadbeef"))
    os.makedirs(os.path.join(env.deps.settings.work_dir, ".trash-t_0123456789ab-deadbeef"))
    os.makedirs(os.path.join(agent, "t_0123456789cd"))
    worker._expire_retained(env.deps)
    assert not [n for n in os.listdir(agent) if n.startswith(".trash")]
    assert not [n for n in os.listdir(env.deps.settings.work_dir) if n.startswith(".trash")]


def test_late_finalizer_leaves_a_newer_attempt_alone(env, monkeypatch):
    """Another worker reopens, claims and finishes the run before this attempt's finalizer runs: the
    finalizer must not overwrite the newer session or metrics, or remove the newer attempt's dir."""
    real_gen, recorded = worker._same_gen, []

    def newer_attempt_first(deps, task_id, gen):
        if not recorded:
            recorded.append("newer")
            env.eng.reopen(task_id, env.chris, "again")
            env.eng.claim()
            env.eng.transition(task_id, "done", session="s_new")
            env.store.exec("UPDATE tasks SET retain_until=NULL WHERE id=?", (task_id,))
        return real_gen(deps, task_id, gen)

    monkeypatch.setattr(worker, "_same_gen", newer_attempt_first)
    monkeypatch.setattr(worker, "_record_metrics", lambda *a: recorded.append("metrics"))
    t = submit(env, "Fix the login redirect")
    assert worker.run_task(t, env.deps).status == "done"
    r = row(env, t.id)
    assert r["session"] == "s_new" and r["retain_until"] is None
    assert os.path.isdir(run_dir(env, t.id))
    assert recorded == ["newer"]  # the old attempt's metrics are not recorded over the newer one's
