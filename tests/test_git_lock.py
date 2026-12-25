"""Host git leads its own session and outlives a SIGKILLed worker on a bare host: recovery ends it, or
waits for it, before it requeues the run. Real processes and a script standing in for a slow git."""
import fcntl
import os
import signal
import stat
import subprocess
import sys
import textwrap
import threading
import time
import types
from pathlib import Path

import pytest

from slcloud import capacity, ownership, recovery, supervisor, worker
from slcloud.engine import Engine
from slcloud.store import Store

SRC = str(Path(ownership.__file__).resolve().parents[1])

# Waits for its record (at most 5 s), then writes until killed. "gc" in argv[1]: leaves a detached
# helper that inherits its descriptors, as git's auto-gc does.
GIT = '''\
#!{py}
import glob, os, subprocess, sys, time
state, workers = {state!r}, {workers!r}
end = time.monotonic() + 5
while time.monotonic() < end and not any(os.path.getsize(p) for p in glob.glob(workers + "/*.git-*")):
    time.sleep(0.02)
if "gc" in sys.argv[1]:
    gc = subprocess.Popen(["sleep", "60"], start_new_session=True, close_fds=False,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    open(state + "/gc.pid", "w").write(str(gc.pid))
with open(state + "/git.pid.new", "w") as f:
    f.write(str(os.getpid()))
os.rename(state + "/git.pid.new", state + "/git.pid")
if "once" not in sys.argv[1]:
    while time.monotonic() < end + 60:
        open(state + "/writes", "a").write("x")
        time.sleep(0.05)
'''

# A real worker whose publisher thread runs host git.
WORKER = '''\
import sys, types
sys.path.insert(0, sys.argv[1])
from slcloud import capacity, recovery, repocache, supervisor, worker
from slcloud.engine import Engine
from slcloud.store import Store
data, git, mode = sys.argv[2], sys.argv[3], sys.argv[4]
capacity.limit = lambda n, m: (1, "test")
recovery.recover = lambda deps: []
recovery.remove_own = lambda deps, t: True
worker.upkeep = lambda deps: None
done = []
def publish(deps):
    if not done:
        done.append(1)
        repocache.run([git, mode], capture_output=True)
        print("returned", flush=True)
    return False
worker.publish_pending = publish
runner = types.SimpleNamespace(machine=lambda: None, labelled=lambda: [], remove=lambda name: True)
deps = worker.Deps(Engine(Store(data + "/db.sqlite")), None, runner,
                   types.SimpleNamespace(data_dir=data, max_runs=1, retain_hours=12))
supervisor.serve(deps, 0.05, lambda: False)
'''


def until(cond, secs=30):
    end = time.monotonic() + secs
    while not cond():
        assert time.monotonic() < end
        time.sleep(0.02)


def running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def host(tmp_path):
    state, data = tmp_path / "state", tmp_path / "data"
    state.mkdir()
    data.mkdir()
    git = tmp_path / "git"
    git.write_text(textwrap.dedent(GIT).format(py=sys.executable, state=str(state), workers=str(data / "workers")))
    git.chmod(git.stat().st_mode | stat.S_IEXEC)
    store = Store(str(data / "db.sqlite"))
    runner = types.SimpleNamespace(labelled=lambda: [], remove=lambda name: True)
    deps = types.SimpleNamespace(
        engine=Engine(store), runner=runner, worker_id="me", clock=lambda: 1_700_000_000.0,
        settings=types.SimpleNamespace(data_dir=str(data), retain_hours=12))
    h = types.SimpleNamespace(deps=deps, data=str(data), state=state, store=store, kill=[])

    def orphan(worker):
        store.exec("INSERT INTO tasks(id,workspace,repo,prompt,agent,base,status,created,updated,name,"
                   "owner,worker) VALUES('t1','w','r','p','claude','main','running','t1','t1','red','m',?)",
                   (worker,))

    def workers():
        return {n for n in os.listdir(data / "workers") if len(n) == 32} if (data / "workers").exists() else set()

    def start(mode="slow"):
        others = workers()
        h.child = subprocess.Popen([sys.executable, "-c", WORKER, SRC, str(data), str(git), mode],
                                   stdout=subprocess.PIPE, text=True)
        until(lambda: (state / "git.pid").exists())
        h.git = int((state / "git.pid").read_text())
        h.kill.append(h.git)
        (h.worker,) = workers() - others

    def kill_worker():
        os.kill(h.child.pid, signal.SIGKILL)
        h.child.wait(timeout=30)
        h.child.stdout.close()

    def crash():
        kill_worker()
        orphan(h.worker)

    h.orphan, h.start, h.crash, h.child = orphan, start, crash, None
    h.kill_worker = kill_worker
    h.records = lambda: [n for n in os.listdir(data / "workers") if ".git-" in n]
    h.status = lambda: store.query("SELECT status FROM tasks")[0]["status"]
    yield h
    if h.child and h.child.poll() is None:
        h.child.kill()
        h.child.wait(timeout=30)
    for pid in h.kill:
        if running(pid):
            os.kill(pid, signal.SIGKILL)


def test_recovery_ends_the_git_of_a_killed_worker_before_it_requeues(host):
    host.start()
    host.crash()
    assert running(host.git)
    assert recovery.recover(host.deps) == [("red", "queued")]
    until(lambda: not running(host.git), 2)


def test_a_finished_git_leaves_no_lock_though_its_auto_gc_lives_on(host):
    host.start("gc once")
    until(lambda: host.child.stdout.readline().strip() == "returned")
    gc = int((host.state / "gc.pid").read_text())
    host.kill.append(gc)
    assert running(gc) and host.records() == []


def test_a_detached_auto_gc_does_not_delay_recovery(host):
    host.start("gc")
    gc = int((host.state / "gc.pid").read_text())
    host.kill.append(gc)
    host.crash()
    os.kill(host.git, signal.SIGKILL)  # git itself has finished; only its gc holds the lock
    until(lambda: not running(host.git))
    started = time.monotonic()
    assert recovery.recover(host.deps) == [("red", "queued")]
    assert time.monotonic() - started < 2.5 and running(gc)


@pytest.mark.parametrize("record", ["{pid} not-when-it-started\n", ""], ids=["reused-pid", "no-pid-yet"])
def test_an_unproven_git_is_never_signalled_only_waited_for(host, monkeypatch, caplog, record):
    other = subprocess.Popen(["sleep", "60"], start_new_session=True)  # has the recorded pid now
    host.kill.append(other.pid)
    workers = Path(host.data) / "workers"
    workers.mkdir(exist_ok=True)
    path = workers / "dead.git-1"
    path.write_text(record.format(pid=other.pid))
    held = open(path)
    fcntl.flock(held, fcntl.LOCK_EX)
    host.orphan("dead")
    monkeypatch.setattr(recovery, "_LAUNCH_WAIT", 0.5)
    try:
        assert recovery.recover(host.deps) == [] and host.status() == "running"
        monkeypatch.setattr(recovery, "_LAUNCH_BOUND", 0)
        assert recovery.recover(host.deps) == [("red", "queued")]
        assert other.poll() is None and "still held" in caplog.text
    finally:
        held.close()
        other.kill()
        other.wait(timeout=30)


class NextWorker:
    """The next worker, its real loop in a thread. `seen` holds, per claim, publish and upkeep, whether
    the old git was still writing then."""

    def __init__(self, host, monkeypatch):
        self.host, self.seen, self.stopped = host, [], threading.Event()
        monkeypatch.setattr(capacity, "limit", lambda n, m: (1, "test"))
        monkeypatch.setattr(recovery, "remove_own", lambda deps, t: True)
        monkeypatch.setattr(worker, "publish_pending", lambda deps: self.note("publish"))
        monkeypatch.setattr(worker, "upkeep", lambda deps: self.note("upkeep"))
        engine = Engine(host.store)
        monkeypatch.setattr(engine, "claim", lambda: self.note("claim"))
        runner = types.SimpleNamespace(machine=lambda: None, labelled=lambda: [], remove=lambda name: True)
        deps = worker.Deps(engine, None, runner,
                           types.SimpleNamespace(data_dir=host.data, max_runs=1, retain_hours=12))
        self.thread = threading.Thread(target=supervisor.serve, args=(deps, 0.05, self.stopped.is_set),
                                       daemon=True)

    def writing(self):
        path = self.host.state / "writes"
        before = path.stat().st_size if path.exists() else 0
        time.sleep(0.2)
        return (path.stat().st_size if path.exists() else 0) != before

    def note(self, what):
        self.seen.append((what, self.writing()))

    def steps(self):
        return {what for what, _ in self.seen}

    def stop(self):
        self.stopped.set()
        self.thread.join(20)
        assert not self.thread.is_alive()


def test_the_next_worker_ends_a_git_no_running_run_shows(host, monkeypatch):
    host.start()  # publishing: no run is `running`
    host.kill_worker()
    assert running(host.git)
    following = NextWorker(host, monkeypatch)
    following.thread.start()
    until(lambda: following.steps() == {"claim", "publish", "upkeep"})
    following.stop()
    assert not any(still for _, still in following.seen), following.seen
    until(lambda: not running(host.git), 2)


def test_a_worker_that_dies_later_has_its_git_ended_too(host, monkeypatch):
    monkeypatch.setattr(supervisor, "RECOVER_EVERY", 0.2)
    following = NextWorker(host, monkeypatch)
    following.thread.start()
    until(lambda: "claim" in following.steps())
    host.start()
    assert running(host.git)  # its worker lives
    host.kill_worker()
    until(lambda: not running(host.git), 10)
    following.stop()


def test_nothing_starts_while_an_unproven_git_holds_and_a_stop_ends_the_wait(host, monkeypatch):
    workers = Path(host.data) / "workers"
    workers.mkdir()
    (workers / "dead.git-1").write_text("")
    held = open(workers / "dead.git-1")
    fcntl.flock(held, fcntl.LOCK_EX)
    monkeypatch.setattr(recovery, "_LAUNCH_WAIT", 0.3)
    try:
        following = NextWorker(host, monkeypatch)
        following.thread.start()
        time.sleep(1.5)
        assert following.seen == [] and (workers / "dead.git-1").exists()  # nor swept by `hold`
        started = time.monotonic()
        following.stop()
        assert time.monotonic() - started < 2 and following.seen == []

        following = NextWorker(host, monkeypatch)
        following.thread.start()
        time.sleep(0.5)
        assert following.seen == []
        fcntl.flock(held, fcntl.LOCK_UN)
        until(lambda: following.steps() == {"claim", "publish", "upkeep"}, 10)
        following.stop()
    finally:
        held.close()
