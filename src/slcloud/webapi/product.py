"""Product routes of the cookie JSON API: repos, model keys, webhooks, lessons, stats and analytics."""
from __future__ import annotations

import importlib
import json
import re
import secrets
import statistics
from datetime import datetime, timezone

from fastapi import Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from ..repos import _key, display_url
from ..runs import _level_of
from ..store import unpurged
from .common import ApiError, audit, need_admin, need_session
from .runs import _body, _s, mapped

CSV_NAME = "slcloud-analytics.csv"
_RANGE = {"7d": 7, "30d": 30, "90d": 90}


def _mod(name: str):
    return importlib.import_module(f"slcloud.{name}")  # late: these modules land in parallel


def repo_name(url: str) -> str:
    """`owner/name` from an https or git@ URL (no scheme, host or .git)."""
    path = re.sub(r"^(https?://[^/]+/|[^@/]+@[^:]+:)", "", url.rstrip("/"))
    path = re.sub(r"\.git$", "", path)
    return path or url


def _repo_json(r: dict) -> dict:
    return {"url": r["url"], "name": repo_name(r["url"]), "default_branch": r.get("default_branch"),
            "live_runs": r.get("live_runs") or 0, "last_run": r.get("last_run"),
            "read": bool(r["read_ok"]) if r.get("read_ok") is not None else None,
            "push": bool(r["push_ok"]) if r.get("push_ok") is not None else None,
            "error": r.get("error"), "source": r.get("source", "added"),
            "start_branch": r.get("start_branch")}


def _key_json(k: dict, member: bool = False) -> dict:
    tail = k.get("tail")
    masked = f"…{tail}" if tail else None
    if member:  # members learn only whether a provider is set: no tail, no detail
        masked = "…" if tail else None
    return {"provider": k["provider"], "label": k["provider"], "used_by": k.get("used_by", []),
            "masked": masked, "tested_at": None if member else k.get("set_at")}  # a key is saved only once its test passed


def _all_providers(rows: list[dict], member: bool = False) -> list[dict]:
    """One row per provider, set or not: the page adds a first key from the row of an unset provider."""
    from slcloud.adapters import _ADAPTERS
    from slcloud.vault import PROVIDERS

    by = {r["provider"]: r for r in rows}
    used = {p: sorted(a.name for a in _ADAPTERS.values() if a.provider == p) for p in PROVIDERS}
    return [_key_json({**by.get(p, {"provider": p}), "used_by": used[p]}, member) for p in PROVIDERS]


def _hook_json(h: dict) -> dict:
    return {"id": h["id"], "url": h["url"], "events": [e.removeprefix("run.") for e in h.get("events") or []],
            "last_status": h.get("last_status"), "last_at": h.get("last_at")}  # the secret is never listed


def _lesson_json(r: dict) -> dict:
    return {"id": r["id"], "text": r["text"], "state": r.get("status") or r.get("state") or "pending",
            "from_run": r.get("from_run"), "by": r.get("by"), "at": r.get("at") or r.get("created") or ""}


def _agent_events(store, run_ids: list[str]):
    """(run, data, at) of the runs' `agent` events, oldest first. One query, over the events_agent index; the
    ids travel as one JSON parameter, so SQLite's parameter limit never applies."""
    if not run_ids:
        return
    for e in store.query("SELECT task, data, at FROM events WHERE kind='agent' AND task IN "
                         "(SELECT value FROM json_each(?)) ORDER BY id", (json.dumps(run_ids),)):
        try:
            data = json.loads(e["data"])
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("id"), str):
            yield e["task"], data, e["at"]


def _minutes(start: str | None, end: str | None) -> float | None:
    try:
        return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 60
    except (TypeError, ValueError):
        return None


def _by_tier(store, run_ids: list[str]) -> list[dict]:
    """A task is (run, task label); its tier is that of its first agent. Unlabelled agents are no task."""
    agents: dict[tuple, dict] = {}  # in order of first appearance
    for run_id, d, at in _agent_events(store, run_ids):
        a = agents.setdefault((run_id, d["id"]), {"task": "", "tier": "?", "start": None, "end": None, "done": False})
        if isinstance(d.get("task"), str) and d["task"]:
            a["task"] = d["task"]
        if isinstance(d.get("tier"), str) and d["tier"] not in ("", "?"):  # it may arrive after the start
            a["tier"] = d["tier"]
        state = d.get("state")
        if state == "start":
            a["start"] = at
        elif state in ("done", "failed"):
            a["end"], a["done"] = at, state == "done"
    tasks: dict[tuple, list[dict]] = {}
    for (run_id, _), a in agents.items():
        if a["task"]:
            tasks.setdefault((run_id, a["task"]), []).append(a)
    tiers: dict[str, list[list[dict]]] = {}
    for attempts in tasks.values():
        tiers.setdefault(attempts[0]["tier"], []).append(attempts)
    out = []
    for tier, ts in sorted(tiers.items()):
        mins = [m for t in ts for a in t if a["done"] and (m := _minutes(a["start"], a["end"])) is not None]
        out.append({"tier": tier, "tasks": len(ts), "first_pass": round(sum(t[0]["done"] for t in ts) / len(ts), 3),
                    "avg_min": round(statistics.fmean(mins), 2) if mins else 0})
    return out


def analytics_response(out: dict | str, fmt: str) -> Response:
    """JSON for a dict; a CSV download for format=csv. Shared with the bearer route in api.py."""
    if fmt == "csv":
        text = out if isinstance(out, str) else ""
        return Response(text, media_type="text/csv; charset=utf-8", headers={
            "Content-Disposition": f'attachment; filename="{CSV_NAME}"', "Cache-Control": "no-store"})
    return Response(json.dumps(out), media_type="application/json", headers={"Cache-Control": "no-store"})


def register(router, deps: dict) -> None:
    store, vault = deps["store"], deps.get("vault")

    @router.get("/repos")
    @mapped
    async def repos_list(request: Request):
        who = need_session(request)
        # repos added by hand plus every repo a run has used ("source": "added" | "history")
        return [_repo_json(r) for r in _mod("repos").list_repos(store, who.workspace)]

    @router.post("/repos")
    @mapped
    async def repos_add(request: Request):
        who = need_session(request)  # anyone can add; only admins remove
        url = _s(await _body(request), "url")
        if not url:
            raise ApiError(400, "url required")
        repo = await run_in_threadpool(_mod("repos").add_repo, store, who.workspace, url, who.member, verify=True)
        return {"repo": _repo_json(repo)}

    @router.post("/repos/check")
    @mapped
    async def repos_check(request: Request):
        who = need_session(request)  # the Add repo dialog checks access first, for anyone
        url = _s(await _body(request), "url")
        if not url:
            raise ApiError(400, "url required")
        res = await run_in_threadpool(_mod("repos").check, url)  # git runs off the event loop
        return {**res, "push": await run_in_threadpool(_may_push, who, url)} if res["read"] else res

    def _may_push(who, url: str) -> bool | None:
        """Could this member's runs push there? It depends on their own token, so it is never stored on the repo."""
        from slcloud import baseline, hostapi
        return baseline.may_push(store, vault, who.member, url, getattr(deps.get("settings"), "require_pr", False),
                                 deps.get("http") or hostapi.urllib_http)

    @router.get("/repo-push")
    @mapped
    async def repo_push(request: Request, url: str = ""):
        who = need_session(request)
        if not url:
            raise ApiError(400, "url required")
        return {"push": await run_in_threadpool(_may_push, who, url)}

    @router.post("/repos/{name:path}/recheck")
    @mapped
    async def repos_recheck(request: Request, name: str):
        who = need_admin(request)
        m = _mod("repos")
        match = [r for r in m.list_repos(store, who.workspace)
                 if r.get("source", "added") == "added" and (repo_name(r["url"]) == name or r["url"] == name)]
        if not match:
            raise ApiError(404, "not found")
        res = await run_in_threadpool(m.recheck, store, who.workspace, match[0]["url"])
        # also when the read failed: that is asked without a token, and says nothing of the member's own
        return {**res, "push": await run_in_threadpool(_may_push, who, match[0]["url"])}

    @router.put("/repos/{name:path}/start-branch")
    @mapped
    async def set_start_branch(request: Request, name: str) -> dict:
        who = need_admin(request)
        b = await _body(request)
        branch = b.get("branch")
        if "branch" not in b or not (branch is None or isinstance(branch, str)):
            raise ApiError(400, "branch must be a name, or null to clear it")
        m = _mod("repos")

        def find() -> dict:
            for r in m.list_repos(store, who.workspace):
                if r.get("source", "added") == "added" and (repo_name(r["url"]) == name or r["url"] == name):
                    return r
            raise ApiError(404, "not found")

        url = find()["url"]
        m.set_start_branch(store, who.workspace, url, (branch or "").strip() or None)
        audit(store, who.member, who.workspace, "repo.start_branch", url)
        return {"repo": _repo_json(find())}

    @router.delete("/repos/{name:path}")
    @mapped
    async def repos_remove(request: Request, name: str):
        who = need_admin(request)
        m = _mod("repos")
        match = [r for r in m.list_repos(store, who.workspace)
                 if r.get("source", "added") == "added" and (repo_name(r["url"]) == name or r["url"] == name)]
        if not match:
            raise ApiError(404, "not found")
        m.remove_repo(store, who.workspace, match[0]["url"])
        audit(store, who.member, who.workspace, "repo.remove", match[0]["url"])
        return {}

    @router.get("/repo-branches")
    @mapped
    async def repo_branches(request: Request, url: str = ""):
        who = need_session(request)
        if not url:
            raise ApiError(400, "url required")
        return await run_in_threadpool(_pushed_branches, who, url)  # reads every result in the workspace

    def _pushed_branches(who, url: str) -> list[dict]:
        want = _key(display_url(url))  # the page holds the display form of a URL with credentials
        shares = {r["task"]: r["level"] for r in
                  store.query("SELECT task, level FROM run_shares WHERE member=?", (who.member,))}
        out, done = [], set()
        for row in store.query("SELECT id, workspace, owner, name, repo, result, status FROM tasks "
                               "WHERE workspace=? AND result IS NOT NULL ORDER BY created DESC, rowid DESC",
                               (who.workspace,)):
            if _key(display_url(row["repo"] or "")) != want or _level_of(who, row, shares) == "none":
                continue
            try:
                res = json.loads(row["result"])
            except (TypeError, ValueError):
                continue
            if isinstance(res, dict) and res.get("pushed") is True and isinstance(res.get("branch"), str):
                out.append({"branch": res["branch"], "run_id": row["id"], "run": row["name"], "at": None})
                if row["status"] == "done":
                    done.add(row["id"])
        # The push is a hand back of the run; `updated` also moves on a rename or a give. A done run saved the
        # result of its last one. Otherwise the last may be a later attempt's, with the result still the one
        # before, so only a single hand back is sure. Anything else is unknown.
        times = {r["task"]: r["at"] for r in store.query(
            "SELECT e.task, e.at, h.n FROM events e JOIN (SELECT MAX(id) AS id, COUNT(*) AS n FROM events "
            "WHERE kind='handback' AND task IN (SELECT value FROM json_each(?)) GROUP BY task) h ON h.id=e.id",
            (json.dumps([b["run_id"] for b in out]),)) if r["n"] == 1 or r["task"] in done} if out else {}
        for b in out:
            b["at"] = times.get(b["run_id"])
        out.sort(key=lambda b: b["at"] or "", reverse=True)  # stable: the unknown ones come last, as they were
        return out

    @router.get("/provider-keys")
    @mapped
    async def keys_list(request: Request):
        who = need_session(request)
        return _all_providers(_mod("keys").list_model_keys(store, vault, who.workspace), who.role != "admin")

    @router.put("/provider-keys/{provider}")
    @mapped
    async def keys_set(request: Request, provider: str):
        who = need_admin(request)
        key = _s(await _body(request), "key")
        if not key:
            raise ApiError(400, "key required")
        from slcloud import keytest
        works, message = await run_in_threadpool(keytest.test_key, provider, key)  # network: off the event loop
        if not works:  # keep the working key; a typo must not replace it
            raise ApiError(400, f"key test failed: {message}")
        _mod("keys").set_model_key(store, vault, who.workspace, provider, key, who.member)
        return {}

    @router.delete("/provider-keys/{provider}")
    @mapped
    async def keys_remove(request: Request, provider: str):
        who = need_admin(request)
        _mod("keys").remove_model_key(store, vault, who.workspace, provider, who.member)
        return {}

    @router.get("/webhooks")
    @mapped
    async def hooks_list(request: Request):
        who = need_admin(request)
        return [_hook_json(h) for h in _mod("webhooks").list_hooks(store, who.workspace)]

    @router.post("/webhooks")
    @mapped
    async def hooks_add(request: Request):
        who = need_admin(request)
        b = await _body(request)
        url, secret = _s(b, "url"), _s(b, "secret")
        if not url.startswith(("http://", "https://")):
            raise ApiError(400, "url must be http(s)")
        if not secret:
            raise ApiError(400, "secret required")
        named = b.get("events")
        events = [e for e in (named if isinstance(named, list) else [])
                  if e in ("started", "waiting", "complete", "done", "failed")]
        if named not in (None, []) and not events:  # [] is stored as "every event"
            raise ApiError(400, "unknown events")
        hid = "wh_" + secrets.token_hex(6)
        open_, params = unpurged(who.workspace)
        if not store.exec(f"INSERT INTO webhooks(id,workspace,url,secret,events) SELECT ?,?,?,?,? WHERE {open_}",
                          (hid, who.workspace, url, secret, json.dumps([f"run.{e}" for e in events]), *params)):
            raise ApiError(404, "not found")
        return {"id": hid}

    @router.post("/webhooks/{hook_id}/test")
    @mapped
    async def hooks_test(request: Request, hook_id: str):
        who = need_admin(request)
        out = await run_in_threadpool(_mod("webhooks").test_hook, store, who.workspace, hook_id)  # DNS + HTTP
        return {"status": int(out.get("status") or 0)}

    @router.delete("/webhooks/{hook_id}")
    @mapped
    async def hooks_remove(request: Request, hook_id: str):
        who = need_admin(request)
        _mod("webhooks").remove_hook(store, who.workspace, hook_id, who.member)
        return {}

    @router.get("/lessons")
    @mapped
    async def lessons_list(request: Request):
        who = need_session(request)
        rows = _mod("learning").all_lessons(store, who.workspace)
        if who.role != "admin":  # members read approved lessons only, without who proposed them
            return [{**_lesson_json(r), "by": None} for r in rows if r.get("status") == "approved"]
        return [_lesson_json(r) for r in rows]

    @router.post("/lessons/{lesson_id}/approve")
    @mapped
    async def lesson_approve(request: Request, lesson_id: str):
        who = need_admin(request)
        _mod("learning").approve(store, who.workspace, lesson_id, who.member)
        return {}

    @router.post("/lessons/{lesson_id}/withdraw")
    @mapped
    async def lesson_withdraw(request: Request, lesson_id: str):
        who = need_admin(request)
        _mod("learning").withdraw(store, who.workspace, lesson_id)
        return {}

    @router.get("/analytics")
    @mapped
    async def analytics(request: Request, format: str = "json", group_by: str | None = None,
                        since: str | None = None):
        who = need_session(request)
        q = request.query_params
        if format not in ("json", "csv"):
            raise ApiError(400, "format must be json or csv")
        limit = q.get("limit") or None
        if limit is not None:
            try:
                limit = int(limit)
            except ValueError:
                raise ApiError(400, "limit must be a positive integer") from None
        out = _mod("analytics").query(store, who, q.get("from") or None, q.get("to") or None,
                                      group_by or None, format, since or None,
                                      workspace=q.get("workspace") or None, limit=limit)
        return analytics_response(out, format)

    @router.get("/stats")
    @mapped
    async def stats(request: Request, range: str = "30d"):
        who = need_session(request)
        if range not in _RANGE:
            raise ApiError(400, "range must be 7d, 30d or 90d")
        days = _RANGE[range]
        frm = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() - days * 86400,
                                     timezone.utc).date().isoformat()
        rows, since = [], None
        while True:  # one page holds at most 1,000 runs: follow the cursor so big workspaces are not cut off
            page = _mod("analytics").query(store, who, frm, None, None, "json", since, workspace=who.workspace)
            rows += page.get("rows") or []
            since = page.get("next")
            if not since:
                break
        outcome = lambda r: r.get("outcome") or r.get("status")  # noqa: E731
        mins = [r.get("total_min") or r.get("minutes") or 0 for r in rows]
        agents: dict[str, list[dict]] = {}
        for r in rows:
            agents.setdefault(r.get("agent") or "", []).append(r)
        return {"runs": len(rows), "done": sum(outcome(r) == "done" for r in rows),
                "failed": sum(outcome(r) == "failed" for r in rows),
                "cancelled": sum(outcome(r) == "cancelled" for r in rows),
                "median_min": statistics.median(mins) if mins else 0,
                "cost_usd": round(sum(r.get("cost_usd") or 0 for r in rows), 4),
                "by_agent": [{"agent": a, "runs": len(rs), "done": sum(outcome(r) == "done" for r in rs),
                              "median_min": statistics.median([r.get("total_min") or 0 for r in rs]),
                              "cost_usd": round(sum(r.get("cost_usd") or 0 for r in rs), 4)}
                             for a, rs in sorted(agents.items())],
                # off the event loop: it reads and parses every agent event of the counted runs
                "by_tier": await run_in_threadpool(_by_tier, store, [r["run_id"] for r in rows if r.get("run_id")])}
