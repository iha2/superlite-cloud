"""A `docker run` client outlives a SIGKILLed worker on a bare host, and may create its container after
the next worker has listed. Real processes and a script standing in for docker; no container runtime."""
import json
import os
import signal
import stat
import subprocess
import sys
import textwrap
import time
import types
from pathlib import Path

import pytest

from slcloud import ownership, recovery
from slcloud.engine import Engine
from slcloud.sandbox import DockerRunner, Job
from slcloud.store import Store

SRC = str(Path(ownership.__file__).resolve().parents[1])

# `run` registers its container once the gate file is there, and stays attached until it is removed.
DOCKER = '''\
#!{py}
import json, os, sys, time
state, args = {state!r}, sys.argv[1:]
box = lambda name: os.path.join(state, name + ".box")

if args[0] == "run":
    name = args[args.index("--name") + 1]
    labels = dict(a.split("=", 1) for prev, a in zip(args, args[1:]) if prev == "--label")
    with open(os.path.join(state, "client.pid"), "w") as f:
        f.write(str(os.getpid()))
    while not os.path.exists(os.path.join(state, "gate")):
        time.sleep(0.02)
    with open(box(name) + ".new", "w") as f:
        json.dump(labels, f)
    os.rename(box(name) + ".new", box(name))
    while os.path.exists(box(name)):
        time.sleep(0.02)
elif args[0] == "ps":
    print("\\n".join(x[:-4] for x in os.listdir(state) if x.endswith(".box")))
elif args[0] == "inspect":
    for name in args[3:]:
        if os.path.exists(box(name)):
            print("/" + name + "\\t" + open(box(name)).read())
elif args[0] == "rm":
    try:
        os.remove(box(args[-1]))
    except FileNotFoundError:
        sys.exit("Error: No such container")
'''

# A worker: holds its locks, launches one sandbox of run t1, and waits to be killed.
WORKER = '''\
import sys, time
sys.path.insert(0, sys.argv[1])
from slcloud import ownership
from slcloud.sandbox import DockerRunner, Job
w = ownership.hold(sys.argv[2])
p = DockerRunner(docker_bin=sys.argv[3]).start(Job(image="img", command=["agent"], env={}, workdir=sys.argv[2],
                                                   labels={"slcloud.run": "t1", "slcloud.worker": w}))
print(w, flush=True)
time.sleep(60)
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
    state = tmp_path / "runtime"
    state.mkdir()
    docker = tmp_path / "docker"
    docker.write_text(textwrap.dedent(DOCKER).format(py=sys.executable, state=str(state)))
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    data = str(tmp_path / "data")
    os.makedirs(data)
    store = Store(str(tmp_path / "db.sqlite"))
    engine = Engine(store)
    deps = types.SimpleNamespace(
        engine=engine, runner=DockerRunner(docker_bin=str(docker)), worker_id="me",
        clock=lambda: 1_700_000_000.0, settings=types.SimpleNamespace(data_dir=data, retain_hours=12))
    h = types.SimpleNamespace(deps=deps, data=data, state=state, docker=str(docker), store=store)

    def crash(gate):
        """A worker launches a sandbox and is SIGKILLed; `gate`: the container exists by then."""
        if gate:
            h.open_gate()
        child = subprocess.Popen([sys.executable, "-c", WORKER, SRC, data, str(docker)],
                                 stdout=subprocess.PIPE, text=True)
        try:
            h.worker = child.stdout.readline().strip()
            until(lambda: (state / "client.pid").exists() and (state / "client.pid").read_text())
            h.client = int((state / "client.pid").read_text())
            if gate:
                until(h.boxes)
            store.exec("INSERT INTO tasks(id,workspace,repo,prompt,agent,base,status,created,updated,name,"
                       "owner,worker) VALUES('t1','w','r','p','claude','main','running','t1','t1','red','m',?)",
                       (h.worker,))
        finally:
            os.kill(child.pid, signal.SIGKILL)
            child.wait(timeout=30)
            child.stdout.close()

    h.client, h.crash = None, crash
    h.open_gate = lambda: (state / "gate").write_text("")
    h.boxes = lambda: [x for x in os.listdir(state) if x.endswith(".box")]
    h.status = lambda: store.query("SELECT status FROM tasks")[0]["status"]
    yield h
    if h.client and running(h.client):
        os.kill(h.client, signal.SIGKILL)


def test_no_requeue_while_a_late_container_may_still_come(host, monkeypatch):
    monkeypatch.setattr(recovery, "_LAUNCH_WAIT", 0.5, raising=False)
    host.crash(gate=False)
    assert recovery.recover(host.deps) == [] and host.status() == "running"
    assert ownership.launching(host.data, host.worker)
    host.open_gate()
    until(host.boxes)  # the dead worker's client creates its container after all
    monkeypatch.setattr(recovery, "_LAUNCH_WAIT", 30, raising=False)
    assert recovery.recover(host.deps) == [("red", "queued")]
    assert not host.boxes() and not ownership.launching(host.data, host.worker)


def test_an_ordinary_crash_recovers_in_one_pass(host):
    host.crash(gate=True)  # its client is attached to the running container
    started = time.monotonic()
    assert recovery.recover(host.deps) == [("red", "queued")]
    assert time.monotonic() - started < 2.5 and not host.boxes()
    until(lambda: not running(host.client))


def test_a_lock_held_past_the_bound_is_given_up_on(host, monkeypatch, caplog):
    monkeypatch.setattr(recovery, "_LAUNCH_WAIT", 0, raising=False)
    host.crash(gate=False)  # the holder never ends, as a long-lived helper would not
    assert recovery.recover(host.deps) == [] and host.status() == "running"
    monkeypatch.setattr(recovery, "_LAUNCH_BOUND", 0, raising=False)
    assert recovery.recover(host.deps) == [("red", "queued")]
    assert "still held" in caplog.text


def test_only_a_container_launch_inherits_the_lock(host, tmp_path):
    seen = {}

    def run(argv, **kw):
        seen[argv[1]] = "pass_fds" in kw
        return subprocess.CompletedProcess(argv, 0, "", "")

    def popen(argv, **kw):
        seen["start"] = "pass_fds" in kw
        return subprocess.Popen(["true"], **kw)

    ownership.hold(str(tmp_path / "other"))
    runner = DockerRunner(run=run, popen=popen)
    job = Job(image="img", command=["x"], env={}, workdir=str(tmp_path))
    runner.run(job)
    runner.start(job).wait()
    runner.labelled()
    runner.remove("slcloud-x")
    assert seen == {"run": True, "start": True, "ps": False, "kill": False, "rm": False}


def test_the_sweep_keeps_a_launch_lock_still_held(host):
    host.crash(gate=False)
    workers = Path(host.data) / "workers"
    assert (workers / host.worker).exists() and (workers / f"{host.worker}.launch").exists()
    ownership.hold(host.data)  # sweeps the dead worker's files
    assert not (workers / host.worker).exists() and (workers / f"{host.worker}.launch").exists()
    os.kill(host.client, signal.SIGKILL)
    until(lambda: not ownership.launching(host.data, host.worker))
    ownership.hold(host.data)
    assert not (workers / f"{host.worker}.launch").exists()
