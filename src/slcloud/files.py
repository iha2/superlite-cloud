"""Read and write run files in the bare repo cache. Never touches a work tree."""
import os
import re
import subprocess
import tempfile

from slcloud.errors import NotFound

_IDENT = {"GIT_AUTHOR_NAME": "superlite", "GIT_AUTHOR_EMAIL": "superlite@localhost",
          "GIT_COMMITTER_NAME": "superlite", "GIT_COMMITTER_EMAIL": "superlite@localhost"}


class NotFastForward(Exception):
    pass


def gate_ref(task_id: str) -> str:
    return f"refs/runs/{task_id}/gate"


def edits_ref(task_id: str) -> str:
    return f"refs/runs/{task_id}/edits"


def final_ref(task_id: str) -> str:
    """Where a finished run's handed-back commit is kept (outside refs/runs/, which a new run clears)."""
    return f"refs/final/{task_id}"


def _incoming_ref(task_id: str) -> str:
    return f"refs/runs/{task_id}/incoming"


def snapshot_ref(task_id: str, sha: str) -> str:
    return f"refs/artifacts/{task_id}/{sha}"


def snapshot_base_ref(task_id: str) -> str:
    return f"refs/artifacts/{task_id}/base"


def snapshot_path(data_dir: str, task_id: str, sha: str) -> str:
    if os.path.basename(task_id) != task_id or task_id in ("", ".", ".."):
        raise ValueError("invalid task id")
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise ValueError("invalid commit")
    return os.path.join(data_dir, "bundles", f"{task_id}.{sha}.bundle")


def _data_dir(cache) -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(cache.path)))


def save_snapshot(cache, task_id: str, sha: str, source_ref: str, data_dir: str,
                  base: str | None = None, store=None) -> str:
    """Persist an immutable run commit outside the evictable repo cache."""
    out = snapshot_path(data_dir, task_id, sha)
    if os.path.isfile(out):
        return out
    bundle_dir = os.path.dirname(out)
    os.makedirs(bundle_dir, exist_ok=True)
    artifact_ref = snapshot_ref(task_id, sha)
    base_ref = snapshot_base_ref(task_id)
    with cache.pin():
        with cache.lock():
            _git(cache, ["update-ref", artifact_ref, sha])
            if base and not _has(cache, base_ref):
                p = _git(cache, ["rev-parse", "--verify", "-q", f"{base}^{{commit}}"], check=False)
                if p.returncode == 0:
                    _git(cache, ["update-ref", base_ref, p.stdout.strip()])
            refs = [artifact_ref]
            if _has(cache, base_ref):
                refs.append(base_ref)

        # A pin prevents eviction, while the repo lock remains free for other workers.
        with tempfile.TemporaryDirectory(prefix=f".{task_id}.", dir=bundle_dir) as td:
            tmp = os.path.join(td, "snapshot.bundle")
            cache.bundle(refs, tmp)
            with cache.lock():
                if store is not None:
                    with store._lock:
                        if not store.query("SELECT 1 FROM tasks WHERE id=?", (task_id,)):
                            raise FileNotFoundError("run was deleted while snapshot was being written")
                        os.replace(tmp, out)
                else:
                    os.replace(tmp, out)
    return out


def restore_snapshot(cache, task_id: str, sha: str, target_ref: str, bundle: str, store=None) -> bool:
    """Restore a persisted snapshot and its base into a newly-created/evicted cache."""
    if not os.path.isfile(bundle):
        return False
    artifact_ref = snapshot_ref(task_id, sha)
    base_ref = snapshot_base_ref(task_id)
    with cache.lock():
        def restore():
            cache._ensure()
            current = _git(cache, ["rev-parse", "--verify", "-q", f"{target_ref}^{{commit}}"],
                           check=False)
            if current.returncode == 0 and current.stdout.strip() == sha:
                return True
            heads = [line.split() for line in _git(cache, ["bundle", "list-heads", bundle]).stdout.splitlines()]
            refs_by_name = {parts[1]: parts[0] for parts in heads if len(parts) >= 2}
            if artifact_ref in refs_by_name:
                refs = [f"+{artifact_ref}:{artifact_ref}"]
                if base_ref in refs_by_name:
                    refs.append(f"+{base_ref}:{base_ref}")
                _git(cache, ["fetch", "-q", "--no-tags", bundle, *refs])
                restored = _git(cache, ["rev-parse", "--verify", "-q", f"{artifact_ref}^{{commit}}"],
                                check=False)
                if restored.returncode != 0 or restored.stdout.strip() != sha:
                    return False
                if target_ref != artifact_ref:
                    _git(cache, ["update-ref", target_ref, sha])
                return True

            # Older gate/hand-back bundles used refs/runs/* or refs/heads/* directly.
            old_refs = [name for name, commit in refs_by_name.items() if commit == sha]
            if not old_refs:
                return False
            _git(cache, ["fetch", "-q", "--no-tags", bundle, f"+{old_refs[0]}:{target_ref}"])
            return _has(cache, target_ref)

        if store is not None and hasattr(store, "_lock"):
            with store._lock:
                if not store.query("SELECT 1 FROM tasks WHERE id=?", (task_id,)):
                    raise NotFound("not found")
                return restore()
        return restore()


def _git(cache, args, env=None, inp=None, check=True):
    e = dict(os.environ, GIT_TERMINAL_PROMPT="0", **_IDENT)
    if env:
        e.update(env)
    p = subprocess.run(["git", "-C", cache.path, *args], env=e, input=inp,
                       capture_output=True, text=True, timeout=120)
    if check and p.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {p.stderr.strip()[:300]}")
    return p


def _has(cache, ref):
    return _git(cache, ["rev-parse", "--verify", "-q", ref + "^{commit}"],
                check=False).returncode == 0


def list_files(cache, sha: str) -> list[str]:
    out = _git(cache, ["ls-tree", "-r", "--name-only", sha]).stdout
    return [ln for ln in out.splitlines() if ln]


def read_file(cache, sha: str, path: str) -> str:
    p = _git(cache, ["show", f"{sha}:{path}"], check=False)
    if p.returncode != 0:
        raise NotFound(path)
    return p.stdout


def changed(cache, base: str, sha: str) -> list[str]:
    out = _git(cache, ["diff", "--name-only", base, sha]).stdout
    return sorted(ln for ln in out.splitlines() if ln)


def make_bundle(cache, task_id: str, out: str, ref: str | None = None) -> str:
    """Bundle `ref`, the gate ref unless the caller names the one it shows (edits, final)."""
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    return cache.bundle(ref or gate_ref(task_id), out)


def _check(cache, gate_sha, sha):
    if sha == gate_sha:
        raise NotFastForward("no new commits")
    if _git(cache, ["merge-base", "--is-ancestor", gate_sha, sha], check=False).returncode != 0:
        raise NotFastForward("not a fast-forward of the gate commit")


def _set_edits(cache, task_id, gate_sha, sha, precheck=None, record=None):
    """Move the edits ref to sha and record it, as one step. The caller holds cache.lock().

    precheck() may raise to refuse the write before anything changes; if record() raises, the
    previous edits ref is restored so ref and database row never disagree."""
    _check(cache, gate_sha, sha)
    if precheck is not None:
        precheck()
    ref = edits_ref(task_id)
    old = _git(cache, ["rev-parse", ref]).stdout.strip() if _has(cache, ref) else None
    _git(cache, ["update-ref", ref, sha])
    try:
        names = changed(cache, gate_sha, sha)
        store = None
        if record is not None:
            store = record(sha, names)
    except BaseException:
        if old:
            _git(cache, ["update-ref", ref, old], check=False)
        else:
            _git(cache, ["update-ref", "-d", ref], check=False)
        raise
    return sha, names, store


def accept_bundle(cache, task_id: str, gate_sha: str, bundle_path: str,
                  precheck=None, record=None) -> tuple[str, list[str]]:
    heads = _git(cache, ["bundle", "list-heads", bundle_path]).stdout.split()
    refs = heads[1::2]
    if len(refs) != 1:
        raise NotFastForward("bundle must hold exactly one head")
    tmp = _incoming_ref(task_id)
    with cache.lock():
        try:
            _git(cache, ["fetch", "-q", "--no-tags", bundle_path, f"+{refs[0]}:{tmp}"])
            sha = _git(cache, ["rev-parse", tmp]).stdout.strip()
            result = _set_edits(cache, task_id, gate_sha, sha, precheck, record)
        finally:
            _git(cache, ["update-ref", "-d", tmp], check=False)
    sha, names, store = result
    if store is not None:
        save_snapshot(cache, task_id, sha, edits_ref(task_id), _data_dir(cache), store=store)
    return sha, names


def accept_remote(cache, task_id: str, gate_sha: str, sha: str,
                  precheck=None, record=None) -> tuple[str, list[str]]:
    with cache.lock():
        cache.fetch()
        if _git(cache, ["cat-file", "-e", sha + "^{commit}"], check=False).returncode != 0:
            raise NotFastForward("unknown commit")
        result = _set_edits(cache, task_id, gate_sha, sha, precheck, record)
    edited_sha, names, store = result
    if store is not None:
        save_snapshot(cache, task_id, edited_sha, edits_ref(task_id), _data_dir(cache), store=store)
    return edited_sha, names


def _clean(path):
    if not path or os.path.isabs(path) or "\\" in path:
        raise ValueError("bad path")
    parts = path.split("/")
    if any(p in ("", ".", "..", ".git") for p in parts):
        raise ValueError("bad path")
    return path


def _mode(cache, parent, path):
    out = _git(cache, ["ls-tree", parent, "--", path]).stdout
    for ln in out.splitlines():
        meta, _, name = ln.partition("\t")
        if name == path:
            mode = meta.split()[0]
            if mode in ("100644", "100755"):
                return mode
            raise ValueError(f"not a regular file: {path}")
    return "100644"


def write_file(cache, task_id: str, gate_sha: str, path: str, text: str,
               precheck=None, record=None) -> tuple[str, list[str]]:
    _clean(path)
    with cache.lock():
        if precheck is not None:
            precheck()
        parent = gate_sha
        if _has(cache, edits_ref(task_id)):
            parent = _git(cache, ["rev-parse", edits_ref(task_id)]).stdout.strip()
        mode = _mode(cache, parent, path)
        blob = _git(cache, ["hash-object", "-w", "--stdin"], inp=text).stdout.strip()
        with tempfile.TemporaryDirectory() as td:
            env = {"GIT_INDEX_FILE": os.path.join(td, "index")}
            _git(cache, ["read-tree", parent], env=env)
            p = _git(cache, ["update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}"],
                     env=env, check=False)
            if p.returncode != 0:
                raise ValueError(f"cannot write {path}: a parent is not a directory")
            tree = _git(cache, ["write-tree"], env=env).stdout.strip()
        new = _git(cache, ["commit-tree", tree, "-p", parent, "-m", f"edit {path}"]).stdout.strip()
        result = _set_edits(cache, task_id, gate_sha, new, None, record)
    edited_sha, names, store = result
    if store is not None:
        save_snapshot(cache, task_id, edited_sha, edits_ref(task_id), _data_dir(cache), store=store)
    return edited_sha, names


def drop_refs(cache, task_id: str) -> None:
    for ref in (gate_ref(task_id), edits_ref(task_id), _incoming_ref(task_id)):
        cache.drop_ref(ref)


def drop_artifact_refs(cache, task_id: str) -> None:
    refs = _git(cache, ["for-each-ref", "--format=%(refname)", f"refs/artifacts/{task_id}/"],
                check=False).stdout.splitlines()
    for ref in refs:
        cache.drop_ref(ref)
