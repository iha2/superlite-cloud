"""Run routes of the cookie JSON API: list, detail, create, respond, cancel, nudge, shares, files, SSE."""
from __future__ import annotations

import functools
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from slcloud import bundles, files, filestore, members, repocache, runs, runviews, stream
from slcloud.bundles import make_bundle as _make_bundle
from slcloud.engine import check_request
from slcloud.errors import BadTransition, Forbidden, NotFound, Rejected

from .common import ApiError, check_base, deps_of, need_session, problems_of, resolve_base, session_check

router = APIRouter()
_ENDED = ("done", "failed", "cancelled")


def mapped(fn):
    """Turn the domain errors into the API's statuses: 404 not found, 409 conflict, 400 bad input."""
    @functools.wraps(fn)
    async def inner(*a, **kw):
        try:
            return await fn(*a, **kw)
        except (NotFound, runs.NoSuchMember):
            raise ApiError(404, "not found") from None
        except BadTransition as e:  # includes runviews.Conflict
            raise ApiError(409, str(e) or "conflict") from None
        except Forbidden as e:
            raise ApiError(403, str(e) or "forbidden") from None
        except (ValueError, Rejected) as e:
            raise ApiError(400, str(e) or "bad request", problems_of(e)) from None
    return inner


async def _body(request: Request) -> dict:
    try:
        b = await request.json()
    except ValueError:
        return {}
    return b if isinstance(b, dict) else {}


def _s(b: dict, key: str) -> str:
    v = b.get(key)
    return v.strip() if isinstance(v, str) else ""


def _handle(store, member: str) -> str:
    rows = store.query("SELECT handle FROM members WHERE id=?", (member,))
    return rows[0]["handle"] if rows else ""


@router.get("/runs")
@mapped
async def runs_list(request: Request, scope: str = "team"):
    who = need_session(request)
    if scope not in runviews.SCOPES:
        raise ApiError(400, "bad scope")
    return await run_in_threadpool(runviews.team_runs, deps_of(request)["store"], who, scope)


@router.post("/runs", status_code=201)
@mapped
async def run_create(request: Request):
    who = need_session(request)
    d = deps_of(request)
    store = d["store"]
    b = await _body(request)
    prompt, repo = _s(b, "prompt"), _s(b, "repo")
    if not prompt:
        raise ApiError(400, "prompt required")
    if not repo:
        raise ApiError(400, "repo required")
    if not getattr(d.get("settings"), "require_pr", False):  # with it on, no email is one of the listed problems
        row = store.query("SELECT email FROM members WHERE id=?", (who.member,))
        if not (row and row[0]["email"]):
            raise ApiError(400, members.NO_EMAIL_MSG)
    agent, name = _s(b, "agent") or "claude", _s(b, "name") or None
    orchestrator = "ai" if b.get("orchestrator") == "ai" else "human"
    check_request(prompt, agent, orchestrator, name)
    base = await run_in_threadpool(resolve_base, store, d.get("vault"), d.get("settings"), d.get("http"),
                                   who.workspace, who.member, repo, agent, _s(b, "base") or "HEAD")
    t = await run_in_threadpool(
        d["engine"].submit, who.workspace, repo, prompt, agent, base,
        owner=who.member, name=name, orchestrator=orchestrator)
    return {"ref": t.id}


@router.post("/runs/check")
@mapped
async def run_check(request: Request):
    who = need_session(request)
    d = deps_of(request)
    b = await _body(request)
    repo = _s(b, "repo")
    if not repo:
        raise ApiError(400, "repo required")
    base, problems = await run_in_threadpool(
        check_base, d["store"], d.get("vault"), d.get("settings"), d.get("http"), who.workspace, who.member,
        repo, _s(b, "agent") or "claude", _s(b, "base") or "HEAD")
    return {"base": base, "problems": [{"code": p.code, "what": p.what, "fix": p.fix, "blocks": p.blocks}
                                       for p in problems]}


def _session_check(request: Request, who):
    d = deps_of(request)
    return session_check(d["store"], d.get("settings"), request, who)


@router.get("/events")
async def events(request: Request, after: int | None = None):
    who = need_session(request)
    d = deps_of(request)
    hdr = request.headers.get("last-event-id", "")
    return stream.workspace_stream(d["engine"], d["store"], who, int(hdr) if hdr.isdigit() else after,
                                   session_ok=_session_check(request, who))


@router.get("/run-events")
async def run_events(request: Request, ref: str = "", after: int = 0):
    who = need_session(request)
    d = deps_of(request)
    hdr = request.headers.get("last-event-id", "")
    return stream.run_stream(d["engine"], d["store"], who, ref, int(hdr) if hdr.isdigit() else after,
                             session_ok=_session_check(request, who), stamp=True)


@router.get("/runs/{ref:path}/plan")
@mapped
async def run_plan(request: Request, ref: str):
    who = need_session(request)
    d = deps_of(request)
    plans = await run_in_threadpool(
        runviews.plan_docs, d["store"], d["settings"].data_dir, who, ref)
    return {"plans": plans}


def _artifact(store, task, cache=None) -> dict:
    """Choose edits first, then a retained final ref, else the gate; never require publishing."""
    row = filestore.get(store, task.id)
    if row is not None and row["sha"]:
        if row["edits"]:
            sha = row["edits"]["sha"]
            return {"sha": sha, "ref": files.artifact_ref(task.id, sha),
                    "source_ref": files.edits_ref(task.id)}
        final_ref = files.final_ref(task.id)
        has_final = cache is not None and files._has(cache, final_ref)
        source_ref = final_ref if task.status == "done" or has_final else files.gate_ref(task.id)
        return {"sha": row["sha"], "ref": files.artifact_ref(task.id, row["sha"]),
                "source_ref": source_ref}
    res = task.result if isinstance(task.result, dict) else {}
    if task.status == "done" and isinstance(res.get("sha"), str) and res["sha"]:
        sha = res["sha"]
        return {"sha": sha, "ref": files.artifact_ref(task.id, sha),
                "source_ref": files.final_ref(task.id)}
    raise NotFound("files not ready")


def _base(cache, task, sha: str) -> str:
    return files.artifact_merge_base(cache, task.id, task.base, sha) or task.base


def _restore_artifact(cache, task, art: dict, store=None) -> None:
    if not art["ref"]:
        return
    current = files._git(cache, ["rev-parse", "--verify", "-q", f"{art['ref']}^{{commit}}"],
                         check=False)
    if current.returncode == 0:
        if current.stdout.strip() != art["sha"]:
            raise NotFound("files not ready")
        return
    source_ref = art.get("source_ref")
    if source_ref:
        with cache.lock():
            def restore():
                if store is not None and not store.query("SELECT 1 FROM tasks WHERE id=?", (task.id,)):
                    raise NotFound("not found")
                resolved = files._git(
                    cache, ["rev-parse", "--verify", "-q", f"{source_ref}^{{commit}}"], check=False)
                if resolved.returncode == 0 and resolved.stdout.strip() == art["sha"]:
                    files._git(cache, ["update-ref", art["ref"], art["sha"]])
                    return
            if store is not None and hasattr(store, "_lock"):
                with store._lock:
                    restore()
            else:
                restore()
            current = files._git(cache, ["rev-parse", "--verify", "-q", f"{art['ref']}^{{commit}}"],
                                 check=False)
            if current.returncode == 0 and current.stdout.strip() == art["sha"]:
                return
    raise NotFound("files not ready")


def _artifact_files(cache, task, art: dict, store=None) -> list[dict]:
    with cache.pin():
        _restore_artifact(cache, task, art, store)
        with cache.lock():
            if store is not None and not store.query("SELECT 1 FROM tasks WHERE id=?", (task.id,)):
                raise NotFound("not found")
            sha = art["sha"]
            out = files._git(cache, ["diff", "--numstat", "-z", _base(cache, task, sha), sha],
                             check=False).stdout
    return _numstat_rows(out)


def _artifact_diff(cache, task, art: dict, path: str, store=None):
    with cache.pin():
        _restore_artifact(cache, task, art, store)
        with cache.lock():
            if store is not None and not store.query("SELECT 1 FROM tasks WHERE id=?", (task.id,)):
                raise NotFound("not found")
            sha = art["sha"]
            return files._git(cache, ["diff", _base(cache, task, sha), sha, "--", path], check=False)


def _numstat_rows(out: str) -> list[dict]:
    """Parse `git diff --numstat -z`, including paths with tabs/newlines and renames."""
    fields = out.split("\0")
    result = []
    i = 0
    while i < len(fields) and fields[i]:
        stats = fields[i].split("\t", 2)
        i += 1
        if len(stats) != 3:
            continue
        added, removed, path = stats
        if not path:  # With -z a renamed path is represented by two following NUL fields.
            if i + 1 >= len(fields):
                break
            i += 1
            path = fields[i]
            i += 1
        result.append({"path": path, "added": int(added) if added.isdigit() else 0,
                       "removed": int(removed) if removed.isdigit() else 0})
    return result


@router.get("/runs/{ref:path}/files")
@mapped
async def run_files(request: Request, ref: str):
    who = need_session(request)
    d = deps_of(request)
    task = runs.get_run(d["store"], who, ref, need="view")
    cache = repocache.cache_for(d["settings"].data_dir, task.ws, task.repo)
    art = await run_in_threadpool(_artifact, d["store"], task, cache)
    return await run_in_threadpool(_artifact_files, cache, task, art, d["store"])


@router.get("/runs/{ref:path}/diff")
@mapped
async def run_diff(request: Request, ref: str, path: str = ""):
    who = need_session(request)
    d = deps_of(request)
    task = runs.get_run(d["store"], who, ref, need="view")
    cache = repocache.cache_for(d["settings"].data_dir, task.ws, task.repo)
    if not path or path.startswith("-"):
        raise NotFound("path")
    art = await run_in_threadpool(_artifact, d["store"], task, cache)
    p = await run_in_threadpool(_artifact_diff, cache, task, art, path, d["store"])
    if p.returncode != 0 or not p.stdout:
        raise NotFound("path")
    return Response(p.stdout, media_type="text/plain")


@router.get("/runs/{ref:path}/bundle")
@mapped
async def run_bundle(request: Request, ref: str):
    who = need_session(request)
    d = deps_of(request)
    task = runs.get_run(d["store"], who, ref, need="view")
    cache = repocache.cache_for(d["settings"].data_dir, task.ws, task.repo)
    art = await run_in_threadpool(_artifact, d["store"], task, cache)
    out = await run_in_threadpool(
        _make_bundle, cache, task.id,
        bundles.bundle_path(d["settings"].data_dir, task.id, art["sha"]),
        art["ref"], d["store"], art["sha"], art.get("source_ref"))
    try:
        handle = await run_in_threadpool(open, out, "rb")
    except FileNotFoundError:
        raise NotFound("files not ready") from None
    return StreamingResponse(iter(lambda: handle.read(64 * 1024), b""),
                             media_type="application/octet-stream",
                             headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(task.name + '.bundle', safe='')}"},
                             background=BackgroundTask(handle.close))


@router.post("/runs/{ref:path}/give")
@mapped
async def run_give(request: Request, ref: str):
    who = need_session(request)
    d = deps_of(request)
    store = d["store"]
    task = runs.get_run(store, who, ref, need="owner")
    to = _s(await _body(request), "to").lower()
    target = members.member_by_handle(store, who.workspace, to) if to else None
    if not to or (target and target["id"] == task.owner):
        raise ApiError(400, "pick another member")
    if not target or target["locked"]:
        raise ApiError(404, "no such member")
    if not target["email"]:
        raise ApiError(400, "that member has no email")
    new = runs.give(store, d["engine"], who, ref, target["email"])
    return {"ref": f"{target['handle']}/{new.name}"}


@router.post("/runs/{ref:path}/respond", status_code=202)
@mapped
async def run_respond(request: Request, ref: str):
    who = need_session(request)
    d = deps_of(request)
    task = runs.get_run(d["store"], who, ref, need="edit")
    answer = _s(await _body(request), "answer")
    if not answer:
        raise ApiError(400, "answer required")
    await run_in_threadpool(d["engine"].respond, who.workspace, task.id, answer)
    return {}


@router.post("/runs/{ref:path}/cancel", status_code=202)
@mapped
async def run_cancel(request: Request, ref: str):
    who = need_session(request)
    d = deps_of(request)
    task = runs.get_run(d["store"], who, ref, need="edit")
    if task.status in _ENDED:
        raise ApiError(409, "run has ended")
    await run_in_threadpool(d["engine"].cancel, who.workspace, task.id)
    return {}


@router.post("/runs/{ref:path}/nudge", status_code=202)
@mapped
async def run_nudge(request: Request, ref: str):
    who = need_session(request)
    d = deps_of(request)
    status, out = stream.nudge(d["engine"], d["store"], who, ref, _s(await _body(request), "text"))
    return JSONResponse(out, status_code=status, headers={"Cache-Control": "no-store"})


def _shares_get(store, who, ref: str) -> list[dict]:
    return runs.shares_of(store, runs.get_run(store, who, ref, need="owner").id)


def _share_put(store, who, ref: str, handle: str, level: str) -> list[dict]:
    runs.share(store, who, ref, handle, level)
    return runs.shares_of(store, runs.get_run(store, who, ref, need="owner").id)


@router.get("/runs/{ref:path}/shares")
@mapped
async def shares_get(request: Request, ref: str):
    who = need_session(request)
    store = deps_of(request)["store"]
    return await run_in_threadpool(_shares_get, store, who, ref)


@router.put("/runs/{ref:path}/shares/{handle}")
@mapped
async def share_put(request: Request, ref: str, handle: str):
    who = need_session(request)
    store = deps_of(request)["store"]
    level = _s(await _body(request), "level")
    return await run_in_threadpool(_share_put, store, who, ref, handle, level)


@router.delete("/runs/{ref:path}/shares/{handle}")
@mapped
async def share_delete(request: Request, ref: str, handle: str):
    await run_in_threadpool(runs.unshare, deps_of(request)["store"], need_session(request), ref, handle)
    return {}


def _detail(store, who, ref: str, settings) -> dict:
    """The run for the page; `has_files` (not on /api) tells it whether asking for the file list makes sense."""
    out = runviews.view_run(store, who, ref, settings)
    if out.get("access") != "none":
        try:
            _artifact(store, runs.get_run(store, who, out["id"], need="view"))
            out["has_files"] = True
        except NotFound:
            out["has_files"] = False
    return out


@router.get("/runs/{ref:path}")
@mapped
async def run_get(request: Request, ref: str):
    d = deps_of(request)
    return await run_in_threadpool(_detail, d["store"], need_session(request), ref, d["settings"])


@router.delete("/runs/{ref:path}")
@mapped
async def run_delete(request: Request, ref: str):
    who = need_session(request)
    d = deps_of(request)
    await run_in_threadpool(runviews.delete_run, d["store"], who, ref, d["settings"].data_dir)
    return {}
