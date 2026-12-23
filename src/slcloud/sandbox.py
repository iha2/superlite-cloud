"""Sandboxed job runners: local process (dev) and docker (optionally gVisor)."""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from slcloud import ownership


@dataclass
class Mount:
    host: str
    path: str
    read_only: bool = True


@dataclass
class Job:
    image: str
    command: list[str]
    env: dict[str, str]
    workdir: str
    timeout_s: int = 3600
    cpus: float = 2.0
    memory: str = "4g"
    mounts: list[Mount] = field(default_factory=list)
    labels: dict[str, str] = field(default_factory=dict)


@dataclass
class JobResult:
    code: int
    stdout: str
    stderr: str
    timed_out: bool


def _text(v) -> str:
    if v is None:
        return ""
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else v


def _signal_group(p, sig: int) -> bool:
    """Send `sig` to the process group that job `p` leads (started with start_new_session, so the group
    id is its pid). False once the group is gone; from then on the id is never signalled again."""
    pgid = p.pid
    if getattr(p, "group_gone", False):
        return False
    try:
        if p.returncode is not None:
            # Reaped. The pid is not reused while the group has members, so a live process with that
            # pid means our group is gone and the id is someone else's.
            try:
                os.getpgid(pgid)
            except ProcessLookupError:
                while os.waitpid(-pgid, os.WNOHANG)[0]:  # as PID 1 the orphans are ours to reap
                    pass
            else:
                raise ProcessLookupError
    except ChildProcessError:
        pass
    except ProcessLookupError:
        p.group_gone = True
        return False
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        p.group_gone = True
        return False
    except PermissionError:
        pass  # macOS: only zombies left, not reaped yet
    return True


def _kill_group(p, timeout: float = 15) -> bool:
    """SIGKILL the job's whole group. True only once every process in it is gone."""
    end = time.monotonic() + timeout
    while True:
        p.poll()
        if not _signal_group(p, signal.SIGKILL):
            break
        if time.monotonic() >= end:
            return False
        time.sleep(0.01)
    try:
        p.wait(max(0.0, end - time.monotonic()))
    except subprocess.TimeoutExpired:
        return False
    return True


class Proc:
    """A running job with open stdin and line-buffered stdout."""

    def __init__(self, popen, timeout_s: int | None = None,
                 on_timeout: Callable[[], None] | None = None,
                 on_kill: Callable[[], None] | None = None, name: str | None = None,
                 group: bool = False):
        self._p = popen
        self._group = group  # the job leads its own process group: kill all of it
        self.name = name
        self._on_kill = on_kill
        self._err: list[str] = []
        self.timed_out = False
        self._on_timeout = on_timeout
        self._timer = None
        if getattr(popen, "stderr", None) is not None:
            self._drain = threading.Thread(target=self._read_err, daemon=True)
            self._drain.start()
        else:
            self._drain = None
        if timeout_s:
            self._timer = threading.Timer(timeout_s, self._expire)
            self._timer.daemon = True
            self._timer.start()

    def _read_err(self) -> None:
        try:
            for chunk in self._p.stderr:
                self._err.append(_text(chunk))
        except (ValueError, OSError):
            pass

    def _expire(self) -> None:
        self.timed_out = True
        self.kill()
        if self._on_timeout:
            try:
                self._on_timeout()
            except Exception:
                pass

    def write(self, text: str) -> None:
        self._p.stdin.write(text)
        self._p.stdin.flush()

    def lines(self) -> Iterator[str]:
        for line in self._p.stdout:
            yield _text(line).rstrip("\r\n")

    def close_stdin(self) -> None:
        try:
            self._p.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass

    def wait(self) -> JobResult:
        code = self._p.wait()
        if self._timer:
            self._timer.cancel()
        if self._drain:
            self._drain.join(2)
        return JobResult(-1 if self.timed_out else code, "", "".join(self._err), self.timed_out)

    def kill(self) -> None:
        try:
            if self._group:
                self._p.poll()
                _signal_group(self._p, signal.SIGKILL)
            else:
                self._p.kill()
        except (ProcessLookupError, OSError):
            pass
        if self._on_kill:
            try:
                self._on_kill()
            except Exception:
                pass


def _spawn(popen, argv, **kw):
    return popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                 text=True, bufsize=1, **kw)


class ProcessRunner:
    """Runs a job as a local process with a minimal environment. Dev and test only: there is no
    container boundary, so the agent runs on the host with whatever permissions it is given."""

    def __init__(self):
        self._live: dict[str, tuple] = {}  # name -> (process, labels), jobs with a run label only
        self._lock = threading.Lock()

    def _track(self, job: Job, p) -> str | None:
        if "slcloud.run" not in job.labels:
            return None
        name = f"slcloud-{uuid.uuid4().hex[:12]}"
        with self._lock:
            self._live[name] = (p, dict(job.labels))
        return name

    def machine(self) -> tuple | None:
        return None

    def labelled(self) -> list:
        with self._lock:
            for name, (p, _) in list(self._live.items()):
                if p.poll() is not None and not _signal_group(p, 0):
                    del self._live[name]
            return [(name, labels["slcloud.run"], labels.get("slcloud.worker", ""))
                    for name, (_, labels) in self._live.items()]

    def remove(self, name: str) -> bool:
        with self._lock:
            entry = self._live.get(name)
        if entry is None:
            return True
        p = entry[0]
        try:
            if not _kill_group(p, 15):
                return False
        except OSError:
            return False
        with self._lock:
            self._live.pop(name, None)
        return True

    def workdir_for(self, workdir: str) -> str:
        return workdir  # the agent runs right in the run directory; there is no /work

    def state_path(self, workdir: str, name: str) -> str:
        """Host path of one agent state dir (a _STATE_DIRS key): HOME is the state root here."""
        return os.path.join(state_root(workdir), os.path.relpath(_STATE_DIRS[name], "/root"))

    def _env(self, job: Job) -> dict[str, str]:
        # HOME is a per-run dir beside the checkout, never the checkout itself: an agent reading
        # "user" settings from $HOME/.claude must not be reading the untrusted repo's files.
        root = state_root(job.workdir)
        _safe_dir(os.path.dirname(root))
        _safe_dir(root)
        return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": root, **job.env}

    def run(self, job: Job, on_name: Callable[[str], None] | None = None) -> JobResult:
        env = self._env(job)
        with subprocess.Popen(job.command, cwd=job.workdir, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, start_new_session=True) as p:
            name = self._track(job, p)  # so remove() can kill a labelled job while it runs
            try:
                out, err = p.communicate(timeout=job.timeout_s)
            except subprocess.TimeoutExpired as e:
                _kill_group(p)  # not communicate(): a process that left the group can hold the pipes
                return JobResult(-1, _text(e.stdout), _text(e.stderr), True)
            except BaseException:
                _kill_group(p)  # Ctrl-C in the terminal does not reach the job's own session
                raise
            finally:
                # A child that outlived the job stays listed, for remove() to end.
                p.poll()
                if name and not _signal_group(p, 0):
                    with self._lock:
                        self._live.pop(name, None)
        return JobResult(p.returncode, out, err, False)

    def start(self, job: Job, popen=subprocess.Popen,
              on_name: Callable[[str], None] | None = None) -> Proc:
        env = self._env(job)
        p = _spawn(popen, job.command, cwd=job.workdir, env=env, start_new_session=True)
        self._track(job, p)
        return Proc(p, job.timeout_s, group=True)


# Client settings the container CLI needs to find its daemon. Never job.env secrets.
_DOCKER_PASSTHROUGH = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG",
                       "DOCKER_CERT_PATH", "DOCKER_TLS_VERIFY")


_LABEL = re.compile(r"[A-Za-z0-9_.-]+")


class DockerRunner:
    def workdir_for(self, workdir: str) -> str:
        return "/work"  # the checkout is mounted at /work

    def state_path(self, workdir: str, name: str) -> str:
        """Host path of one agent state dir (a _STATE_DIRS key), as state_mounts mounts it."""
        return os.path.join(state_root(workdir), name)

    def __init__(self, gvisor: bool = False, run=subprocess.run, docker_bin: str | None = None,
                 popen=subprocess.Popen, network: str = ""):
        self.gvisor = gvisor
        self.network = network
        # Every CLI child gets its own session: a terminal Ctrl-C signals the worker's whole group, and
        # the worker must still be able to stop its runs and remove their containers.
        self._run = functools.partial(run, start_new_session=True)
        self._popen = functools.partial(popen, start_new_session=True)
        self.docker_bin = docker_bin or os.environ.get("SLCLOUD_DOCKER_BIN") or "docker"

    def _cli_env(self) -> dict[str, str]:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "HOME": os.environ.get("HOME", "/")}
        for k in _DOCKER_PASSTHROUGH:
            if k in os.environ:
                env[k] = os.environ[k]
        return env

    def argv(self, job: Job) -> list[str]:
        if job.image.startswith("-") or not job.image:
            raise ValueError("invalid image")
        if ":" in job.workdir or "," in job.workdir or not os.path.isabs(job.workdir):
            raise ValueError("invalid workdir")
        for m in job.mounts:
            for v in (m.host, m.path):
                if ":" in v or "," in v or not os.path.isabs(v):
                    raise ValueError("invalid mount")
        if self.network and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", self.network):
            raise ValueError("invalid network")
        for k in job.env:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
                raise ValueError(f"invalid env name: {k!r}")
        for k, v in job.labels.items():
            if not _LABEL.fullmatch(k) or (v and not _LABEL.fullmatch(v)):
                raise ValueError(f"invalid label: {k!r}")
        a = [self.docker_bin, "run", "--rm", "--init", "--cpus", str(job.cpus), "--memory", job.memory,
             "--pids-limit", "512", "--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
        if self.gvisor:
            a += ["--runtime", "runsc"]
        if self.network:
            a += ["--network", self.network]
        a += ["-v", f"{job.workdir}:/work", "-w", "/work"]
        for m in [*job.mounts, *state_mounts(job.workdir)]:
            a += ["-v", f"{m.host}:{m.path}" + (":ro" if m.read_only else "")]
        for k in job.env:
            a += ["-e", k]
        for k, v in job.labels.items():
            a += ["--label", f"{k}={v}"]
        return a + [job.image, *job.command]

    def start(self, job: Job, on_name: Callable[[str], None] | None = None) -> Proc:
        cli_env = self._cli_env()
        name = f"slcloud-{uuid.uuid4().hex[:12]}"
        argv = self.argv(job)
        argv[2:2] = ["-i", "--name", name]
        if on_name:
            on_name(name)

        def rm() -> None:
            self._run([self.docker_bin, "rm", "-f", name], env=cli_env, capture_output=True,
                      text=True, timeout=30)

        client = _spawn(self._popen, argv, env={**cli_env, **job.env}, **ownership.inherit())
        return Proc(client, job.timeout_s, rm, on_kill=rm, name=name)

    def _cli(self, args: list[str], timeout: int):
        return self._run([self.docker_bin, *args], env=self._cli_env(), capture_output=True,
                         text=True, timeout=timeout)

    def machine(self) -> tuple | None:
        """(cpus, memory bytes) of the runtime's machine, or None if it cannot be asked."""
        for fmt in ("{{.NCPU}} {{.MemTotal}}", "{{.Host.CPUs}} {{.Host.MemTotal}}"):  # Docker, Podman
            try:
                p = self._cli(["info", "--format", fmt], 10)
                if p.returncode != 0:
                    continue
                cpus, memory = map(int, _text(p.stdout).split())
            except (OSError, subprocess.TimeoutExpired, ValueError):
                continue
            if cpus > 0 and memory > 0:
                return cpus, memory
        return None

    def labelled(self) -> list:
        """(name, run id, worker id) of every container, running or not, that carries a run label.
        Raises RuntimeError if the runtime cannot be queried."""
        try:
            p = self._cli(["ps", "-a", "--filter", "label=slcloud.run", "--format", "{{.Names}}"], 30)
            if p.returncode != 0:
                raise RuntimeError(f"{self.docker_bin} ps failed: {_text(p.stderr).strip()}")
            names = _text(p.stdout).split()
            found = {}
            for i in range(0, len(names), _INSPECT_BATCH):  # bounded: the argument list has a limit
                found.update(self._labels(names[i:i + _INSPECT_BATCH]))
            out = []
            for name in names:
                labels = found.get(name)
                if labels is None:  # not in the answer: gone since ps, or the call failed. Ask alone.
                    p = self._cli(["inspect", "--format", "{{json .Config.Labels}}", name], 30)
                    if p.returncode != 0:
                        if "no such" in _text(p.stderr).lower():
                            continue  # gone since ps
                        raise RuntimeError(f"{self.docker_bin} inspect failed: {_text(p.stderr).strip()}")
                    labels = json.loads(_text(p.stdout))
                out.append((name, labels["slcloud.run"], labels.get("slcloud.worker", "")))
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as e:
            raise RuntimeError(f"cannot list {self.docker_bin} containers: {e}") from e
        return out

    def _labels(self, names: list[str]) -> dict:
        """name -> labels for what one inspect of all `names` printed. Its exit code is not read: it is
        non-zero when any one is gone, with the others still printed. Each line names its container, and
        whatever is missing is asked for alone."""
        p = self._cli(["inspect", "--format", "{{.Name}}\t{{json .Config.Labels}}", *names], 30)
        found = {}
        for line in _text(p.stdout).splitlines():
            name, tab, labels = line.partition("\t")
            if tab:
                try:
                    found[name.removeprefix("/")] = json.loads(labels)  # Docker names have a slash
                except ValueError:
                    pass
        return found

    def remove(self, name: str) -> bool:
        """Force-remove one container; True when it is gone."""
        # kill first: Podman's `rm -f` sends SIGTERM and waits up to 10 s (5 s + 10 s = the 15 s limit)
        deadline = time.monotonic() + 15
        try:
            self._cli(["kill", name], 5)  # fails when the container is not running
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            p = self._cli(["rm", "-f", name], 10)
        except (OSError, subprocess.TimeoutExpired):
            return False
        err = _text(p.stderr).lower()
        if p.returncode == 0 or "no such" in err:
            return True
        # the kill started the container's own --rm removal: wait for that one to finish
        return "already in progress" in err and self._gone_by(name, deadline)

    def _gone_by(self, name: str, deadline: float) -> bool:
        """True once the runtime no longer knows the container; False at the deadline."""
        while (left := deadline - time.monotonic()) > 0:
            try:
                p = self._cli(["inspect", "--format", "{{.Id}}", name], left)
            except (OSError, subprocess.TimeoutExpired):
                return False
            if p.returncode != 0 and "no such" in _text(p.stderr).lower():
                return True
            time.sleep(max(0.0, min(0.2, deadline - time.monotonic())))
        return False

    def live_names(self) -> set[str]:
        """Names of the containers that are not exited or dead (created, running, paused, ...), so a
        container `docker run` has created but not yet started counts as live. Raises RuntimeError if
        the runtime cannot be queried."""
        p = self._run([self.docker_bin, "ps", "-a", "--format", "{{.Names}}\t{{.State}}"],
                      env=self._cli_env(), capture_output=True, text=True, timeout=30)
        if p.returncode != 0:
            raise RuntimeError(f"{self.docker_bin} ps failed: {_text(p.stderr).strip()}")
        live = set()
        for line in _text(p.stdout).splitlines():
            name, _, state = line.strip().partition("\t")
            if name and state.strip().lower() not in ("exited", "dead"):
                live.add(name)
        return live

    def run(self, job: Job, on_name: Callable[[str], None] | None = None) -> JobResult:
        cli_env = self._cli_env()
        env = {**cli_env, **job.env}
        name = f"slcloud-{uuid.uuid4().hex[:12]}"
        argv = self.argv(job)
        argv[2:2] = ["--name", name]
        if on_name:
            on_name(name)
        try:
            p = self._run(argv, env=env, capture_output=True, text=True,
                          timeout=job.timeout_s, **ownership.inherit())
        except subprocess.TimeoutExpired as e:
            try:
                self._run([self.docker_bin, "rm", "-f", name], env=cli_env, capture_output=True,
                          text=True, timeout=30)
            except Exception:
                pass
            return JobResult(-1, _text(e.stdout), _text(e.stderr), True)
        return JobResult(p.returncode, _text(p.stdout), _text(p.stderr), False)


_INSPECT_BATCH = 100  # containers named in one inspect


# Agent session state that must survive between the per-turn containers of one run.
_STATE_DIRS = {"claude": "/root/.claude", "codex": "/root/.codex", "gemini": "/root/.gemini",
               "cursor": "/root/.cursor", "cursor-config": "/root/.config/cursor"}


def state_root(workdir: str) -> str:
    """Worker-controlled home of a run's agent state: beside the checkout, never inside it,
    because the agent can write anywhere in the checkout (including by planting symlinks)."""
    workdir = os.path.abspath(workdir)
    return os.path.join(os.path.dirname(workdir), ".slcloud-agent", os.path.basename(workdir))


def _safe_dir(path: str) -> None:
    """Create path if missing; refuse anything already there that is not a real directory."""
    try:
        os.mkdir(path)
    except FileExistsError:
        pass
    if not stat.S_ISDIR(os.lstat(path).st_mode):  # lstat: a symlink is not a directory here
        raise ValueError(f"unsafe agent state path: {path}")


def remove_state(workdir: str) -> None:
    """Drop a run's agent state; call wherever the run directory is removed."""
    shutil.rmtree(state_root(workdir), ignore_errors=True)


def state_mounts(workdir: str) -> list[Mount]:
    """Per-run agent state, kept outside the checkout so it is never committed and cannot be
    redirected by the agent. Empty when the workdir is not a git checkout."""
    if not os.path.isdir(os.path.join(workdir, ".git")):
        return []
    root = state_root(workdir)
    _safe_dir(os.path.dirname(root))
    _safe_dir(root)
    out = []
    for name, target in _STATE_DIRS.items():
        host = os.path.join(root, name)
        _safe_dir(host)
        out.append(Mount(host, target, False))
    return out


def get_runner(kind: str, gvisor: bool = False, network: str = ""):
    if kind == "process":
        return ProcessRunner()
    if kind == "docker":
        return DockerRunner(gvisor=gvisor, network=network)
    raise ValueError(f"unknown sandbox kind: {kind}")
