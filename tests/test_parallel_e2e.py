"""Acceptance checks of parallel runs: a real worker process, a fake `claude`, a local remote.

Every scenario has its own data folder, remote and worker. The selected ones all start at once, each on a
thread; each test reports its scenario's outcome.
"""

import os
import shutil
import signal
import stat
import subprocess
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest

from repo_helpers import REPO, register_repo
from slcloud import app as slapp
from slcloud import members, repocache, worker
from slcloud import engine as slengine
from slcloud.config import load_settings
from slcloud.store import Store
from slcloud.vault import Vault

API = "https://github.com/acme/api"
TESTS = Path(__file__).parent
SRC = Path(worker.__file__).parents[1]
# How long a state may take to be reached. Only a hang should hit it: runs on one repo take turns to clone,
# so on a busy machine ten launches alone can take over a minute.
SLOW = 120

# Stream-json agent: one step of work.txt per 0.2 s up to the prompt's "steps N" (or a `finish` file),
# going on from the lines already there. It dies as soon as its stdin closes.
FAKE_CLAUDE = textwrap.dedent("""\
    #!{py}
    import json, os, sys, threading, time

    def say(o):
        print(json.dumps(o), flush=True)

    def add(path, line):
        with open(path, "a") as f:
            f.write(line + "\\n")

    tid = os.path.basename(os.getcwd())
    mine = os.path.join({agents!r}, tid)
    resumed = sys.argv[sys.argv.index("--resume") + 1] if "--resume" in sys.argv else "-"
    add(mine, "%d %s" % (os.getpid(), resumed))
    sid = "s-" + tid

    def replay(line):
        text = json.loads(line)["message"]["content"]
        say({{"type": "user", "isReplay": True, "message": {{"role": "user", "content": text}}}})
        return text

    first = sys.stdin.readline()
    if not first:
        os._exit(1)
    prompt = replay(first)
    if not os.path.exists(mine + ".target"):
        add(mine + ".target", prompt.split()[1])
    target = int(open(mine + ".target").read())
    tdir = os.path.join(os.environ["HOME"], ".claude", "projects", "-work")
    os.makedirs(tdir, exist_ok=True)
    add(os.path.join(tdir, sid + ".jsonl"), "{{}}")
    say({{"type": "assistant", "session_id": sid, "message": {{"content": [
        {{"type": "text", "text": "working"}}]}}}})

    def listen():
        for line in sys.stdin:
            add(mine + ".nudges", replay(line))
        os._exit(0)

    threading.Thread(target=listen, daemon=True).start()
    done = len(open("work.txt").readlines()) if os.path.exists("work.txt") else 0
    finish = [os.path.join({agents!r}, "finish"), mine + ".finish"]
    while done < target and not any(map(os.path.exists, finish)):
        time.sleep(0.2)
        done += 1
        add("work.txt", "step %d" % done)
    say({{"type": "result", "session_id": sid, "result": "all done", "is_error": False}})
    threading.Event().wait()
""")

FAKE_CLI = textwrap.dedent("""\
    import subprocess, sys
    a = sys.argv[1:]
    if a[1] == "create":
        subprocess.run(["git", "checkout", "-q", "-b", "superlite/sessions/" + a[a.index("--slug") + 1]], check=True)
""")

# The worker process: app.run_worker with the fake CLI, a short poll and the local remote.
CHILD = textwrap.dedent("""\
    import dataclasses, os, sys
    import pytest
    from repo_helpers import serve_remote
    from slcloud import app
    from slcloud.config import load_settings
    from slcloud.sandbox import ProcessRunner

    remote, cli = sys.argv[1:]
    patch = pytest.MonkeyPatch()
    for url in {urls!r}:
        serve_remote(patch, remote, url)
    real = app._parts

    def parts(settings, runner=None):
        out = real(settings, runner)
        out[-1].cli, out[-1].poll = [sys.executable, cli], 0.05
        return out

    app._parts = parts
    # No git credential on a local remote, and these scenarios are not about pull requests.
    settings = dataclasses.replace(load_settings(dict(os.environ)), require_pr=False)
    app.run_worker(settings, runner=ProcessRunner(), poll=0.05)
""")


def until(cond, what, timeout=SLOW):
    end = time.monotonic() + timeout
    while not (got := cond()):
        assert time.monotonic() < end, f"timed out waiting for {what}"
        time.sleep(0.03)
    return got


def alive(pid):
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def steps(n):
    return [f"step {k}" for k in range(1, n + 1)]


def read_lines(path):
    try:
        return Path(path).read_text().splitlines()
    except FileNotFoundError:
        return []


class World:
    def __init__(self, root):
        self.root, self.agents_dir = root, root / "agents"
        for d in (root / "bin", root / "home", self.agents_dir):
            d.mkdir()
        claude = root / "bin" / "claude"
        claude.write_text(FAKE_CLAUDE.format(py=sys.executable, agents=str(self.agents_dir)))
        claude.chmod(claude.stat().st_mode | stat.S_IEXEC)
        (root / "cli.py").write_text(FAKE_CLI)
        (root / "child.py").write_text(CHILD.format(urls=(REPO, API)))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("SLCLOUD_", "GIT_"))}
        self.env.update(HOME=str(root / "home"), PATH=f"{root / 'bin'}:{os.environ['PATH']}",
                        PYTHONPATH=f"{SRC}{os.pathsep}{TESTS}", SLCLOUD_DATA=str(root / "d"),
                        SLCLOUD_MASTER_KEY="k", SLCLOUD_SANDBOX="process")
        self._make_remote()
        self.st = load_settings(self.env)
        slapp.init_workspace(self.st, "team", member="chris")
        self.store = Store(self.st.db_path)
        self.engine = slengine.Engine(self.store)
        row = self.store.query("SELECT id, workspace FROM members WHERE handle='chris'")[0]
        self.member, self.ws = row["id"], row["workspace"]
        members.set_email(self.store, self.member, "chris@example.com")
        for url in (REPO, API):
            register_repo(self.store, self.ws, self.member, url)
        Vault(self.store, "k").set(self.ws, "anthropic", "sk-dummy-1234")
        self.proc, self.starts = None, 0
        self.overlaps, self.over = [], threading.Event()
        self.watcher = threading.Thread(target=self._watch, daemon=True)

    def _git(self, *args, cwd=None):
        env = {**self.env, **{f"GIT_{who}_{what}": "t@t" for who in ("AUTHOR", "COMMITTER")
                              for what in ("NAME", "EMAIL")}}
        return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout

    def _make_remote(self):
        seed = self.root / "seed"
        self._git("init", "-q", "-b", "main", str(seed))
        (seed / "a.txt").write_text("a")
        self._git("add", "-A", cwd=seed)
        self._git("commit", "-qm", "init", cwd=seed)
        self._git("clone", "-q", "--bare", str(seed), str(self.root / "remote.git"))

    # the worker process

    def _spawn(self, **env):
        self.starts += 1
        self.log = self.root / f"worker{self.starts}.log"
        with open(self.log, "w") as out:
            self.proc = subprocess.Popen(
                [sys.executable, str(self.root / "child.py"), str(self.root / "remote.git"),
                 str(self.root / "cli.py")], env={**self.env, **env}, stdout=out, stderr=subprocess.STDOUT)

    def up(self, **env):
        self._spawn(**env)

        def started():
            assert self.proc.poll() is None, self.log.read_text()
            return " started: up to " in self.log.read_text()

        until(started, "the worker up")

    # runs

    def send(self, name, n, repo=REPO):
        return self.engine.submit(self.ws, repo, f"steps {n}", "claude", "main",
                                  owner=self.member, name=name).id

    def row(self, tid):
        return self.store.query("SELECT * FROM tasks WHERE id=?", (tid,))[0]

    def status(self, *tids):
        return [self.row(t)["status"] for t in tids]

    def done(self, *tids):
        def check():
            got = self.status(*tids)
            assert not {"failed", "cancelled"} & set(got), (got, self.log.read_text()[-3000:])
            return got == ["done"] * len(tids)

        until(check, "runs done")

    def went(self, tid, status):
        """When the worker recorded the run's first change to `status`."""
        at = self.store.query("SELECT at FROM events WHERE task=? AND kind='status' AND data LIKE ? ORDER BY id",
                              (tid, f'%"to": "{status}"%'))[0]["at"]
        return datetime.fromisoformat(at).timestamp()

    def takes_over(self, waiting, ended):
        """`waiting` starts once `ended` frees its slot, within 2 s by the worker's own times (usually some
        ms): a slow machine delays what this process sees by far more."""
        until(lambda: self.status(waiting) != ["queued"], "the waiting run starting")
        gap = self.went(waiting, "running") - self.went(ended, "done")
        assert 0 <= gap < 2, f"started {gap:.3f} s after the slot's run ended"

    def work(self, tid):
        return read_lines(os.path.join(self.st.work_dir, tid, "work.txt"))

    def agents(self, tid):
        """(pid, resumed session) of every agent started for the run, oldest first."""
        return [(int(p), s) for p, s in (x.split() for x in read_lines(self.agents_dir / tid))]

    def pids(self, *tids):
        return [p for t in tids for p, _ in self.agents(t)]

    def live(self, *tids):
        return [p for p in self.pids(*tids) if alive(p)]

    def finish(self, tid=None):
        (self.agents_dir / (f"{tid}.finish" if tid else "finish")).touch()

    def all_pids(self):
        return [int(x.split()[0]) for p in self.agents_dir.iterdir() if "." not in p.name and p.name != "finish"
                for x in read_lines(p) if x.strip()]

    def _watch(self):
        """No run may ever have two agents alive at once."""
        while not self.over.wait(0.03):
            for p in self.agents_dir.glob("t_*"):
                if "." in p.name:
                    continue
                # newest first: an agent seen alive after its successor started is a true overlap
                live = [pid for pid, _ in reversed(self.agents(p.name)) if alive(pid)]
                if len(live) > 1:
                    self.overlaps.append((p.name, live))

    def play(self, scenario):
        self.watcher.start()
        try:
            scenario(self)
        finally:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(SLOW)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(10)
            self.over.set()
            self.watcher.join(5)
            end = time.monotonic() + 30
            while any(map(alive, self.all_pids())) and time.monotonic() < end:
                time.sleep(0.05)
            left = [p for p in self.all_pids() if alive(p)]
            for pid in left:
                os.kill(pid, signal.SIGKILL)
        assert not left, f"agents outlived their worker: {left}"
        assert not self.overlaps, self.overlaps[:3]


def ten_at_once_by_default(w):
    w.up()
    assert "up to 10 runs at once (automatic, machine size unknown)" in w.log.read_text()
    runs = [w.send(f"run_{k}", 1000) for k in range(11)]
    first, last = runs[:10], runs[10]
    until(lambda: w.status(*first) == ["running"] * 10 and len(w.live(*first)) == 10, "ten agents live")
    time.sleep(0.3)  # several polls: the 11th must stay where it is
    assert w.status(*runs) == ["running"] * 10 + ["queued"]
    assert len(w.live(*first)) == 10 and not w.agents(last)
    w.finish(first[0])
    w.done(first[0])
    w.takes_over(last, first[0])
    w.finish()
    w.done(*runs)


def limit_two_queues_third(w):
    w.up(SLCLOUD_MAX_RUNS="2")
    red, blue, green = (w.send(n, 1000) for n in ("red", "blue", "green"))
    until(lambda: len(w.live(red, blue)) == 2, "two agents live")
    time.sleep(0.3)
    assert w.status(red, blue, green) == ["running", "running", "queued"]
    w.finish(red)
    w.done(red)
    w.takes_over(green, red)
    assert w.status(blue) == ["running"]
    w.finish()
    w.done(blue, green)


def bad_limit_refused(w):
    tid = w.send("red", 1)
    for bad in ("0", "abc"):
        w._spawn(SLCLOUD_MAX_RUNS=bad)
        assert w.proc.wait(SLOW) != 0
        assert "SLCLOUD_MAX_RUNS" in w.log.read_text()
        assert w.status(tid) == ["queued"] and w.row(tid)["worker"] is None and not w.agents(tid)


def cancel_and_nudge_hit_one_run(w):
    w.up(SLCLOUD_MAX_RUNS="2")
    red, blue = w.send("red", 1000), w.send("blue", 1000)
    until(lambda: w.work(red) and w.work(blue), "both working")
    [(red_pid, _)], [(blue_pid, _)] = w.agents(red), w.agents(blue)
    w.engine.cancel(w.ws, red)
    w.engine.add_nudge(blue, w.member, "hello blue")
    until(lambda: not alive(red_pid), "red's agent gone")
    until(lambda: read_lines(w.agents_dir / f"{blue}.nudges") == ["hello blue"], "blue nudged")
    assert alive(blue_pid) and not (w.agents_dir / f"{red}.nudges").exists()
    w.finish(blue)
    w.done(blue)
    assert w.status(red) == ["cancelled"]
    assert w.pids(blue) == [blue_pid]


def busy_repo_does_not_block_other(w):
    w.up(SLCLOUD_MAX_RUNS="2")
    with repocache.cache_for(w.st.data_dir, w.ws, REPO).lock():
        red = w.send("red", 2, REPO)
        until(lambda: w.status(red) == ["running"], "red claimed")
        blue = w.send("blue", 2, API)
        w.done(blue)
        assert w.status(red) == ["running"] and not w.agents(red)
    w.done(red)


def stop_then_nudge_continues(w):
    w.up(SLCLOUD_MAX_RUNS="2")
    runs = [w.send("red", 1000), w.send("blue", 1000)]
    until(lambda: all(len(w.work(t)) >= 2 and w.row(t)["session"] for t in runs), "both working")
    w.proc.send_signal(signal.SIGTERM)
    assert w.proc.wait(28) == 0, w.log.read_text()
    assert not w.live(*runs)
    kept = {t: w.work(t) for t in runs}
    for t in runs:
        row = w.row(t)
        assert (row["status"], row["error"], row["session"]) == ("failed", worker.STOPPED, f"s-{t}")
        assert len(kept[t]) >= 2 and kept[t] == steps(len(kept[t]))
        assert "?? work.txt" in w._git("status", "--porcelain", cwd=os.path.join(w.st.work_dir, t))
    w.up(SLCLOUD_MAX_RUNS="2")
    probe = w.send("probe", 1)
    w.done(probe)  # the new worker is claiming, and has left the stopped runs alone
    assert w.status(*runs) == ["failed"] * 2 and len(w.pids(*runs)) == 2
    assert {t: w.work(t) for t in runs} == kept
    for t in runs:
        w.engine.reopen(t, w.member, "carry on")
    until(lambda: all(len(w.work(t)) > len(kept[t]) for t in runs), "both working again")
    w.finish()
    w.done(*runs)
    for t in runs:
        assert w.work(t) == steps(len(w.work(t)))
        assert [s for _, s in w.agents(t)] == ["-", f"s-{t}"]


def crash_continues_twice_then_fails(w):
    w.up(SLCLOUD_MAX_RUNS="2")
    runs = [w.send("red", 1000), w.send("blue", 1000)]

    def working(attempt):
        until(lambda: all(len(w.agents(t)) == attempt for t in runs), f"agents of attempt {attempt}")
        have = {t: len(w.work(t)) for t in runs}
        until(lambda: all(len(w.work(t)) > have[t] and w.row(t)["session"] for t in runs),
              f"work in attempt {attempt}")

    for attempt in (1, 2, 3):
        working(attempt)
        assert [w.row(t)["recoveries"] for t in runs] == [attempt - 1] * 2
        w.proc.kill()
        w.proc.wait(10)
        until(lambda: not w.live(*runs), "the agents gone")
        w.up(SLCLOUD_MAX_RUNS="2")
    until(lambda: w.status(*runs) == ["failed"] * 2, "both failed")
    for t in runs:
        assert w.row(t)["error"] == slengine.CRASHED
        assert len(w.agents(t)) == 3
        w.engine.reopen(t, w.member, "try again")
    working(4)
    assert [w.row(t)["recoveries"] for t in runs] == [0, 0]
    w.finish()
    w.done(*runs)
    for t in runs:
        assert w.work(t) == steps(len(w.work(t)))
        assert [s for _, s in w.agents(t)] == ["-"] + [f"s-{t}"] * 3


SCENARIOS = {f"test_{fn.__name__}": fn for fn in (
    ten_at_once_by_default, limit_two_queues_third, bad_limit_refused, cancel_and_nudge_hit_one_run,
    busy_repo_does_not_block_other, stop_then_nudge_continues, crash_continues_twice_then_fails)}


@pytest.fixture(scope="module")
def outcomes(request, tmp_path_factory):
    wanted = [i.name for i in request.session.items if i.module is request.module]
    worlds = {name: World(tmp_path_factory.mktemp(name)) for name in wanted}
    with ThreadPoolExecutor(len(SCENARIOS)) as pool:
        yield {name: pool.submit(worlds[name].play, SCENARIOS[name]) for name in wanted}


def test_ten_at_once_by_default(outcomes, request):
    outcomes[request.node.name].result()


def test_limit_two_queues_third(outcomes, request):
    outcomes[request.node.name].result()


def test_bad_limit_refused(outcomes, request):
    outcomes[request.node.name].result()


def test_cancel_and_nudge_hit_one_run(outcomes, request):
    outcomes[request.node.name].result()


def test_busy_repo_does_not_block_other(outcomes, request):
    outcomes[request.node.name].result()


def test_stop_then_nudge_continues(outcomes, request):
    outcomes[request.node.name].result()


def test_crash_continues_twice_then_fails(outcomes, request):
    outcomes[request.node.name].result()


# The worker's git: while the flag is there, a clone hangs until a signal ends it.
FAKE_GIT = """#!/bin/sh
case " $* " in *" clone "*) if [ -e {flag} ]; then : > {flag}.cloning; exec sleep 60; fi;; esac
exec {git} "$@"
"""


class OwnGroupWorld(World):
    """The worker leads its own process group, as one started from a terminal does."""

    def _spawn(self, **env):
        self.starts += 1
        self.log = self.root / f"worker{self.starts}.log"
        with open(self.log, "w") as out:
            self.proc = subprocess.Popen(
                [sys.executable, str(self.root / "child.py"), str(self.root / "remote.git"),
                 str(self.root / "cli.py")], env={**self.env, **env}, stdout=out, stderr=subprocess.STDOUT,
                start_new_session=True)


def ctrl_c_records_every_run_as_stopped(w):
    w.__class__ = OwnGroupWorld
    flag = w.root / "hang-clone"
    fake = w.root / "bin" / "git"
    fake.write_text(FAKE_GIT.format(flag=flag, git=shutil.which("git")))
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    w.up(SLCLOUD_MAX_RUNS="3")
    runs = [w.send("red", 1000), w.send("blue", 1000)]
    until(lambda: all(len(w.work(t)) >= 2 for t in runs), "both working")
    flag.touch()
    runs.append(w.send("green", 1000))  # caught in the worker's own git
    until(Path(f"{flag}.cloning").exists, "green cloning")
    os.killpg(w.proc.pid, signal.SIGINT)
    assert w.proc.wait(28) == 0, w.log.read_text()
    got = {w.row(t)["name"]: (w.row(t)["status"], w.row(t)["error"]) for t in runs}
    assert got == {n: ("failed", worker.STOPPED) for n in ("red", "blue", "green")}, w.log.read_text()


SCENARIOS["test_ctrl_c_records_every_run_as_stopped"] = ctrl_c_records_every_run_as_stopped


def test_ctrl_c_records_every_run_as_stopped(outcomes, request):
    outcomes[request.node.name].result()


def closed_terminal_records_every_run_as_stopped(w):
    w.__class__ = OwnGroupWorld
    w.up(SLCLOUD_MAX_RUNS="2")
    runs = [w.send("red", 1000), w.send("blue", 1000)]
    until(lambda: all(len(w.work(t)) >= 2 for t in runs), "both working")
    os.killpg(w.proc.pid, signal.SIGHUP)
    assert w.proc.wait(28) == 0, w.log.read_text()
    got = {w.row(t)["name"]: (w.row(t)["status"], w.row(t)["error"]) for t in runs}
    assert got == {n: ("failed", worker.STOPPED) for n in ("red", "blue")}, w.log.read_text()
    assert not w.live(*runs)


SCENARIOS["test_closed_terminal_records_every_run_as_stopped"] = closed_terminal_records_every_run_as_stopped


def test_closed_terminal_records_every_run_as_stopped(outcomes, request):
    outcomes[request.node.name].result()
