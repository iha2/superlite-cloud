"""Live event stream (SSE) and nudge routes for a run."""

from __future__ import annotations

import json
import time
from typing import AsyncIterator, Callable, Iterator

import anyio
from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .engine import phase_of
from .errors import BadTransition, Conflict, NotFound


def _get_run(store, who, ref, need="owner"):
    from . import runs

    return runs.get_run(store, who, ref, need=need)


def _seen(store, who, task) -> None:
    from . import runs

    runs.mark_seen_run(store, who.member, task.id)


TERMINAL = ("done", "failed", "cancelled")


def sse_lines(engine, task_id: str, after: int, alive: Callable[[], bool],
              sleep: Callable[[float], None] | None, keepalive_s: float = 15.0,
              clock: Callable[[], float] = time.monotonic,
              run: str | None = None,
              finished: Callable[[], bool] | None = None,
              transform: Callable[[dict], dict] | None = None,
              stamp: bool = False,
              name_of: Callable[[str], str | None] | None = None) -> Iterator[str | None]:
    """Yield SSE frames for events after `after` until alive() is False, or until the run is
    terminal (done, failed, cancelled) and its remaining events are flushed.

    `stamp` (cookie streams only) adds the event's stored time as "at"; data that has one keeps it.
    `name_of` (cookie streams only) turns the member id a `reopened` event stores in `by` into a handle."""
    last = after
    quiet_since = clock()
    ending = False
    while alive():
        term = ending or (finished is not None and finished())  # read before the fetch
        fresh = [e for e in engine.events(task_id, after=last) if e["id"] > last]
        if term and not fresh:
            return
        if fresh:
            for e in fresh:
                if e["kind"] == "status":
                    # Only a terminal status that is still the latest ends the stream: a reopen
                    # moves the run on to queued after its old done or failed.
                    ending = (e.get("data") or {}).get("to") in TERMINAL
                data = dict(e.get("data") or {})
                if transform is not None:
                    data = transform(data)
                if run is not None:
                    data = {"run": run, **data}
                if name_of is not None and e["kind"] == "reopened" and isinstance(data.get("by"), str):
                    data["by"] = name_of(data["by"])
                if stamp:
                    data.setdefault("at", e.get("at"))
                last = e["id"]
                yield f"id: {e['id']}\nevent: {e['kind']}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"
            quiet_since = clock()
        elif clock() - quiet_since >= keepalive_s:
            yield ": keep-alive\n\n"
            quiet_since = clock()
        if not alive():
            return
        if not ending:
            if sleep is None:
                yield None
            else:
                sleep(1.0)


async def _async_lines(lines, alive) -> AsyncIterator[str]:
    """Run one finite generator step at a time; never hold a worker while idle."""
    end = object()

    def step():
        frame = next(lines, end)
        if frame is not end and frame is not None and not alive():
            return end
        return frame

    try:
        while True:
            frame = await anyio.to_thread.run_sync(step)
            if frame is end:
                return
            if frame is None:
                await anyio.sleep(1.0)
            else:
                yield frame
    finally:
        close = getattr(lines, "close", None)
        if close is not None:
            close()


def async_sse_lines(engine, task_id: str, after: int, alive: Callable[[], bool],
                    keepalive_s: float = 15.0, clock: Callable[[], float] = time.monotonic,
                    run: str | None = None,
                    finished: Callable[[], bool] | None = None,
                    transform: Callable[[dict], dict] | None = None,
                    stamp: bool = False,
                    name_of: Callable[[str], str | None] | None = None) -> AsyncIterator[str]:
    lines = sse_lines(engine, task_id, after, alive, None, keepalive_s=keepalive_s,
                      clock=clock, run=run, finished=finished, transform=transform,
                      stamp=stamp, name_of=name_of)
    return _async_lines(lines, alive)


def _nf() -> JSONResponse:
    return JSONResponse({"error": "not found"}, status_code=404)


def _member_ok(store, member: str) -> bool:
    rows = store.query(
        "SELECT m.locked, m.removed FROM members m WHERE m.id=? AND "
        "NOT EXISTS (SELECT 1 FROM workspaces w WHERE w.id=m.workspace AND w.deleted_at IS NOT NULL)", (member,))
    # a locked or removed member's open stream closes, and so does one whose workspace was soft-deleted
    return bool(rows) and not rows[0]["locked"] and not rows[0]["removed"]


def _current_who(store, who):
    from .auth import Principal

    rows = store.query(
        "SELECT m.workspace, m.role, m.locked, m.removed FROM members m WHERE m.id=? AND "
        "NOT EXISTS (SELECT 1 FROM workspaces w WHERE w.id=m.workspace AND w.deleted_at IS NOT NULL)",
        (who.member,))
    if not rows or rows[0]["locked"] or rows[0]["removed"] or rows[0]["workspace"] != who.workspace:
        return None
    role = "admin" if who.role == rows[0]["role"] == "admin" else "member"
    return Principal(who.workspace, role, who.member, getattr(who, "handle", ""))


def run_stream(engine, store, who, ref: str, after: int, session_ok=None, stamp: bool = False):
    """SSE response for one run the caller may view (404 JSON if not). Closes when access is lost.

    `session_ok`, for a cookie stream: a no-argument check that the web session it was opened with still
    exists, so signing out or a password change elsewhere closes it. Bearer streams pass None.
    `stamp` as in sse_lines: bearer frames stay as they are.
    """
    try:
        task = _get_run(store, who, ref, need="view")
    except NotFound:
        return _nf()
    _seen(store, who, task)
    tid = task.id  # pin: a later rename or give must not retarget the access and alive checks

    def alive() -> bool:
        current = _current_who(store, who)
        if current is None or (session_ok is not None and not session_ok()):
            return False
        try:
            _get_run(store, current, tid, need="view")
            return True
        except NotFound:
            return False

    def finished() -> bool:
        try:
            return getattr(_get_run(store, who, tid, need="view"), "status", None) in TERMINAL
        except NotFound:
            return True

    # view means full detail and live feed: a sharee gets the same frames as the owner, unmasked
    gen = async_sse_lines(engine, tid, after, alive, run=task.name, finished=finished, stamp=stamp,
                          name_of=handles_of(store) if stamp else None)
    return StreamingResponse(gen, media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


def _handle(store, member: str | None, cache: dict) -> str | None:
    if member is None:
        return None
    if member not in cache:
        rows = store.query("SELECT handle FROM members WHERE id=?", (member,))
        cache[member] = rows[0]["handle"] if rows else member
    return cache[member]


def handles_of(store) -> Callable[[str], str | None]:
    """A cached member id to handle lookup; anything that is no member id ("server") stays as it is."""
    cache: dict = {}
    return lambda member: _handle(store, member, cache)


def _workspace_lines(store, who, after: int, alive, sleep, keepalive_s: float = 15.0,
                     clock=time.monotonic) -> Iterator[str | None]:
    last, quiet, handles = after, clock(), {}
    while alive():
        rows = store.query(
            "SELECT e.id, e.data, t.id AS tid, t.name, t.owner, t.started_by, t.status, t.waiting_on, t.updated, "
            "t.phase, t.needs_you FROM events e JOIN tasks t ON t.id=e.task "
            "WHERE e.kind='status' AND t.workspace=? AND e.id>? ORDER BY e.id", (who.workspace, last))
        for r in rows:
            try:
                event = json.loads(r["data"] or "{}") or {}
            except ValueError:
                event = {}
            to = event.get("to")
            # the event's own phase, else the row's while the row is still in that status
            phase = event.get("phase") or (r["phase"] if r["status"] == to else None)
            last = r["id"]
            on = None
            if r["status"] == "waiting":  # detail needs view, like runviews.visible_runs
                try:
                    _get_run(store, who, r["tid"], need="view")
                    on = r["waiting_on"]
                except NotFound:
                    pass
            owner = _handle(store, r["owner"], handles)
            data = {"run": r["name"], "ref": f"{owner}/{r['name']}", "owner_handle": owner,
                    "started_by": _handle(store, r["started_by"] or r["owner"], handles), "to": to,
                    "status": to, "phase": phase_of({"status": to, "phase": phase}), "needs_you": r["needs_you"] or 0,
                    "waiting_on": on, "updated": r["updated"]}
            yield f"id: {r['id']}\nevent: status\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"
        if rows:
            quiet = clock()
        elif clock() - quiet >= keepalive_s:
            yield ": keep-alive\n\n"
            quiet = clock()
        if not alive():
            return
        if sleep is None:
            yield None
        else:
            sleep(1.0)


def latest_event_id(store) -> int:
    """The event id a workspace stream with no `after` resumes after (list, then stream from here)."""
    return store.query("SELECT COALESCE(MAX(id), 0) AS id FROM events")[0]["id"]


def workspace_stream(engine, store, who, after: int | None, session_ok=None):
    """SSE of status changes for every run in the caller's workspace; never closes by itself.

    `session_ok` as in run_stream: a cookie stream closes once its web session is gone.
    """
    if after is None:
        after = latest_event_id(store)

    def alive() -> bool:
        return _current_who(store, who) is not None and (session_ok is None or bool(session_ok()))

    gen = _async_lines(_workspace_lines(store, who, after, alive, None), alive)
    return StreamingResponse(gen, media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


def nudge(engine, store, who, ref: str, text: str) -> tuple[int, dict]:
    """Queue a nudge for a run the caller may edit, or reopen it if done or failed:
    (202, body), or (400|404|409, {"error": ...}). Cancelled runs are final."""
    try:
        task = _get_run(store, who, ref, need="edit")
    except NotFound:
        return 404, {"error": "not found"}
    text = str(text or "").strip()
    if not text:
        return 400, {"error": "text required"}
    status = getattr(task, "status", None)
    if status == "cancelled":
        return 409, {"error": f"{task.name} was cancelled; cancelled runs are final"}
    if status in ("done", "failed"):
        try:
            engine.reopen(task.id, who.member, text)
        except NotFound:
            return 404, {"error": "not found"}
        except Conflict as e:
            return 409, {"error": str(e)}
        except BadTransition:  # the status moved under us (another reopen, a cancel)
            return 409, {"error": f"{task.name} is live again; refresh and retry"}
        _seen(store, who, task)
        return 202, {"id": None, "status": "reopened"}
    _seen(store, who, task)
    return 202, {"id": engine.add_nudge(task.id, who.member, text), "status": "queued"}


def make_router(store, engine, whoami: Callable) -> APIRouter:
    router = APIRouter()

    @router.get("/api/runs/{ref:path}/events")
    def events(ref: str, request: Request, after: int = 0):
        hdr = request.headers.get("last-event-id", "")
        if hdr.isdigit():
            after = int(hdr)
        return run_stream(engine, store, whoami(), ref, after)

    @router.post("/api/runs/{ref:path}/nudge", status_code=202)
    def nudge_route(ref: str, body: dict = Body(...)):
        status, out = nudge(engine, store, whoami(), ref, body.get("text", ""))
        return out if status == 202 else JSONResponse(out, status_code=status)

    return router
