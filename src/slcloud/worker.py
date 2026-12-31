"""Worker: runs one long-lived agent per run in a sandbox, streams events, takes nudges,
and hands the branch back through the shared repo cache."""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import errno
import fcntl
import inspect
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import islice
from typing import Any, Callable

from urllib.parse import urlsplit

from slcloud import adversary, baseline, files, filestore, gitops, hostapi, names, previews, proof, prwatch
from slcloud import pullrequest, recovery, repocache, repos
from slcloud import rebuild as rebuild_mod
from slcloud import reopen
from slcloud.adapters import PLAN_MARKER, get_adapter, is_question, redact
from slcloud.capture import Capture
from slcloud.drivers import get_driver
from slcloud.drivers.base import STYLE_NOTE, usage_of
from slcloud.engine import CONTINUE, Superseded, Task, owns
from slcloud.errors import BadTransition, Rejected
from slcloud.sandbox import Job, Mount, remove_state, state_root
from slcloud.vault import mask
from slcloud.waiting import BackgroundWait

PLAN_MARK = PLAN_MARKER
_log = logging.getLogger(__name__)
_TERMINAL = ("done", "failed", "cancelled")
_RUN_DIR = re.compile(r"t_[0-9a-f]{12}")
STOPPED = "the worker was stopped; nudge this run to continue"
_KILL_WAIT = 10.0  # seconds stop_attempts waits, in total, for the agents to die
_SIGNAL_SETTLE = 0.2  # seconds a failure waits for the handler of a signal that may have caused it
_CLOSE_WAIT = 30.0  # seconds a failure waits, after that signal, for the gate to close
_LEFTOVER_WAIT = 60.0  # seconds an attempt tries to remove an earlier attempt's sandboxes
_LEFTOVER_PAUSE = 0.5  # the first pause between those tries; it doubles each time
_LEFTOVER = ("this run's previous sandbox could not be removed, so nothing was started; "
             "nudge it to try again")
_PREFIX = "superlite/sessions/"
_UNREACHABLE_PAUSE = 30.0  # seconds between tries to reach the git host before a start
_UNREACHABLE_WAIT = 600.0  # seconds of those tries before the run fails
_REMINDERS = 2  # times an agent is told what is not proven, before the PR opens as a draft
_WAKE = "New on the pull request:"  # how prwatch starts the instruction of a wake


def _safe_remove(work_dir: str, tid) -> None:
    """Remove work_dir/<tid> only when tid is a plain run id and the path is a real directory under
    work_dir; a symlink is unlinked, never followed."""
    if not isinstance(tid, str) or not _RUN_DIR.fullmatch(tid):
        return
    run_dir = os.path.join(work_dir, tid)
    if os.path.islink(run_dir):
        try:
            os.unlink(run_dir)
        except OSError:
            pass
    else:
        shutil.rmtree(run_dir, ignore_errors=True)
    remove_state(run_dir)


_TRASH = ".trash-"


def _remove_if(deps, tid, check_sql: str, params: tuple, update_sql: str | None = None) -> bool:
    """Remove a run's dir and agent state only while `check_sql` still finds its row, with no reopen
    or claim able to land in between: inside one write transaction the row is re-checked, updated, and
    the paths are renamed aside; they are deleted after the commit. A reopen that lands after it then
    finds no dir and rebuilds. True if removed."""
    if not isinstance(tid, str) or not _RUN_DIR.fullmatch(tid):
        return False
    work_dir, store = deps.settings.work_dir, deps.engine.store
    moved: list[str] = []
    with store._lock:
        db = store._db
        db.execute("BEGIN IMMEDIATE")
        try:
            if db.execute(check_sql, params).fetchone() is None:
                db.rollback()
                return False
            if update_sql:
                db.execute(update_sql, (tid,))
            _detach(work_dir, tid, moved)
            db.commit()
        except BaseException:
            db.rollback()
            for dst in moved:  # put back what moved, so a failed attempt never half-detaches
                try:
                    os.rename(dst, os.path.join(os.path.dirname(dst), tid))
                except OSError:
                    pass
            raise
    _drop_detached(moved)
    return True


def _detach(work_dir: str, tid: str, moved: list[str]) -> None:
    """Rename a run's dir and agent state aside, adding the new paths to `moved`; the sweep removes
    any that are never deleted (_stale_trash). Only inside the write transaction that has just checked
    the run may lose them."""
    tag = f"{_TRASH}{tid}-{uuid.uuid4().hex[:8]}"
    run_dir = os.path.join(work_dir, tid)
    for src, dst in ((run_dir, os.path.join(work_dir, tag)),
                     (state_root(run_dir), os.path.join(os.path.dirname(state_root(run_dir)), tag))):
        if os.path.lexists(src):
            os.rename(src, dst)
            moved.append(dst)


def _stale_trash(deps) -> list[str]:
    """Paths left renamed aside by a delete that died midway, in the work dir and the agent-state dir.
    Listed under the write lock: a detach renames only inside its transaction, so none listed here can
    belong to one still in flight (and about to roll back)."""
    roots = [deps.settings.work_dir, os.path.join(deps.settings.work_dir, ".slcloud-agent")]
    store, found = deps.engine.store, []
    with store._lock:
        db = store._db
        db.execute("BEGIN IMMEDIATE")
        try:
            for root in roots:
                try:
                    found += [os.path.join(root, n) for n in os.listdir(root) if n.startswith(_TRASH)]
                except OSError:
                    pass
        finally:
            db.rollback()
    return found


def _drop_detached(paths: list[str]) -> None:
    """Delete renamed-aside run paths; a symlink is unlinked, never followed."""
    for p in paths:
        if os.path.islink(p):
            try:
                os.unlink(p)
            except OSError:
                pass
        else:
            shutil.rmtree(p, ignore_errors=True)


# The factory identity: it commits every run, but never authors one (the starter does).
_GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_AUTHOR_NAME": "superlite",
            "GIT_AUTHOR_EMAIL": "superlite@localhost", "GIT_COMMITTER_NAME": "superlite",
            "GIT_COMMITTER_EMAIL": "superlite@localhost"}
_SECRET_GLOBS = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*",
                 ".npmrc", ".netrc", ".pypirc", "credentials*.json")
_NO_SECRETS = "-- . " + " ".join(f"':(exclude,glob)**/{g}'" for g in _SECRET_GLOBS)
_COMMIT = (f"git add -A {_NO_SECRETS} && "
           "(git diff --cached --quiet || git commit --quiet -m \"$SL_MSG\" -m \"Started-by: $SL_STARTER\")")


@dataclass
class Deps:
    engine: Any
    vault: Any
    runner: Any
    settings: Any
    clock: Callable[[], float] = time.time
    poll: float = 0.5
    purge_every: float = 900.0  # seconds between purges of workspaces past their undo window
    last_purge: float | None = None
    cleanup_every: float = 900.0
    last_cleanup: float | None = None
    started: bool = False  # set once the worker's startup housekeeping has run
    sandbox_sweep_every: float = 60.0  # seconds between sweeps of dead `sandboxes` rows
    last_sandbox_sweep: float | None = None
    cli: list[str] = field(default_factory=lambda: [
        "bash", "/opt/superlite/skills/swarm/scripts/superlite-cli"])
    worker_id: str = ""
    # The start gate: every sandbox launch holds `gate` and is refused once `closed` is set.
    gate: Any = field(default_factory=threading.Lock)
    closed: threading.Event = field(default_factory=threading.Event)
    attempts: dict = field(default_factory=dict)  # task id -> (task, box) of every live run_task
    signalled: Callable[[], bool] | None = None  # set by serve: has a stop signal arrived?
    watch_every: float = 60.0  # seconds between looks at the open pull requests
    last_watch: float | None = None
    watcher: Any = None  # the thread of the look that is running, or ran last


def answer_for(answer: str, edited: list[str]) -> str:
    if not edited:
        return answer
    return (f"{answer}\n\nBefore approving, the user edited these files on the branch: "
            f"{', '.join(edited)}. Reread them before you build.")


def _pub_ref(task_id: str) -> str:
    return f"refs/published/{task_id}"


def _published(cache, task_id: str) -> str:
    """The sha an earlier publish pushed for this task (survives the row clear on resume)."""
    p = repocache.run(["git", "-C", cache.path, "rev-parse", "--verify", "-q", _pub_ref(task_id)],
                       capture_output=True, text=True, timeout=60)
    return p.stdout.strip() if p.returncode == 0 else ""


# Every sha an attempt or a publish was about to push to the run's branch, written before the push: a
# stop can end git after origin took it, and origin standing there is then still this run's work.
def _pushed_path(deps, task_id: str) -> str:
    return files.pushed_path(deps.settings.data_dir, task_id)


def _pushed_rows(deps, task_id: str) -> list[list[str]]:
    try:
        with open(_pushed_path(deps, task_id)) as f:
            rows = [line.split() for line in f]
    except FileNotFoundError:
        return []
    return [r for r in rows if len(r) == 2]


def _pushed(deps, task_id: str, branch: str) -> list[str]:
    """The shas recorded for `branch`, the latest last."""
    return [sha for sha, to in _pushed_rows(deps, task_id) if to == branch]


def _nothing_new(cache, task_id: str, commit: str) -> bool:
    """True when `commit` holds nothing of the run's: it is the run's pinned base or behind it."""
    base = files.artifact_base_ref(task_id)
    return files._has(cache, base) and _is_ancestor(cache.path, commit, base)


# A branch lives on the host, so every run of its repo, in any workspace, can come to hold its name. It
# is the run's that claimed it last. A claim is timed right before the push, so that whoever sees the
# commits on origin sees the claim too; "when branch" lines, 0 for a push origin refused.
def _claims_path(deps, task_id: str) -> str:
    return os.path.join(deps.settings.data_dir, "gitstate", task_id, "claims")


def _stamps(deps, task_id: str) -> dict[str, float]:
    try:
        with open(_claims_path(deps, task_id)) as f:
            return {branch: float(at) for at, branch in (line.split() for line in f)}
    except FileNotFoundError:
        return {}


def _stamp(deps, task_id: str, branch: str, at: float) -> None:
    _replace_file(_claims_path(deps, task_id),
                  "".join(f"{t} {b}\n" for b, t in {**_stamps(deps, task_id), branch: at}.items()))


def _claims(deps, row) -> dict[str, float]:
    """Branch -> when the run of `row` claimed it. A branch that only its result, records or pull request
    name, with no time of a claim, counts from when the run was made."""
    last = json.loads(row["result"]) if row["result"] else None
    branch = last.get("branch") if isinstance(last, dict) else None
    named = [*_own_branches(deps, row["id"]), *(to for _, to in _pushed_rows(deps, row["id"]))]
    if row["pr"] or branch and last.get("pushed"):  # a result that was never pushed claims nothing
        named.append(branch or _PREFIX + names.slug(row["name"]))
    created = datetime.fromisoformat(row["created"]).timestamp()
    return {**dict.fromkeys(named, created), **_stamps(deps, row["id"])}


_CLAIMANTS = ("SELECT t.id, t.repo, t.name, t.created, t.result, p.task IS NOT NULL AS pr "
              "FROM tasks t LEFT JOIN pull_requests p ON p.task=t.id")


def _lost_branches(deps, task_id: str) -> set[str]:
    """The branches another run of the repo claimed after this one did, or, where this one never did,
    after it was made. They are not this run's: it neither takes them in nor pushes to them."""
    rows = deps.engine.store.query(_CLAIMANTS)
    me = next((r for r in rows if r["id"] == task_id), None)
    if me is None:
        return set()
    repo, mine = repos.repo_id(me["repo"]), _claims(deps, me)
    made = datetime.fromisoformat(me["created"]).timestamp()
    return {branch for r in rows if r["id"] != task_id and repos.repo_id(r["repo"]) == repo
            for branch, at in _claims(deps, r).items() if at > (mine.get(branch) or made)}


def _record_push(deps, cache, task_id: str, ref: str, branch: str):
    """Claim `branch` and record what `ref` holds as about to go to it, if only this run can have put it
    there: not its base, and nothing a branch of origin already holds, where another run's branch may
    stand too. The caller holds the cache lock, as every writer of this record does.

    False when the branch is another run's: do not push. Else what to call when the push was refused."""
    if branch in _lost_branches(deps, task_id):
        return False
    row = deps.engine.store.query(f"{_CLAIMANTS} WHERE t.id=?", (task_id,))
    had = _claims(deps, row[0]).get(branch, 0.0) if row else 0.0
    _stamp(deps, task_id, branch, time.time())

    def refused() -> None:
        _stamp(deps, task_id, branch, had)

    sha = files._git(cache, ["rev-parse", "--verify", ref]).stdout.strip()
    if (_nothing_new(cache, task_id, sha)
            or not files._git(cache, ["rev-list", "-n1", sha, "--not", "--branches"]).stdout.strip()):
        return refused
    try:
        with open(_pushed_path(deps, task_id)) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        lines = []
    line = f"{sha} {branch}"
    _replace_file(_pushed_path(deps, task_id), "".join(f"{x}\n" for x in [*(x for x in lines if x != line), line]))
    return refused


def _own_path(deps, task_id: str) -> str:
    return os.path.join(deps.settings.data_dir, "gitstate", task_id, "own")


def _own_branches(deps, task_id: str) -> list[str]:
    """The branches a build of the run found to be its own."""
    try:
        with open(_own_path(deps, task_id)) as f:
            return f.read().splitlines()
    except FileNotFoundError:
        return []


def _drop_pushed(deps, task_id: str) -> None:
    for path in (_pushed_path(deps, task_id), _own_path(deps, task_id)):
        try:
            os.remove(path)
        except OSError:
            pass


def _push_over_own(deps, cache, task_id: str, ref: str, branch: str) -> bool:
    """After a refused publish: push again, leased on origin's tip, only if origin stands exactly at a
    sha this run recorded before pushing it (accepted, then cut before it was marked published)."""
    try:
        cache.fetch()
    except RuntimeError:  # origin unreachable: the bundle
        return False
    tip = cache.tip(branch)
    return (bool(tip) and tip in _pushed(deps, task_id, branch) and not _nothing_new(cache, task_id, tip)
            and cache.push(ref, branch, expect=tip))


def _anothers_branch(cache, task, ref: str, branch: str) -> bool:
    """With nothing of the run's to push, a branch already on origin that it neither published nor handed
    back is someone else's: git would call that push up to date, lease or not, and publishing would take
    the branch."""
    if not _nothing_new(cache, task.id, ref):
        return False
    try:
        cache.fetch()
    except RuntimeError:  # origin unreachable: the push fails by itself
        return False
    tip = cache.tip(branch)
    if not tip or tip == _published(cache, task.id):
        return False
    # A hand back records its push in the run's result only; a reopen leaves that there.
    last = task.result if isinstance(task.result, dict) else {}
    return not (last.get("pushed") and last.get("branch") == branch and last.get("sha") == tip)


def _has_run_refs(cache, task_id: str) -> bool:
    p = repocache.run(["git", "-C", cache.path, "for-each-ref", "--count=1",
                       f"refs/runs/{task_id}/"], capture_output=True, text=True, timeout=60)
    return p.returncode == 0 and bool(p.stdout.strip())


def _gate(task, deps: Deps, cache, sb, branch: str, who: dict | None = None,
          box: dict | None = None) -> None:
    """Commit the checkout, copy it into the cache as the gate ref and record the plans."""
    box = box if box is not None else {}
    _require(deps, task, box)
    sb.sh(["sh", "-c", _COMMIT], {**(who or _GIT_ENV), "SL_MSG": "superlite: plan gate"})
    with cache.lock():
        _require(deps, task, box)
        cache.drop_ref(f"refs/runs/{task.id}")  # left by a hand back cut before its cleanup
        sha = cache.fetch_from(sb.run_dir, branch, into=files.gate_ref(task.id))
        try:
            cache.fetch()  # the agent may have merged a base newer than the cache's
            fresh = True
        except RuntimeError:  # origin unreachable: the cached base has to do
            fresh = False
        plans = files.own_plans(cache, task.id, task.base, sha, record=True, fresh=fresh,
                                pushed=files.pushed_commits(deps.settings.data_dir, task.id))
        try:
            # Keep each gate reachable even after the run resumes.
            files._git(cache, ["update-ref", files.artifact_ref(task.id, sha), sha])
        except Exception:  # noqa: BLE001 - publishing the gate must not depend on extra refs
            _log.warning("Unable to retain gate artifact ref for task %s", task.id, exc_info=True)
        with _writing(deps, task, box) as ours:  # still under the cache lock: ref and row agree there
            if ours:
                filestore.set_gate_sha(deps.engine.store, task.id, sha, plans)
    deps.engine.add_live_event(task.id, "plan", {"plans": plans})


def _check_repo(deps: Deps, task) -> None:
    """Raise Rejected unless the run's repo is a valid URL. The repo list is not an allow-list."""
    try:
        repos.canonical(task.repo)
    except Rejected:
        if repos.has_https_userinfo(task.repo):
            raise Rejected(repos.CREDENTIALS_MSG) from None
        raise Rejected("repo url is not valid: it must be https://... or git@host:path") from None


def _set_gate_if_same(store, tid: str, was: str | None, branch: str, sha: str, pushed: bool,
                      plans: list[str], bundle: str) -> None:
    """Record a publish, unless the gate row is no longer the one that was pushed."""
    with store._lock:
        store._db.execute("BEGIN IMMEDIATE")
        try:
            row = filestore.get(store, tid)
            if row is not None and row["sha"] == was:
                filestore.set_gate(store, tid, branch, sha, pushed, plans, bundle)
            store._db.commit()
        except BaseException:
            store._db.rollback()
            raise


def _clear_ended_gate(store, tid: str) -> None:
    """Delete the run's gate row, only while the run is still ended."""
    store.exec("DELETE FROM task_files WHERE task_id=? AND EXISTS(SELECT 1 FROM tasks WHERE id=? "
               f"AND status IN {_TERMINAL!r})", (tid, tid))


def publish_pending(deps: Deps) -> bool:
    """Serve publish requests: push each gate to origin, else keep a bundle."""
    eng, st = deps.engine, deps.settings
    done = False
    for tid in filestore.pending(eng.store):
        try:
            asked = filestore.get(eng.store, tid)  # the gate first, so a newer one shows as a change
            task = eng._load(tid)
            judged = (task.status, task.waiting_on, asked and asked["sha"])
            cache = repocache.cache_for(st.data_dir, task.ws, task.repo)
            if task.status != "waiting" or task.waiting_on == "question":
                # Never push a stale gate or publish a question wait.
                if task.status in _TERMINAL:
                    with cache.try_lock() as held:
                        # A busy cache leaves the request for the next pass. Read again: the run may
                        # have been nudged and paused since, and then these are its new gate's.
                        status = eng._load(tid).status if held else None
                        if status in _TERMINAL:
                            row = filestore.get(eng.store, tid)
                            if status != "cancelled" and row and row["edits"]:
                                # No attempt has applied them, and a nudge still will: only the request
                                # goes. The nudge, a delete or a purge removes them.
                                filestore.mark_gated(eng.store, tid, judged)
                            else:
                                files.drop_refs(cache, tid)
                                _clear_ended_gate(eng.store, tid)
                else:
                    filestore.mark_gated(eng.store, tid, judged)
                continue
            try:
                _check_repo(deps, task)
            except Rejected as e:
                # Never push a gate to an invalid repo URL; the waiting run fails on resume.
                if filestore.mark_gated(eng.store, tid, judged):
                    eng.add_live_event(tid, "notice", {"text": f"not published: {e}"})
                continue
            gref, bundle = files.gate_ref(tid), ""
            with cache.try_lock() as held:
                if not held:  # a run is cloning or handing back in this repo: the next pass publishes
                    continue
                filestore.require_waiting(eng.store, tid)
                # Read only now: the run may have resumed and paused again since. While the cache is
                # ours no attempt can move the gate ref or clear the row.
                task, row = eng._load(tid), filestore.get(eng.store, tid)
                if row is None or row["state"] != "pending":  # nobody asked for this gate
                    continue
                branch = _PREFIX + names.slug(task.name)
                sha = row.get("sha")
                if not sha:
                    cache.drop_ref(f"refs/runs/{tid}")  # as in _gate
                    sha = cache.fetch_from(os.path.join(st.work_dir, tid), branch, into=gref)
                # Asked before the claim: a worker that stops here must not leave one on a branch that origin
                # holds and this run never pushed. The lease would refuse that push anyway.
                with contextlib.suppress(RuntimeError):  # origin unreachable: the push fails by itself
                    cache.fetch()
                tip = cache.tip(branch)
                theirs = (_anothers_branch(cache, task, gref, branch) or bool(tip) and tip != sha
                          and not (_published(cache, tid) or _pushed(deps, tid, branch)))
                refused = False if theirs else _record_push(deps, cache, tid, gref, branch)
                pushed = (refused is not False
                          and (cache.push(gref, branch, expect=_published(cache, tid))
                               or _push_over_own(deps, cache, tid, gref, branch)))
                if not pushed and refused:
                    refused()
                if pushed:
                    with repocache.late():  # it was pushed: recorded even as the worker stops
                        repocache.run(["git", "-C", cache.path, "update-ref", _pub_ref(tid), sha],
                                      capture_output=True, timeout=60, check=True)
                if not pushed:
                    bundle = cache.bundle(gref, os.path.join(st.data_dir, "bundles", f"{tid}.gate.bundle"))
                _set_gate_if_same(eng.store, tid, row["sha"], branch, sha, pushed, row["plans"], bundle)
            eng.add_live_event(tid, "published", {"branch": branch, "sha": sha, "pushed": pushed})
            done = True
        except Exception:  # noqa: BLE001 - one bad request must not stop the loop
            continue
    return done


def _cancelled(task, deps: Deps) -> bool:
    try:
        return deps.engine.is_cancelled(task.id)
    except Exception:  # noqa: BLE001 - an unreadable status is not a cancel
        return False


def _gone(task, deps: Deps):
    """The cancelled task, as left by the user; the worker changes and emits nothing more."""
    return deps.engine._load(task.id)


def _current(deps: Deps, task, box: dict) -> bool:
    """True while this attempt may still write and hand off: its run is running, claimed by this
    worker, in its reopen generation. Once False, or once the attempt ended or paused the run itself,
    it stays False. A box without an identity is not an attempt's and is not checked."""
    if box.get("over"):
        return False
    attempt = box.get("attempt")
    if attempt is None or owns(deps.engine.store, task.id, attempt):
        return True
    box["over"] = True
    return False


def _require(deps: Deps, task, box: dict) -> None:
    if not _current(deps, task, box):
        raise Superseded(f"run {task.id} moved on")


@contextlib.contextmanager
def _writing(deps: Deps, task, box: dict):
    """Yield whether this attempt still owns its run, holding the database's write lock so the answer
    holds for the one write made inside. Never around a container or git call."""
    store = deps.engine.store
    with store._lock:
        store._db.execute("BEGIN IMMEDIATE")
        try:
            yield _current(deps, task, box)
            store._db.commit()
        except BaseException:
            store._db.rollback()
            raise


def _move(task, deps: Deps, status: str, box: dict, fields: dict, save):
    """This attempt's own status change, refused once it is over; after it, the attempt is over."""
    with deps.engine.store._lock:  # no claim in this process lands between the write and the mark
        if box.get("over"):
            raise Superseded(f"run {task.id} moved on")
        got, _ = deps.engine._move(task.id, status, fields, before=save, attempt=box.get("attempt"))
        box["over"] = True
    return got


def stop_arrived(deps: Deps) -> bool:
    """True once the worker is stopping. A terminal's Ctrl-C also kills the host git and container
    CLIs, and an attempt can see that before the main thread ran the handler: wait a moment for it."""
    if deps.signalled is not None and not deps.signalled():
        deps.closed.wait(_SIGNAL_SETTLE)
    return deps.closed.is_set() or bool(deps.signalled and deps.signalled())


def _fail(task, deps: Deps, message: str, secrets: list[str] | None = None, box: dict | None = None, **fields):
    if _cancelled(task, deps):
        return _gone(task, deps)
    # Once the worker is stopping the STOPPED record is stop_attempts' to write: a run's own failure
    # (its agent or git killed, its next launch refused) changes nothing. This attempt stays listed
    # until the gate closes, so that the stop finds it.
    if message != STOPPED and stop_arrived(deps):
        deps.closed.wait(_CLOSE_WAIT)
        return _gone(task, deps)
    text = mask(message, secrets or [])
    return _end(task, deps, "failed", box, error=text[-2000:], **fields)


def _accepted(box: dict) -> bool:
    """True once the attempt's agent has its prompt: the driver saw it taken, or a turn finished.
    An agent that only started (box["started"]) may still be waiting to read it."""
    return bool(box.get("accepted") or getattr(box.get("driver"), "accepted", False))


def _delivered(db, task, box: dict) -> None:
    """In the attempt's own write: its agent has the prompt, so a reopen must not send it again."""
    if _accepted(box):
        db.execute("UPDATE tasks SET undelivered=0, unprompted=0 WHERE id=?", (task.id,))


def _end(task, deps: Deps, status: str, box: dict | None, **fields):
    """Move to done or failed with the attempt's session, retention and usage saved in the same write,
    as _pause does: a reopen claimed right after the transition must find them all."""
    eng, box = deps.engine, box if box is not None else {}
    driver = box.get("driver")
    if driver is not None:  # an agent that never started has no real session (see _forget_unstarted)
        if box.get("started"):
            fields["session"] = getattr(driver, "session", None) or task.session
        elif fields.get("error") != STOPPED:  # a stop is no launch failure: the row's session stays
            fields["session"] = None
    if "session" in box:  # the build's session: a later process that is not remembered never replaces it
        fields["session"] = box["session"]
    hours = getattr(deps.settings, "retain_hours", 12)
    # A stopped run and one blocked by a leftover sandbox were promised a nudge: kept even with
    # retention off.
    if (hours and hours > 0) or fields.get("error") in (STOPPED, _LEFTOVER) or box.get("keep"):
        fields["retain_until"] = recovery.nudge_until(deps)
    saved = False

    def save(db):
        nonlocal saved
        _delivered(db, task, box)
        if box.get("usage_saved"):
            return
        try:
            from slcloud import metrics
            usage, total = usage_of(driver), getattr(driver, "process_cost", None)
            if usage is not None and total is not None:
                usage["process_cost"] = total
            metrics.save_usage(eng.store, task.id, usage, db=db)
            saved = usage is not None
        except Exception:  # noqa: BLE001 - bookkeeping must not fail the run
            pass

    done = _move(task, deps, status, box, fields, save)
    if saved:
        box["usage_saved"] = True
    eng._fire(done)
    return done


def _record_metrics(task, deps: Deps, status: str | None, box: dict) -> None:
    """Record terminal metrics, including usage saved by earlier pauses."""
    try:
        from slcloud import metrics
        if status in _TERMINAL:
            usage = None if box.get("usage_saved") else usage_of(box.get("driver"))
            metrics.record_run(deps.engine.store, task.id, usage, box.get("changed"))
    except Exception:  # noqa: BLE001 - bookkeeping must not fail the run
        pass


def _pause(task, deps: Deps, box: dict, **fields):
    """Save this attempt before a response or cancellation can observe the pause."""
    eng = deps.engine
    saved = False

    def save(db):
        nonlocal saved
        _delivered(db, task, box)
        try:
            from slcloud import metrics
            usage, total = usage_of(box.get("driver")), getattr(box.get("driver"), "process_cost", None)
            if usage is not None and total is not None:
                usage["process_cost"] = total
            metrics.save_usage(eng.store, task.id, usage, db=db)
            saved = usage is not None
        except Exception:  # noqa: BLE001 - bookkeeping must not fail the run
            pass

    paused = _move(task, deps, "waiting", box, fields, save)
    box["usage_saved"] = saved
    eng._fire(paused)
    return paused


def _resume_cost(deps: Deps, task) -> float | None:
    """The previous attempt's raw process cost total, which a resumed agent may report as its start."""
    try:
        from slcloud import metrics
        prior = metrics._prior_usage(deps.engine.store, task.id)
        return prior[-1].get("process_cost") if prior else None
    except Exception:  # noqa: BLE001 - bookkeeping only
        return None


def _keep_final(task, deps: Deps, cache, hb, box: dict) -> None:
    """Keep the handed-back commit reachable and record it, so Files, Diff, Bundle and the plan
    documents of a finished run do not depend on the temporary gate row that resuming deletes."""
    try:
        with cache.lock(), repocache.late():  # the record of work handed back, even as the worker stops
            if not _current(deps, task, box):  # it can have ended while this waited for the cache
                return
            try:
                before = files._ref_sha(cache, files.final_ref(task.id))
                if before:  # a reopened run: what it finished with is still its own work
                    files._git(cache, ["update-ref", files.artifact_ref(task.id, before), before])
            except Exception:  # noqa: BLE001 - recording this hand back must not depend on the last one
                _log.warning("Unable to keep the earlier final commit of task %s", task.id, exc_info=True)
            repocache.run(["git", "-C", cache.path, "update-ref", files.final_ref(task.id), hb.sha],
                          capture_output=True, timeout=60, check=True)
            base = files.artifact_merge_base(cache, task.id, task.base, hb.sha)
            names_ = files.changed(cache, base, hb.sha) if base else None
            plans = files.own_plans(cache, task.id, task.base, hb.sha, record=True,
                                    fresh=bool(box.get("fetched")),
                                    pushed=files.pushed_commits(deps.settings.data_dir, task.id))
        if names_ is not None:
            box["changed"] = len(names_)
        with _writing(deps, task, box) as ours:
            if ours:
                filestore.set_gate(deps.engine.store, task.id, hb.branch, hb.sha, hb.pushed, plans,
                                   hb.bundle or "")
    except Exception:  # noqa: BLE001 - the run is handed back; this is bookkeeping
        pass


def _save_attempt(task, deps: Deps, status: str | None, box: dict) -> None:
    """Keep a finished run's last attempt in run_usage, so a later reopen sums it with its own."""
    if status not in ("done", "failed") or box.get("usage_saved"):
        return
    try:
        from slcloud import metrics
        usage, total = usage_of(box.get("driver")), getattr(box.get("driver"), "process_cost", None)
        if usage is not None and total is not None:
            usage["process_cost"] = total
        metrics.save_usage(deps.engine.store, task.id, usage)
        box["usage_saved"] = usage is not None
    except Exception:  # noqa: BLE001 - bookkeeping must not fail the run
        pass


def _same_gen(deps: Deps, task_id: str, gen: int) -> bool:
    """True while no reopen has been claimed since the attempt of generation `gen` started."""
    try:
        rows = deps.engine.store.query("SELECT COALESCE(reopens,0) AS n FROM tasks WHERE id=?", (task_id,))
        return bool(rows) and rows[0]["n"] == gen
    except Exception:  # noqa: BLE001 - on any doubt, leave the row alone
        return False


def _retain(task, deps: Deps, status: str | None, box: dict, gen: int | None = None) -> bool:
    """Keep the run dir of a done or failed run for retain_hours and save its session; True if kept."""
    hours = getattr(deps.settings, "retain_hours", 12)
    if status not in ("done", "failed") or not hours or hours < 0:
        return False
    try:
        until = (datetime.fromtimestamp(deps.clock(), timezone.utc) + timedelta(hours=hours)).isoformat()
        last = getattr(box.get("driver"), "session", None) if box.get("started") else None
        session = box["session"] if "session" in box else last
        n = deps.engine.store.exec(
            "UPDATE tasks SET session=COALESCE(?, session), retain_until=? "
            "WHERE id=? AND status IN ('done','failed') AND COALESCE(reopens,0)=COALESCE(?, COALESCE(reopens,0))",
            (session, until, task.id, gen))
        return n == 1
    except Exception:  # noqa: BLE001 - on any doubt the dir is removed as before
        return False


def _forget_unstarted(task, deps: Deps, status: str | None, box: dict, gen: int | None = None) -> None:
    """An attempt whose agent never ran (exec or launch failure) has no real session: drop the one
    the row holds, so the next attempt does not --resume a session the agent never wrote."""
    if status not in ("done", "failed") or "driver" not in box or box.get("started") or "session" in box:
        return
    try:
        deps.engine.store.exec("UPDATE tasks SET session=NULL WHERE id=? AND status IN ('done','failed') "
                               "AND COALESCE(reopens,0)=COALESCE(?, COALESCE(reopens,0))", (task.id, gen))
    except Exception:  # noqa: BLE001 - bookkeeping must not fail the run
        pass


def _session_alive(deps: Deps, task, run_dir: str, session: str | None) -> bool:
    """False when the run's agent state no longer holds `session` (resume would exit at once);
    True when it does or when the runner or agent cannot tell."""
    path = getattr(deps.runner, "state_path", None)
    if not session or path is None:
        return bool(session)
    try:
        from slcloud.drivers import _DRIVERS
        cls = _DRIVERS.get(task.agent)
        got = cls.has_session(lambda name: path(run_dir, name), session) if cls else None
    except Exception:  # noqa: BLE001 - unknown: try the resume as before
        got = None
    return got is not False


_KILLED = (137, -9)  # SIGKILL, as a container and as a local process report it
# claude prints this on every resumed container (only /root/.claude is mounted); it is harmless.
_CONFIG_NOISE = re.compile(r"\s*(Claude configuration file not found at:|A backup file exists at:|"
                           r"You can manually restore it by running:).*\.claude\.json")


def _exit_reason(r, text: str | None = None) -> str:
    """A short reason for an agent that failed: its exit code and the tail of its stderr."""
    code = getattr(r, "code", None)
    head = f"agent failed (exit {code})" if code is not None else "agent failed"
    if code in _KILLED:
        head = f"agent was killed (exit {code}), probably because the machine ran out of memory"
    detail = (text or "").strip()[:400]
    if not detail and r is not None and r.stderr:
        lines = [ln for ln in r.stderr.strip().splitlines() if ln.strip() and not _CONFIG_NOISE.match(ln)]
        detail = "\n".join(lines[-5:])[-400:]
    return redact(f"{head}: {detail}" if detail else head)


def _stopped(deps: Deps, task_id: str) -> bool:
    """True once the worker is stopping and this run's row says so: nothing more may change."""
    if not deps.closed.is_set():
        return False
    rows = deps.engine.store.query("SELECT status, error FROM tasks WHERE id=?", (task_id,))
    return bool(rows) and rows[0]["status"] == "failed" and rows[0]["error"] == STOPPED


class _AttemptEngine:
    """The engine as a run's own threads see it: once the attempt is over (the run ended, was stopped,
    reopened or claimed elsewhere), their writes are dropped. Each check and write is one transaction."""

    def __init__(self, deps: Deps, task, box: dict):
        self._deps, self._engine, self._task, self._box = deps, deps.engine, task, box

    def __getattr__(self, name):
        return getattr(self._engine, name)

    def add_live_event(self, task_id: str, kind: str, data: dict) -> bool:
        with _writing(self._deps, self._task, self._box) as ours:
            return ours and self._engine.add_live_event(task_id, kind, data)

    def mark_nudge(self, nudge_id: int, status: str, *, unacked: bool = False) -> None:
        with _writing(self._deps, self._task, self._box) as ours:
            # A stopping worker's dead drivers refuse nudges; only what an agent was handed is recorded.
            if ours and (status == "delivered" or not self._deps.closed.is_set()):
                self._engine.mark_nudge(nudge_id, status, unacked=unacked)

    def ack_nudges(self, task_id: str, ids: list[int]) -> None:
        with _writing(self._deps, self._task, self._box) as ours:
            if ours:
                self._engine.ack_nudges(task_id, ids)

    def rename(self, task_id: str, name: str):
        with _writing(self._deps, self._task, self._box) as ours:
            return self._engine.rename(task_id, name) if ours else self._engine._load(task_id)


def stop_attempts(deps: Deps) -> list:
    """Close the start gate, record every live run as failed with STOPPED, then kill their agents.
    Returns the names of the runs recorded."""
    with deps.gate:
        deps.closed.set()
        live = list(deps.attempts.values())
    names_, doomed = [], []
    for task, box in live:
        try:
            got = _fail(task, deps, STOPPED, box=box)
        except BadTransition:  # it ended or paused by itself, or another attempt has it now
            continue
        except Exception:  # noqa: BLE001 - one run's error must not keep the others from stopping
            _log.warning("Unable to record stopped run %s", task.id, exc_info=True)
            continue
        doomed.append(box)
        if got.status == "failed":
            names_.append(got.name)
            _record_metrics(task, deps, got.status, box)
    killers = [threading.Thread(target=_kill_box, args=(box,), daemon=True) for box in doomed]
    for t in killers:
        t.start()
    end = time.monotonic() + _KILL_WAIT
    for t in killers:
        t.join(max(0.0, end - time.monotonic()))
    return names_


def _kill_box(box: dict) -> None:
    """Kill an attempt's agent jobs and whatever command its sandbox is running."""
    for kill in (box.get("kill"), getattr(box.get("sandbox"), "kill", None)):
        if kill is not None:
            try:
                kill()
            except Exception:  # noqa: BLE001 - the run is already recorded
                _log.warning("Unable to kill a stopped run's agent", exc_info=True)


def run_task(task, deps: Deps):
    with deps.gate:
        late = deps.closed.is_set()
        box: dict = {"attempt": (getattr(deps.engine, "worker_id", None), getattr(task, "reopens", 0) or 0)}
        entry = (task, box)
        if not late:
            # The same run reopened and claimed again while this thread ran late: the newer entry stays.
            held = deps.attempts.get(task.id)
            if held is None or (getattr(held[0], "reopens", 0) or 0) <= (getattr(task, "reopens", 0) or 0):
                deps.attempts[task.id] = entry
    try:
        if late:  # claimed as the worker stopped: nothing may start
            got = _fail(task, deps, STOPPED, box=box)
            if got.status == "failed":  # not in stop_attempts' list, and no finalizer will run
                _record_metrics(task, deps, got.status, box)
            return got
        return _run_attempt(task, deps, box)
    except Superseded:
        return _gone(task, deps)
    finally:
        with deps.gate:  # only this attempt's own entry: a newer one must stay visible to a stop
            if deps.attempts.get(task.id) is entry:
                del deps.attempts[task.id]


def _superseded(task, deps: Deps) -> bool:
    """True once the run was reopened after this attempt was claimed."""
    rows = deps.engine.store.query("SELECT COALESCE(reopens,0) AS n FROM tasks WHERE id=?", (task.id,))
    return bool(rows) and rows[0]["n"] != (getattr(task, "reopens", 0) or 0)


def _clear_leftovers(task, deps: Deps, box: dict):
    """Remove the sandboxes an earlier attempt left of this run before this one touches the checkout
    they share; only this attempt launches sandboxes for a running run. None once none is left, else
    the run as this attempt leaves it: failed, or untouched on a cancel, a stop or a newer attempt."""
    listing = getattr(deps.runner, "labelled", None)
    if listing is None:
        return None
    end, pause = time.monotonic() + _LEFTOVER_WAIT, _LEFTOVER_PAUSE

    def halted() -> bool:
        return deps.closed.is_set() or _cancelled(task, deps) or _superseded(task, deps)

    while not halted():
        try:
            mine = [name for name, tid, _ in listing() if tid == task.id]
        except RuntimeError:
            _log.warning("could not list sandboxes before run %s", task.id, exc_info=True)
        else:
            if mine and halted():  # the listing can be slow: a newer attempt's sandbox is not ours
                break
            if not mine or all([recovery._remove(deps, name, task.id) for name in mine]):  # try every one
                if halted():  # a stop, cancel or newer attempt came while the runtime answered
                    break
                return None
        left = end - time.monotonic()
        if left <= 0:
            return _fail(task, deps, _LEFTOVER, box=box)
        wake = time.monotonic() + min(pause, left)
        pause *= 2
        while (rest := wake - time.monotonic()) > 0 and not _cancelled(task, deps):
            if deps.closed.wait(min(rest, deps.poll)):
                break
    return _gone(task, deps)


def _run_attempt(task, deps: Deps, box: dict):
    run_dir = os.path.join(deps.settings.work_dir, task.id)
    keep, status, ran, blocked = False, None, False, False
    adeps = copy.copy(deps)
    adeps.engine = _AttemptEngine(deps, task, box)
    try:
        try:
            res = _clear_leftovers(task, adeps, box)
            blocked = res is not None
            if not blocked:
                ran = True
                res = _run_task(task, adeps, run_dir, box)
        except Superseded:  # the run moved on: this attempt changes nothing more
            res = _gone(task, deps)
        status = getattr(res, "status", None)
        # A blocked attempt never had the checkout, and one that could not rename its branch promised to
        # keep it: it stays for the nudge, even with retention off.
        keep = status == "waiting" or ((blocked or box.get("keep", False)) and status == "failed")
        return res
    finally:
        if status is None:  # an exception got out: use whatever status the row holds
            try:
                status = deps.engine._load(task.id).status
            except Exception:  # noqa: BLE001
                status = None
        if box.get("sandbox") is not None:
            box["sandbox"].clear()
        # `_run_task` drops a cancelled run's pre-run branch record; an attempt that never got there does here.
        if not ran and status == "cancelled":
            _drop_pushed(deps, task.id)
            _drop_branch_before(deps, task.id)
        # A stopping worker's run is stop_attempts' to record: its row, session and dir stay as they are.
        left = deps.closed.is_set() and (deps.engine._load(task.id).status == "running"
                                         or _stopped(deps, task.id))
        if not left:
            _finish(task, deps, run_dir, status, keep, box)
            if status == "failed" and box.get("reopen") and not deps.closed.is_set():
                _reopen_unproven(task, deps, box["reopen"])


def _reopen_unproven(task, deps: Deps, text: str) -> None:
    """The one automatic reopen of a run that is not proven finished, in a fresh session."""
    gen = getattr(task, "reopens", 0) or 0
    still = "id=? AND status='failed' AND COALESCE(reopens,0)=?"  # the row is still this attempt's

    def claim(db) -> None:  # in the reopen's own transaction: a person's nudge wins
        if not db.execute(f"UPDATE tasks SET session=NULL WHERE {still}", (task.id, gen)).rowcount:
            raise BadTransition("the run moved on")

    try:
        deps.engine.reopen(task.id, "server", text, auto=True, before=claim)
    except Exception as e:  # noqa: BLE001 - the run stays failed, with its draft PR; a nudge reopens it
        _log.warning("Unable to reopen run %s", task.id, exc_info=True)
        with contextlib.suppress(Exception):
            if deps.engine.store.query(f"SELECT 1 FROM tasks WHERE {still}", (task.id, gen)):
                deps.engine.add_live_event(task.id, "notice", {"text": (
                    f"Could not reopen this run by itself ({redact(str(e))[:200] or type(e).__name__}); "
                    "nudge this run to finish it.")})


def _finish(task, deps: Deps, run_dir: str, status: str | None, keep: bool, box: dict) -> None:
    # This attempt's reopen generation: a reopen claimed since (by any worker) bumped it, and the
    # newer attempt's session, usage and dir are then not this finalizer's to touch.
    gen = getattr(task, "reopens", 0) or 0
    with deps.engine.store._lock:  # in-process writers wait; the check and the writes stay together
        if _same_gen(deps, task.id, gen):
            _record_metrics(task, deps, status, box)
            _save_attempt(task, deps, status, box)
    _forget_unstarted(task, deps, status, box, gen)
    if not keep and not _retain(task, deps, status, box, gen):
        # Detached only while the row is still ended and still this attempt's.
        try:
            # A stop can record the run after _retain read it as running: retain_until then says to keep it.
            _remove_if(deps, task.id, "SELECT 1 FROM tasks WHERE id=? AND status NOT IN "
                                      "('queued','running','waiting') AND COALESCE(reopens,0)=? "
                                      "AND retain_until IS NULL", (task.id, gen))
        except Exception:  # noqa: BLE001 - housekeeping: the sweep removes it later as an orphan or expiry
            _log.warning("Unable to remove run dir %s", task.id, exc_info=True)


def _num(v) -> float:
    return v if isinstance(v, (int, float)) and v > 0 else 0


class _Watchdog:
    """The agent run's limits: no output line for run_idle_minutes, or longer than run_max_hours.
    On a hit it records why and calls on_hit (which kills the sandbox)."""

    def __init__(self, settings, on_hit: Callable[[], None], clock: Callable[[], float] = time.monotonic):
        self.idle_s = _num(getattr(settings, "run_idle_minutes", 60)) * 60
        self.cap_s = _num(getattr(settings, "run_max_hours", 0)) * 3600
        self._idle_min = getattr(settings, "run_idle_minutes", 60)
        self._cap_h = getattr(settings, "run_max_hours", 0)
        self._on_hit, self._clock = on_hit, clock
        self.why: str | None = None
        self._start = self._last = clock()
        self._stop = threading.Event()
        self._thread = None
        if self.idle_s or self.cap_s:
            self._thread = threading.Thread(target=self._watch, daemon=True)
            self._thread.start()

    def seen(self) -> None:
        self._last = self._clock()

    def stop(self) -> None:
        self._stop.set()

    def _watch(self) -> None:
        tick = max(0.05, min(5.0, *(s / 4 for s in (self.idle_s, self.cap_s) if s)))
        while not self._stop.wait(tick):
            now = self._clock()
            if self.cap_s and now - self._start >= self.cap_s:
                self.why = f"hit the {self._cap_h:g} h run cap"
            elif self.idle_s and now - self._last >= self.idle_s:
                self.why = f"no output for {self._idle_min:g} min"
            if self.why:
                try:
                    self._on_hit()
                except Exception:  # noqa: BLE001 - the run fails on `why` either way
                    pass
                return


_PREVIEW_HINT = ("\n\nTo share a running server for testing, run `superlite-cli preview <port> [label]` "
                 "after it listens on 0.0.0.0."
                 "\n\nDo not push to the default branch or to the branch this run started from, even if you can, "
                 "unless the request asks for it: keep your work on this run's own branch, which is handed "
                 "back for you.")


def _opening_hint(agent: str) -> str:
    """What the worker adds to a new session's prompt. Claude has the style note in its system prompt."""
    return _PREVIEW_HINT if agent == "claude" else f"{_PREVIEW_HINT}\n\n{STYLE_NOTE}"


def _announce(task, deps: Deps, ev: dict, secrets: list[str] = ()) -> None:
    """Emit a preview event per announce; detection reads the command masked as Capture stores it."""
    if isinstance(ev, dict) and isinstance(ev.get("target"), str):
        ev = {**ev, "target": redact(mask(ev["target"], list(secrets)))}
    found = previews.detect_previews(ev)
    if not found:
        return
    u = urlsplit(getattr(deps.settings, "public_url", "") or "http://localhost")
    for port, label in found:
        url = previews.preview_url(task.id, port, previews.preview_domain(deps.settings),
                                   u.scheme or "http", u.port)
        deps.engine.add_live_event(task.id, "preview", {"port": port, "label": label, "url": url})


def _turn_end(ev: dict) -> str | None:
    """Normalise both turn-end shapes to 'done' or 'error' (else None)."""
    kind = ev.get("kind")
    if kind == "status":
        return ev.get("status") if ev.get("status") in ("done", "error") else None
    return kind if kind in ("done", "error") else None


def _accepts_on_name(runner) -> bool:
    """Whether runner.start takes `on_name` (injected or older runners may not); inspected per call."""
    try:
        params = inspect.signature(runner.start).parameters
    except (TypeError, ValueError):
        return False
    return "on_name" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


class _Sandbox:
    def __init__(self, task, deps: Deps, run_dir: str, cache, env: dict[str, str]):
        self.deps, self.run_dir, self.env = deps, run_dir, env
        self.task_id, self.containers = getattr(task, "id", None), []
        self.attempt = (getattr(deps.engine, "worker_id", None), getattr(task, "reopens", 0) or 0)
        self.procs: list = []  # the sh commands still running, for stop_attempts
        self.agents: list = []  # the agent jobs started, for stop_attempts
        self.mounts = [Mount(cache.path, cache.path, True)]

    @property
    def workdir(self) -> str:
        """Where the agent sees the checkout: /work in a container, the run dir under `process`."""
        for_ = getattr(self.deps.runner, "workdir_for", None)
        return for_(self.run_dir) if for_ else "/work"

    def job(self, command: list[str], env: dict[str, str] | None = None) -> Job:
        labels = {"slcloud.run": self.task_id}
        if self.deps.worker_id:
            labels["slcloud.worker"] = self.deps.worker_id
        return Job(self.deps.settings.worker_image, command, {**self.env, **(env or {})},
                   self.run_dir, mounts=list(self.mounts), labels=labels)

    def _launch(self, start: Callable[[], Any]):
        """Every launch goes through the start gate, held only while the process is started: never
        for the database, a container or git, which a stop waiting for the gate cannot afford."""
        with self.deps.gate:
            if self.deps.closed.is_set():
                raise RuntimeError(STOPPED)
            return start()

    def start(self, command: list[str]):
        """The long-lived agent process: no wall-clock timeout on the job (_Watchdog enforces the run
        limits); its container is registered so previews can reach it."""
        job = self.job(command)
        job.timeout_s = 0
        late: list[str] = []  # not recorded under the gate: the database was busy
        naming = ({"on_name": lambda name: self._named(name, late)}
                  if _accepts_on_name(self.deps.runner) else {})

        def start():
            p = self.deps.runner.start(job, **naming)
            self.agents.append(p)  # listed before the gate is free: a stop that takes it next kills it
            return p

        p = self._launch(start)
        for name in late:
            self._register(name)
        return p

    def kill(self) -> None:
        for p in [*self.procs, *self.agents]:
            p.kill()

    def _record(self, name: str) -> None:
        """Record the sandbox for previews; no row is written for a run that is over."""
        previews.record_sandbox(self.deps.engine.store, self.task_id, name, attempt=self.attempt)

    def _named(self, name: str, late: list[str]) -> None:
        """Called under the start gate, so it records only if that takes no waiting at all."""
        self.containers.append(name)
        try:
            with self.deps.engine.store.briefly(0):
                self._record(name)
        except Exception:  # noqa: BLE001 - busy: recorded once the gate is free
            late.append(name)

    def _register(self, name: str) -> None:
        """Record after the gate, waiting for the database. A failure costs only the previews; recovery
        and a stop find the sandbox by its labels."""
        try:
            self._record(name)
        except Exception:  # noqa: BLE001 - the agent is running; the run does not depend on the row
            _log.warning("could not register sandbox %s of %s", name, self.task_id, exc_info=True)

    def clear(self) -> None:
        for name in self.containers:
            try:
                previews.clear_sandbox(self.deps.engine.store, self.task_id, name)
            except Exception:  # noqa: BLE001 - cleanup must not mask the run's outcome
                pass
        self.containers.clear()

    def sh(self, command: list[str], env: dict[str, str] | None = None) -> None:
        job = self.job(command, env)

        def start():
            p = self.deps.runner.start(job)
            self.procs.append(p)  # listed before the gate is free: a stop that takes it next kills it
            return p

        p = self._launch(start)
        try:
            p.close_stdin()
            for _ in p.lines():
                pass
            r = p.wait()
        finally:
            self.procs.remove(p)
        if r.timed_out or r.code != 0:
            raise RuntimeError((r.stderr or f"exit {r.code}").strip()[-500:])


class _PushGuard:
    """The repo cache as safe_hand_back sees it: `check`, then `record`, run right before every push, and
    `fetched` after every fetch of origin. `record` may answer as `_record_push` does; the branches
    `fetched` returns read as taken on origin, whether they are there or not."""

    def __init__(self, cache, check: Callable[[], None],
                 record: Callable[[str, str], None] = lambda ref, branch: None,
                 fetched: Callable[[], None] = lambda: None):
        self._cache, self._check, self._record, self._fetched = cache, check, record, fetched
        self.fresh = False  # has a fetch of origin worked?

    def __getattr__(self, name):
        return getattr(self._cache, name)

    def fetch(self) -> set[str]:
        branches = self._cache.fetch()
        self.fresh = True
        return branches | (self._fetched() or set())

    def push(self, ref: str, branch: str, *args, **kwargs) -> bool:
        self._check()
        refused = self._record(ref, branch)
        if refused is False:
            return False
        ok = self._cache.push(ref, branch, *args, **kwargs)
        if not ok and refused:
            refused()
        return ok

    def drop_ref(self, ref: str) -> None:
        # The hand back's last step, after it let the cache lock go: a newer attempt imports this same
        # ref, and uses it only while it holds the lock. Still run once a stop has closed the gate.
        with self._cache.lock(), repocache.late():
            self._cache.drop_ref(ref)


def _handle(deps: Deps, member: str) -> str:
    try:
        rows = deps.engine.store.query("SELECT handle FROM members WHERE id=?", (member,))
    except Exception:  # noqa: BLE001 - label only
        rows = []
    return rows[0]["handle"] if rows else member


def starter_env(deps: Deps, task) -> dict[str, str]:
    """Git env for one run: authored by the starter, committed by the factory, plus the trailer.
    A starter without an email is refused: the run never falls back to the factory identity.
    A removed starter is still credited with the address they had (removed_email)."""
    rows = deps.engine.store.query(
        "SELECT m.handle, COALESCE(m.email, CASE WHEN m.removed=1 THEN m.removed_email END) AS email "
        "FROM tasks t JOIN members m ON m.id=COALESCE(t.started_by, t.owner) WHERE t.id=?", (task.id,))
    if not rows or not (rows[0]["email"] or "").strip():
        raise Rejected("the person who started this run has no email: add one in Settings first")
    return {**_GIT_ENV, **gitops.author_env(rows[0]["handle"], rows[0]["email"]),
            "SL_STARTER": f"{rows[0]['handle']} {rows[0]['email']}"}


GIT_TOKEN_DIR = "/run/slcloud-git"
GIT_TOKEN_PATH = GIT_TOKEN_DIR + "/git-token"


def _token_dir(deps: Deps, task_id: str) -> str:
    """The task's dir; every attempt of the task writes its token in its own subdir (_attempt_dir)."""
    return os.path.join(deps.settings.data_dir, "gitcreds", task_id)


def _attempt_dir(deps: Deps, task_id: str) -> str:
    """A fresh <data_dir>/gitcreds/<task_id>/<attempt-id> (0700): attempts of one task never share
    a dir, so one attempt's cleanup cannot delete the token of the next (claimed after a pause)."""
    d = os.path.join(_token_dir(deps, task_id), uuid.uuid4().hex)
    for _ in range(5):  # a sweep or another attempt may rmdir the empty task dir in between
        try:
            os.makedirs(d, mode=0o700)
            break
        except FileNotFoundError:
            continue
    else:
        os.makedirs(d, mode=0o700)
    os.chmod(d, 0o700)
    return d


# Each attempt holds an exclusive flock on <attempt dir>/lock while the dir is in use; the sweep
# deletes only dirs whose lock it can take. flock assumes every worker sharing data_dir runs on one
# host kernel (true for compose: one bind mount); it does not work across hosts on a network share.
_TOKEN_LOCK = "lock"
_LOCKLESS_AGE = 600  # the sweep never touches a dir younger than this (lock file or not)


def _lock_attempt(d: str) -> int:
    """Create and flock <d>/lock. A sweep may delete the dir between the create and the flock; the
    lock then sits on an unlinked file, so it is checked against the path: FileNotFoundError when
    the locked file is no longer <d>/lock."""
    path = os.path.join(d, _TOKEN_LOCK)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        held, now = os.fstat(fd), os.stat(path)
        if (held.st_ino, held.st_dev) != (now.st_ino, now.st_dev):
            raise FileNotFoundError(errno.ENOENT, "attempt lock replaced", path)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _locked_attempt(deps: Deps, task_id: str) -> tuple[str, int]:
    """A fresh attempt dir and the fd of its held lock; a dir swept before its lock was verified is
    abandoned for a new one (bounded retries)."""
    for i in range(5):
        d = _attempt_dir(deps, task_id)
        try:
            return d, _lock_attempt(d)
        except FileNotFoundError:
            if i == 4:
                raise
    raise AssertionError("unreachable")


def _remove_attempt(d: str, fd: int | None) -> None:
    """Delete the attempt dir (while still holding its lock), then the task dir if now empty."""
    try:
        shutil.rmtree(d, ignore_errors=True)
    finally:
        if fd is not None:
            os.close(fd)
    try:
        os.rmdir(os.path.dirname(d))
    except OSError:  # another attempt's dir is there, or it is gone already
        pass


def _commit_email(cred, member_email: str) -> str:
    """Every host: the member's current cloud email (spec: commit email), so a later email change
    applies; the credential's saved email is only a fallback when the member has none."""
    return member_email or (cred.email if cred is not None else None) or ""


def _reap_token_dirs(deps: Deps) -> None:
    """Remove attempt dirs left by a worker killed mid-run (OOM, SIGKILL never reaches _run_task's
    finally). A live attempt holds its dir's flock, so a dir whose lock this sweep can take is
    abandoned and deleted under the lock; a held lock means live (any worker): skip. No DB snapshot,
    so a task claimed between listing and deleting cannot lose its token."""
    root = os.path.join(deps.settings.data_dir, "gitcreds")
    try:
        tasks = os.listdir(root)
    except OSError:
        return
    now = time.time()
    for name in tasks:
        tdir = os.path.join(root, name)
        try:
            entries = os.listdir(tdir)
        except OSError:
            continue
        for e in entries:
            d = os.path.join(tdir, e)
            try:
                if not os.path.isdir(d) or os.path.islink(d):  # a token file of the old layout
                    if now - os.lstat(d).st_mtime > _LOCKLESS_AGE:
                        os.remove(d)
                    continue
                if now - os.stat(d).st_mtime <= _LOCKLESS_AGE:
                    continue  # young: maybe an attempt between creating its lock and taking it
                try:
                    fd = os.open(os.path.join(d, _TOKEN_LOCK), os.O_RDWR)
                except FileNotFoundError:
                    shutil.rmtree(d, ignore_errors=True)
                    continue
                try:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError as exc:
                        if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                            continue  # live attempt
                        raise
                    shutil.rmtree(d, ignore_errors=True)
                finally:
                    os.close(fd)
            except OSError:  # gone meanwhile, or unreadable: retry on the next sweep
                continue
        try:
            os.rmdir(tdir)
        except OSError:
            pass


_HOST_NAMES = {"github": "GitHub", "bitbucket": "Bitbucket"}


def _cred_unusable(deps: Deps, task, handle: str, host: str, exc: BaseException, cred) -> None:
    """Feed notice for a credential the run cannot use; never carries token material."""
    if isinstance(exc, OSError):
        why = f"{type(exc).__name__}: {exc.strerror or 'error'}"
    else:
        why = str(exc) or type(exc).__name__
    why = mask(why, [cred.token] if cred is not None and cred.token else [])
    name = _HOST_NAMES.get(host, host)
    try:
        deps.engine.add_live_event(task.id, "notice", {
            "text": f"Could not use {handle}'s {name} credential ({why[:120]}): using worker credentials."})
    except Exception:  # noqa: BLE001 - the notice must not fail the run
        _log.warning("Unable to record the credential notice", exc_info=True)


def git_identity(deps: Deps, task, token_dir: str | None = None):
    """(cred, sandbox git env, host) for one run: the starter's git identity, and their sealed
    credential for the repo's host when they have one. A credential's token is written to
    <token_dir>/git-token (file 0400), token_dir being the attempt's dir (a fresh one when not
    given); the caller removes it."""
    from slcloud import sandboxgit
    from slcloud.githosts import GitCreds
    rows = deps.engine.store.query(
        "SELECT m.id, m.handle, COALESCE(m.email, CASE WHEN m.removed=1 THEN m.removed_email END) AS email "
        "FROM tasks t JOIN members m ON m.id=COALESCE(t.started_by, t.owner) WHERE t.id=?", (task.id,))
    member, handle, email = (rows[0]["id"], rows[0]["handle"], rows[0]["email"]) if rows else ("", "", "")
    host = hostapi.host_for_repo(task.repo)
    cred, token_path = None, None
    try:  # C6: an unusable credential (undecryptable, token file not writable) runs unconnected
        if host and member:
            creds = getattr(deps, "gitcreds", None) or GitCreds(deps.engine.store, deps.vault, None)
            cred = creds.for_run(member, host)
        if cred is not None:
            if token_dir == "":  # the attempt's credential dir could not be prepared
                raise OSError("credential dir unavailable")
            d = token_dir or _attempt_dir(deps, task.id)
            sandboxgit.write_token_file(d, cred.token)
            token_path = GIT_TOKEN_PATH
            for_ = getattr(deps.runner, "workdir_for", None)
            if for_ is not None and for_("/x") == "/x":  # no container (ProcessRunner): read the host file
                token_path = os.path.join(d, "git-token")
    except (Rejected, OSError) as exc:
        _cred_unusable(deps, task, handle, host, exc, cred)
        cred, token_path = None, None
    name = (cred.name or cred.login) if cred is not None else ""
    # Connected runs push to the hosted repo (the checkout's origin is the read-only cache) and
    # gh/bkt are told which repo they work on; committer stays the factory (spec: commit identity).
    env = sandboxgit.git_env(cred, name or handle, _commit_email(cred, email),
                             token_path, hostapi.push_url(task.repo) if cred is not None else None)
    if cred is not None:
        env.update({k: _GIT_ENV[k] for k in ("GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")})
        try:  # pin the author too, so an inherited GIT_AUTHOR_* can't override user.name/email
            env.update(gitops.author_env(name or handle, _commit_email(cred, email)))
        except Rejected:  # an odd profile name keeps the user.name/user.email config only
            pass
    return cred, env, host


def _resolve_key(deps: Deps, task, provider: str) -> str | None:
    try:
        from slcloud import keys
    except ImportError:  # keys.py not there: the workspace vault is the only source
        return deps.vault.get(task.ws, provider)
    return keys.resolve_key(deps.engine.store, deps.vault, task.ws, provider)


def _kill(driver) -> None:
    """Stop the agent now: kill the sandbox job (container removed too), then end its input. Killing
    first: closing stdin waits for a write blocked on a full pipe, which only the kill unblocks.
    `stopped` is set first, so the driver starts no queued turn meanwhile."""
    try:
        driver.stopped = True
        proc = getattr(driver, "proc", None)
        if proc is not None:
            proc.kill()
    finally:
        driver.stop()


def _asks(driver) -> str | None:
    """What the driver's last answer waits for: "plan", "question" (human-orchestrated runs only) or None."""
    res = driver.result()
    if not res.ok:
        return None
    if res.plan or PLAN_MARK in (res.text or ""):
        return "plan"
    return "question" if driver.orchestrator == "human" and is_question(res.text or "") else None


_LEAVE_S = 2  # how long an agent that asked something or failed has to exit by itself, before its sandbox is stopped


def _close_input(driver) -> None:
    """End a lingering agent's input once it is over, so the agent exits. On another thread: closing waits
    for a nudge write blocked on a full pipe."""
    if not driver.end_input():
        return
    threading.Thread(target=driver.stop, daemon=True).start()


def _pump_nudges(task, deps: Deps, driver, stop: threading.Event, secrets: list[str],
                 cancel: threading.Event | None = None) -> None:
    eng, off = deps.engine, False
    cancel = cancel if cancel is not None else threading.Event()
    # Nudges a driver has queued for its next turn: still pending in the inbox until that turn starts.
    # Ids handed to the driver this run: a poll snapshot read before resumed() marked one delivered
    # must not hand it over again (F-R8-5).
    lock, accepted, handed = threading.Lock(), [], set()

    # The ids the driver took, in order, and those its ack has named; an ack can arrive before or while
    # its nudge is marked, so both happen under one lock.
    sent, taken, marking = [], set(), threading.Lock()

    def delivered(nudge_id: int) -> None:
        with marking:
            eng.mark_nudge(nudge_id, "delivered",
                           unacked=getattr(driver, "acks", False) and nudge_id not in taken)

    def acked(lo: int, hi: int) -> None:
        try:
            with marking:
                ids = sent[lo:hi]
                taken.update(ids)
                eng.ack_nudges(task.id, ids)
        except Exception:  # noqa: BLE001 - left unacked: a later attempt sends it again
            pass

    def resumed(count: int) -> None:
        with lock:
            batch, accepted[:] = accepted[:count], accepted[count:]
        for n in batch:
            try:
                delivered(n["id"])
                eng.add_live_event(task.id, "nudge", {"by": _handle(deps, n["sender"]),
                                                      "text": redact(mask(n["text"], secrets))})
            except Exception:  # noqa: BLE001 - bookkeeping must not break the turn
                pass

    def notice(text: str) -> None:
        try:
            eng.add_live_event(task.id, "notice", {"text": text})
        except Exception:  # noqa: BLE001 - bookkeeping must not break the turn
            pass

    if hasattr(driver, "on_resume"):
        driver.on_resume = resumed
    if hasattr(driver, "on_ack"):
        driver.on_ack = acked
    if hasattr(driver, "on_notice"):
        driver.on_notice = notice
    while not stop.is_set():
        try:
            if _cancelled(task, deps):
                cancel.set()
                _kill(driver)
                return
            for n in eng.pending_nudges(task.id):
                with lock:
                    if n["id"] in handed:
                        continue  # queued in the driver or already delivered: stale snapshot
                    # Registered before the hand-over, so resumed() finds it however soon the agent
                    # reads it; the lock is not held during driver.nudge(), which may block on a full
                    # stdin pipe while the output reader (which calls resumed()) must keep draining.
                    if not off:
                        handed.add(n["id"])
                        accepted.append(n)
                        sent.append(n["id"])  # before the hand-over: its ack may beat the return
                if off:
                    eng.mark_nudge(n["id"], "unsupported")
                    continue
                try:
                    res = driver.nudge(n["text"])
                except (OSError, ValueError):  # the pipe to the agent is gone
                    res = "failed"
                except Exception:  # noqa: BLE001 - a broken driver means watch-only
                    res = "unsupported"
                if res == "queued":
                    continue
                with lock:
                    if n in accepted:
                        accepted.remove(n)
                    if res != "delivered":
                        sent.pop()  # the driver did not take it, and counts only those it took
                if res == "delivered":
                    delivered(n["id"])
                    eng.add_live_event(task.id, "nudge",
                                       {"by": _handle(deps, n["sender"]),
                                        "text": redact(mask(n["text"], secrets))})
                elif stop.is_set() or getattr(driver, "stopped", False):
                    continue  # the run is ending: still queued, for the next attempt
                elif res == "failed":  # not offered again in this attempt (it stays in `handed`)
                    notice("a nudge could not be sent; it is kept for the next attempt")
                else:
                    off = True
                    with lock:
                        handed.discard(n["id"])  # a write that fails here is made again next poll
                    eng.mark_nudge(n["id"], "unsupported")
                    eng.add_live_event(task.id, "notice", {"text": "nudges are off"})
            if hasattr(driver, "tick"):
                driver.tick()  # a nudge still unread may now move a long tool call to the background
            if getattr(driver, "lingers", False):
                _close_input(driver)  # no turn came for the last background work; no line would tell the reader
        except Exception:  # noqa: BLE001 - polling must never kill the run
            pass
        stop.wait(deps.poll)


def _run_task(task, deps: Deps, run_dir: str, box: dict | None = None):
    secrets: list[str] = []
    tokdir, fd = None, None
    out = None
    try:
        try:
            tokdir, fd = _locked_attempt(deps, task.id)  # this attempt's own dir, locked before any token
        except OSError:
            # C6: no credential dir must not fail a run; "" makes git_identity run it unconnected
            tokdir, fd = "", None
        out = _run_task_inner(task, deps, run_dir, box, secrets, tokdir)
        return out
    finally:
        if tokdir:
            _remove_attempt(tokdir, fd)
        # Every other run can run again (an answer, a reopen, also after an exception left it for the
        # supervisor to fail) and must still know which branch it pushed; the sweep drops the records
        # once the run is deleted.
        if not deps.closed.is_set() and _over_for_good(deps, task.id):
            _drop_pushed(deps, task.id)
            _drop_branch_before(deps, task.id)


def _over_for_good(deps: Deps, task_id: str) -> bool:
    """True once the run is cancelled or deleted: neither is undone."""
    try:
        rows = deps.engine.store.query("SELECT status FROM tasks WHERE id=?", (task_id,))
    except Exception:  # noqa: BLE001 - on any doubt, keep the records
        return False
    return not rows or rows[0]["status"] == "cancelled"


# Present from before a run's clone until its `session create` succeeded: while it is there the checkout
# is half made and never reused.
def _cloning_path(deps: Deps, task_id: str) -> str:
    return os.path.join(deps.settings.data_dir, "gitstate", task_id, "cloning")


def _mark_cloning(deps: Deps, task_id: str) -> None:
    path = _cloning_path(deps, task_id)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path, "w"):
        pass


def _git_locks(run_dir: str) -> list[str]:
    """The lock files in the checkout's own .git. The agent wrote that tree: no link is followed, so
    nothing outside it is named."""
    git_dir = os.path.join(run_dir, ".git")
    if os.path.islink(git_dir) or not os.path.isdir(git_dir):
        return []
    found = [os.path.join(git_dir, n) for n in os.listdir(git_dir) if n.endswith(".lock")]
    refs = os.path.join(git_dir, "refs")
    if not os.path.islink(refs):
        for root, _, names_ in os.walk(refs):  # does not descend into linked directories
            found += [os.path.join(root, n) for n in names_ if n.endswith(".lock")]
    return found


def _remove_git_locks(run_dir: str, found: list[str] | None = None) -> None:
    """Remove the lock files a killed git left; only with no sandbox of the run left."""
    for path in _git_locks(run_dir) if found is None else found:
        try:
            os.remove(path)  # of a link: the link itself, never its target
        except OSError:
            _log.warning("could not remove %s", path, exc_info=True)


# Exit 0 only when nothing of an agent's is in the checkout: a HEAD that only cloning ever moved, no
# stash or commit of its own, nothing staged but removals, and every file there (ignored ones too) as
# in HEAD. Files may be missing, as a clone or checkout cut short leaves them, but then only without a
# superlite branch: an agent removed them otherwise. Compared through a fresh index, so the checkout's
# own may be missing. Any doubt (git fails) exits non-zero, and the checkout stays.
_UNTOUCHED = ('l=$(git log -g --format=%gs HEAD) && ! printf "%s\\n" "$l" | grep -qvE "^(clone|checkout):" && '
              '! git rev-parse -q --verify refs/stash >/dev/null && '
              'c=$(git rev-list --branches --not --remotes) && [ -z "$c" ] && '
              '{ [ ! -e .git/index ] || { a=$(git diff --cached --name-only --diff-filter=d HEAD) && '
              '[ -z "$a" ]; }; } && '
              'd=$(mktemp -d) && GIT_INDEX_FILE="$d/index" git read-tree HEAD && '
              'w=$(GIT_INDEX_FILE="$d/index" git status --porcelain --ignored --untracked-files=all) && '
              '! printf "%s" "$w" | grep -qv "^ D " && '
              '{ [ -z "$w" ] || { b=$(git for-each-ref refs/heads/superlite) && [ -z "$b" ]; }; }')


def _branch_state(run_dir: str, name: str) -> int:
    """0 when the checkout has the session branch of `name`, 1 when it has not, else git could not say."""
    ref = f"refs/heads/superlite/sessions/{names.slug(name)}"
    return repocache.in_checkout(run_dir, "rev-parse", "--verify", "-q", ref).returncode


def _half_made(sb, run_dir: str, name: str) -> bool:
    """True for a checkout cut short before `session create` by a version that left no `cloning`
    marker: no session branch, and nothing done in it. git status runs in the sandbox, since the
    checkout's own git config is the agent's to write."""
    if _branch_state(run_dir, name) != 1:
        return False
    try:
        sb.sh(["sh", "-c", _UNTOUCHED])
    except RuntimeError:
        return False
    return True


# Written before the edits are merged into a checkout that holds nothing of its own on any path they
# change: "<HEAD> <edits>". A retry that finds HEAD still there knows the merge alone wrote those paths.
def _merging_path(deps: Deps, task_id: str) -> str:
    return os.path.join(deps.settings.data_dir, "gitstate", task_id, "merging")


def _drop_merging(deps: Deps, task_id: str) -> None:
    try:
        os.remove(_merging_path(deps, task_id))
    except FileNotFoundError:
        pass


# Run `$2` in sh with the paths commit `$1` changes against HEAD as its arguments, in the checkout.
_ON_EDITED = ('d=$(mktemp -d) && git diff --name-only --no-renames -z HEAD "$1" >"$d/paths" && '
              'xargs -0 sh -c "$2" sh <"$d/paths"')
# Exit 0 only when no path holds anything a merge or its undoing could lose: a file as HEAD has it in
# the index and the checkout (as git compares them, filters applied), or nothing at all.
_PATHS_CLEAN = ('for p; do if [ "$(git cat-file -t "HEAD:$p" 2>/dev/null)" = blob ]; then '
                'git --literal-pathspecs diff --quiet --cached HEAD -- "$p" && '
                'git --literal-pathspecs diff --quiet HEAD -- "$p" || exit 1; '
                'else [ ! -e "$p" ] && [ ! -L "$p" ] && [ -z "$(git --literal-pathspecs ls-files -- "$p")" ] '
                '|| exit 1; fi; done')
# Put those paths back as HEAD has them, whole or half written: first drop the added ones, then restore.
_UNMERGE = ('for p; do git cat-file -e "HEAD:$p" 2>/dev/null && continue; '
            'git --literal-pathspecs rm -q -f --cached --ignore-unmatch -- "$p" || exit 1; '
            'if [ -e "$p" ] || [ -L "$p" ]; then rm -f -- "$p" || exit 1; fi; '
            'd=$(dirname -- "$p"); while [ "$d" != . ] && rmdir -- "$d" 2>/dev/null; do d=$(dirname -- "$d"); '
            'done; done; '
            'for p; do git cat-file -e "HEAD:$p" 2>/dev/null || continue; '
            'git --literal-pathspecs checkout -q HEAD -- "$p" || exit 1; done')


def _merge_edits(task, deps: Deps, sb, run_dir: str, sha: str, box: dict) -> None:
    """Fast-forward the checkout to the user's edits, finishing a merge that was cut after it wrote
    files and before it moved HEAD. All git that reads the files runs in the sandbox."""
    head = repocache.in_checkout(run_dir, "rev-parse", "--verify", "HEAD", text=True, check=True).stdout.strip()
    mark = f"{head} {sha}"
    try:
        with open(_merging_path(deps, task.id)) as f:
            cut = f.read() == mark
    except FileNotFoundError:
        cut = False
    if cut:
        sb.sh(["sh", "-c", _ON_EDITED, "sh", sha, _UNMERGE])
    try:
        sb.sh(["sh", "-c", _ON_EDITED, "sh", sha, _PATHS_CLEAN])
        clean = True
    except RuntimeError:
        if deps.closed.is_set():
            raise
        clean = False  # something of the agent's is on a path the merge writes: it is never undone
    with _writing(deps, task, box) as ours:
        if not ours:
            raise Superseded(f"run {task.id} moved on")
        if clean:
            _replace_file(_merging_path(deps, task.id), mark)
        else:
            _drop_merging(deps, task.id)
    sb.sh(["git", "merge", "--ff-only", "-q", sha])
    with _writing(deps, task, box) as ours:
        if ours:
            _drop_merging(deps, task.id)


# The run's name before a rename at hand back, kept from before the database changes until the
# checkout's branch agrees with it, so that a resume finishes a rename a stop or crash cut in two.
def _renaming_path(deps: Deps, task_id: str) -> str:
    return os.path.join(deps.settings.data_dir, "gitstate", task_id, "renaming")


def _replace_file(path: str, value: str) -> None:
    """Write a gitstate file so that a crash leaves the old content or the new, never a part of it."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = f"{path}.{uuid.uuid4().hex}"
    with open(tmp, "w") as f:
        f.write(value)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _record_renaming(deps: Deps, task_id: str, old: str) -> None:
    _replace_file(_renaming_path(deps, task_id), old)


def _drop_renaming(deps: Deps, task_id: str) -> None:
    try:
        os.remove(_renaming_path(deps, task_id))
    except FileNotFoundError:
        pass


class _NameLost(Exception):
    """The checkout's branch cannot take the name the database holds for the run, so nothing may be
    handed back. Not a RuntimeError: safe_hand_back keeps the old name on one of those."""


def _renamed(task, deps: Deps, box: dict) -> None:
    """Drop the record of a finished rename, unless a newer attempt's may be there."""
    with _writing(deps, task, box) as ours:
        if ours:
            _drop_renaming(deps, task.id)


def _rename_session(task, deps: Deps, sb, run_dir: str, old: str, new: str, box: dict) -> str:
    """Give the checkout's session branch the name the database got, then drop the record of the
    rename; return the name both now hold. When the CLI refuses (it takes a stale tracking ref for the
    name in use, or lost track of the session) git renames the branch itself. When that fails too, the
    database takes the old name back, so that both agree and no resume repeats what cannot work;
    RuntimeError then. When another live run has taken the old name meanwhile, the database holds yet
    another one and the checkout takes that: _NameLost when it cannot."""
    def ref(name: str) -> str:
        return _PREFIX + names.slug(name)

    def moved(to: str) -> bool:
        return _branch_state(run_dir, to) == 0 and _branch_state(run_dir, old) == 1

    try:
        try:
            sb.sh([*deps.cli, "session", "rename", "--slug", names.slug(old), "--to", names.slug(new)])
        except RuntimeError:
            if not moved(new):
                sb.sh(["git", "branch", "-m", ref(old), ref(new)])
    except RuntimeError:
        if deps.closed.is_set():  # a stopping worker's run keeps the record for the nudge
            raise
        back = deps.engine.rename(task.id, old).name
        _require(deps, task, box)
        if back != old:
            try:
                if not moved(back):
                    sb.sh(["git", "branch", "-m", ref(old), ref(back)])
            except RuntimeError:
                if deps.closed.is_set():
                    raise
                raise _NameLost(f"could not rename the session branch from {old} to {back}, the name this "
                                "run has now; nothing was pushed and the checkout is kept: nudge it to "
                                "try again") from None
        _renamed(task, deps, box)
        deps.engine.add_live_event(task.id, "notice", {
            "text": f"could not rename the session branch to {new}; it "
                    + (f"stays {old}" if back == old else f"is {back}")})
        if back == old:
            raise
        return back
    _renamed(task, deps, box)
    return new


def _finish_rename(task, deps: Deps, sb, run_dir: str, box: dict) -> None:
    """Rename the kept checkout's session branch when the database got the new name and it did not."""
    try:
        with open(_renaming_path(deps, task.id)) as f:
            old = f.read().strip()
    except FileNotFoundError:
        return
    has = _branch_state(run_dir, task.name)
    if has not in (0, 1):  # git could not say: keep the record
        return
    if has == 1 and old != task.name and _branch_state(run_dir, old) == 0:
        try:
            task.name = _rename_session(task, deps, sb, run_dir, old, task.name, box)
        except RuntimeError:
            if deps.closed.is_set():
                raise
            task.name = old  # the branch kept it: this attempt goes on with it
        return
    _renamed(task, deps, box)


# The session branch's tip on origin before the task's first attempt started, kept for every attempt
# of the task (a pause/resume must not re-record it: a branch the agent pushed in attempt 1 would look
# pre-existing). Worker-only: under data_dir, never in the run_dir checkout the sandbox can write.
def _branch_before_path(deps: Deps, task_id: str) -> str:
    return os.path.join(deps.settings.data_dir, "gitstate", task_id, "branch-before")


def _load_branch_before(deps: Deps, task_id: str) -> str | None:
    """The recorded pre-run tip ("" = absent), or None when nothing was recorded (unknown)."""
    try:
        with open(_branch_before_path(deps, task_id)) as f:
            return f.read().strip()
    except OSError:
        return None


def _record_branch_before(deps: Deps, task_id: str, value: str) -> None:
    """Write the pre-run tip atomically, only if no attempt of the task recorded one yet."""
    path = _branch_before_path(deps, task_id)
    d = os.path.dirname(path)
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)
    tmp = f"{path}.{uuid.uuid4().hex}"
    with open(tmp, "w") as f:
        f.write(value)
    try:
        os.link(tmp, path)  # fails if present: the first attempt's record wins
    except FileExistsError:
        pass
    finally:
        os.unlink(tmp)


def _drop_branch_before(deps: Deps, task_id: str) -> None:
    path = _branch_before_path(deps, task_id)
    try:
        os.remove(path)
        os.rmdir(os.path.dirname(path))  # stays while the `cloning` marker is in it
    except OSError:
        pass


def _is_ancestor(repo: str, a: str, b: str) -> bool:
    return repocache.in_checkout(repo, "merge-base", "--is-ancestor", a, b).returncode == 0


def _owns_pushed_branch(cache, run_dir: str, branch: str, before: str | None, base: str) -> bool:
    """True when the agent pushed `branch` itself during this run: origin now holds it at a commit the
    run's checkout contains, and it was absent before the run (`before` == "") or moved during the run
    to a commit past the run's `base`. A branch already there and unchanged (or `before` unknown,
    None) is someone else's: the hand back renames instead of advancing it."""
    tip = cache.tip(branch)
    if not tip or before is None or tip == before or not _is_ancestor(run_dir, tip, "HEAD"):
        return False
    if before == "":
        return True
    return bool(base) and tip != base and _is_ancestor(cache.path, base, tip)


@dataclass
class Turns:
    """What one agent process left: `early` is returned as is by the caller (the run ended), else its turns
    ended well with `res`."""
    early: Any = None
    res: Any = None
    driver: Any = None
    error: str = ""  # why a process that is not remembered failed; the run has not ended


def _next_process(task, deps: Deps, box: dict, remember: bool) -> None:
    """Before an attempt's next agent process: keep the last one's usage, and the build's session when the
    next one is not remembered."""
    last = box.get("driver")
    if not remember and "session" not in box:
        box["session"] = (getattr(last, "session", None) if box.get("started") else None) or task.session
    if last is None or box.get("usage_saved"):
        return
    usage, total = usage_of(last), getattr(last, "process_cost", None)
    if usage is not None and total is not None:
        usage["process_cost"] = total
    with _writing(deps, task, box) as ours:
        if ours:
            from slcloud import metrics
            metrics.save_usage(deps.engine.store, task.id, usage, db=deps.engine.store._db)
            box["usage_saved"] = True


def _agent_turns(task: Task, deps: Deps, box: dict, *, prompt: str, session: str | None,
                 remember: bool = True) -> Turns:
    """Run one agent process to its end, in the attempt's sandbox (box["sandbox"], box["secrets"]).
    `remember=False`: its session is not the run's and is never saved."""
    eng, st = deps.engine, deps.settings
    sb, secrets = box["sandbox"], box["secrets"]
    if _cancelled(task, deps):
        return Turns(_gone(task, deps))
    _require(deps, task, box)
    _next_process(task, deps, box, remember)

    def bad(message: str, hide: list[str] | None = None) -> Turns:
        """This process failed. The build's ends the run; another one's caller decides."""
        if remember or stop_arrived(deps):
            return Turns(_fail(task, deps, message, hide, box=box))
        return Turns(error=mask(message, secrets))
    cap = Capture(task.id, eng.add_live_event, secrets, deps.clock)
    # Every agent job this attempt launches, and a kill that outlives them: a job started after the
    # kill (a slow launch, a later turn) is killed as it appears, before any stdin write.
    jobs, jobs_lock, killing = [], threading.Lock(), threading.Event()

    def start_job(command):
        p = sb.start(command)
        with jobs_lock:
            jobs.append(p)
            if killing.is_set():
                p.kill()
        return p

    def kill_all() -> None:
        with jobs_lock:
            killing.set()
            for p in jobs:
                p.kill()
        _kill(driver)

    saved_session = None

    def save_session() -> None:
        # As soon as the driver reports it, so a run whose worker dies can still resume it.
        nonlocal saved_session
        got = getattr(driver, "session", None)
        if not remember or not got or got == saved_session or not box.get("started"):
            return
        try:
            eng.store.exec("UPDATE tasks SET session=? WHERE id=? AND status='running' AND worker IS ? "
                           "AND COALESCE(reopens,0)=?",
                           (got, task.id, eng.worker_id, getattr(task, "reopens", 0) or 0))
            saved_session = got
        except Exception:  # noqa: BLE001 - saved again at the end of the attempt
            pass

    delivered = False

    def save_delivered() -> None:
        # As soon as the agent has the prompt, so a run cut later does not send it twice; a write
        # that fails here is made again with the attempt's own status change.
        nonlocal delivered
        if delivered or not remember or not _accepted(box):
            return
        try:
            eng.store.exec("UPDATE tasks SET undelivered=0, unprompted=0 "
                           "WHERE id=? AND status='running' AND worker IS ? AND COALESCE(reopens,0)=?",
                           (task.id, eng.worker_id, getattr(task, "reopens", 0) or 0))
            delivered = True
        except Exception:  # noqa: BLE001 - saved again at the end of the attempt
            pass

    # A process that is not remembered is adversary: always Claude, where superlite is loaded.
    driver = get_driver(task.agent if remember else "claude", start_job, session, slug=names.slug(task.name),
                        workdir=sb.workdir)
    box["driver"] = driver
    box["usage_saved"] = False
    box["kill"] = kill_all
    if session:
        driver.resume_cost = _resume_cost(deps, task)
    driver.orchestrator = (getattr(task, "orchestrator", None) if remember else None) or "ai"
    if hasattr(driver, "report_grace") and _num(getattr(st, "run_idle_minutes", 60)):
        # The pump must close stdin well before the idle limit would call the wait a hang.
        idle = _num(getattr(st, "run_idle_minutes", 60)) * 60
        driver.report_grace = min(driver.report_grace, max(0, idle / 2 - deps.poll))
    if hasattr(driver, "background_after"):
        driver.background_after = _num(getattr(st, "nudge_background_seconds", 30))
    # The limits and cancellation hold from launch: start() writes the prompt (it can block on a full
    # pipe) and may wait for a handshake, and agent jobs have no timeout of their own.
    dog = _Watchdog(st, kill_all)
    dog._start = box.setdefault("began", dog._start)  # the run cap is the attempt's, over every process
    stop, cancel, watching = threading.Event(), threading.Event(), threading.Event()

    def watch_cancel() -> None:
        # Its own thread for the whole attempt: a nudge write blocked on a full pipe holds the
        # pump, so the pump's own cancel check alone could miss a cancel.
        while not watching.wait(deps.poll):
            if _cancelled(task, deps):
                cancel.set()
                kill_all()
                return

    threading.Thread(target=watch_cancel, daemon=True).start()
    try:
        driver.start(prompt)
    except BaseException:
        watching.set()
        dog.stop()
        kill_all()  # a failed handshake must not leave the sandbox running
        if cancel.is_set() or _cancelled(task, deps):
            return Turns(_gone(task, deps))
        if dog.why:
            return bad(dog.why)
        if not remember:
            return bad("the agent could not be started")
        raise
    if driver.handshake:
        box["started"] = True
        save_session()
    pump = threading.Thread(target=_pump_nudges, args=(task, deps, driver, stop, secrets, cancel),
                            daemon=True)
    pump.start()

    def say(text: str) -> None:
        eng.add_live_event(task.id, "notice", {"text": redact(mask(text, secrets))})

    # The driver says when the agent's input is over; this only bounds how long its background work may run.
    wait = BackgroundWait(driver, kill_all, say, remind_s=_num(getattr(st, "background_remind_minutes", 15)) * 60,
                          limit_s=_num(getattr(st, "background_max_hours", 2)) * 3600,
                          spent=box.get("waited", 0.0)) if driver.lingers else None
    ticking = threading.Event()

    def tend() -> None:
        while not ticking.wait(min(1.0, max(0.05, deps.poll))):
            try:
                wait.tick()
                if wait.waiting:
                    dog.seen()  # waiting is not idle
            except Exception:  # noqa: BLE001 - the next tick tries again
                _log.warning("background wait of %s failed", task.id, exc_info=True)

    if wait is not None:
        threading.Thread(target=tend, daemon=True).start()
    end, asked, late, serving, ours = None, False, None, False, threading.Event()

    def leave(seconds: float) -> threading.Timer:
        """Nothing is waited for any more: stop the sandbox if the agent has not left by then. Started before
        anything that a nudge write blocked on a full pipe can hold."""
        ticking.set()
        timer = threading.Timer(seconds, lambda: (ours.set(), kill_all()))
        timer.daemon = True
        timer.start()
        return timer

    try:  # the limits hold through teardown too: agent jobs have no timeout of their own
        try:
            for line in driver.lines():
                box["started"] = True  # the agent ran: its session is real
                save_delivered()
                dog.seen()
                events = list(driver.events(line))
                save_session()
                for ev in events:
                    if _turn_end(ev) == "done" and (driver.accepted or not driver.lingers):
                        box["accepted"] = True
                    end = _turn_end(ev) or end
                    if _turn_end(ev) is None:
                        cap.feed(ev)
                        _announce(task, deps, ev, secrets)
                if wait is not None:
                    wait.line()
                if end and driver.lingers and (driver.in_turn or (end == "done" and not driver.accepted)):
                    end = None  # a later turn started, or the prompt's is to come: not the outcome
                if end == "error" and driver.lingers and driver.working:
                    late = leave(_LEAVE_S)  # its work may never end, and nothing is left to report it to
                if cancel.is_set() or end == "error" or (end and not driver.lingers):
                    break
                # Nobody answers a pass that is not remembered: what it says there is no plan or question.
                if remember and driver.lingers and driver.between_turns and _asks(driver):
                    # The run waits for a person now. Other work, such as a preview's server, may never
                    # end, and a nudge's turn would replace the plan: nudges stay for the next attempt.
                    end, asked, driver.stopped = "done", True, True
                    serving = driver.working
                    if serving or driver.unread or driver.unfinished or driver.writing:
                        # At once with an unread nudge: its turn must not start before the answer.
                        late = leave(0 if driver.unread else _LEAVE_S)
                    break
                if end:
                    # Not while background work runs: it may never end (a preview's server), and a
                    # nudge then starts a new turn. Claude exits once this is closed; read until then.
                    _close_input(driver)
        finally:
            stop.set()
            pump.join(5)
            if _cancelled(task, deps):
                cancel.set()
                _kill(driver)
            else:
                cap.flush()
                if asked:  # not here: closing waits for a blocked nudge write, and the output must be read
                    threading.Thread(target=driver.stop, daemon=True).start()
                else:
                    driver.stop()
        proc = getattr(driver, "proc", None)
        if asked:
            for line in proc.lines():  # drained, so it can exit; the answer above stands
                driver.acknowledge(line)
        r = proc.wait() if proc is not None else None
        if late is not None:
            late.cancel()
            late.join()  # a kill under way ends before the run is saved
            if asked and ours.is_set() and serving and not cancel.is_set():
                eng.add_live_event(task.id, "notice", {
                    "text": "background work was stopped (a preview too): the run waits for you"})
    finally:
        ticking.set()
        watching.set()
        dog.stop()
        if wait is not None:
            box["waited"] = wait.spent()  # the limit is the attempt's, as the run cap is
    if not remember:  # no later attempt resumes this process: the next resume starts from the build's total
        driver.process_cost = _resume_cost(deps, task)
    sb.clear()  # the turn's container is gone; the preview is stopped
    if cancel.is_set() or _cancelled(task, deps):
        return Turns(_gone(task, deps))
    why = dog.why or (wait.why if wait is not None else None)  # the limit that ended the process
    if (end is None and driver.withheld and r is not None and not r.timed_out
            and (why or (r.code == 0 and not killing.is_set()))):
        end = "done"  # the turn its last result was held back for never came; a bad exit still fails
    if why and end is None:  # a hang after the result only cost the teardown: the result stands
        return bad(why)
    if r is not None and r.timed_out:
        return bad("timed out")
    res = driver.result()
    # Died between turns, not by our own kill, with background work cut off: the last result was
    # an interim one.
    died = bool(end == "done" and not asked and driver.unfinished and r is not None and r.code != 0
                and not killing.is_set())
    if end is None or died:
        interim = driver.lingers and res.ok  # an earlier turn's answer, not why the agent died
        return bad(_exit_reason(r, None if interim else res.text), secrets)
    if dog.why and driver.unfinished:
        eng.add_live_event(task.id, "notice", {"text": f"background work was stopped: {dog.why}"})
    if end == "error" or not res.ok:
        return bad(res.text or _exit_reason(r), secrets)
    return Turns(None, res, driver)


def _paused(task, deps: Deps, box: dict, turns: Turns, cache, sb, name: str, who: dict, final: str):
    """The run as it waits on the plan or question its turns ended with, else None."""
    eng, secrets, res, driver = deps.engine, box["secrets"], turns.res, turns.driver
    if res.plan or PLAN_MARK in (res.text or ""):
        eng.add_live_event(task.id, "result", {"text": final})
        _gate(task, deps, cache, sb, "superlite/sessions/" + names.slug(name), who, box)
        return _pause(task, deps, box, session=driver.session or res.session,
                      plan=mask(res.plan or res.text, secrets), waiting_on="plan")
    if driver.orchestrator == "human" and is_question(res.text or ""):
        lines = (res.text or "").strip().splitlines()
        ask = mask("\n".join(lines[:-1]).strip(), secrets)  # text minus the marker line
        eng.add_live_event(task.id, "question", {"run": task.name, "text": ask})
        eng.add_live_event(task.id, "result", {"text": final})
        return _pause(task, deps, box, session=driver.session or res.session, waiting_on="question")
    return None


def _baseline(task, deps: Deps, run_dir: str, box: dict):
    """Refuse to start a run that could not be pushed. None to go on, else the run as this leaves it."""
    if os.path.isdir(run_dir):
        box["keep"] = True  # an earlier attempt's checkout stays for the nudge
    try:
        _check_repo(deps, task)
    except Rejected as e:
        return _fail(task, deps, str(e), box=box)
    http = getattr(deps, "githost_http", None) or hostapi.urllib_http
    end, told = time.monotonic() + _UNREACHABLE_WAIT, False
    while True:
        problems = baseline.for_run(deps.engine.store, deps.vault, task,
                                    adversary=getattr(deps.settings, "adversary", True), http=http)
        blocking = [p for p in problems if p.blocks]
        if not blocking:
            box.pop("keep", None)
            return None
        if any(p.code != "unreachable" for p in blocking) or time.monotonic() >= end:
            break
        if not told:
            told = True
            deps.engine.add_live_event(task.id, "notice", {
                "text": "the git host could not be reached; trying again"})
        wake = time.monotonic() + _UNREACHABLE_PAUSE
        while (rest := wake - time.monotonic()) > 0:
            if deps.closed.wait(min(rest, deps.poll)) or _cancelled(task, deps) or _superseded(task, deps):
                return _gone(task, deps)
    text = baseline.text(problems)
    deps.engine.add_live_event(task.id, "notice", {"text": text})
    return _fail(task, deps, text, box=box)


def _start_proof(task, deps: Deps, box: dict) -> None:
    """Only records newer than the run's first build start count."""
    with _writing(deps, task, box) as ours:
        if ours:
            deps.engine.store._db.execute("UPDATE tasks SET proof_since=COALESCE(proof_since, ?) WHERE id=?",
                                          (datetime.now(timezone.utc).isoformat(), task.id))


def _run_git(run_dir: str, *args: str, check: bool = True) -> str:
    p = repocache.in_checkout(run_dir, *args, text=True)
    if check and p.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {p.stderr.strip()[:300]}")
    return p.stdout.strip() if p.returncode == 0 else ""


def _head_and_base(cache, run_dir: str, task, name: str) -> tuple[str, str]:
    """(the commit the hand back would take, the commit the run started from)."""
    head = (_run_git(run_dir, "rev-parse", "--verify", "-q", f"refs/heads/{_PREFIX}{names.slug(name)}^{{commit}}",
                     check=False) or _run_git(run_dir, "rev-parse", "--verify", "HEAD^{commit}"))
    base = files._git(cache, ["rev-parse", "--verify", "-q", files.artifact_base_ref(task.id)],
                      check=False).stdout.strip()
    return head, base or _run_git(run_dir, "merge-base", cache.tip(task.base) or task.base, head)


# Uncommitted work in a linked worktree. Run in the sandbox: `status` runs the checkout's own filters.
_OTHER_DIRTY = ('git worktree list --porcelain | sed -n "s/^worktree //p" | sed 1d | while IFS= read -r w; do '
                f'if [ -d "$w" ] && [ -n "$(git -C "$w" status --porcelain {_NO_SECRETS})" ]; then '
                'printf "dirty-worktree:%.200s\\n" "$w" >&2; exit 3; fi; done')


_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
# Reflog subjects of a commit made in the checkout; a fetch, clone, checkout or fast-forward makes none.
_MADE = re.compile(r"(commit( \([^)]*\))?|cherry-pick|revert|am):|(merge|pull)[^:]*: Merge made|"
                   r"(rebase|pull)[^:]*\((pick|reword|edit|squash|fixup|continue)\):")
_REFLOGS, _REFLOG_BYTES = 2000, 32 * 1024 * 1024  # how much of the checkout's reflogs is read


def _made_here(run_dir: str) -> set[str]:
    """The commits the checkout's own reflogs (of HEAD, of its worktrees and of the local branches) say were
    made in it. The files are read as they are: `git log` runs the programs the checkout's config names."""
    rels = [".git/logs/HEAD", *(f".git/worktrees/{n}/logs/HEAD"
                                for n in proof.list_records(run_dir, ".git/worktrees")), ".git/logs/refs/heads"]
    made: set[str] = set()
    left = _REFLOG_BYTES
    for _ in range(_REFLOGS):
        if not rels:
            break
        rel = rels.pop(0)
        text = proof.read_record(run_dir, rel, left)
        if text is None:  # a folder of branches, else nothing to read
            rels += [f"{rel}/{n}" for n in proof.list_records(run_dir, rel)]
            continue
        left -= len(text)
        for line in text.split("\n"):
            ids, _, what = line.partition("\t")
            sha = ids.split(" ", 2)[1:2]
            if sha and _SHA.fullmatch(sha[0]) and _MADE.match(what) and what != "cherry-pick: fast-forward":
                made.add(sha[0])
    return made


def _elsewhere(cache, sb, run_dir: str, head: str, base: str) -> list[str]:
    """Work of the checkout that the session branch does not hold, one line each: commits `head` lacks that
    were made in the checkout or that origin does not have, on a local branch or a detached HEAD, and
    uncommitted changes in another worktree."""
    def shown(name: str) -> str:
        return "".join(c if c.isprintable() else "?" for c in name)[:100]

    def known() -> list[str]:  # the checkout's copy too: origin may have dropped a branch since the clone
        return [head, base, *_run_git(run_dir, "for-each-ref", "--format=%(objectname)", "refs/remotes").split(),
                *files._git(cache, ["for-each-ref", "--format=%(objectname)", "refs/heads"]).stdout.split()]

    def new(shas: list[str], old: list[str], most: int = 1) -> list[str]:
        p = repocache.in_checkout(run_dir, "rev-list", f"-n{most}", "--ignore-missing", "--stdin",
                                  input="\n".join([*shas, *("^" + o for o in old)]), text=True)
        if p.returncode != 0:
            raise RuntimeError(f"git rev-list failed: {p.stderr.strip()[:300]}")
        return p.stdout.split()

    def mine(shas: list[str]) -> bool:  # pushed by the agent itself, origin has it and it is still its work
        return bool(made) and not made.isdisjoint(new(shas, [head, base], 5000))

    trees = [dict(ln.partition(" ")[::2] for ln in block.splitlines())
             for block in _run_git(run_dir, "worktree", "list", "--porcelain").split("\n\n")]
    refs = _run_git(run_dir, "for-each-ref", "--format=%(objectname) %(refname:short)", "refs/heads")
    tips = [ln.split(" ", 1) for ln in refs.splitlines()]
    tips += [[t["HEAD"], f"a detached HEAD in {t['worktree']}"] for t in trees if "detached" in t]
    found: list[str] = []
    made = _made_here(run_dir)
    shas = [sha for sha, _ in tips]
    old = known()
    unknown = new(shas, old)
    if unknown:
        try:  # commits the agent fetched from upstream itself are not its work
            with cache.lock():
                cache.fetch()
        except RuntimeError:
            pass
        old = known()
    if unknown or mine(shas):
        found = list(islice((f"commits are on {shown(n)}" for sha, n in tips
                             if new([sha], old) or mine([sha])), 3))
    if len(trees) > 1:
        try:
            sb.sh(["sh", "-c", _OTHER_DIRTY])
        except RuntimeError as e:
            _, mark, path = str(e).rpartition("dirty-worktree:")
            if not mark:
                raise
            found.append(f"uncommitted changes are in the worktree {shown(path.strip())}")
    return found


def _nothing_to_hand_off(task, deps: Deps, box: dict, run_dir: str, head: str, base: str, final: str,
                         branch: str, cache, review: Callable[[dict], Any] | None = None):
    """The run as done when it changed nothing, or nothing since its pull request; else None. Failed
    when it holds nothing and its pull request is open: the work of that one is gone.
    `review` runs the adversary pass, for a pull request whose head never had one."""
    if head == base or _is_ancestor(run_dir, head, base):
        rows = deps.engine.store.query("SELECT url, state, draft FROM pull_requests WHERE task=?", (task.id,))
        if rows and rows[0]["state"] == "open":
            draft = "draft " if rows[0]["draft"] else ""
            box["keep"] = True
            return _fail(task, deps, f"the earlier changes were lost; the {draft}PR {rows[0]['url']} is still open",
                         box["secrets"], box=box)
        box["changed"] = 0
        result, note = {"changed": 0}, "changed nothing, so there is no pull request"
    else:
        rows = deps.engine.store.query("SELECT url, head, draft, synced_at FROM pull_requests WHERE task=?",
                                       (task.id,))
        # A draft is judged again: it is not proven, or the host still has to take it out of draft.
        if not rows or head not in (rows[0]["head"], box.get("taken")) or rows[0]["draft"]:
            return None
        if _gaps(task, deps, run_dir, base, head, box.get("taken")):  # a later test run can be red
            return None
        result = {**(task.result if isinstance(task.result, dict) else {}), "pr_url": rows[0]["url"]}
        note = "nothing new since the pull request"
        if head != rows[0]["head"]:
            # What others pushed is accepted from here on, so that a rewrite that drops it is not undone
            # by a merge; the pass it is owed stays owed until one succeeds.
            result |= {"branch": branch, "sha": head, "pushed": True, "bundle": None,
                       "fetch": f"git fetch origin {branch}"}
            with _writing(deps, task, box) as ours:
                if ours:
                    deps.engine.store._db.execute(
                        "UPDATE pull_requests SET head=?, synced_at=NULL WHERE task=?", (head, task.id))
            rows[0]["synced_at"] = None
            _keep_final(task, deps, cache, gitops.HandBack(branch, head, True, None, result["fetch"]), box)
    deps.engine.add_live_event(task.id, "notice", {"text": note})
    deps.engine.add_live_event(task.id, "result", {"text": final})
    if review is not None and "pr_url" in result and rows[0]["synced_at"] is None:
        # A crash right after the pull request row leaves no saved result.
        return review({"branch": branch, "sha": head, "pushed": True, **result})
    return _end(task, deps, "done", box, result=result)


def _changed(run_dir: str, base: str, head: str) -> list[str]:
    # bytes, not _run_git: a name may start or end with blanks and need not be UTF-8
    p = repocache.in_checkout(run_dir, "diff-tree", "-r", "--name-only", "--no-renames", "--no-ext-diff", "-z",
                              base, head)
    if p.returncode != 0:
        raise RuntimeError(f"git diff-tree failed: {p.stderr.decode(errors='replace').strip()[:300]}")
    return [os.fsdecode(n) for n in p.stdout.split(b"\0") if n]


def _gaps(task, deps: Deps, run_dir: str, base: str, head: str, taken: str | None = None) -> list[str]:
    """What is not proven. `taken`: the pull request's head, when all it has beyond the accepted one is others'."""
    row = deps.engine.store.query("SELECT proof_since FROM tasks WHERE id=?", (task.id,))[0]
    since = datetime.fromisoformat(row["proof_since"]).timestamp() if row["proof_since"] else 0.0
    pr = deps.engine.store.query("SELECT head, draft FROM pull_requests WHERE task=?", (task.id,))
    result = task.result if isinstance(task.result, dict) else {}
    # No code committed since a commit that was proven: its review still counts, and a rebuilt
    # checkout, which holds no records, has nothing to prove again.
    proven = (result.get("proven"), *((pr[0]["head"], taken) if pr and not pr[0]["draft"] else ()))
    if head in proven:  # accepted as it stands: file times say nothing, only a later red run does
        red = proof.red_since(run_dir, None, result.get("proven_at") or 0.0)
        return [red] if red and proof.code(_changed(run_dir, base, head)) else []
    kept = any(p and (p == head or _is_ancestor(run_dir, p, head) and not proof.code(_changed(run_dir, p, head)))
               for p in proven)
    if kept:
        if not proof.has_tests(run_dir):
            return []
        since = 0.0
    # a rebuild or merge can rewrite a proven commit's files after its review
    return proof.missing(run_dir, _changed(run_dir, base, head), since, reviews=task.agent == "claude",
                         current_review=not kept)


def _proof_hint(agent: str) -> str:
    """The rules, told before the agent has to be reminded of them."""
    review = " and a final review (a `superlite:final-reviewer` subagent)" if agent == "claude" else ""
    return ("\n\nThis run counts as finished only when superlite has recorded a green test run "
            "(`superlite-cli run_tests --affected --base <the commit you started from>`) after your last code change"
            f"{review}. The server pushes the branch and opens the pull request.")


def _finish_pr(task, deps: Deps, box: dict, out, hb, host: str | None, gaps: list[str], result: dict,
               secrets: list[str], review: Callable[[dict], Any] | None = None):
    """With require_pr: failed without an open, proven pull request, else done after its `review`."""
    pr = getattr(out, "pr", None)
    if getattr(out, "failed", None) or pr is None:
        why = getattr(out, "failed", None) or "no pull request was opened; nudge this run to try again"
        return _fail(task, deps, why, secrets, box=box, result=result)
    with _writing(deps, task, box) as ours:
        if not ours:
            raise Superseded(f"run {task.id} moved on")
        deps.engine.store._db.execute(
            "INSERT INTO pull_requests(task, host, number, url, state, draft, head, opened) "
            "VALUES(?,?,?,?,'open',?,?,?) ON CONFLICT(task) DO UPDATE SET host=excluded.host, "
            "number=excluded.number, url=excluded.url, state='open', draft=excluded.draft, head=excluded.head, "
            "synced_at=NULL, "  # a new hand off owes a pass
            # another pull request is watched from the start
            "opened=CASE WHEN number IS excluded.number THEN opened ELSE excluded.opened END, "
            "checked=CASE WHEN number IS excluded.number THEN checked END, "
            "wakes=CASE WHEN number IS excluded.number THEN wakes ELSE 0 END, "
            "seen_checks=CASE WHEN number IS excluded.number THEN seen_checks END, "
            "checklist=CASE WHEN number IS excluded.number THEN checklist END",
            (task.id, host, pr.number, pr.url, int(bool(out.draft or gaps)), hb.sha,
             datetime.now(timezone.utc).isoformat()))
    if not gaps:
        return review(result) if review is not None else _end(task, deps, "done", box, result=result)
    if not deps.engine.store.query("SELECT auto_reopens FROM tasks WHERE id=?", (task.id,))[0]["auto_reopens"]:
        box["reopen"], box["keep"] = proof.reopen_text([mask(g, secrets) for g in gaps]), True
    draft = "draft " if out.draft else ""
    return _fail(task, deps, f"not proven finished: {'; '.join(gaps)}; {draft}PR {pr.url} is open", secrets,
                 box=box, result=result)


# The checkout's origin is the local cache: adversary finds the repo through its branch's remote.
_PR_REMOTE = ('{ git remote set-url pr "$1" 2>/dev/null || git remote add pr "$1"; } && '
              'git config "branch.$2.remote" pr && git config "branch.$2.merge" "refs/heads/$2" && '
              'git config "branch.$2.pushRemote" pr && git checkout -q "$2" && mkdir -p .git/info && '
              # a rebuilt checkout: what adversary keeps there is never committed
              '{ grep -qxF .superlite/ .git/info/exclude 2>/dev/null || echo .superlite/ >>.git/info/exclude; }')
# Take what others pushed to the PR branch `$2` of `$1` into the checkout. A branch rewritten there replaces a
# clean checkout that holds nothing beyond `$3`, the accepted head. A checkout that diverged is left as it is,
# or with `$4` merged; exit 1 when that is left to the agent.
_PR_CATCH_UP = ('git fetch -q "$1" "refs/heads/$2" && git update-ref "refs/remotes/pr/$2" FETCH_HEAD || exit 1; '
                '[ "$(git symbolic-ref -q HEAD)" = "refs/heads/$2" ] && on=1 || on=; '
                'if [ "$on" ] && git merge-base --is-ancestor HEAD "$3" && '
                '! git merge-base --is-ancestor "$3" FETCH_HEAD && '
                f"w=$(git status --porcelain {_NO_SECRETS} ':(exclude).superlite') && "
                '[ -z "$w" ] && '
                'git reset -q --keep FETCH_HEAD; then exit 0; fi; '
                'git merge-base --is-ancestor FETCH_HEAD "refs/heads/$2" && exit 0; '
                '[ "$on" ] && git merge -q --ff-only FETCH_HEAD && exit 0; '
                '[ "$4" ] || exit 0; [ "$on" ] || exit 1; '
                '! git rev-parse -q --verify MERGE_HEAD >/dev/null || exit 1; '  # a merge of the agent's own
                'git merge -q -m "$4" FETCH_HEAD && exit 0; git merge --abort; exit 1')
# Commits made off the branch (a detached HEAD) still go to it.
_ON_BRANCH = ('if git merge-base --is-ancestor "refs/heads/$1" HEAD; then git update-ref "refs/heads/$1" HEAD; fi')


def _take_pr_in(task, deps: Deps, box: dict, run_dir: str, cache, sb, who: dict, branch: str) -> str:
    """Before a build: take in what others pushed to `branch` if it is the run's own, whatever became of its
    pull request: the run pushed it, or its result or pull request names it. box["own"] then says so, and it
    stays so. The sentence that leaves a merge to the agent, else "". Never fails the run."""
    rows = deps.engine.store.query("SELECT head FROM pull_requests WHERE task=?", (task.id,))
    last = task.result if isinstance(task.result, dict) else {}
    marks = _own_branches(deps, task.id)
    named = (branch in marks or bool(last.get("pushed")) and last.get("branch") == branch
             or bool(rows) and last.get("branch") in (None, branch))
    # about to be pushed, or published at a plan pause (maybe with nothing of its own, so in no record):
    # its own once origin holds one
    published = _published(cache, task.id)
    recorded = [*_pushed(deps, task.id, branch), *([published] if published else [])]
    if not (named or recorded) or branch in _lost_branches(deps, task.id):
        return ""
    accepted = (rows[0]["head"] if rows else "") or ""
    what = "pull request branch" if rows else "run's branch"

    def keep() -> None:
        box["own"] = branch
        if branch not in marks:  # a refused push leaves a result that no longer says so
            _replace_file(_own_path(deps, task.id), "".join(f"{b}\n" for b in [*marks, branch]))

    def say(text: str) -> None:
        deps.engine.add_live_event(task.id, "notice", {"text": text})

    if named:
        keep()
    try:
        with cache.lock():
            _require(deps, task, box)
            cache.fetch()
            tip = cache.tip(branch)
    except RuntimeError:
        say(f"could not read the {what}")
        return ""
    if not tip or branch in _lost_branches(deps, task.id):  # asked again: claimed before it was pushed
        return ""
    if not named:
        if not any(_is_ancestor(cache.path, sha, tip) for sha in recorded):
            return ""  # someone else's branch of that name: the hand back renames
        keep()
    try:
        sb.sh(["sh", "-c", _PR_CATCH_UP, "sh", cache.path, branch, accepted,
               "Merge what others pushed to the pull request"], who)
    except RuntimeError:
        if deps.closed.is_set():
            raise
        if _run_git(run_dir, "rev-parse", "--verify", "-q", f"refs/remotes/pr/{branch}", check=False) != tip:
            say(f"could not read the {what}")
            return ""
        say(f"others pushed to the {what} and it could not be merged; the agent is asked to")
        return (f"\n\nOthers pushed to this run's {what}: before anything else, merge "
                f"refs/remotes/pr/{branch} into {branch} and resolve the conflicts.")
    try:
        if (accepted and _run_git(run_dir, "rev-parse", "HEAD") == tip
                and not _pass_code(cache, task.base, accepted, tip)):
            box["taken"] = tip
    except RuntimeError:  # it then needs its own proof
        pass
    return ""


def _pr_closed(task, deps: Deps, cred, number: int) -> str:
    """"merged" or "closed" once the pull request is; "" while open or when the host cannot say."""
    http = getattr(deps, "githost_http", None) or hostapi.urllib_http
    try:
        state = pullrequest.read_pr(cred, task.repo, number, time.time(), http)["state"]
    except Exception:  # noqa: BLE001 - unknown: the pass finds out
        return ""
    return "" if state == "open" else state


def _push_leftovers(task, deps: Deps, box: dict, cache, sb, run_dir: str, branch: str,
                    push_env: dict | None) -> tuple[str, bool, gitops.HandBack | None]:
    """Push what the checkout holds beyond the PR branch with the member's credential, never forced.
    (The branch's newest commit on origin, False when commits of the checkout are not on it, and then
    those commits as a bundled hand back.)"""
    sb.sh(["sh", "-c", _ON_BRANCH, "sh", branch])
    ref = f"refs/runs/{task.id}"
    guarded = _PushGuard(cache, lambda: _require(deps, task, box),
                         lambda r, b: _record_push(deps, cache, task.id, r, b))
    with cache.lock():
        _require(deps, task, box)
        cache.fetch()
        # another run's: what stands there is not this run's, and nothing goes to it
        tip = "" if branch in _lost_branches(deps, task.id) else cache.tip(branch)
        try:
            sha = cache.fetch_from(run_dir, branch, into=ref)
            if tip and _is_ancestor(cache.path, sha, tip):
                return tip, True, None
            if (tip and push_env and _is_ancestor(cache.path, tip, sha)
                    and guarded.push(ref, branch, tip, env=push_env)):
                return sha, True, None
            path = cache.bundle(ref, os.path.join(deps.settings.data_dir, "bundles", f"{task.id}.bundle"))
            return tip, False, gitops.HandBack(branch, sha, False, path,
                                               f"git fetch <bundle-url> {ref}:refs/heads/{branch}")
        finally:
            cache.drop_ref(ref)


def _pass_code(cache, base: str, start: str, tip: str) -> list[str]:
    """The files changed after `start` by commits made in this server's sandboxes: what others pushed, and what
    the base branch brought in, is not the pass's own."""
    upstream = cache.tip(base)
    # bytes, as in _changed
    p = repocache.run(["git", "-C", cache.path, "log", "-c", "--name-only", "--no-renames", "--format=", "-z",
                       "--fixed-strings", f"--committer=<{_GIT_ENV['GIT_COMMITTER_EMAIL']}>", tip, f"^{start}",
                       *([f"^{upstream}"] if upstream else []), "--"], capture_output=True, timeout=120)
    if p.returncode != 0:
        raise RuntimeError(f"git log failed: {p.stderr.decode(errors='replace').strip()[:300]}")
    return sorted({os.fsdecode(n) for n in p.stdout.split(b"\0") if n})


def _has_code(task, cache, sha: str) -> bool:
    """False only when the run's changes up to `sha` are known to hold no code."""
    base = files.artifact_merge_base(cache, task.id, task.base, sha)
    return not base or bool(proof.code(_changed(cache.path, base, sha)))


def _adversary(task, deps: Deps, box: dict, run_dir: str, cache, sb, cred, tokdir: str, result: dict,
               commit: Callable[[], None], why: str = ""):
    """Run adversary on the run's open pull request: done once its checklist proves the pass, else failed
    with the pull request kept."""
    eng, secrets = deps.engine, box["secrets"]
    pr = eng.store.query("SELECT url, number, checklist, head FROM pull_requests WHERE task=?", (task.id,))[0]
    url, branch, attempt = pr["url"], result["branch"], box.get("attempt")
    if not (eng.save_result(task.id, result, attempt=attempt)  # first: a crash keeps the PR link
            # a woken or recovered run is there already: writing it again would announce it again
            and (task.phase == "complete" or eng.set_phase(task.id, "complete", attempt=attempt))):
        if _cancelled(task, deps):
            return _gone(task, deps)
        raise Superseded(f"run {task.id} moved on")

    def failed(reason: str):
        box["keep"] = True
        return _fail(task, deps, f"adversary did not finish: {reason}. The pull request stays open", secrets,
                     box=box, result=result)

    def over(state: str):
        with _writing(deps, task, box) as ours:
            if ours:
                eng.store._db.execute("UPDATE pull_requests SET state=? WHERE task=?", (state, task.id))
        eng.add_live_event(task.id, "notice", {"text": f"The pull request was {state}; nothing more to check."})
        return _end(task, deps, "done", box, result=result)

    try:
        if cred is None:
            return failed("there is no credential for the repo's host; connect it in Settings \u2192 Git hosts")
        state = _pr_closed(task, deps, cred, pr["number"])
        if state:
            return over(state)
        if task.agent != "claude":  # its sandbox has the run's agent key only
            claude = get_adapter("claude")
            key = _resolve_key(deps, task, claude.provider)
            if not key:
                return failed("this workspace has no Anthropic key; add it in Settings, Keys")
            secrets.append(key)
            other = get_adapter(task.agent).key_env
            sb.env = {**{k: v for k, v in sb.env.items() if k != other}, **claude.env, claude.key_env_for(key): key}
        from slcloud import sandboxgit
        push_url = hostapi.push_url(task.repo)
        push_env = sandboxgit.git_env(cred, cred.name or cred.login, cred.email or "",
                                      os.path.join(tokdir, "git-token"), push_url)
        sb.sh(["sh", "-c", _PR_REMOTE, "sh", push_url, branch])
        with cache.lock():
            cache.fetch()
        taken = "another run of this repo has its branch now"
        if branch in _lost_branches(deps, task.id):
            return failed(taken)
        try:
            sb.sh(["sh", "-c", _PR_CATCH_UP, "sh", cache.path, branch, pr["head"] or "", ""])
        except RuntimeError:
            eng.add_live_event(task.id, "notice", {"text": "could not read the pull request branch"})
        if pr["checklist"]:
            adversary.restore(run_dir, url, pr["checklist"])
        plans = (filestore.get(eng.store, task.id) or {}).get("plans") or []
        started, again = time.time(), ""
        tested = proof.newest_tests(run_dir)
        for last in (False, True):
            later = adversary.later(eng.store, task.id, planned=bool(plans))
            turns = _agent_turns(task, deps, box, session=None, remember=False,
                                 prompt=adversary.prompt(task, url, plans, again=again, why=why, later=later))
            if turns.early is not None:
                return turns.early
            if _cancelled(task, deps):
                return _gone(task, deps)
            commit()
            tip, pushed, local = _push_leftovers(task, deps, box, cache, sb, run_dir, branch, push_env)
            if tip:
                result = {**result, "sha": tip}
            if local:  # kept as a failed hand back is: fetched from the bundle, rebuilt from the final ref
                result = {**result, "bundle": local.bundle, "fetch": local.fetch}
            elif result.get("bundle"):
                result = {**result, "bundle": None, "fetch": f"git fetch origin {branch}"}
            if local or tip:
                _keep_final(task, deps, cache,
                            local or gitops.HandBack(branch, tip, True, None, result.get("fetch")), box)
            if branch in _lost_branches(deps, task.id):
                return failed(taken)
            verdict = adversary.read(run_dir, url, tip)
            # since the accepted head, so what an interrupted pass pushed is still checked
            untested = proof.missing(run_dir, _pass_code(cache, task.base, pr["head"], tip), 0.0,
                                     reviews=False) if pushed and tip else []
            red = proof.red_since(run_dir, tested, started)  # also when the pass changed no code
            if red and tip and not _has_code(task, cache, tip):  # but the pull request has some, as `_gaps` asks
                red = ""
            if turns.error:
                reason = turns.error
            elif not pushed:
                reason = "its commits could not be pushed to the pull request branch"
            elif not verdict.ok:
                reason = verdict.why
            elif verdict.synced_at <= started:
                reason = "the checklist was not read from the pull request in this pass"
            elif untested:
                reason = f"its code changes are not proven: {'; '.join(untested)}"
            elif red:
                reason = red
            else:
                break
            state = _pr_closed(task, deps, cred, pr["number"])
            if state:
                return over(state)
            if last:
                return failed(reason)
            again = mask(reason, secrets)
            eng.add_live_event(task.id, "notice", {"text": f"adversary did not finish: {again}; trying once more"})
        if "proven" in result:  # the pass's own commits are accepted with it
            result = {**result, "proven": tip, "proven_at": time.time()}
        with _writing(deps, task, box) as ours:
            if not ours:
                raise Superseded(f"run {task.id} moved on")
            db = eng.store._db
            row = db.execute("SELECT seen_checks FROM pull_requests WHERE task=?", (task.id,)).fetchone()
            seen = json.loads(row["seen_checks"] or "[]")
            seen += [c for c in (f"{tip}:{n}" for n in verdict.failed_checks) if c not in seen]
            db.execute("UPDATE pull_requests SET checklist=?, synced_at=?, seen_checks=?, head=?, checked=? "
                       "WHERE task=?", (verdict.text, verdict.synced_at, json.dumps(seen), tip,
                                        datetime.now(timezone.utc).isoformat(), task.id))
            db.execute("UPDATE tasks SET needs_you=? WHERE id=?", (verdict.needs_you, task.id))
        return _end(task, deps, "done", box, result=result)
    except Superseded:
        raise
    except Exception as exc:  # noqa: BLE001 - the PR and the work stay
        return failed(f"{type(exc).__name__}: {exc}")


def _run_task_inner(task, deps: Deps, run_dir: str, box: dict | None, secrets: list[str], tokdir: str):
    eng, st = deps.engine, deps.settings
    box = box if box is not None else {}
    require_pr = getattr(st, "require_pr", False)
    review_on = require_pr and getattr(st, "adversary", True)
    # A finished build (a wake, or a crash during the pass) goes straight to adversary.
    complete = bool(require_pr and task.phase == "complete" and isinstance(task.result, dict)
                    and task.result.get("branch")
                    and eng.store.query("SELECT 1 FROM pull_requests WHERE task=?", (task.id,)))
    try:
        if complete and not review_on:
            return _end(task, deps, "done", box, result=task.result)
        if complete:  # a pass is owed until one succeeds, also after this attempt fails and is nudged
            with _writing(deps, task, box) as ours:
                if ours:
                    eng.store._db.execute("UPDATE pull_requests SET synced_at=NULL WHERE task=?", (task.id,))
        if require_pr:
            blocked = _baseline(task, deps, run_dir, box)  # before anything is cloned or spent
            if blocked is not None:
                return blocked
        try:
            who = starter_env(deps, task)  # before anything is cloned or started
        except Rejected as e:
            return _fail(task, deps, str(e), box=box)
        adapter = get_adapter(task.agent)
        key = _resolve_key(deps, task, adapter.provider)
        if not key:
            try:
                from slcloud import keys  # noqa: F401
                return _fail(task, deps, f"no key for {adapter.provider}", box=box)
            except ImportError:
                return _fail(task, deps, f"no {adapter.provider} key", box=box)
        secrets.append(key)
        try:
            _check_repo(deps, task)  # every attempt, resume included: before any fetch or push
        except Rejected as e:
            return _fail(task, deps, str(e), box=box)
        cache = repocache.cache_for(st.data_dir, task.ws, task.repo)
        cred, gitenv, host = git_identity(deps, task, tokdir)
        if cred is not None:  # the hand-back commit is authored by the host profile name
            secrets.append(cred.token)
            nm, em = cred.name or cred.login or who["GIT_AUTHOR_NAME"], _commit_email(cred, who["GIT_AUTHOR_EMAIL"])
            try:
                who = {**who, **gitops.author_env(nm, em)}
            except Rejected:  # an odd profile name must not fail the run: keep the starter's identity
                pass
        penv = ({"SLCLOUD_PREVIEW_URL": previews.url_template(st).replace("{id}", task.id.removeprefix("t_"))}
                if getattr(st, "public_url", None) else {})
        sb = _Sandbox(task, deps, run_dir, cache, {
            **adapter.env, **gitenv, adapter.key_env_for(key): key, **penv})
        if cred is not None:
            sb.mounts.append(Mount(tokdir, GIT_TOKEN_DIR, True))
        box["sandbox"] = sb
        if not task.base or task.base.startswith("-") or any(c.isspace() or ord(c) < 32 for c in task.base):
            return _fail(task, deps, "invalid base", box=box)  # never let a base act as a git option
        # A reopened run's kept checkout is reused even when its session was dropped (a launch
        # failure): _session_alive then starts a fresh session there instead of re-cloning.
        half = os.path.exists(_cloning_path(deps, task.id))  # cut short: neither kept nor resumed
        if (not half and (complete or task.answer and (task.session or getattr(task, "reopens", 0) > 0))
                and os.path.isdir(os.path.join(run_dir, ".git"))):  # a kept checkout
            locks = _git_locks(run_dir)
            with _writing(deps, task, box) as ours:  # a newer attempt's git may hold the same paths
                if not ours:
                    raise Superseded(f"run {task.id} moved on")
                _remove_git_locks(run_dir, locks)
            _finish_rename(task, deps, sb, run_dir, box)
            half = _half_made(sb, run_dir, task.name)
        state = {"name": task.name}
        kept = not half and getattr(task, "reopens", 0) > 0 and os.path.isdir(os.path.join(run_dir, ".git"))
        resuming = not half and bool((task.session or kept) and task.answer) and os.path.isdir(run_dir)
        if complete:
            resuming = not half and os.path.isdir(os.path.join(run_dir, ".git"))
        pushed_gate = bool(_published(cache, task.id)) if resuming else False
        if resuming and getattr(task, "reopens", 0) > 0 and isinstance(task.result, dict):
            pushed_gate = pushed_gate or bool(task.result.get("pushed"))  # its own branch is its own
        # a reopened or finished run whose checkout is gone
        rebuild = (complete or getattr(task, "reopens", 0) > 0) and not resuming
        # A first clone that never finished has nothing to rebuild: it is a first start still.
        if (rebuild and half and not task.session and task.result is None
                and not (os.path.isdir(cache.path) and files._has(cache, files.final_ref(task.id)))):
            rebuild = False
        if resuming and complete:
            prompt, session = "", None  # the pass builds no prompt, and its gate row keeps the plans
        elif resuming:
            prompt, session, plans = task.answer, task.session, []
            with cache.lock():
                _require(deps, task, box)
                row = filestore.get(eng.store, task.id)
                if row:
                    pushed_gate = pushed_gate or bool(row["pushed"])
                    edited: list[str] = []
                    if row["edits"]:
                        sha = row["edits"]["sha"]
                        # An attempt cut short may have applied them already, and dropped the ref. A ref
                        # gone with them unapplied leaves the commit in the cache, which the checkout reads.
                        if not _is_ancestor(run_dir, sha, "HEAD"):
                            if files._has(cache, files.edits_ref(task.id)):
                                sb.sh(["git", "fetch", "-q", cache.path, files.edits_ref(task.id)])
                            _merge_edits(task, deps, sb, run_dir, sha, box)
                        edited = list(row["edits"]["files"])
                    prompt = answer_for(task.answer, edited)
                    plans = list(row.get("plans") or [])
                    _require(deps, task, box)
                    files.drop_refs(cache, task.id)
                    with _writing(deps, task, box) as ours:
                        if ours:
                            if edited:
                                # The row goes with the answer naming the files, in one commit (clear's):
                                # an attempt cut before its agent has the prompt still names them.
                                eng.store._db.execute("UPDATE tasks SET answer=? WHERE id=?", (prompt, task.id))
                            filestore.clear(eng.store, task.id)
            alive = _session_alive(deps, task, run_dir, session)
            unprompted = eng.store.query("SELECT unprompted FROM tasks WHERE id=?", (task.id,))[0]["unprompted"]
            # A session that is there but whose agent never took what it was opened with knows nothing
            # either: both get the brief.
            if not alive or unprompted:
                brief = reopen.brief(task, eng.events(task.id), prompt, plans, intro=reopen.INTRO_KEPT)
                prompt = f"{_opening_hint(task.agent).lstrip()}\n\n{brief}"  # ahead of it: the instruction stays last
            if not alive:
                # --resume of a session the agent no longer has exits at once: start a fresh session
                # in the kept checkout from the brief instead.
                session = None
                eng.add_live_event(task.id, "notice", {
                    "text": "the agent's earlier session was gone, so it starts a fresh one in the kept checkout"})
                with _writing(deps, task, box) as ours:
                    if ours:  # a new session again: until its agent has the brief, it has no request
                        eng.store._db.execute("UPDATE tasks SET unprompted=1 WHERE id=?", (task.id,))
        else:
            prompt, session = task.prompt + _opening_hint(task.agent), None
            if require_pr:
                prompt += _proof_hint(task.agent)
            plans: list[str] = []
            added = (task.answer or "").replace(CONTINUE, "").strip()  # a crash note says nothing here
            if half and added and not rebuild:  # the first clone was cut short: keep the added text
                prompt += "\n\n" + added
            old: list[str] = []
            with _writing(deps, task, box) as ours:  # the marker and old dir may be a newer attempt's
                if not ours:
                    raise Superseded(f"run {task.id} moved on")
                _mark_cloning(deps, task.id)  # before the old dir goes; a run that cannot write it fails
                eng.store._db.execute("UPDATE tasks SET unprompted=1 WHERE id=?", (task.id,))  # a new session
                _drop_renaming(deps, task.id)  # no branch of the old checkout is left to rename
                _drop_merging(deps, task.id)  # nor a merge in it to finish
                _detach(st.work_dir, task.id, old)
            _drop_detached(old)
            os.makedirs(os.path.dirname(run_dir), exist_ok=True)
            with cache.lock():
                _require(deps, task, box)
                lost = filestore.get(eng.store, task.id)
                sha, src = "", ""
                if rebuild:
                    # Read what the cleared gate row holds before it goes.
                    pushed_gate = (rebuild_mod.was_pushed(eng.store, task) or bool(_published(cache, task.id))
                                   or pushed_gate)
                    plans = list((lost or {}).get("plans") or [])
                    sha, src = rebuild_mod.start_point(cache, task)
                if not complete and (lost is not None or _has_run_refs(cache, task.id)):
                    files.drop_refs(cache, task.id)
                    with _writing(deps, task, box) as ours:
                        if ours:
                            filestore.clear(eng.store, task.id)
                    if lost and lost["edits"]:
                        eng.add_live_event(task.id, "notice", {
                            "text": "the checkout was gone, so the edits you pushed were not applied"})
                cache.fetch()
                base_ref = files.artifact_base_ref(task.id)
                pinned = files._git(cache, ["rev-parse", "--verify", "-q", base_ref],
                                    check=False).stdout.strip()
                # A run that already pinned its base (the checkout was lost) restarts on that commit,
                # never on the branch's current tip: upstream commits would look like the run's own.
                if pinned and not files._has(cache, pinned) and not cache.fetch_commit(pinned):
                    return _fail(task, deps, f"the checkout was gone and its base commit {pinned[:12]} "
                                             "is no longer available, so the run cannot restart on it",
                                 box=box)
                start = sha or pinned or task.base
                cache.light_clone(start, run_dir)
                if src == "base":
                    eng.add_live_event(task.id, "notice",
                                       {"text": "rebuilt from the base; the final commit was gone"})
                if not pinned and not sha:  # never pin the base to a final commit
                    base_sha = repocache.run(
                        ["git", "-C", run_dir, "rev-parse", "--verify", "HEAD^{commit}"],
                        capture_output=True, text=True, timeout=60, check=True).stdout.strip()
                    files._git(cache, ["update-ref", base_ref, base_sha])
            sb.sh([*deps.cli, "session", "create", "--slug", names.slug(task.name),
                   "--base", start, "--branch-name", "superlite"])
            # origin's session branch before the task's first attempt ("" = absent): recorded once per
            # task, so a resumed attempt sees a branch the agent pushed before the pause as its own.
            # Recorded while the marker is there: an attempt cut here clones again, and records it then.
            if _load_branch_before(deps, task.id) is None and cred is not None:
                try:
                    with cache.lock():
                        tip = cache.tip(_PREFIX + names.slug(task.name))
                    _record_branch_before(deps, task.id, tip)
                except repocache.GitStopped:
                    raise
                except Exception:  # noqa: BLE001 - unknown: the branch is never adopted
                    pass
            with _writing(deps, task, box) as ours:
                if not ours:
                    raise Superseded(f"run {task.id} moved on")
                os.remove(_cloning_path(deps, task.id))
            if rebuild:
                brief = reopen.brief(task, eng.events(task.id), task.answer or "", plans)
                prompt = f"{_opening_hint(task.agent).lstrip()}\n\n{brief}"
                if require_pr:
                    prompt = f"{_proof_hint(task.agent).lstrip()}\n\n{prompt}"

        # None = unknown: a resumed attempt with no record never adopts the branch
        before: str | None = _load_branch_before(deps, task.id)
        def commit() -> None:
            _require(deps, task, box)
            sb.sh(["sh", "-c", _COMMIT], {**who, "SL_MSG": f"superlite: {state['name']}"})

        box["secrets"] = secrets

        def review(result: dict, why: str = ""):
            return _adversary(task, deps, box, run_dir, cache, sb, cred, tokdir, result, commit, why)

        if complete:
            answer = (task.answer or "").replace(CONTINUE, "").strip()
            return review(dict(task.result), answer if _WAKE in answer else "")
        if require_pr:
            _start_proof(task, deps, box)
            prompt += _take_pr_in(task, deps, box, run_dir, cache, sb, who, _PREFIX + names.slug(state["name"]))
        turns = _agent_turns(task, deps, box, prompt=prompt, session=session)
        gaps: list[str] = []
        lost: list[str] = []  # work the session branch does not hold, while it holds none itself
        reminders = 0
        while True:
            if turns.early is not None:
                return turns.early
            res, driver = turns.res, turns.driver
            final = mask(res.text or res.plan or "", secrets)
            paused = _paused(task, deps, box, turns, cache, sb, state["name"], who, final)
            if paused is not None:
                return paused
            if _cancelled(task, deps):
                return _gone(task, deps)
            if not require_pr:
                break
            commit()
            head, base = _head_and_base(cache, run_dir, task, state["name"])
            branch = _PREFIX + names.slug(state["name"])
            stray = _elsewhere(cache, sb, run_dir, head, base)
            lost = stray if head == base or _is_ancestor(run_dir, head, base) else []
            if lost:
                gaps = [f"{s}, not on {branch}; merge them into it" for s in lost]
            else:
                if stray:
                    eng.add_live_event(task.id, "notice",
                                       {"text": mask(f"not part of {branch}: {'; '.join(stray)}", secrets)})
                ended = _nothing_to_hand_off(task, deps, box, run_dir, head, base, final, branch, cache,
                                             review if review_on else None)
                if ended is not None:
                    return ended
                gaps = _gaps(task, deps, run_dir, base, head, box.get("taken"))
            if not gaps or reminders == _REMINDERS:
                break
            reminders += 1
            eng.add_live_event(task.id, "notice", {"text": mask("not finished yet: " + "; ".join(gaps), secrets)})
            again = driver.session or res.session
            told = f"Not finished yet: {'; '.join(gaps)}." if lost else proof.reminder(gaps)
            if not _session_alive(deps, task, run_dir, again):
                brief = reopen.brief(task, eng.events(task.id), told, plans, intro=reopen.INTRO_KEPT)
                again, told = None, f"{_opening_hint(task.agent).lstrip()}\n\n{brief}"
            turns = _agent_turns(task, deps, box, prompt=told, session=again)
        if lost:
            box["keep"] = True  # the work is in the checkout only
            return _fail(task, deps, "; ".join(gaps), secrets, box=box)

        def rename(old: str, new: str) -> str:
            with _writing(deps, task, box) as ours:
                if not ours:
                    raise Superseded(f"run {task.id} moved on")
                _record_renaming(deps, task.id, old)  # before the database: a resume finishes what is cut short
            new = eng.rename(task.id, new).name  # reserved against other live runs; may differ
            new = _rename_session(task, deps, sb, run_dir, old, new, box)
            state["name"] = new
            eng.add_live_event(task.id, "rename", {"from": old, "to": new, "why": "branch taken on origin"})
            return new

        def log(msg: str) -> None:
            eng.add_live_event(task.id, "notice", {"text": msg})

        if _cancelled(task, deps):
            return _gone(task, deps)
        pr = eng.store.query("SELECT url, state FROM pull_requests WHERE task=?", (task.id,))
        # the branch of its pull request stays its own, also after a refused push
        own = {task.name} if pushed_gate or pr or box.get("own") == _PREFIX + names.slug(task.name) else set()
        push_env = None
        if cred is not None:
            from slcloud import sandboxgit
            # the HTTPS push URL: an SSH repo's cache origin would push with the worker's SSH key
            push_env = sandboxgit.git_env(
                cred, cred.name or cred.login, cred.email or "",
                os.path.join(tokdir, "git-token"), hostapi.push_url(task.repo))
            try:  # best effort: an unreachable origin falls through to the bundle hand back
                with cache.lock():
                    cache.fetch()  # the agent may have pushed the branch itself
                base = files._git(cache, ["rev-parse", "--verify", "-q", files.artifact_base_ref(task.id)],
                                  check=False).stdout.strip()
                if not pushed_gate and _owns_pushed_branch(
                        cache, run_dir, "superlite/sessions/" + names.slug(task.name), before, base):
                    own = own | {task.name}
            except Exception as exc:  # noqa: BLE001
                log(f"could not check for an agent-pushed branch: {type(exc).__name__}")
        notes: list[str] = []
        member_failed: list[str] = []  # set when the member push was refused (worker retry followed)
        kept_own = set(own)

        def adopt() -> set[str]:
            # Origin standing exactly where this run was pushing it, and the checkout built on that, is
            # the run's own: an attempt cut after origin took the push. Never any other sha.
            branch = _PREFIX + names.slug(state["name"])
            tip = cache.tip(branch)
            own.clear()
            own.update(kept_own)
            if (tip and tip in _pushed(deps, task.id, branch) and not _nothing_new(cache, task.id, tip)
                    and _is_ancestor(run_dir, tip, "HEAD")):
                own.add(state["name"])
            # asked after the fetch: a claim is made before its push, and the lease refuses a later one
            others = _lost_branches(deps, task.id)
            own.difference_update({n for n in own if _PREFIX + names.slug(n) in others})
            return others

        seen = _published(cache, task.id)
        guarded = _PushGuard(cache, lambda: _require(deps, task, box),
                             lambda ref, branch: _record_push(deps, cache, task.id, ref, branch), adopt)
        hb = gitops.safe_hand_back(guarded, run_dir, task.name, task.id, own, rename, commit,
                                   lambda m: (notes.append(m), log(m))[1],
                                   os.path.join(st.data_dir, "bundles"),
                                   live=lambda: eng.live_names(task.id), git_env=push_env,
                                   **({"member_push_failed": member_failed.append} if push_env else {}))
        def abandon():
            """Over after the hand back: no gate row, no pull request."""
            if hb.pushed:  # still this run's branch: a nudge advances it instead of taking another name
                with cache.lock(), repocache.late():
                    # Never over a newer publish (compare-and-set on what this attempt saw) or push.
                    later = _pushed(deps, task.id, hb.branch)
                    if hb.sha not in later or later[-1] == hb.sha:
                        repocache.run(["git", "-C", cache.path, "update-ref", _pub_ref(task.id), hb.sha, seen],
                                      capture_output=True, timeout=60)
            return _gone(task, deps)

        if not _current(deps, task, box):
            return abandon()
        eng.add_live_event(task.id, "handback", {"text": f"handed back on {hb.branch}"})
        eng.add_live_event(task.id, "result", {"text": final})
        result = {k: mask(v, secrets) if isinstance(v, str) else v
                  for k, v in dataclasses.asdict(hb).items()}
        box["fetched"] = guarded.fresh
        # The newest commit whose proof was complete, kept also when the hand off then fails: a nudge
        # that changes no code needs no new review (`_gaps`).
        last = task.result if isinstance(task.result, dict) else {}
        if not gaps:
            last = {"proven": hb.sha, "proven_at": time.time()}
        if require_pr and last.get("proven"):
            result |= {k: last[k] for k in ("proven", "proven_at") if k in last}
        _keep_final(task, deps, cache, hb, box)
        if not _current(deps, task, box):  # right before the pull request
            return abandon()
        if not hb.pushed and state["name"] in own and _moved(cache, hb):
            text = (f"{hb.branch} moved while this run worked: it has commits of others that this work does not "
                    "hold, so nothing was pushed (handed back as a bundle).")
            out = pullrequest.HandOff([("notice", {"text": text})], f"{text} Nudge this run to take them in.")
            if pr and pr[0]["state"] not in ("merged", "closed"):
                result["pr_url"] = pr[0]["url"]
        else:
            out = _hand_off(task, deps, cred, host, hb, notes, secrets, member_failed, gaps)
        for kind, data in out:
            eng.add_live_event(task.id, kind, data)
            if kind == "pr" and data.get("url"):
                result["pr_url"] = data["url"]
        try:
            if require_pr:
                return _finish_pr(task, deps, box, out, hb, host, gaps, result, secrets,
                                  review if review_on else None)
            return _end(task, deps, "done", box, result=result)
        except Superseded:
            return abandon()
    except _NameLost as exc:
        box["keep"] = True  # the work is in the checkout only
        return _fail(task, deps, str(exc), secrets, box=box)
    except Exception as exc:  # noqa: BLE001 - any failure fails the task, masked
        return _fail(task, deps, f"{type(exc).__name__}: {exc}", secrets, box=box)


def _moved(cache, hb) -> bool:
    """After a refused push: True when origin's branch holds commits the run's work does not."""
    with cache.lock():
        try:
            cache.fetch()
        except RuntimeError:  # unreachable: what the last fetch saw
            pass
        tip = cache.tip(hb.branch)
        return bool(tip) and not _is_ancestor(cache.path, tip, hb.sha)


def _hand_off(task, deps: Deps, cred, host, hb, notes: list[str], secrets: list[str],
              member_failed: list[str] | None = None, gaps: list[str] = ()):
    """The PR (or the fallback notice) for a finished run, as a pullrequest.HandOff; never raises."""
    def masked(d: dict) -> dict:
        return {k: mask(v, secrets) if isinstance(v, str) else v for k, v in d.items()}

    try:
        http = getattr(deps, "githost_http", None) or hostapi.urllib_http
        starter = deps.engine.store.query(
            "SELECT COALESCE(started_by, owner) AS m FROM tasks WHERE id=?", (task.id,))
        handle = _handle(deps, starter[0]["m"]) if starter else ""
        extra = {"gaps": [mask(g, secrets) for g in gaps]} if gaps else {}
        others = {r["url"] for r in deps.engine.store.query("SELECT url FROM pull_requests WHERE task!=?",
                                                             (task.id,))}
        if others:
            extra["others"] = others
        if member_failed:  # member push refused; hb.pushed says whether the worker retry landed
            out = pullrequest.hand_off(cred, host, handle, task.repo, hb.branch, task.base, False,
                                       member_failed[-1], http, worker_pushed=hb.pushed, **extra)
        else:
            out = pullrequest.hand_off(cred, host, handle, task.repo, hb.branch, task.base, hb.pushed,
                                       notes[-1] if notes and not hb.pushed else "", http, **extra)
        failed = getattr(out, "failed", None)
        return pullrequest.HandOff([(k, masked(d)) for k, d in out], mask(failed, secrets) if failed else None,
                                   getattr(out, "pr", None), getattr(out, "draft", False))
    except Exception as exc:  # noqa: BLE001 - reported, never raised
        text = mask(f"pull request skipped: {type(exc).__name__}", secrets)
        return pullrequest.HandOff([("notice", {"text": text})], f"{text}; nudge this run to try again")


def _cleanup(deps: Deps) -> None:
    try:
        st, eng = deps.settings, deps.engine
        rows = eng.store.query("SELECT DISTINCT workspace, repo FROM tasks WHERE repo IS NOT NULL AND repo!=''")
        now = deps.clock()
        in_use = {repocache.cache_for(st.data_dir, row["workspace"], row["repo"]).path
                  for row in rows}
        # A raw-URL cache not yet carried to its canonical path still holds those runs' refs: retry the
        # move, and never evict one that is still pending.
        from slcloud import migrate
        in_use |= {repocache.cache_path(st.data_dir, ws, raw)
                   for ws, raw, _ in migrate.retry_cache_moves(eng.store, st.data_dir)}
        repocache.cleanup(st.data_dir, in_use, now)
    except Exception:  # noqa: BLE001 - housekeeping only
        pass


def _expire_retained(deps: Deps) -> int:
    """Remove the run dirs of done/failed runs whose retention has passed, and orphan run dirs (no row).
    A run reopened since is skipped: the UPDATE re-checks its status and only a hit removes the dir."""
    st, store = deps.settings, deps.engine.store
    now = datetime.fromtimestamp(deps.clock(), timezone.utc).isoformat()
    removed = 0
    for row in store.query("SELECT id FROM tasks WHERE status IN ('done','failed') "
                           "AND retain_until IS NOT NULL AND retain_until<=?", (now,)):
        tid = row["id"]
        if not _RUN_DIR.fullmatch(tid):
            continue
        if _remove_if(deps, tid, "SELECT 1 FROM tasks WHERE id=? AND status IN ('done','failed') "
                                 "AND retain_until IS NOT NULL AND retain_until<=?", (tid, now),
                      "UPDATE tasks SET session=NULL, retain_until=NULL WHERE id=?"):
            removed += 1
    try:
        names_ = os.listdir(st.work_dir)
    except OSError:
        names_ = []
    for name in names_:
        if not _RUN_DIR.fullmatch(name):
            continue
        if store.query("SELECT 1 FROM tasks WHERE id=?", (name,)):
            continue
        _safe_remove(st.work_dir, name)
        removed += 1
    _drop_detached(_stale_trash(deps))
    gitstate = os.path.join(st.data_dir, "gitstate")
    try:
        kept = os.listdir(gitstate)
    except OSError:
        kept = []
    for name in kept:  # a done or failed run keeps its pre-run branch record until it is deleted
        if _RUN_DIR.fullmatch(name) and not store.query("SELECT 1 FROM tasks WHERE id=?", (name,)):
            shutil.rmtree(os.path.join(gitstate, name), ignore_errors=True)
    return removed


def _purge(deps: Deps) -> None:
    """Purge workspaces whose undo window has passed; at most once per `purge_every`, idle or busy."""
    now = deps.clock()
    if deps.last_purge is not None and now - deps.last_purge < deps.purge_every:
        return
    deps.last_purge = now
    try:
        from slcloud import operator
        stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        operator.purge_due(deps.engine.store, stamp)
    except Exception:  # noqa: BLE001 - housekeeping must never stop the worker
        pass


def _start(deps: Deps) -> None:
    """Worker startup housekeeping; the first dead-sandbox sweep runs on this same loop."""
    deps.started = True


def _sweep_sandboxes(deps: Deps) -> None:
    """Rows left by a crashed or killed worker would report runs as live. At start and then every
    `sandbox_sweep_every` seconds, only dead rows are cleared: the container is absent from the runtime
    or exited (`DockerRunner.live_names`) and the row is older than `previews.SANDBOX_GRACE_S`, so
    another worker's live or still-launching sandboxes keep theirs. Repeating the sweep catches rows
    that were inside the grace window, or a runtime that could not be queried, on an earlier pass. A
    runner that cannot list containers clears nothing."""
    now = deps.clock()
    if deps.last_sandbox_sweep is not None and now - deps.last_sandbox_sweep < deps.sandbox_sweep_every:
        return
    deps.last_sandbox_sweep = now
    probe = getattr(deps.runner, "live_names", None)
    if probe is None:
        return
    try:
        previews.clear_dead_sandboxes(deps.engine.store, probe)
    except Exception:  # noqa: BLE001 - housekeeping must never stop the worker
        _log.warning("Unable to clear stale sandbox rows", exc_info=True)


def _watch_prs(deps: Deps) -> None:
    """Look at the open pull requests in a thread of its own, one look at a time: a slow git host never
    holds up the housekeeping or a run."""
    st = deps.settings
    if not (getattr(st, "require_pr", False) and getattr(st, "adversary", True)) or deps.closed.is_set():
        return
    if deps.watcher is not None and deps.watcher.is_alive():
        return
    now = deps.clock()
    if deps.last_watch is not None and now - deps.last_watch < deps.watch_every:
        return
    deps.last_watch = now

    def look() -> None:
        try:
            http = getattr(deps, "githost_http", None) or hostapi.urllib_http
            prwatch.sweep(deps.engine, deps.vault, http, now)
        except Exception:  # noqa: BLE001 - tried again on the next look
            _log.warning("Unable to check the open pull requests", exc_info=True)

    deps.watcher = threading.Thread(target=look, daemon=True)
    deps.watcher.start()


def upkeep(deps: Deps) -> None:
    """The worker's housekeeping, each step on its own timer."""
    if not deps.started:
        _start(deps)
    _watch_prs(deps)
    _sweep_sandboxes(deps)
    _purge(deps)
    now = deps.clock()
    if deps.last_cleanup is None or now - deps.last_cleanup >= deps.cleanup_every:
        deps.last_cleanup = now
        try:
            files.sweep_bundle_build_refs(deps.settings.data_dir)
        except Exception:  # noqa: BLE001 - retry abandoned builds on the next sweep
            _log.warning("Unable to sweep abandoned bundle refs", exc_info=True)
        _reap_token_dirs(deps)
        try:
            _expire_retained(deps)
        except Exception:  # noqa: BLE001 - housekeeping only
            _log.warning("Unable to expire retained run dirs", exc_info=True)
        _cleanup(deps)


def loop_once(deps: Deps) -> bool:
    upkeep(deps)
    try:
        if publish_pending(deps):
            return True
    except Exception:  # noqa: BLE001 - never kill the loop
        pass
    task = deps.engine.claim()
    if task is None:
        return False
    try:
        run_task(task, deps)
    except Exception:  # noqa: BLE001 - e.g. task cancelled mid-run; never kill the loop
        pass
    return True
