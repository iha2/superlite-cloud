import os
import threading
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

from slcloud import ownership, previews, recovery
from slcloud.engine import Engine
from slcloud.store import Store

REAL = os.environ.get("SUPERLITE_REAL") == "1"


class Runner:
    def __init__(self):
        self.boxes = {}  # name -> (run, worker)
        self.stuck, self.broken, self.down = set(), set(), False
        self.calls, self.on_remove = [], lambda name: None

    def labelled(self):
        if self.down:
            raise RuntimeError("cannot connect")
        return [(n, run, w) for n, (run, w) in list(self.boxes.items())]

    def remove(self, name):
        self.calls.append(name)
        self.on_remove(name)
        if name in self.broken:
            raise OSError("boom")
        if name in self.stuck:
            return False
        self.boxes.pop(name, None)
        return True


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    c = types.SimpleNamespace()
    data = str(tmp_path)
    c.store = Store(str(tmp_path / "db.sqlite"))
    if "worker" not in {r["name"] for r in c.store.query("PRAGMA table_info(tasks)")}:
        c.store.exec("ALTER TABLE tasks ADD COLUMN worker TEXT")
    engine = Engine(c.store)
    c.moves = []
    if REAL:
        c.me = ownership.hold(data)
        c.other = ownership.hold(data)
    else:
        c.me, c.other = "me", "other"
        monkeypatch.setattr(ownership, "alive", lambda d, w: w in (c.me, c.other))

        def recover(task_id, worker, retain_until):
            c.moves.append((task_id, worker, retain_until))
            n = c.store.exec("UPDATE tasks SET status='queued' WHERE id=? AND status='running' "
                             "AND worker IS ?", (task_id, worker))
            return "queued" if n else None

        engine = types.SimpleNamespace(store=c.store, recover=recover)
    c.runner = Runner()
    c.deps = types.SimpleNamespace(
        engine=engine, runner=c.runner, worker_id=c.me, clock=lambda: 1_700_000_000.0,
        settings=types.SimpleNamespace(data_dir=data, retain_hours=12))

    def task(tid, worker="dead", status="running", box=None, row=None):
        c.store.exec("INSERT INTO tasks(id,workspace,repo,prompt,agent,base,status,created,updated,name,owner,worker) "
                     "VALUES(?,'w','r','p','claude','main',?,?,?,?,'m',?)",
                     (tid, status, tid, tid, tid, worker))
        if box:
            c.runner.boxes[box] = (tid, worker or "")
        if row:
            previews.record_sandbox(c.store, tid, row)

    c.task = task
    c.status = lambda tid: c.store.query("SELECT status FROM tasks WHERE id=?", (tid,))[0]["status"]
    c.rows = lambda: {r["container"] for r in c.store.query("SELECT container FROM sandboxes")}
    return c


def test_sandbox_removed_before_requeue(ctx):
    ctx.task("red", box="slcloud-a", row="slcloud-a")
    seen = []
    ctx.runner.on_remove = lambda name: seen.append(ctx.status("red"))
    assert recovery.recover(ctx.deps) == [("red", "queued")]
    assert seen == ["running"] and ctx.runner.boxes == {} and ctx.rows() == set()
    if not REAL:
        until = datetime.fromtimestamp(1_700_000_000, timezone.utc) + timedelta(hours=12)
        assert ctx.moves == [("red", "dead", until.isoformat())]


def test_no_retention(ctx):
    ctx.deps.settings.retain_hours = 0
    ctx.task("red", worker=None)
    assert recovery.recover(ctx.deps) == [("red", "queued")]
    if not REAL:
        assert ctx.moves == [("red", None, None)]


def test_not_requeued_while_sandbox_remains(ctx):
    ctx.task("red", box="slcloud-a", row="slcloud-a")
    ctx.runner.stuck.add("slcloud-a")
    assert recovery.recover(ctx.deps) == []
    assert ctx.status("red") == "running" and ctx.rows() == {"slcloud-a"}


@pytest.mark.parametrize("status", ["done", "failed", "cancelled"])
def test_ended_run_sandbox_swept(ctx, status):
    ctx.task("red", status=status, box="slcloud-a", row="slcloud-a")
    assert recovery.recover(ctx.deps) == []
    assert ctx.runner.boxes == {} and ctx.rows() == set() and ctx.status("red") == status


def test_live_worker_untouched(ctx):
    ctx.task("red", worker=ctx.other, box="slcloud-a", row="slcloud-a")
    ctx.task("old", worker=ctx.other, status="done", box="slcloud-b", row="slcloud-b")
    ctx.task("bare", worker=ctx.me, row="slcloud-c")
    assert recovery.recover(ctx.deps) == []
    assert ctx.runner.calls == [] and ctx.status("red") == ctx.status("bare") == "running"
    assert ctx.rows() == {"slcloud-a", "slcloud-b", "slcloud-c"}


@pytest.mark.parametrize("worker,status", [(None, "running"), ("", "running"), ("dead", "running"),
                                           (None, "done")])
def test_unlabelled_sandbox_from_before_upgrade_removed(ctx, worker, status):
    ctx.task("red", worker=worker, status=status, row="slcloud-old")
    recovery.recover(ctx.deps)
    assert ctx.runner.calls == ["slcloud-old"] and ctx.rows() == set()


def test_unlabelled_left_alone(ctx):
    ctx.task("wait", worker=None, status="waiting", row="slcloud-w")
    ctx.task("app", worker=None, row="app-web")
    recovery.recover(ctx.deps)
    assert ctx.runner.calls == [] and ctx.rows() == {"slcloud-w", "app-web"}


def test_unlabelled_stuck_not_requeued(ctx):
    ctx.task("red", row="slcloud-old")
    ctx.runner.stuck.add("slcloud-old")
    assert recovery.recover(ctx.deps) == [] and ctx.status("red") == "running"


def test_runtime_down_raises(ctx):
    ctx.task("red", row="slcloud-a")
    ctx.runner.down = True
    with pytest.raises(RuntimeError):
        recovery.recover(ctx.deps)
    assert ctx.status("red") == "running" and ctx.rows() == {"slcloud-a"}


def test_one_bad_run_does_not_stop_others(ctx):
    ctx.task("bad", box="slcloud-a")
    ctx.task("good", box="slcloud-b")
    ctx.runner.broken.add("slcloud-a")
    assert recovery.recover(ctx.deps) == [("good", "queued")]
    assert ctx.status("bad") == "running"


def test_database_unlocked_while_removing(ctx):
    ctx.task("red", box="slcloud-a")
    got = []

    def probe(name):
        def ask():
            got.append(ctx.store.query("SELECT 1 AS x"))
        t = threading.Thread(target=ask, daemon=True)
        t.start()
        t.join(30)

    ctx.runner.on_remove = probe
    recovery.recover(ctx.deps)
    assert got


def test_remove_own_parallel(ctx):
    ctx.task("a", worker=ctx.me, box="slcloud-a", row="slcloud-a")
    ctx.task("b", worker=ctx.me, box="slcloud-b", row="slcloud-b")
    ctx.task("c", worker=ctx.other, box="slcloud-c", row="slcloud-c")
    barrier = threading.Barrier(2, timeout=30)  # passes only if both removals run at once
    ctx.runner.on_remove = lambda name: barrier.wait()
    assert recovery.remove_own(ctx.deps, 15) is True
    assert list(ctx.runner.boxes) == ["slcloud-c"] and ctx.rows() == {"slcloud-c"}


def test_remove_own_lists_again(ctx):
    ctx.task("a", worker=ctx.me, box="slcloud-a")

    def late(name):
        if name == "slcloud-a":
            ctx.runner.boxes["slcloud-late"] = ("a", ctx.me)

    ctx.runner.on_remove = late
    assert recovery.remove_own(ctx.deps, 15) is True
    assert ctx.runner.boxes == {}


@pytest.mark.parametrize("how", ["stuck", "down", "hung"])
def test_remove_own_gives_up(ctx, how):
    ctx.task("a", worker=ctx.me, box="slcloud-a", row="slcloud-a")
    release = threading.Event()
    if how == "stuck":
        ctx.runner.stuck.add("slcloud-a")
    elif how == "down":
        ctx.runner.down = True
    else:
        ctx.runner.on_remove = lambda name: release.wait(30)
    start = time.monotonic()
    try:
        assert recovery.remove_own(ctx.deps, 0.5) is False
        assert time.monotonic() - start < 10
    finally:
        release.set()


def test_other_installations_sandbox_left_alone(ctx):
    ctx.runner.boxes["slcloud-theirs"] = ("t_elsewhere", "their-worker")
    assert recovery.recover(ctx.deps) == []
    assert ctx.runner.calls == [] and "slcloud-theirs" in ctx.runner.boxes


def test_remove_own_gives_up_on_hung_listing(ctx):
    release = threading.Event()
    ctx.runner.labelled = lambda: release.wait(30) and []
    start = time.monotonic()
    try:
        assert recovery.remove_own(ctx.deps, 0.5) is False
        assert time.monotonic() - start < 10
    finally:
        release.set()


def test_third_crash_with_retention_off_keeps_the_checkout_12_hours(ctx):
    ctx.deps.settings.retain_hours = 0
    ctx.task("red", worker=None)
    ctx.deps.engine.store.exec("UPDATE tasks SET recoveries=2")
    recovery.recover(ctx.deps)
    until = datetime.fromtimestamp(1_700_000_000, timezone.utc) + timedelta(hours=12)
    if not REAL:
        assert ctx.moves == [("red", None, until.isoformat())]
    else:
        assert ctx.deps.engine.store.query("SELECT retain_until FROM tasks")[0]["retain_until"] == until.isoformat()
