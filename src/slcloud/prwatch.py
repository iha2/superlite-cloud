"""Watch the open PRs of done runs and put a run back in the queue when there is news on its PR."""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from datetime import datetime, timezone

from . import adversary, hostapi, pullrequest
from .engine import Engine
from .errors import BadTransition, Conflict, NotFound
from .githosts import GitCreds
from .vault import Vault, mask

_log = logging.getLogger(__name__)

EVERY_S, SLACK_S, MAX_WAKES, DAYS = 300, 120, 10, 14
_MARK = "<!-- adversary"
# superlite's adversary_reviewers.REVIEWERS: the login patterns, and the bare comments that only ask one to look
_REVIEWERS = re.compile("copilot|coderabbit|codex|gemini-code-assist|^cursor|greptile|^claude", re.I)
_TRIGGERS = {"@coderabbitai review", "@codex review", "/gemini review", "bugbot run", "@greptileai review",
             "@claude review"}
# The row and its run as the sweep read them (_as_read): a newer build's writes are not written over.
_AS_READ = ("task=? AND number IS ? AND head IS ? AND state='open' "
            "AND EXISTS (SELECT 1 FROM tasks WHERE id=? AND status='done' AND COALESCE(reopens,0)=?)")


def sweep(engine: Engine, vault: Vault, http: Callable, now: float, *, limit: int = 20) -> int:
    """Look at up to `limit` open PRs not looked at for 5 minutes; returns how many this call took."""
    store = engine.store
    due = datetime.fromtimestamp(now - EVERY_S, timezone.utc).isoformat()
    rows = store.query(
        "SELECT p.*, COALESCE(t.reopens,0) AS reopens FROM pull_requests p JOIN tasks t ON t.id=p.task "
        "WHERE p.state='open' AND t.status='done' AND (p.checked IS NULL OR p.checked<?) "
        "AND NOT EXISTS (SELECT 1 FROM workspaces w WHERE w.id=t.workspace "
        "AND (w.deleted_at IS NOT NULL OR w.purging IS NOT NULL)) ORDER BY p.checked LIMIT ?", (due, limit))
    taken = 0
    for row in rows:
        stamp = datetime.fromtimestamp(now, timezone.utc).isoformat()
        if not store.exec("UPDATE pull_requests SET checked=? WHERE task=? AND checked IS ?",
                          (stamp, row["task"], row["checked"])):
            continue  # another worker has it
        taken += 1
        try:
            _check(engine, vault, http, now, row)
        except Exception as e:  # noqa: BLE001 - one PR must not stop the others; tried again later
            _log.warning("cannot check the pull request of %s: %s", row["task"], type(e).__name__)
    return taken


def _as_read(row: dict) -> tuple:
    return row["task"], row["number"], row["head"], row["task"], row["reopens"]


def _stop(engine: Engine, row: dict, state: str, text: str) -> None:
    if engine.store.exec(f"UPDATE pull_requests SET state=? WHERE {_AS_READ}", (state, *_as_read(row))):
        engine.add_live_event(row["task"], "notice", {"text": text})


def _blind(engine: Engine, row: dict, why: str, fix: str) -> None:
    """Say once per outage that the watch cannot read the pull request."""
    if engine.store.exec(f"UPDATE pull_requests SET blind=1 WHERE blind=0 AND {_AS_READ}", _as_read(row)):
        engine.add_live_event(row["task"], "notice", {"text": (
            f"Cannot read the pull request ({why}), so new comments no longer wake this run. {fix}")})


def _epoch(text: str | None) -> float:
    try:
        return datetime.fromisoformat(text or "").timestamp()
    except ValueError:
        return 0.0


def _listed(checklist: str | None) -> set[str]:
    """The comment URLs adversary's saved checklist already holds."""
    try:
        return {str(i.get("url")) for i in adversary._parse(checklist or "")[1]}
    except ValueError:
        return set()


def _wakes(comment: dict) -> bool:
    body = comment["body"]
    if _MARK in body or body.strip().lower() in _TRIGGERS:
        return False
    return comment["may_wake"] or bool(comment["bot"] and _REVIEWERS.search(comment["author"]))


def _line(text: str) -> str:
    return " ".join(text.split())[:100]


def _check(engine: Engine, vault: Vault, http: Callable, now: float, row: dict) -> None:
    task_id, opened = row["task"], _epoch(row["opened"])
    if opened and now - opened >= DAYS * 86400:
        _stop(engine, row, "stopped", f"No longer watching the pull request after {DAYS} days. "
                                          "Nudge this run to act on new comments.")
        return
    found = engine.store.query(
        "SELECT repo, workspace, COALESCE(started_by, owner) AS member FROM tasks WHERE id=?", (task_id,))
    if not found:
        return
    repo, member = found[0]["repo"], found[0]["member"]
    cred = GitCreds(engine.store, vault, None).for_run(member, hostapi.host_for_repo(repo))
    if cred is None:  # connected again later: looked at then
        _blind(engine, row, "no git host credential", "Connect one in Settings \u2192 Git hosts.")
        return
    since = (row["synced_at"] or opened) - SLACK_S
    try:
        pr = pullrequest.read_pr(cred, repo, row["number"], since, http)
    except pullrequest.PRError as e:  # an unreachable host or a 5xx passes by itself, as a rate limit does
        if e.status in (401, 403, 404) and "rate limit" not in e.detail.lower():
            _blind(engine, row, f"HTTP {e.status}",
                   "Save a token with access to the repo in Settings \u2192 Git hosts.")
        raise
    engine.store.exec("UPDATE pull_requests SET blind=0 WHERE task=? AND blind=1", (task_id,))
    if pr["state"] != "open":
        _stop(engine, row, pr["state"], f"The pull request was {pr['state']}. No longer watching it.")
        return
    listed = _listed(row["checklist"])
    fresh = [c for c in pr["comments"] if c["at"] > since and c["url"] not in listed and _wakes(c)]
    seen = json.loads(row["seen_checks"] or "[]")
    bad = [name for name in pr["failed_checks"] if f"{pr['head']}:{name}" not in seen]
    if not fresh and not bad:
        return
    if row["wakes"] >= MAX_WAKES:
        _stop(engine, row, "stopped", f"Adversary was woken {MAX_WAKES} times on this pull request. "
                                          "No longer watching it. Nudge this run if more is needed.")
        return
    # a name is the host's free text and goes into the agent's instruction: one short line
    why = (f"comment by {_line(fresh[0]['author'])}" if fresh else f"check failed: {_line(bad[0])}")
    seen += [f"{pr['head']}:{name}" for name in bad]

    def count(db) -> None:
        if not db.execute(f"UPDATE pull_requests SET wakes=wakes+1, seen_checks=? WHERE {_AS_READ}",
                          (json.dumps(seen), *_as_read(row))).rowcount:
            raise BadTransition("the run or its pull request moved on")

    try:
        engine.reopen(task_id, "server", mask(f"New on the pull request: {why}. Make one more pass.", [cred.token]),
                      phase="complete", before=count)
    except (Conflict, BadTransition, NotFound):
        return  # the name is in use, or the run moved on: the next sweep looks again
