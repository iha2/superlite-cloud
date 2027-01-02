"""Operator routes of the cookie JSON API: workspaces, operators, factory tokens and model prices.

Every route needs an operator session (401 with none, 403 for admins and members), except GET
/agent-tokens, which any signed-in user may read without the token details. The domain modules
(operator, keys, metrics) write the audit rows for what they change; this module audits the rest."""
from __future__ import annotations

import functools
import importlib
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from slcloud import accounts, adapters, errors, members, runs as runsmod, runviews, setup, stream
from slcloud.auth import Principal
from slcloud.repos import display_url
from slcloud.errors import BadRequest, BadTransition, Conflict, Forbidden, NotFound, Rejected

from .account import invite_email
from .common import ApiError, deps_of, need_session, session_check

router = APIRouter()


def _mod(name: str):
    """The domain module, imported on first use (tests swap this for fakes)."""
    return importlib.import_module(f"slcloud.{name}")


def mapped(fn):
    """Domain errors to API statuses: 404 unknown, 400 bad input, 409 conflict, 403 role."""
    @functools.wraps(fn)
    async def inner(*a, **kw):
        try:
            return await fn(*a, **kw)
        except ApiError:
            raise
        except NotFound:
            raise ApiError(404, "not found") from None
        except Forbidden as e:
            raise ApiError(403, str(e) or "forbidden") from None
        except (Conflict, BadTransition) as e:
            raise ApiError(409, str(e) or "conflict") from None
        except (ValueError, Rejected, BadRequest) as e:
            raise ApiError(400, str(e) or "bad request") from None
    return inner


def need_operator(request: Request):
    who = need_session(request)
    if not _mod("operator").is_operator(deps_of(request)["store"], who.member):
        raise ApiError(403, "forbidden")
    return who


async def _body(request: Request) -> dict:
    try:
        b = await request.json()
    except ValueError:
        return {}
    return b if isinstance(b, dict) else {}


def _s(b: dict, key: str) -> str:
    v = b.get(key)
    return v.strip() if isinstance(v, str) else ""


def _audit(store, actor: str, ws: str | None, action: str, target: str) -> None:
    store.exec("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
               (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), actor, ws, action, target, ""))


def _ws(store, wid: str) -> dict:
    """The workspace with this id. Operator routes address workspaces by id only: names repeat and may hold `/`."""
    rows = store.query("SELECT * FROM workspaces WHERE id=?", (wid,))
    if not rows:
        raise ApiError(404, "not found")
    return rows[0]


def _member(store, ws: dict, member_id: str) -> dict:
    rows = store.query("SELECT id, workspace, role FROM members WHERE id=?", (member_id,))
    if not rows or rows[0]["workspace"] != ws["id"]:
        raise ApiError(404, "not found")
    return rows[0]


# -- workspaces
@router.get("/operator/workspaces")
@mapped
async def workspaces(request: Request):
    need_operator(request)
    store = deps_of(request)["store"]
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=30)
    out = []
    for w in _mod("operator").list_workspaces(store):
        row = store.query("SELECT created FROM workspaces WHERE id=?", (w["id"],))
        wid = w["id"]
        admins = [m["handle"] for m in store.query(
            "SELECT handle FROM members WHERE workspace=? AND role='admin' AND COALESCE(removed,0)=0 ORDER BY handle",
            (wid,))]
        live = store.query("SELECT COUNT(*) n FROM tasks WHERE workspace=? AND status NOT IN "
                           "('done','failed','cancelled')", (wid,))[0]["n"]
        runs_30d = store.query(
            "SELECT COUNT(*) n FROM tasks WHERE workspace=? AND julianday(created) BETWEEN julianday(?) AND julianday(?)",
            (wid, cutoff.isoformat(), now.isoformat()))[0]["n"]
        out.append({**w, "admins": admins, "live_runs": live, "runs_30d": runs_30d,
                    "created": row[0]["created"] if row else ""})
    return out


def _admin_handle(store, email: str) -> str:
    """A valid, free handle from the email's local part: jane.doe -> jane-doe, then jane-doe-2 if taken."""
    base = re.sub(r"[^a-z0-9-]+", "-", email.split("@")[0].lower()).strip("-") or "admin"
    for n in range(1, 1000):
        handle = base if n == 1 else f"{base}-{n}"
        if not members.handle_taken(store, handle):
            return members.check_handle(handle)
    raise ApiError(409, "no free handle for that email")


@router.post("/operator/workspaces")
@mapped
async def workspace_create(request: Request):
    who = need_operator(request)
    store = deps_of(request)["store"]
    b = await _body(request)
    name, email = _s(b, "name"), _s(b, "admin_email").lower()
    if not name or "@" not in email:
        raise ApiError(400, "a name and an admin email are required")
    from slcloud import auth
    with store._lock:  # workspace, admin and invite land together or not at all
        _mod("operator").check_new_workspace_name(store, name)  # no `/`, no duplicate
        handle = _admin_handle(store, email)  # before any write
        wid = mid = None
        try:
            wid = auth.create_workspace(store, name)
            mid = members.create_member(store, wid, handle, email, "admin")
            code = accounts.create_invite(store, mid, time.time())
        except BaseException:
            if mid:
                store.exec("DELETE FROM invites WHERE member=?", (mid,))
                store.exec("DELETE FROM members WHERE id=?", (mid,))
            if wid:
                store.exec("DELETE FROM workspaces WHERE id=?", (wid,))
            raise
        _audit(store, who.member, wid, "workspace.create", name)
    return {"invite_url": f"/register?code={code}"}


@router.get("/operator/workspaces/{wid}")
@mapped
async def workspace_detail(request: Request, wid: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, wid)
    ppl = members.admin_list(store, ws["id"])
    ops = [r for r in store.query("SELECT * FROM tasks WHERE workspace=? ORDER BY created DESC LIMIT 50", (ws["id"],))]
    handles = {m["id"]: m["handle"] for m in ppl}
    as_op = _as_operator(who, ws)
    questions = runviews.open_questions(store, ws["id"])
    runs = [runviews._summary(store, as_op, r, handles, questions=questions) for r in ops]
    audit = store.query("SELECT at, actor, action, target FROM audit WHERE workspace=? ORDER BY id DESC LIMIT 50",
                        (ws["id"],))
    _name_audit(store, audit)
    return {"id": ws["id"], "name": ws["name"],
            "members": [{k: m[k] for k in ("id", "handle", "email", "role")}
                        | {"locked": bool(m["locked"]), "removed": bool(m["removed"])} for m in ppl],
            "runs": runs, "audit": audit,
            "deleted_at": ws.get("deleted_at"), "purge_at": ws.get("purge_at")}


def _name_audit(store, rows: list[dict]) -> None:
    """Add actor_name and target_name: a member's handle, a run's name or a webhook's host, else the id
    (a repo URL target loses its credentials).

    Members of any workspace: an actor may be the operator. A webhook shows its host only, never the URL."""
    ids = list({r[k] for r in rows for k in ("actor", "target") if r[k]})
    marks = ",".join("?" * len(ids))

    def pairs(table: str, col: str) -> dict:
        if not ids:
            return {}
        return {r["id"]: r[col] for r in store.query(f"SELECT id, {col} FROM {table} WHERE id IN ({marks})", ids)}

    names = {**pairs("members", "handle"), **pairs("tasks", "name")}
    for hook, url in pairs("webhooks", "url").items():
        try:
            names[hook] = urlsplit(url).hostname or hook
        except ValueError:
            pass
    for r in rows:
        r["actor_name"] = names.get(r["actor"], r["actor"])
        r["target_name"] = names.get(r["target"], display_url(r["target"]))


def _as_operator(who: Principal, ws: dict) -> Principal:
    """The operator acting inside `ws`: owner-level on its runs (as an admin there), still themself as member.

    Only built after need_operator, so the run helpers resolve refs in the target workspace."""
    return Principal(workspace=ws["id"], role="admin", member=who.member, handle=who.handle)


# -- runs of any workspace: /web/api/operator/workspaces/{wid}/runs/{handle}/{run}[/action]
def _op_run(request: Request, wid: str) -> tuple[dict, Principal, Principal]:
    who = need_operator(request)
    ws = _ws(deps_of(request)["store"], wid)
    return ws, who, _as_operator(who, ws)


@router.get("/operator/workspaces/{wid}/run-events")
async def op_run_events(request: Request, wid: str, ref: str = "", after: int = 0):
    ws, who, as_op = _op_run(request, wid)
    d = deps_of(request)
    store, engine = d["store"], d["engine"]
    hdr = request.headers.get("last-event-id", "")
    after = int(hdr) if hdr.isdigit() else after
    try:
        task = runsmod.get_run(store, as_op, ref, need="view")
    except NotFound:
        return JSONResponse({"error": "not found"}, status_code=404)
    tid = task.id
    op = _mod("operator")
    session_ok = session_check(store, d.get("settings"), request, who)

    def alive() -> bool:  # closes when the operator loses the role, can no longer sign in, or its session ends
        return stream._member_ok(store, who.member) and op.is_operator(store, who.member) and session_ok() and bool(
            store.query("SELECT 1 FROM tasks WHERE id=? AND workspace=?", (tid, ws["id"])))

    def finished() -> bool:
        rows = store.query("SELECT status FROM tasks WHERE id=?", (tid,))
        return not rows or rows[0]["status"] in stream.TERMINAL

    gen = stream.async_sse_lines(engine, tid, after, alive, run=task.name, finished=finished, stamp=True,
                                 name_of=stream.handles_of(store))
    return StreamingResponse(gen, media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


@router.get("/operator/workspaces/{wid}/runs/{ref:path}/plan")
@mapped
async def op_run_plan(request: Request, wid: str, ref: str):
    _, _, as_op = _op_run(request, wid)
    d = deps_of(request)
    plans = await run_in_threadpool(runviews.plan_docs, d["store"], d["settings"].data_dir, as_op, ref)
    return {"plans": plans}


@router.post("/operator/workspaces/{wid}/runs/{ref:path}/cancel", status_code=202)
@mapped
async def op_run_cancel(request: Request, wid: str, ref: str):
    ws, who, as_op = _op_run(request, wid)
    d = deps_of(request)
    task = runsmod.get_run(d["store"], as_op, ref, need="edit")
    if task.status in stream.TERMINAL:
        raise ApiError(409, "run has ended")
    await run_in_threadpool(d["engine"].cancel, ws["id"], task.id)
    _audit(d["store"], who.member, ws["id"], "run.cancel", task.id)
    return {}


@router.post("/operator/workspaces/{wid}/runs/{ref:path}/respond", status_code=202)
@mapped
async def op_run_respond(request: Request, wid: str, ref: str):
    ws, who, as_op = _op_run(request, wid)
    d = deps_of(request)
    task = runsmod.get_run(d["store"], as_op, ref, need="edit")
    answer = _s(await _body(request), "answer")
    if not answer:
        raise ApiError(400, "answer required")
    await run_in_threadpool(d["engine"].respond, ws["id"], task.id, answer)
    _audit(d["store"], who.member, ws["id"], "run.respond", task.id)
    return {}


@router.post("/operator/workspaces/{wid}/runs/{ref:path}/nudge", status_code=202)
@mapped
async def op_run_nudge(request: Request, wid: str, ref: str):
    ws, who, as_op = _op_run(request, wid)
    d = deps_of(request)
    status, out = stream.nudge(d["engine"], d["store"], as_op, ref, _s(await _body(request), "text"))
    if status == 202:
        _audit(d["store"], who.member, ws["id"], "run.reopen" if out.get("status") == "reopened" else "run.nudge", ref)
    return JSONResponse(out, status_code=status, headers={"Cache-Control": "no-store"})


@router.get("/operator/workspaces/{wid}/runs/{ref:path}")
@mapped
async def op_run_get(request: Request, wid: str, ref: str):
    _, _, as_op = _op_run(request, wid)
    return runviews.view_run(deps_of(request)["store"], as_op, ref, deps_of(request)["settings"])


@router.delete("/operator/workspaces/{wid}/runs/{ref:path}")
@mapped
async def op_run_delete(request: Request, wid: str, ref: str):
    _, _, as_op = _op_run(request, wid)
    d = deps_of(request)
    await run_in_threadpool(runviews.delete_run, d["store"], as_op, ref, d["settings"].data_dir)
    return {}


@router.delete("/operator/workspaces/{wid}")
@mapped
async def workspace_delete(request: Request, wid: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, wid)
    if _s(await _body(request), "confirm") != ws["name"]:
        raise ApiError(400, "type the workspace name to confirm")
    return _mod("operator").delete_workspace(store, wid, who.member)


@router.post("/operator/workspaces/{wid}/restore")
@mapped
async def workspace_restore(request: Request, wid: str):
    who = need_operator(request)
    return _mod("operator").undo_delete(deps_of(request)["store"], wid, who.member)


# -- members of any workspace
@router.post("/operator/workspaces/{wid}/members/{mid}/unlock")
@mapped
async def member_unlock(request: Request, wid: str, mid: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, wid)
    _member(store, ws, mid)
    members.unlock(store, mid)
    _audit(store, who.member, ws["id"], "member.unlock", mid)
    return {}


@router.post("/operator/workspaces/{wid}/members/{mid}/lock")
@mapped
async def member_lock(request: Request, wid: str, mid: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, wid)
    _member(store, ws, mid)
    if mid == who.member:
        raise ApiError(409, "you can't lock yourself")
    try:
        members.lock(store, mid, keep_admin=True)
    except PermissionError as e:
        raise ApiError(409, str(e)) from None
    _audit(store, who.member, ws["id"], "member.lock", mid)
    return {}


@router.delete("/operator/workspaces/{wid}/members/{mid}")
@mapped
async def member_remove(request: Request, wid: str, mid: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, wid)
    _member(store, ws, mid)
    try:
        members.remove(store, mid, who.member)
    except PermissionError as e:
        raise ApiError(409, str(e)) from None
    _audit(store, who.member, ws["id"], "member.remove", mid)
    return {}


@router.put("/operator/workspaces/{wid}/members/{mid}/role")
@mapped
async def member_role(request: Request, wid: str, mid: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, wid)
    _member(store, ws, mid)
    role = _s(await _body(request), "role")
    if role not in ("admin", "member"):
        raise ApiError(400, "role must be admin or member")
    try:  # the last-admin check and the write happen under one lock and transaction
        members.set_role(store, mid, role, keep_admin=True)
    except PermissionError as e:
        raise ApiError(409, str(e)) from None
    _audit(store, who.member, ws["id"], f"member.role.{role}", mid)
    return {}


@router.post("/operator/workspaces/{wid}/invites")
@mapped
async def member_invite(request: Request, wid: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, wid)
    body = await _body(request)
    handle = _s(body, "handle").lower()
    email = invite_email(body)  # before any write
    rows = store.query("SELECT id, workspace, removed FROM members WHERE handle=?", (handle,))
    if rows:
        if rows[0]["workspace"] != ws["id"] or rows[0]["removed"]:
            raise ApiError(404, "not found")
        mid = rows[0]["id"]
        if email is not None:
            members.set_email(store, mid, email)  # ValueError -> 400 via @mapped
            _audit(store, who.member, ws["id"], "member.email", mid)  # never the address
    else:
        try:
            mid = members.create_member(store, ws["id"], handle, email, "member")
        except errors.HandleTaken:
            raise ApiError(409, "handle taken") from None
    code = accounts.create_invite(store, mid, time.time())
    _audit(store, who.member, ws["id"], "member.invite", mid)
    return {"url": f"/register?code={code}"}


# -- operators
@router.get("/operator/operators")
@mapped
async def operators(request: Request):
    need_operator(request)
    return [r["handle"] for r in deps_of(request)["store"].query(
        "SELECT m.handle FROM operators o JOIN members m ON m.id=o.member ORDER BY m.handle")]


def _by_handle(store, handle: str) -> str:
    rows = store.query("SELECT id FROM members WHERE handle=?", (handle.lower(),))
    if not rows:
        raise ApiError(404, "not found")
    return rows[0]["id"]


@router.put("/operator/operators/{handle}")
@mapped
async def operator_grant(request: Request, handle: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    _mod("operator").grant(store, _by_handle(store, handle), who.member)
    return {}


@router.delete("/operator/operators/{handle}")
@mapped
async def operator_revoke(request: Request, handle: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    _mod("operator").revoke(store, _by_handle(store, handle), who.member)
    return {}


# -- model prices
@router.get("/operator/prices")
@mapped
async def prices(request: Request):
    need_operator(request)
    return _mod("metrics").list_prices(deps_of(request)["store"])


@router.put("/operator/prices/{model}")
@mapped
async def price_set(request: Request, model: str):
    who = need_operator(request)
    b = await _body(request)
    vals = []
    for k in ("input_per_mtok", "output_per_mtok"):
        v = b.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ApiError(400, f"{k} must be a number")
        vals.append(v)
    store = deps_of(request)["store"]
    out = _mod("metrics").set_price(store, model, vals[0], vals[1], who.member)  # metrics does not audit
    _audit(store, who.member, None, "price.set", out["model"])
    return out


# -- factory tokens: GET/PUT/DELETE /web/api/agent-tokens
def _installed(data_dir: str) -> dict[str, str | None] | None:
    """Read the inventory published by the worker."""
    from slcloud import inventory
    return inventory.read(data_dir)


def _provider_of(agent: str) -> str:
    """The factory-token provider an agent runs on (claude -> anthropic); a provider name maps to itself."""
    try:
        return adapters.get_adapter(agent).provider
    except ValueError:
        from slcloud.vault import PROVIDERS
        if agent in PROVIDERS:
            return agent
        raise ApiError(404, "unknown agent") from None


@router.get("/agent-tokens")
@mapped
async def tokens(request: Request):
    """Every signed-in user sees which agents are installed and ready; only operators see token details."""
    who = need_session(request)
    d = deps_of(request)
    is_op = _mod("operator").is_operator(d["store"], who.member)
    rows = {r["provider"]: r for r in _mod("keys").list_factory_tokens(d["store"], d["vault"])}
    out = []
    data_dir = d["settings"].data_dir
    versions = await run_in_threadpool(_installed, data_dir)
    if versions is None:
        from slcloud import inventory
        await run_in_threadpool(inventory.request, data_dir)
    setters = list({r["set_by"] for r in rows.values() if r.get("set_by")}) if is_op else []
    handles = {}
    if setters:  # members of any workspace
        marks = ",".join("?" * len(setters))
        handles = {m["id"]: m["handle"] for m in
                   d["store"].query(f"SELECT id, handle FROM members WHERE id IN ({marks})", setters)}
    for agent in setup.AGENTS:
        version = versions.get(agent) if versions is not None else None
        row = rows.get(_provider_of(agent))
        installed = version is not None
        hint = ("worker inventory unavailable" if versions is None
                else "not installed in worker sandbox" if not installed
                else "" if row else "no factory token set")
        out.append({"agent": agent, "version": version or None, "installed": installed,
                    "masked": f"••••{row['tail']}" if row and is_op else None,
                    "set_by": row.get("set_by") if row and is_op else None,
                    "set_by_name": handles.get(row.get("set_by"), row.get("set_by")) if row and is_op else None,
                    "tested_at": (row.get("tested_at") or row.get("set_at")) if row and is_op else None,
                    "ready": bool(row) and installed, "hint": hint})
    return out


@router.put("/agent-tokens/{agent}")
@mapped
async def token_set(request: Request, agent: str):
    who = need_operator(request)
    d = deps_of(request)
    provider = _provider_of(agent)
    token = _s(await _body(request), "token")
    if not token:
        raise ApiError(400, "token is required")
    works, message = await run_in_threadpool(_mod("keytest").test_key, provider, token)
    if not works:  # the stored token stays as it was
        message = (message or "").replace(token, "***")
        raise ApiError(400, f"token did not work: {message}" if message else "token did not work")
    _mod("keys").set_factory_token(d["store"], d["vault"], provider, token, who.member)
    return {}


@router.delete("/agent-tokens/{agent}")
@mapped
async def token_remove(request: Request, agent: str):
    who = need_operator(request)
    d = deps_of(request)
    _mod("keys").remove_factory_token(d["store"], d["vault"], _provider_of(agent), who.member)
    return {}
