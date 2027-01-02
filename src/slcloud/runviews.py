"""Run views and delete for the web API: summaries for the team, detail by level, plan docs."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from contextlib import nullcontext
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .auth import Principal

from . import files, filestore, migrate, previews, repocache, repos, runs
from .adapters import redact
from .errors import BadTransition, NotFound

if TYPE_CHECKING:
    from .engine import Task
    from .store import Store

PLAN_CAP = 256 * 1024
BASE_PLANS_MAX = 3  # newest base plan docs shown when the plan text names none
_DATED = re.compile(r"(\d{4}-\d{2}-\d{2})")
DEAD = ("done", "failed", "cancelled")
SCOPES = ("mine", "shared", "team")
QUESTION_MAX = 120  # a waiting run's Doing shows this much of the question's first line


class Conflict(BadTransition):
    """The run cannot be deleted while it is live (HTTP 409)."""


def plan_kind(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    if name.endswith(".review.md"):
        return "review"
    if name.endswith(".feature.md"):
        return "feature"
    if name.endswith((".proto.md", ".notes.md", ".report.md")):
        return "other"
    return "machine"


def _handles(store: Store, ws: str) -> dict[str, str]:
    return {r["id"]: r["handle"] for r in store.query("SELECT id, handle FROM members WHERE workspace=?", (ws,))}


def _progress(store: Store, task_id: str) -> tuple[str, str]:
    """Step and doing text from the newest captured event that carries a step."""
    for ev in store.query("SELECT kind, data FROM events WHERE task=? ORDER BY id DESC LIMIT 30", (task_id,)):
        try:
            data = json.loads(ev["data"]) if ev["data"] else None
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get("step"), int):
            doing = runs._doing(ev["kind"], data)
            if ev["kind"] == "agent" and doing is None:
                continue
            return str(data["step"]), redact(doing or "")
    return "", ""


_PR_HOSTS = ("github.com", "bitbucket.org")


def _pr_origin(url: str) -> bool:
    try:
        u = urlsplit(url)
    except ValueError:
        return False
    return u.scheme == "https" and u.netloc in _PR_HOSTS and url.startswith(f"https://{u.netloc}/")


def _pr_result(raw: object) -> dict | None:
    """Only the PR link of a run's result, for the list rows."""
    try:
        res = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None
    url = res.get("pr_url") if isinstance(res, dict) else None
    return {"pr_url": url} if isinstance(url, str) and _pr_origin(url) else None


def _waiting_doing(store: Store, row: dict, access: str, questions: dict[str, str | None] | None) -> str | None:
    """What a waiting run's Doing says, or None for any other run. The question is detail: it needs view."""
    if row["status"] != "waiting":
        return None
    if access != "none":
        if row.get("waiting_on") == "plan":
            return "plan ready"
        if row.get("waiting_on") != "question":
            return None
        text = _question(store, row) if questions is None else questions.get(row["id"])
        lines = (text or "").strip().splitlines()
        if lines:
            return lines[0][:QUESTION_MAX]
    return "waiting"


def _summary(store: Store, who: Principal, row: dict, handles: dict[str, str], shares: dict[str, str] | None = None,
             questions: dict[str, str | None] | None = None) -> dict:
    """`shares` maps task id to the caller's explicit share level; given, access needs no extra query.
    `questions` (from open_questions) likewise spares a query per waiting run."""
    owner = handles.get(row["owner"], "")
    live = row["status"] not in DEAD
    step, doing = _progress(store, row["id"]) if live else ("", "")
    phase = runs.phase_of(row)
    if row["status"] == "running" and phase == "complete":
        doing = runs.ADVERSARY_DOING
    access = runs._level(store, who, row) if shares is None else runs._level_of(who, row, shares)
    doing = _waiting_doing(store, row, access, questions) or doing
    # the PR link is detail: like view_run, it needs view or more
    pr = _pr_result(row.get("result")) if access != "none" else None
    return {"id": row["id"], "name": row["name"], "ref": f"{owner}/{row['name']}", "owner_handle": owner,
            "started_by": handles.get(row.get("started_by") or row["owner"], ""),
            "repo": repos.display_url(row["repo"] or ""), "agent": row["agent"] or "", "status": row["status"],
            "phase": phase, "needs_you": row.get("needs_you") or 0,
            "step": step, "doing": doing, "created": row["created"] or "", "updated": row["updated"] or "",
            "access": access, **({"result": pr} if pr else {})}


def team_runs(store: Store, who: Principal, scope: str,
              questions: dict[str, str | None] | None = None) -> list[dict]:
    """Summaries of runs: mine (owner is me), shared (shared with me) or team (the workspace).
    `questions` (from open_questions) is for a caller that lists several scopes."""
    if scope not in SCOPES:
        raise ValueError("scope must be mine, shared or team")
    rows = store.query("SELECT * FROM tasks WHERE workspace=? ORDER BY created DESC, rowid DESC", (who.workspace,))
    handles = _handles(store, who.workspace)
    # the caller's explicit share rows, read once: an admin's access is "owner" everywhere, so access can't tell
    mine = {r["task"]: r["level"] for r in store.query("SELECT task, level FROM run_shares WHERE member=?", (who.member,))}
    if questions is None:
        questions = open_questions(store, who.workspace)
    if scope == "mine":
        rows = [r for r in rows if r["owner"] == who.member]
    elif scope == "shared":
        me = handles.get(who.member)
        rows = [r for r in rows if me is not None and r["owner"] != who.member and r["id"] in mine]
    return [{**_summary(store, who, r, handles, mine, questions), "shared_with_me": r["id"] in mine} for r in rows]


def visible_runs(store: Store, who: Principal) -> list[dict]:
    """Every run the caller may see (the union of the scopes, each run once), newest `updated` first.

    `waiting_on` (plan, question or None) is detail, so like view_run it needs view or more."""
    waiting = {r["id"]: r["waiting_on"] for r in
               store.query("SELECT id, waiting_on FROM tasks WHERE workspace=?", (who.workspace,))}
    questions = open_questions(store, who.workspace)
    seen: set[str] = set()
    out = []
    for scope in SCOPES:
        for r in team_runs(store, who, scope, questions):
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            on = waiting.get(r["id"]) if r["status"] == "waiting" and r["access"] != "none" else None
            out.append({**r, "waiting_on": on})
    out.sort(key=lambda r: r["updated"], reverse=True)  # stable: ties keep created-newest-first
    return out


def _find(store: Store, who: Principal, ref: str) -> dict:
    """The run in the caller's workspace, whatever the caller's level (summary-only for none)."""
    row = runs._resolve(store, who, ref)
    if row is None or row["workspace"] != who.workspace:
        raise NotFound("not found")
    return row


def _question(store: Store, row: dict) -> str | None:
    if row["status"] != "waiting" or row.get("waiting_on") != "question":
        return None
    ev = store.query("SELECT data FROM events WHERE task=? AND kind='question' ORDER BY id DESC LIMIT 1", (row["id"],))
    return _question_text(ev[0]["data"]) if ev else None


def open_questions(store: Store, ws: str) -> dict[str, str | None]:
    """The newest question of each run in `ws` that waits on one, redacted, in one query."""
    if not store.query("SELECT 1 FROM tasks WHERE workspace=? AND status='waiting' AND waiting_on='question' LIMIT 1",
                       (ws,)):
        return {}  # the question query scans `events`: not worth it on every list
    rows = store.query(
        "SELECT task, data FROM events WHERE id IN (SELECT MAX(e.id) FROM events e JOIN tasks t ON t.id=e.task "
        "WHERE t.workspace=? AND t.status='waiting' AND t.waiting_on='question' AND e.kind='question' "
        "GROUP BY e.task)", (ws,))
    return {r["task"]: _question_text(r["data"]) for r in rows}


def _question_text(data: str) -> str | None:
    try:
        text = json.loads(data).get("text")
    except (TypeError, ValueError, AttributeError):
        text = None
    return redact(text) if isinstance(text, str) else None


def _clean_result(res: object) -> dict | None:
    if not isinstance(res, dict):
        return None
    out = {k: redact(str(res[k])) for k in ("fetch", "author", "committer", "pr_note") if res.get(k) is not None}
    url = res.get("pr_url")
    if isinstance(url, str) and _pr_origin(url):  # same origin check as the list rows
        out["pr_url"] = redact(url)
    return out


def run_previews(store: Store, settings, task_id: str) -> list[dict]:
    """The run's announced previews: [{port,label,url,live}], live while a sandbox container is up."""
    events = [{"kind": r["kind"], "data": _json(r["data"])} for r in store.query(
        "SELECT kind, data FROM events WHERE task=? AND kind='preview' ORDER BY id", (task_id,))]
    u = urlsplit(settings.public_url)
    return previews.previews_for(task_id, events, previews.live_container(store, task_id) is not None,
                                 previews.preview_domain(settings), u.scheme or "http", u.port)


def _json(raw):
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def view_run(store: Store, who: Principal, ref: str, settings=None) -> dict:
    """Summary for anyone in the workspace; prompt, plan, events-derived fields and shares need view or more."""
    row = _find(store, who, ref)
    out = _summary(store, who, row, _handles(store, who.workspace))
    if out["access"] == "none":
        return out
    task = runs._task(row)
    out.update(prompt=redact(row["prompt"] or ""), plan=redact(row["plan"]) if row["plan"] else None,
               result=_clean_result(task.result), error=redact(row["error"]) if row["error"] else None,
               orchestrator=row.get("orchestrator") or "ai", waiting_on=row.get("waiting_on"),
               question=_question(store, row),
               # the run page's sign of news on a finished run; `updated` is left alone, it orders the lists
               last_event=store.query("SELECT MAX(id) AS id FROM events WHERE task=?", (row["id"],))[0]["id"] or 0)
    if out["access"] == "owner":
        out["shares"] = runs.shares_of(store, row["id"])
    if settings is not None:
        out["previews"] = run_previews(store, settings, row["id"])
    return out


def _plans_of(cache, task: Task, sha: str, pushed: list[str] | None = None) -> list[str]:
    """Plan documents the commit adds on top of the run's base."""
    return files.own_plans(cache, task.id, task.base, sha, pushed=pushed)


def _mentioned(name: str, text: str) -> bool:
    return re.search(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])", text) is not None


def _base_plans(cache, task: Task, sha: str) -> tuple[str, list[str]]:
    """Plan docs a run waiting on plan works from when they were committed to its base before it
    started: the docs/plans/*.md at the base that its plan text or prompt names, else the newest few."""
    base = files.artifact_merge_base(cache, task.id, task.base, sha)
    if not base:
        return "", []
    out = files._git(cache, ["ls-tree", "--name-only", base, "docs/plans/"], check=False).stdout
    docs = sorted(n for n in out.splitlines() if n.startswith("docs/plans/") and n.endswith(".md")
                  and "/" not in n[len("docs/plans/"):])
    text = f"{task.plan or ''}\n{task.prompt or ''}"
    named = [n for n in docs if _mentioned(os.path.basename(n), text)]
    if named:
        return base, named
    dated = [n for n in docs if _DATED.match(os.path.basename(n))]
    dated.sort(key=lambda n: os.path.basename(n))  # names ascending within a date
    dated.sort(key=lambda n: _DATED.match(os.path.basename(n)).group(1), reverse=True)  # newest date first
    return base, dated[:BASE_PLANS_MAX]


def _may_have_forgotten(store: Store, task_id: str, sha: str, pushed: list[str]) -> bool:
    """Can the commit a run first finished with be lost? Only a reopened run's, whose log of pushes names no
    other commit than `sha`: it finished before that log, or never pushed. (task.reopens counts crashes too.)"""
    return not set(pushed) - {sha} and bool(
        store.query("SELECT 1 FROM events WHERE task=? AND kind='reopened' LIMIT 1", (task_id,)))


def plan_docs(store: Store, data_dir: str, who: Principal, ref: str) -> list[dict]:
    """Plan files at the edits-else-gate commit (else the handed-back one): secrets masked, each capped at 256 KB."""
    task: Task = runs.get_run(store, who, ref, need="view")
    row = filestore.get(store, task.id)
    cache = repocache.cache_for(data_dir, task.ws, task.repo)
    if row and row["sha"]:
        sha, plans = (row["edits"]["sha"] if row["edits"] else row["sha"]), row["plans"]
    else:
        # The gate row is deleted when the run resumes: read the handed-back commit instead.
        res = task.result if isinstance(task.result, dict) else {}
        sha = res.get("sha") if task.status == "done" and isinstance(res.get("sha"), str) else ""
        plans = None
    on_plan = task.status == "waiting" and task.waiting_on == "plan"
    if not sha or (plans == [] and not on_plan):
        return []
    if not os.path.isdir(os.path.join(cache.path, "objects")):
        return []
    with cache.pin():
        with cache.lock():
            if not store.query("SELECT 1 FROM tasks WHERE id=?", (task.id,)):
                raise NotFound("not found")
            if plans is None:
                try:
                    plans = _plans_of(cache, task, sha, files.pushed_commits(data_dir, task.id))
                except (RuntimeError, OSError, subprocess.TimeoutExpired):
                    plans = []
            elif plans:
                try:  # a row can have been recorded with the plans of a merged base
                    pushed = files.pushed_commits(data_dir, task.id)
                    plans = files.own_plans(cache, task.id, task.base, sha, plans, pushed=pushed,
                                            forgotten=_may_have_forgotten(store, task.id, row["sha"], pushed))
                except (RuntimeError, OSError, subprocess.TimeoutExpired):
                    pass
            if not plans and on_plan:
                try:
                    sha, plans = _base_plans(cache, task, sha)  # read them at the base they came from
                except (RuntimeError, OSError):
                    plans = []
            if not sha or not plans:
                return []
            out = []
            for path in plans:
                if not isinstance(path, str):
                    continue
                try:
                    text = redact(files.read_file(cache, sha, path))
                except NotFound:
                    continue
                raw = text.encode("utf-8")
                if len(raw) > PLAN_CAP:
                    text = raw[:PLAN_CAP].decode("utf-8", errors="ignore")
                out.append({"path": path, "markdown": text, "kind": plan_kind(path)})
    return out


def delete_run(store: Store, who: Principal, ref: str, data_dir: str | None = None) -> None:
    """Owner or admin deletes a finished run; its run_metrics row stays so stats survive.

    Its bundles and refs are removed before the row is committed deleted, so an I/O failure leaves
    the run available for a retry (`data_dir` defaults to the database folder)."""
    task = runs.get_run(store, who, ref, need="owner")
    if task.status not in DEAD:
        raise Conflict("run is still live")
    share_col = "task" if migrate.has_column(store, "run_shares", "task") else "task_id"
    if data_dir is None:
        data_dir = "" if store.path == ":memory:" else os.path.dirname(store.path)
    cache = _artifact_cache(data_dir, task.ws, task.repo)
    lock = cache.lock() if cache is not None else nullcontext()
    with lock:
        # Keep lock ordering consistent with worker publish paths: repo cache before store.
        with store._lock:
            db = store._db
            try:
                # The write lock first: a reopen (any process) can no longer commit between the status
                # check below and the DELETE, after the run's refs and bundles are already gone.
                if not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                # The caller may have lost run access or operator privileges while waiting for
                # the cache lock. Rebuild the principal from current membership before resolving.
                member = store.query(
                    "SELECT m.workspace, m.role, m.handle, m.locked, COALESCE(m.removed,0) AS removed, "
                    "source.id AS source_id, source.deleted_at AS source_deleted, target.deleted_at AS target_deleted, "
                    "EXISTS(SELECT 1 FROM operators o WHERE o.member=m.id) AS is_operator "
                    "FROM members m LEFT JOIN workspaces source ON source.id=m.workspace "
                    "LEFT JOIN workspaces target ON target.id=? WHERE m.id=?",
                    (who.workspace, who.member))
                if not member:
                    raise NotFound("not found")
                m = member[0]
                if not m["source_id"] or m["locked"] or m["removed"] or m["source_deleted"] or m["target_deleted"]:
                    raise NotFound("not found")
                projected_operator = m["workspace"] != who.workspace
                if projected_operator and not m["is_operator"]:
                    raise NotFound("not found")
                if who.role == "admin" and m["is_operator"]:
                    projected_operator = True
                current_who = Principal(
                    who.workspace if projected_operator else m["workspace"],
                    "admin" if projected_operator else m["role"],
                    who.member, m["handle"])
                current = runs.get_run(store, current_who, ref, need="owner")
                if current.id != task.id:
                    raise NotFound("not found")
                if current.status not in DEAD:
                    raise Conflict("run is still live")
                if current.ws != task.ws or current.repo != task.repo:
                    raise Conflict("run changed while waiting; retry")
                _drop_run_artifacts_locked(data_dir, current.ws, current.repo, current.id, cache)
                gone = db.execute(f"DELETE FROM tasks WHERE id=? AND status IN {DEAD!r}",
                                  (current.id,)).rowcount
                if gone != 1:
                    db.rollback()
                    raise Conflict("run is still live")
                for sql in ("DELETE FROM events WHERE task=?", f"DELETE FROM run_shares WHERE {share_col}=?",
                            "DELETE FROM task_files WHERE task_id=?", "DELETE FROM nudges WHERE task=?",
                            "DELETE FROM notices WHERE task=?", "DELETE FROM run_usage WHERE task=?",
                            "DELETE FROM pull_requests WHERE task=?"):
                    db.execute(sql, (task.id,))
                db.execute("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
                           (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), who.member, current.ws,
                            "run.delete", current.id, ""))
                db.commit()
            except Exception:
                db.rollback()
                raise


def _artifact_cache(data_dir: str | None, workspace: str, repo: str):
    if not data_dir:
        return None
    cache = repocache.cache_for(data_dir, workspace, repo or "")
    return cache if os.path.isdir(os.path.join(cache.path, "objects")) else None


def _drop_run_artifacts_locked(data_dir: str | None, workspace: str, repo: str, task_id: str,
                               cache=None) -> None:
    """Drop bundles and refs while the caller holds the repo-cache lock, if one exists."""
    if os.path.basename(task_id) != task_id or task_id in ("", ".", ".."):
        raise ValueError("invalid task id")
    if data_dir:
        _remove_run_bundles(os.path.join(data_dir, "bundles"), task_id)
    if cache is not None:
        repocache.remove_bundle_lock(cache.path + "." + task_id + ".bundle.lock")
        repocache.remove_bundle_lock(cache.path + ".bundle.lock")
        files.drop_refs(cache, task_id)
        cache.drop_ref(files.final_ref(task_id))
        cache.drop_ref(f"refs/published/{task_id}")
        files.drop_artifact_refs(cache, task_id)


def _drop_run_artifacts(data_dir: str | None, workspace: str, repo: str, task_id: str) -> None:
    """Remove artifacts and surface persistent errors so callers can retain rows and retry."""
    cache = _artifact_cache(data_dir, workspace, repo)
    lock = cache.lock() if cache is not None else nullcontext()
    with lock:
        _drop_run_artifacts_locked(data_dir, workspace, repo, task_id, cache)


def _remove_run_bundles(bundle_dir: str, task_id: str) -> None:
    """Idempotently remove this run's named bundle files; surface persistent I/O errors."""
    for attempt in range(3):
        try:
            with os.scandir(bundle_dir) as entries:
                paths = [entry.path for entry in entries
                         if entry.name.startswith(task_id + ".")
                         and (entry.is_file(follow_symlinks=False) or entry.is_symlink())]
            for path in paths:
                try:
                    os.unlink(path)
                except FileNotFoundError:  # another request already removed it
                    continue
            return
        except FileNotFoundError:  # no bundle directory/files is already clean
            return
        except OSError:
            if attempt == 2:
                raise
            time.sleep(0.05 * (attempt + 1))
