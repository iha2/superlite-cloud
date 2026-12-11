"""Operator routes of the cookie JSON API: workspaces, operators, factory tokens and model prices.

Every route needs an operator session: 401 with none, 403 for admins and members. The domain modules
(operator, keys, metrics) write the audit rows for what they change; this module audits the rest."""
from __future__ import annotations

import functools
import importlib
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Request

from slcloud import accounts, errors, members, runviews
from slcloud.errors import BadRequest, BadTransition, Conflict, Forbidden, NotFound, Rejected

from .common import ApiError, deps_of, need_session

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


def _ws(store, name: str) -> dict:
    rows = store.query("SELECT * FROM workspaces WHERE name=?", (name,))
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
    out = []
    for w in _mod("operator").list_workspaces(store):
        row = store.query("SELECT id, created FROM workspaces WHERE name=?", (w["name"],))
        wid = row[0]["id"] if row else None
        admins = [m["handle"] for m in store.query(
            "SELECT handle FROM members WHERE workspace=? AND role='admin' AND COALESCE(removed,0)=0 ORDER BY handle",
            (wid,))]
        live = store.query("SELECT COUNT(*) n FROM tasks WHERE workspace=? AND status NOT IN "
                           "('done','failed','cancelled')", (wid,))[0]["n"]
        out.append({**w, "admins": admins, "live_runs": live, "runs_30d": w.get("runs", 0),
                    "created": row[0]["created"] if row else ""})
    return out


@router.post("/operator/workspaces")
@mapped
async def workspace_create(request: Request):
    who = need_operator(request)
    store = deps_of(request)["store"]
    b = await _body(request)
    name, email = _s(b, "name"), _s(b, "admin_email").lower()
    if not name or "@" not in email:
        raise ApiError(400, "a name and an admin email are required")
    if store.query("SELECT 1 FROM workspaces WHERE name=?", (name,)):
        raise ApiError(409, "workspace exists")
    from slcloud import auth
    wid = auth.create_workspace(store, name)
    handle = email.split("@")[0]
    mid = members.create_member(store, wid, handle, email, "admin")
    code = accounts.create_invite(store, mid, time.time())
    _audit(store, who.member, wid, "workspace.create", name)
    return {"invite_url": f"/register?code={code}"}


@router.get("/operator/workspaces/{name}")
@mapped
async def workspace_detail(request: Request, name: str):
    need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, name)
    ppl = members.admin_list(store, ws["id"])
    ops = [r for r in store.query("SELECT * FROM tasks WHERE workspace=? ORDER BY created DESC LIMIT 50", (ws["id"],))]
    handles = {m["id"]: m["handle"] for m in ppl}
    runs = [runviews._summary(store, _OP, r, handles) for r in ops]
    audit = store.query("SELECT at, actor, action, target FROM audit WHERE workspace=? ORDER BY id DESC LIMIT 50",
                        (ws["id"],))
    return {"members": [{k: m[k] for k in ("id", "handle", "email", "role")}
                        | {"locked": bool(m["locked"]), "removed": bool(m["removed"])} for m in ppl],
            "runs": runs, "audit": audit,
            "deleted_at": ws.get("deleted_at"), "purge_at": ws.get("purge_at")}


class _Op:
    """Principal used to render run summaries for an operator: no workspace, no member."""
    workspace, role, member, handle = "", "operator", "", ""


_OP = _Op()


@router.delete("/operator/workspaces/{name}")
@mapped
async def workspace_delete(request: Request, name: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    if _s(await _body(request), "confirm") != name:
        raise ApiError(400, "type the workspace name to confirm")
    return _mod("operator").delete_workspace(store, name, who.member)


@router.post("/operator/workspaces/{name}/restore")
@mapped
async def workspace_restore(request: Request, name: str):
    who = need_operator(request)
    return _mod("operator").undo_delete(deps_of(request)["store"], name, who.member)


# -- members of any workspace
@router.post("/operator/workspaces/{name}/members/{mid}/unlock")
@mapped
async def member_unlock(request: Request, name: str, mid: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, name)
    _member(store, ws, mid)
    members.unlock(store, mid)
    _audit(store, who.member, ws["id"], "member.unlock", mid)
    return {}


@router.post("/operator/workspaces/{name}/members/{mid}/lock")
@mapped
async def member_lock(request: Request, name: str, mid: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, name)
    _member(store, ws, mid)
    if mid == who.member:
        raise ApiError(409, "you can't lock yourself")
    members.lock(store, mid)
    _audit(store, who.member, ws["id"], "member.lock", mid)
    return {}


@router.delete("/operator/workspaces/{name}/members/{mid}")
@mapped
async def member_remove(request: Request, name: str, mid: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, name)
    _member(store, ws, mid)
    try:
        members.remove(store, mid, who.member)
    except PermissionError as e:
        raise ApiError(409, str(e)) from None
    _audit(store, who.member, ws["id"], "member.remove", mid)
    return {}


@router.put("/operator/workspaces/{name}/members/{mid}/role")
@mapped
async def member_role(request: Request, name: str, mid: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, name)
    m = _member(store, ws, mid)
    role = _s(await _body(request), "role")
    if role not in ("admin", "member"):
        raise ApiError(400, "role must be admin or member")
    if m["role"] == "admin" and role != "admin" and not store.query(
            "SELECT 1 FROM members WHERE workspace=? AND role='admin' AND id<>? AND locked=0 AND COALESCE(removed,0)=0",
            (ws["id"], mid)):
        raise ApiError(409, "you can't demote the last admin")
    members.set_role(store, mid, role)
    _audit(store, who.member, ws["id"], f"member.role.{role}", mid)
    return {}


@router.post("/operator/workspaces/{name}/invites")
@mapped
async def member_invite(request: Request, name: str):
    who = need_operator(request)
    store = deps_of(request)["store"]
    ws = _ws(store, name)
    handle = _s(await _body(request), "handle").lower()
    rows = store.query("SELECT id, workspace, removed FROM members WHERE handle=?", (handle,))
    if rows:
        if rows[0]["workspace"] != ws["id"] or rows[0]["removed"]:
            raise ApiError(404, "not found")
        mid = rows[0]["id"]
    else:
        try:
            mid = members.create_member(store, ws["id"], handle, None, "member")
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
@router.get("/agent-tokens")
@mapped
async def tokens(request: Request):
    need_operator(request)
    d = deps_of(request)
    rows = {r["provider"]: r for r in _mod("keys").list_factory_tokens(d["store"], d["vault"])}
    from slcloud.vault import PROVIDERS
    return [{"agent": p, "version": None, "installed": True,
             "masked": f"••••{rows[p]['tail']}" if p in rows else None,
             "set_by": rows[p].get("set_by") if p in rows else None, "tested_at": None,
             "ready": p in rows, "hint": "" if p in rows else "no factory token set"} for p in PROVIDERS]


@router.put("/agent-tokens/{agent}")
@mapped
async def token_set(request: Request, agent: str):
    who = need_operator(request)
    d = deps_of(request)
    token = _s(await _body(request), "token")
    if not token:
        raise ApiError(400, "token is required")
    _mod("keys").set_factory_token(d["store"], d["vault"], agent, token, who.member)
    return {}


@router.delete("/agent-tokens/{agent}")
@mapped
async def token_remove(request: Request, agent: str):
    who = need_operator(request)
    d = deps_of(request)
    _mod("keys").remove_factory_token(d["store"], d["vault"], agent, who.member)
    return {}
