"""Run routes of the cookie JSON API: list, detail, create, respond, cancel, nudge, shares, files, SSE."""
from __future__ import annotations

import functools
import fcntl
import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from slcloud import files, filestore, members, repocache, runs, runviews, stream
from slcloud.errors import BadTransition, Forbidden, NotFound, Rejected

from .common import ApiError, deps_of, need_session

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
            raise ApiError(400, str(e) or "bad request") from None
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
    return runviews.team_runs(deps_of(request)["store"], who, scope)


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
    row = store.query("SELECT email FROM members WHERE id=?", (who.member,))
    if not (row and row[0]["email"]):
        raise ApiError(400, "add your email in Settings first")
    t = d["engine"].submit(who.workspace, repo, prompt, _s(b, "agent") or "claude", _s(b, "base") or "HEAD",
                           owner=who.member, name=_s(b, "name") or None,
                           orchestrator="ai" if b.get("orchestrator") == "ai" else "human")
    return {"ref": t.id}


@router.get("/events")
async def events(request: Request, after: int | None = None):
    who = need_session(request)
    d = deps_of(request)
    hdr = request.headers.get("last-event-id", "")
    return stream.workspace_stream(d["engine"], d["store"], who, int(hdr) if hdr.isdigit() else after)


@router.get("/run-events")
async def run_events(request: Request, ref: str = "", after: int = 0):
    who = need_session(request)
    d = deps_of(request)
    hdr = request.headers.get("last-event-id", "")
    return stream.run_stream(d["engine"], d["store"], who, ref, int(hdr) if hdr.isdigit() else after)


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
    p = files._git(cache, ["merge-base", sha, task.base], check=False)
    if p.returncode == 0 and p.stdout.strip():
        return p.stdout.strip()
    base_ref = files.artifact_base_ref(task.id)
    p = files._git(cache, ["merge-base", sha, base_ref], check=False)
    return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else task.base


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
    if (os.path.basename(task.id) != task.id or task.id in ("", ".", "..")
            or not re.fullmatch(r"[0-9a-f]{40,64}", art["sha"])):
        raise NotFound("files not ready")
    out = await run_in_threadpool(
        _make_bundle, cache, task.id,
        os.path.join(d["settings"].data_dir, "bundles", f"{task.id}.{art['sha']}.bundle"),
        art["ref"], d["store"], art["sha"], art.get("source_ref"))
    try:
        handle = await run_in_threadpool(open, out, "rb")
    except FileNotFoundError:
        raise NotFound("files not ready") from None
    return StreamingResponse(iter(lambda: handle.read(64 * 1024), b""),
                             media_type="application/octet-stream",
                             headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(task.name + '.bundle', safe='')}"},
                             background=BackgroundTask(handle.close))


def _reusable_bundle(cache, path: str, task_id: str, sha: str) -> bool:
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
        return (heads.returncode == 0 and len(parts) == 2 and parts[0] == sha
                and re.fullmatch(rf"refs/bundle-build/{re.escape(task_id)}/[0-9a-f]{{32}}", parts[1]) is not None)
    except OSError:
        return False


@contextmanager
def _bundle_lock(cache, task_id, store):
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


def _make_bundle(cache, task_id: str, out: str, ref: str, store=None, sha: str | None = None,
                 source_ref: str | None = None) -> str:
    """Create outside the cache lock, then publish only if deletion has not won the race."""
    bundle_dir = os.path.dirname(out)
    os.makedirs(bundle_dir, exist_ok=True)
    temp_ref = f"refs/bundle-build/{task_id}/{uuid.uuid4().hex}"
    with cache.pin(), _bundle_lock(cache, task_id, store):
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
                if _reusable_bundle(cache, out, task_id, captured_sha):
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
                files.make_bundle(cache, task_id, tmp, temp_ref)
                with cache.lock():
                    if store is not None and hasattr(store, "_lock"):
                        with store._lock:
                            if not store.query("SELECT 1 FROM tasks WHERE id=?", (task_id,)):
                                raise NotFound("not found")
                            os.replace(tmp, out)
                    else:
                        os.replace(tmp, out)
                    pattern = re.compile(rf"{re.escape(task_id)}\.[0-9a-f]{{8,64}}\.bundle\Z")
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
    d["engine"].respond(who.workspace, task.id, answer)
    return {}


@router.post("/runs/{ref:path}/cancel", status_code=202)
@mapped
async def run_cancel(request: Request, ref: str):
    who = need_session(request)
    d = deps_of(request)
    task = runs.get_run(d["store"], who, ref, need="edit")
    if task.status in _ENDED:
        raise ApiError(409, "run has ended")
    d["engine"].cancel(who.workspace, task.id)
    return {}


@router.post("/runs/{ref:path}/nudge", status_code=202)
@mapped
async def run_nudge(request: Request, ref: str):
    who = need_session(request)
    d = deps_of(request)
    status, out = stream.nudge(d["engine"], d["store"], who, ref, _s(await _body(request), "text"))
    return JSONResponse(out, status_code=status, headers={"Cache-Control": "no-store"})


@router.get("/runs/{ref:path}/shares")
@mapped
async def shares_get(request: Request, ref: str):
    who = need_session(request)
    store = deps_of(request)["store"]
    task = runs.get_run(store, who, ref, need="owner")
    return runs.shares_of(store, task.id)


@router.put("/runs/{ref:path}/shares/{handle}")
@mapped
async def share_put(request: Request, ref: str, handle: str):
    who = need_session(request)
    store = deps_of(request)["store"]
    runs.share(store, who, ref, handle, _s(await _body(request), "level"))
    return runs.shares_of(store, runs.get_run(store, who, ref, need="owner").id)


@router.delete("/runs/{ref:path}/shares/{handle}")
@mapped
async def share_delete(request: Request, ref: str, handle: str):
    runs.unshare(deps_of(request)["store"], need_session(request), ref, handle)
    return {}


@router.get("/runs/{ref:path}")
@mapped
async def run_get(request: Request, ref: str):
    return runviews.view_run(deps_of(request)["store"], need_session(request), ref)


@router.delete("/runs/{ref:path}")
@mapped
async def run_delete(request: Request, ref: str):
    who = need_session(request)
    d = deps_of(request)
    await run_in_threadpool(runviews.delete_run, d["store"], who, ref, d["settings"].data_dir)
    return {}
