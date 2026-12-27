"""Shared bare repo cache per workspace and repo."""
from __future__ import annotations

import fcntl
import glob
import hashlib
import os
import shutil
import signal
import subprocess
import threading
import time
from contextlib import contextmanager

from slcloud.sandbox import _signal_group

_TIMEOUT = 600
_SAFE = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor="]


_END_GRACE = 1.0  # seconds git has to end by itself after SIGTERM, removing its lock files
_END_KILL = 1.0  # seconds more for SIGKILL to take
_bound = threading.local()  # .gits: the Gits this thread's host git runs through; .late: see late()


class GitStopped(Exception):
    """Host git was not started, or was ended, because the worker is stopping. Not a RuntimeError:
    that is a git that failed, which callers take as an unreachable origin and fall back from."""


class Gits:
    """The host git processes of one worker, so that its stop can end them. Each leads its own process
    group, which takes its helpers (git-remote-https, index-pack) with it."""

    def __init__(self, closed: threading.Event, hold=None):
        self._closed = closed  # the worker's start gate
        self._hold = hold  # makes the ownership.GitLock each git inherits, so recovery can find it
        self._ended = False
        self._lock = threading.Lock()  # never held while waiting for a process
        self._live: dict = {}  # process -> started under late()

    def run(self, cmd: list[str], late: bool, *, input=None, timeout=None, check: bool = False,
            capture_output: bool = False, **kw) -> subprocess.CompletedProcess:
        """subprocess.run, listed for end()."""
        if capture_output:
            kw["stdout"] = kw["stderr"] = subprocess.PIPE
        if input is not None:
            kw["stdin"] = subprocess.PIPE
        with self._lock:  # end() sees every git that was not refused
            if not late and (self._ended or self._closed.is_set()):
                raise GitStopped("the worker is stopping: git was not started")
            held = self._hold() if self._hold else None
            try:
                p = subprocess.Popen(cmd, start_new_session=True,
                                     **({"pass_fds": (held.fd,)} if held else {}), **kw)
            except BaseException:
                if held:
                    held.release()
                raise
            self._live[p] = late
        try:
            with p:
                try:
                    if held:
                        held.started(p.pid)
                    out, err = p.communicate(input, timeout=timeout)
                except BaseException:
                    _signal_group(p, signal.SIGKILL)
                    p.wait()
                    raise
        finally:
            with self._lock:
                self._live.pop(p, None)
            if held:
                held.release()
        if p.returncode != 0 and getattr(p, "stopped", False):
            raise GitStopped("the worker is stopping: git was ended")
        if check and p.returncode != 0:
            raise subprocess.CalledProcessError(p.returncode, cmd, out, err)
        return subprocess.CompletedProcess(cmd, p.returncode, out, err)

    def end(self) -> bool:
        """Refuse new gits, end the live ones with their groups and reap them: SIGTERM first (not one
        started under late(), which the stop needs done), SIGKILL after _END_GRACE. False if one
        outlived that."""
        with self._lock:
            self._ended = True
        kill_at = time.monotonic() + _END_GRACE
        seen, told = {}, set()
        while True:
            with self._lock:
                seen.update(self._live)
            seen = {p: late for p, late in seen.items() if p.poll() is None or _signal_group(p, 0)}
            if not seen:
                return True
            now = time.monotonic()
            if now >= kill_at + _END_KILL:
                return False
            for p, late in seen.items():
                if now >= kill_at:
                    p.stopped = True
                    _signal_group(p, signal.SIGKILL)
                elif not late and p not in told:
                    told.add(p)
                    p.stopped = True
                    _signal_group(p, signal.SIGTERM)
            time.sleep(0.01)


@contextmanager
def tracking(gits: Gits):
    """Run this thread's host git through `gits`."""
    before, _bound.gits = getattr(_bound, "gits", None), gits
    try:
        yield
    finally:
        _bound.gits = before


@contextmanager
def late():
    """Host git that a stop itself needs, such as recording a push already made: it may start after
    the gate closed, and gets _END_GRACE to finish."""
    before, _bound.late = getattr(_bound, "late", False), True
    try:
        yield
    finally:
        _bound.late = before


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    """How host git is run: plain subprocess.run, except on a thread of a worker (see tracking)."""
    gits = getattr(_bound, "gits", None)
    if gits is None:
        return subprocess.run(cmd, **kw)
    return gits.run(cmd, getattr(_bound, "late", False), **kw)


# Host git in an agent's checkout obeys a config the agent wrote. Reading objects, refs and worktrees runs
# no program it names but one: a missing object of a "partial clone" is fetched, through any command the
# config gives. So no lazy fetch, and no transport for a git too old to know that variable. Commands that
# take programs from the config by themselves (log, diff, status, anything that writes) stay in the sandbox.
_NO_FETCH = {"GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "none"}


def in_checkout(run_dir: str, *args: str, **kw) -> subprocess.CompletedProcess:
    """Host git that only reads refs and objects of the checkout an agent wrote."""
    return run(["git", "-C", run_dir, *_SAFE, "--no-pager", *args], env={**os.environ, **_NO_FETCH},
               capture_output=True, timeout=60, **kw)


def _merge_git_config(base_env: dict, extra: dict) -> dict:
    """Overlay `extra` on `base_env`; GIT_CONFIG_COUNT/KEY_n/VALUE_n entries in `extra` are appended after
    those already in `base_env` (renumbered), not allowed to replace them."""
    out = dict(base_env)
    try:
        n = int(out.get("GIT_CONFIG_COUNT") or 0)
    except ValueError:
        n = 0
    try:
        m = int(extra.get("GIT_CONFIG_COUNT") or 0)
    except ValueError:
        m = 0
    for k, v in extra.items():
        if k == "GIT_CONFIG_COUNT" or k.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")):
            continue
        out[k] = v
    if m > 0:
        for i in range(m):
            out[f"GIT_CONFIG_KEY_{n + i}"] = extra.get(f"GIT_CONFIG_KEY_{i}", "")
            out[f"GIT_CONFIG_VALUE_{n + i}"] = extra.get(f"GIT_CONFIG_VALUE_{i}", "")
        out["GIT_CONFIG_COUNT"] = str(n + m)
    return out


def _git(args: list[str], cwd: str | None = None, check: bool = True, *,
         protocols: str | None = None, extra_env: dict | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    if extra_env:
        env = _merge_git_config(env, extra_env)
    if protocols is not None:
        env["GIT_ALLOW_PROTOCOL"] = protocols
    try:
        p = run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"git {args[0]} timed out") from None
    if check and p.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {p.stderr.strip()[:300]}")
    return p


class RepoCache:
    _tlocks: dict[str, threading.Lock] = {}
    _tlocks_guard = threading.Lock()

    def __init__(self, path: str, repo: str):
        self.path = path
        self.repo = repo

    def _ensure(self) -> None:
        if os.path.isdir(os.path.join(self.path, "objects")):
            return
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with late():  # a stop between the two would leave a cache without origin for good
            _git(["init", "--bare", "-q", self.path])
            _git(["-C", self.path, "remote", "add", "origin", self.repo])

    @contextmanager
    def lock(self):
        with RepoCache._tlocks_guard:
            tl = RepoCache._tlocks.setdefault(self.path, threading.Lock())
        with tl:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path + ".lock", "a+") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(fh, fcntl.LOCK_UN)

    @contextmanager
    def try_lock(self):
        with RepoCache._tlocks_guard:
            tl = RepoCache._tlocks.setdefault(self.path, threading.Lock())
        if not tl.acquire(blocking=False):
            yield False
            return
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path + ".lock", "a+") as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    yield False
                    return
                try:
                    yield True
                finally:
                    fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            tl.release()

    @contextmanager
    def pin(self):
        """Keep cleanup from evicting this cache while an operation runs without the cache lock."""
        with self.lock():
            fh = open(self.path + ".pin", "a+")
            fcntl.flock(fh, fcntl.LOCK_SH)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
            fh.close()

    def _touch(self) -> None:
        try:
            os.utime(self.path, None)
        except OSError:
            pass

    def fetch(self) -> set[str]:
        self._ensure()
        _git(["-C", self.path, *_SAFE, "fetch", "--prune", "origin", "+refs/heads/*:refs/heads/*"],
             protocols="https:ssh")
        self._set_head()
        self._touch()
        out = _git(["-C", self.path, "for-each-ref", "--format=%(refname:short)", "refs/heads"]).stdout
        return {ln for ln in out.splitlines() if ln}

    def _set_head(self) -> None:
        """Point the cache's HEAD at origin's default branch, so base 'HEAD' resolves."""
        p = _git(["-C", self.path, *_SAFE, "ls-remote", "--symref", "origin", "HEAD"],
                 check=False, protocols="https:ssh")
        for ln in p.stdout.splitlines():
            if ln.startswith("ref: refs/heads/"):
                ref = ln.split("\t")[0][len("ref: "):]
                _git(["-C", self.path, "symbolic-ref", "HEAD", ref], check=False)
                return

    def light_clone(self, base: str, dest: str) -> None:
        self._ensure()
        _git([*_SAFE, "clone", "--shared", "--no-checkout", "-q", self.path, dest])
        _git([*_SAFE, "-C", dest, "checkout", "-q", base])
        self._touch()

    def fetch_commit(self, sha: str) -> bool:
        """Fetch one commit by sha from origin (a pinned base no branch holds any more)."""
        self._ensure()
        try:
            _git(["-C", self.path, *_SAFE, "fetch", "-q", "--no-tags", "origin", sha],
                 check=False, protocols="https:ssh")
        except RuntimeError:
            return False
        return _git(["-C", self.path, "cat-file", "-e", sha + "^{commit}"], check=False).returncode == 0

    def fetch_from(self, src: str, branch: str, into: str) -> str:
        self._ensure()
        # the serving side runs in the checkout, under its config: see _NO_FETCH
        serve = " ".join(["env", *(f"{k}={v}" for k, v in _NO_FETCH.items()), "git-upload-pack"])
        _git(["-C", self.path, *_SAFE, "fetch", f"--upload-pack={serve}", "--no-tags", src,
              f"+refs/heads/{branch}:{into}"])
        return _git(["-C", self.path, "rev-parse", into]).stdout.strip()

    def tip(self, branch: str) -> str:
        """The cached sha of a branch, or "" when it is absent."""
        p = _git(["-C", self.path, "rev-parse", "--verify", "-q", f"refs/heads/{branch}^{{commit}}"],
                 check=False)
        return p.stdout.strip() if p.returncode == 0 else ""

    def push(self, ref: str, branch: str, expect: str = "", env: dict | None = None) -> bool:
        """Push `ref` to `branch` only if origin's branch is still `expect` ("" = still absent).

        A plain push would advance a branch another client created after the clash check; the
        lease makes that a refusal, so the caller renames and retries. An owned branch (expect
        is a sha) must also stay a fast-forward. `env` is merged into this push's environment only.
        """
        try:
            if expect and _git(["-C", self.path, "merge-base", "--is-ancestor", expect, ref],
                               check=False).returncode != 0:
                return False
            p = _git(["-C", self.path, *_SAFE, "push",
                      f"--force-with-lease=refs/heads/{branch}:{expect}", "origin",
                      f"{ref}:refs/heads/{branch}"], check=False, protocols="https:ssh",
                     **({"extra_env": env} if env else {}))
        except RuntimeError:  # timed out: origin unreachable, the caller falls back to a bundle
            return False
        return p.returncode == 0

    def bundle(self, ref: str | list[str], out: str) -> str:
        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        refs = [ref] if isinstance(ref, str) else ref
        _git(["-C", self.path, "bundle", "create", out, *refs])
        return out

    def drop_ref(self, ref: str) -> None:
        _git(["-C", self.path, "update-ref", "-d", ref], check=False)


def cache_key(repo: str) -> str:
    """The repo URL in canonical form, so ".../repo.git" and ".../repo" share one cache; a value
    canonical() rejects is kept as it is."""
    from slcloud import repos
    try:
        return repos.canonical(repo)
    except Exception:  # noqa: BLE001 - Rejected, or not a string
        return repo


def cache_path(data_dir: str, workspace: str, repo: str) -> str:
    """Where cache_for keeps a repo's cache; `repo` is hashed exactly as given."""
    return os.path.join(data_dir, "repos", workspace, hashlib.sha256(repo.encode()).hexdigest()[:16] + ".git")


def cache_for(data_dir: str, workspace: str, repo: str) -> RepoCache:
    key = cache_key(repo)
    return RepoCache(cache_path(data_dir, workspace, key), key)


def remove_bundle_lock(path: str) -> None:
    """Unlink an idle bundle lock; callers hold the associated cache lock."""
    try:
        with open(path, "rb") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            try:
                if os.path.samestat(os.fstat(fh.fileno()), os.stat(path)):
                    os.unlink(path)
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
    except FileNotFoundError:
        pass


def cleanup(data_dir: str, in_use: set[str], now: float, idle_days: int = 14) -> list[str]:
    root = os.path.join(data_dir, "repos")
    removed: list[str] = []
    if not os.path.isdir(root):
        return removed
    cutoff = now - idle_days * 86400
    for ws in sorted(os.listdir(root)):
        wdir = os.path.join(root, ws)
        if not os.path.isdir(wdir):
            continue
        for ent in sorted(os.listdir(wdir)):
            if not ent.endswith(".bundle.lock") or ".git." not in ent:
                continue
            cache_name, suffix = ent.split(".git.", 1)
            cache = RepoCache(os.path.join(wdir, cache_name + ".git"), "")
            try:
                with cache.lock():
                    if suffix == "bundle.lock" or not os.path.isdir(cache.path):
                        remove_bundle_lock(os.path.join(wdir, ent))
            except OSError:
                continue
        for ent in sorted(os.listdir(wdir)):
            p = os.path.join(wdir, ent)
            if not ent.endswith(".git") or not os.path.isdir(p) or p in in_use:
                continue
            cache = RepoCache(p, "")
            try:
                # The lock file is deliberately left in place: unlinking a locked inode can
                # let another process lock a new inode while this eviction is in progress.
                with cache.lock():
                    if not os.path.isdir(p) or os.path.getmtime(p) >= cutoff:
                        continue
                    with open(p + ".pin", "a+") as pin_fh:
                        try:
                            fcntl.flock(pin_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            continue
                        try:
                            shutil.rmtree(p, ignore_errors=True)
                            if not os.path.exists(p):
                                for lock_path in glob.glob(glob.escape(p) + "*.bundle.lock"):
                                    remove_bundle_lock(lock_path)
                                removed.append(p)
                        finally:
                            fcntl.flock(pin_fh, fcntl.LOCK_UN)
            except OSError:
                continue
    return removed
