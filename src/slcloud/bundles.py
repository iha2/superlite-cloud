"""One cached run-bundle build, shared by the cookie web route and the bearer files route.

Both call `bundle_path` for the name and `make_bundle` for the build, so one lock and one sweep
cover every `<task>.<sha>.bundle` file; nothing else writes names the sweep could match.
"""
from __future__ import annotations

import fcntl
import os
import re
import tempfile
import uuid
from contextlib import contextmanager

from . import files, repocache
from .errors import NotFound
from .repocache import RepoCache

_SHA = r"(?:[0-9a-f]{40}|[0-9a-f]{64})"


def _name_re(task_id: str):
    return re.compile(rf"{re.escape(task_id)}\.{_SHA}\.bundle\Z")


def bundle_path(data_dir: str, task_id: str, sha: str) -> str:
    """The cache path of the bundle of `sha`; the only name `make_bundle` sweeps."""
    if (os.path.basename(task_id) != task_id or task_id in ("", ".", "..")
            or not re.fullmatch(_SHA, sha or "")):
        raise NotFound("files not ready")
    return os.path.join(data_dir, "bundles", f"{task_id}.{sha}.bundle")


def reusable_bundle(cache, path: str, task_id: str, sha: str, name: str | None = None) -> bool:
    try:
        with open(path, "rb") as fh:
            if fh.readline(128) not in (b"# v2 git bundle\n", b"# v3 git bundle\n"):
                return False
            for _ in range(100):
                line = fh.readline(4096)
                if line == b"\n":
                    break
                if not line or line.startswith(b"-") or not line.endswith(b"\n"):
                    return False
            else:
                return False
        heads = files._git(cache, ["bundle", "list-heads", path], check=False)
        parts = heads.stdout.split()
        return heads.returncode == 0 and len(parts) == 2 and parts[0] == sha and parts[1] == name
    except OSError:
        return False


@contextmanager
def bundle_lock(cache, task_id, store):
    path = cache.path + "." + task_id + ".bundle.lock"
    while True:
        with open(path, "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            with cache.lock():
                try:
                    current = os.path.samestat(os.fstat(fh.fileno()), os.stat(path))
                except FileNotFoundError:
                    current = False
            if not current:
                fcntl.flock(fh, fcntl.LOCK_UN)
                continue
            try:
                yield
            finally:
                with cache.lock():
                    if (store is not None and hasattr(store, "query")
                            and not store.query("SELECT 1 FROM tasks WHERE id=?", (task_id,))):
                        try:
                            if os.path.samestat(os.fstat(fh.fileno()), os.stat(path)):
                                os.unlink(path)
                        except FileNotFoundError:
                            pass
                fcntl.flock(fh, fcntl.LOCK_UN)
            return


def _scratch(cache, td: str, name: str, sha: str) -> RepoCache:
    """A throwaway bare repo that borrows the cache's objects and holds only `name` -> `sha`.

    The bundle is built there, so its one head carries the run's stable ref name (for example
    refs/runs/<id>/gate) while the commit stays the one captured under the lock: the cache's
    own ref may have moved since, and the cache keeps the commit alive through the build ref."""
    path = os.path.join(td, "scratch.git")
    repocache._git(["init", "--bare", "-q", path])
    with open(os.path.join(path, "objects", "info", "alternates"), "w") as fh:
        fh.write(os.path.join(os.path.abspath(cache.path), "objects") + "\n")
    scratch = RepoCache(path, "")
    files._git(scratch, ["update-ref", name, sha])
    return scratch


def make_bundle(cache, task_id: str, out: str, ref: str, store=None, sha: str | None = None,
                 source_ref: str | None = None) -> str:
    """Create outside the cache lock, then publish only if deletion has not won the race.

    The bundle's one head is named after the run's stable ref (`source_ref`, else `ref`), so
    both download routes give the same file for the same commit."""
    name = source_ref or ref
    if not re.fullmatch(r"refs/[A-Za-z0-9._/-]+", name or "") or ".." in name or name.endswith((".lock", "/")):
        raise NotFound("files not ready")
    bundle_dir = os.path.dirname(out)
    os.makedirs(bundle_dir, exist_ok=True)
    temp_ref = f"refs/bundle-build/{task_id}/{uuid.uuid4().hex}"
    with cache.pin(), bundle_lock(cache, task_id, store):
        with cache.lock():
            def capture():
                if (store is not None and hasattr(store, "query")
                        and not store.query("SELECT 1 FROM tasks WHERE id=?", (task_id,))):
                    raise NotFound("not found")
                resolved = files._git(cache, ["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"],
                                      check=False)
                if resolved.returncode != 0 and source_ref:
                    resolved = files._git(
                        cache, ["rev-parse", "--verify", "-q", f"{source_ref}^{{commit}}"],
                        check=False)
                if resolved.returncode != 0 or (sha and resolved.stdout.strip() != sha):
                    raise NotFound("files not ready")
                captured_sha = resolved.stdout.strip()
                if reusable_bundle(cache, out, task_id, captured_sha, name):
                    return None
                files._git(cache, ["update-ref", temp_ref, captured_sha])
                return captured_sha
            if store is not None and hasattr(store, "_lock"):
                with store._lock:
                    sha = capture()
            else:
                sha = capture()
        if sha is None:
            return out
        try:
            with tempfile.TemporaryDirectory(prefix=f".{task_id}.", dir=bundle_dir) as td:
                tmp = os.path.join(td, "run.bundle")
                files.make_bundle(_scratch(cache, td, name, sha), task_id, tmp, name)
                with cache.lock():
                    if store is not None and hasattr(store, "_lock"):
                        with store._lock:
                            if not store.query("SELECT 1 FROM tasks WHERE id=?", (task_id,)):
                                raise NotFound("not found")
                            os.replace(tmp, out)
                    else:
                        os.replace(tmp, out)
                    pattern = _name_re(task_id)
                    for name in os.listdir(bundle_dir):
                        if pattern.fullmatch(name) and os.path.join(bundle_dir, name) != out:
                            try:
                                os.unlink(os.path.join(bundle_dir, name))
                            except FileNotFoundError:
                                pass
        finally:
            with cache.lock():
                cache.drop_ref(temp_ref)
    return out
