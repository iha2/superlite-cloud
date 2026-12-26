"""Read and write run files in the bare repo cache. Never touches a work tree."""
import functools
import logging
import os
import subprocess
import tempfile

from slcloud import repocache
from slcloud.errors import NotFound

_log = logging.getLogger("slcloud")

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


def artifact_ref(task_id: str, sha: str) -> str:
    return f"refs/artifacts/{task_id}/{sha}"


def artifact_base_ref(task_id: str) -> str:
    return f"refs/artifacts/{task_id}/base"


def artifact_merge_base(cache, task_id: str, base: str, sha: str) -> str:
    """Compare against the clone-time base, or the configured base for legacy runs."""
    pinned = artifact_base_ref(task_id)
    has_pin = _has(cache, pinned)
    ref = pinned if has_pin else base
    p = _git(cache, ["merge-base", ref, sha], check=False)
    if p.returncode == 0 and p.stdout.strip():
        return p.stdout.strip()
    return pinned if has_pin else ""


def _picked_ref(task_id: str, sha: str, branch: str) -> str:
    """A commit that a recorded gate or final commit's own work is compared with, on `branch` (base, or
    default: the repo's default branch); dropped with the artifacts."""
    return f"refs/artifacts/{task_id}/picked/{sha}/{branch}"


def is_plan(path: str) -> bool:
    return path.startswith("docs/plans/") and path.endswith(".md")


def pushed_path(data_dir: str, task_id: str) -> str:
    """Where the worker lists the commits it was about to push for a run, a line each: sha, branch."""
    return os.path.join(data_dir, "gitstate", task_id, "pushed")


def pushed_commits(data_dir: str, task_id: str) -> list[str]:
    try:
        with open(pushed_path(data_dir, task_id)) as f:
            return [line.split()[0] for line in f if line.strip()]
    except OSError:
        return []


def own_plans(cache, task_id: str, base: str, sha: str, recorded: list[str] | None = None,
              record: bool = False, fresh: bool = False, pushed: list[str] | None = None,
              forgotten: bool = False) -> list[str]:
    """The plan documents `sha` holds as the run's own work, without those it merged in from its base or
    from the default branch. Given `recorded`, that list without the ones merged in, or all of it
    if none would be left and earlier commits of the run may be `forgotten`.

    A commit is compared with the newest commit of those branches it picked up by merging or rebasing.
    What an earlier gate or final commit in its history added counts too: the base holds that work once
    the run's pull request is merged. `record`, for a gate or hand back, keeps the commits found for
    `sha`, for when the branches have moved on. Without a `fresh` fetch of them it does so only when they
    already hold `sha`, as they may be behind what the agent merged. `pushed` (see pushed_commits) names
    more commits of the run, from before anything was kept.

    Limits, where history cannot tell the run's commits from the base's: a commit that
    reached the base before any gate or hand back recorded it (pushed there by the agent, or its pull
    request merged and the base merged back) counts as the base's; and a commit recorded with nothing
    kept (before `record` existed, or with origin down) that the base's first-parent line holds is
    compared at the clone-time pin, which lists too much rather than too little.

    A run from before clone-time pins is compared from the newest base commit that it and all its known
    commits hold."""
    start = artifact_merge_base(cache, task_id, base, sha)
    try:
        if not _has(cache, artifact_base_ref(task_id)):
            found = _start_without_pin(cache, task_id, base, sha, pushed or [])
            if not found and recorded is not None:
                return recorded
            start = found or start
        if not start:
            return [] if recorded is None else recorded
        own = _own_since(cache, task_id, base, sha, start, record, fresh, pushed or [])
    except (RuntimeError, subprocess.TimeoutExpired):
        # Never lose a gate, a final commit or a plan request to this: all plans since the clone.
        _log.warning("cannot tell task %s's own plans from its base's", task_id, exc_info=True)
        if recorded is not None:
            return recorded
        return [p for p in changed(cache, start, sha) if is_plan(p)] if start else []
    if recorded is None:
        return sorted(own)
    left = [p for p in recorded if p in own]
    return left or (recorded if forgotten else [])


def _start_without_pin(cache, task_id: str, base: str, sha: str, pushed: list[str]) -> str:
    """Where a run that pinned no base started, as far as history tells: the newest commit on the base's
    first-parent line (the default branch's, if the base is gone) in the history of `sha` and of every
    known commit of the run. "" when that line holds one of them, as after a fast-forward merge."""
    ref = next((r for r in (base, "HEAD") if _has(cache, r)), "")
    if not ref:
        return ""
    line = _git(cache, ["rev-list", "--first-parent", ref]).stdout.split()
    held = set(_git(cache, ["rev-list", sha]).stdout.split())
    refs = [ln.split() for ln in _git(cache, [
        "for-each-ref", "--format=%(refname) %(objectname)", f"refs/artifacts/{task_id}/", final_ref(task_id),
        f"refs/published/{task_id}"]).stdout.splitlines()]
    known = ({c for name, c in refs if "/picked/" not in name} | set(pushed)) & held | {sha}
    if known & set(line):
        return ""
    for commit in known - {sha}:
        held &= set(_git(cache, ["rev-list", commit]).stdout.split())
    return next((c for c in line if c in held), "")


def _own_since(cache, task_id: str, base: str, sha: str, start: str, record: bool,
               fresh: bool, pushed: list[str]) -> set[str]:
    def revs(*args) -> list[str]:
        return _git(cache, ["rev-list", *args, "--not", start]).stdout.split()

    @functools.cache
    def plans(commit: str) -> dict[str, str]:
        """Plan path -> blob."""
        rows = _git(cache, ["ls-tree", "-r", commit, "--", "docs/plans/"]).stdout.splitlines()
        return {path: meta.split()[2] for meta, _, path in (r.partition("\t") for r in rows) if is_plan(path)}

    prefix = f"refs/artifacts/{task_id}/"
    refs = dict(ln.split() for ln in _git(cache, [
        "for-each-ref", "--format=%(refname) %(objectname)", prefix, final_ref(task_id),
        f"refs/published/{task_id}"]).stdout.splitlines())
    refs.pop(artifact_base_ref(task_id), None)
    saved: dict[str, dict[str, str]] = {}
    for ref in [r for r in refs if r.startswith(prefix + "picked/")]:
        commit, branch = ref[len(prefix + "picked/"):].split("/")
        saved.setdefault(commit, {})[branch] = refs.pop(ref)
    # First parents only: a pull request merged into a branch leaves the run's commits off this line.
    lines = {"base": revs("--first-parent", base) if _has(cache, base) else []}
    if _has(cache, "HEAD") and _ref_sha(cache, "HEAD") != _ref_sha(cache, base + "^{commit}"):
        lines["default"] = revs("--first-parent", "HEAD")

    def compare_with(commit: str) -> dict[str, str]:
        if "base" in saved.get(commit, {}):
            return saved[commit]
        held, found = set(revs(commit)), {"base": start}
        for branch, line in lines.items():
            if commit not in line:
                tip = next((c for c in line if c in held), "")
            elif (record and commit == sha and sha not in pushed
                  and _ref_sha(cache, artifact_ref(task_id, sha)) != sha):
                tip = commit  # the branch's own commit: the run added nothing to it
            else:  # recorded before the branch was fast-forwarded to it
                tip = ""
            if tip:
                found[branch] = tip
        if "default" in found:
            # Of two in one line of history only the newer counts: the run merged what it changed since.
            for older, newer in (("base", "default"), ("default", "base")):
                if _git(cache, ["merge-base", "--is-ancestor", found[older], found[newer]],
                        check=False).returncode == 0:
                    return {"base": found[newer]}
        return found

    against = compare_with(sha)
    if record and (fresh or sha in against.values()):
        for branch in sorted(against, reverse=True):  # "base" last: with it the set is complete
            _git(cache, ["update-ref", _picked_ref(task_id, sha, branch), against[branch]])
    now = plans(sha)
    own = {p for p, blob in now.items() if all(plans(c).get(p) != blob for c in against.values())}
    for commit in (set(saved) | set(refs.values()) | set(pushed)) & set(revs(sha)) - {sha}:
        then = [plans(c) for c in compare_with(commit).values()]
        for p, blob in plans(commit).items():
            if p in now and all(t.get(p) != blob for t in then):
                # An edit of a branch's own plan counts only while it stands: the run can take it back.
                if now[p] == blob or not any(p in t for t in then):
                    own.add(p)
    return own


def _git(cache, args, env=None, inp=None, check=True):
    e = dict(os.environ, GIT_TERMINAL_PROMPT="0", **_IDENT)
    if env:
        e.update(env)
    p = repocache.run(["git", "-C", cache.path, *args], env=e, input=inp,
                      capture_output=True, text=True, timeout=120)
    if check and p.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {p.stderr.strip()[:300]}")
    return p


def _has(cache, ref):
    return _git(cache, ["rev-parse", "--verify", "-q", ref + "^{commit}"],
                check=False).returncode == 0


def _ref_sha(cache, ref: str) -> str:
    return _git(cache, ["rev-parse", "--verify", "-q", ref], check=False).stdout.strip()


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
    sha, names, _ = result
    return sha, names


def accept_remote(cache, task_id: str, gate_sha: str, sha: str,
                  precheck=None, record=None) -> tuple[str, list[str]]:
    with cache.lock():
        cache.fetch()
        if _git(cache, ["cat-file", "-e", sha + "^{commit}"], check=False).returncode != 0:
            raise NotFastForward("unknown commit")
        result = _set_edits(cache, task_id, gate_sha, sha, precheck, record)
    edited_sha, names, _ = result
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
    edited_sha, names, _ = result
    return edited_sha, names


def drop_bundle_build_refs(cache, task_id: str | None = None) -> bool:
    """Drop abandoned bundle refs while holding cache.lock(); return False if pinned.

    Bundle builders hold a shared pin for their entire lifetime, including while
    the repo lock is released. An exclusive pin prevents a concurrent builder
    in another process from losing its ref. Retry later if any pin is active.
    """
    import fcntl

    if task_id is not None and (not task_id or "/" in task_id or task_id in (".", "..")):
        raise ValueError("invalid task id")
    prefix = f"refs/bundle-build/{task_id}/" if task_id is not None else "refs/bundle-build/"
    with open(cache.path + ".pin", "a+") as pin:
        try:
            fcntl.flock(pin, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        try:
            refs = _git(cache, ["for-each-ref", "--format=%(refname)", prefix],
                        check=False).stdout.splitlines()
            for ref in refs:
                cache.drop_ref(ref)
        finally:
            fcntl.flock(pin, fcntl.LOCK_UN)
    return True


def sweep_bundle_build_refs(data_dir: str) -> None:
    """Retry abandoned build-ref cleanup across all existing repo caches."""
    import glob
    import logging

    from .repocache import RepoCache

    pattern = os.path.join(data_dir, "repos", "*", "*.git")
    for path in glob.iglob(pattern):
        if not os.path.isdir(os.path.join(path, "objects")):
            continue
        cache = RepoCache(path, "")
        try:
            with cache.try_lock() as acquired:
                if acquired and os.path.isdir(os.path.join(path, "objects")):
                    drop_bundle_build_refs(cache)
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            logging.getLogger("slcloud").exception("bundle ref cleanup failed for %s", path)


def drop_refs(cache, task_id: str) -> None:
    for ref in (gate_ref(task_id), edits_ref(task_id), _incoming_ref(task_id)):
        cache.drop_ref(ref)
    drop_bundle_build_refs(cache, task_id)


def drop_artifact_refs(cache, task_id: str) -> None:
    refs = _git(cache, ["for-each-ref", "--format=%(refname)", f"refs/artifacts/{task_id}/"],
                check=False).stdout.splitlines()
    for ref in refs:
        cache.drop_ref(ref)
    drop_bundle_build_refs(cache, task_id)
