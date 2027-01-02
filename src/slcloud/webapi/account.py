"""Sign-in, register, me, tokens, members and invites for the cookie JSON API."""
from __future__ import annotations

import asyncio
import functools
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from slcloud import accounts, auth, members
from slcloud.webauth import request_sid
from slcloud.errors import Forbidden, HandleTaken

from . import common
from .common import COOKIE, ApiError, audit, cookie_name, deps_of, err, need_admin, need_session

router = APIRouter()
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="slcloud-web-scrypt")
MAX_AGE = accounts.SESSION_TTL


async def _offload(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(_pool, functools.partial(fn, *args))


async def _body(request: Request) -> dict:
    try:
        b = await request.json()
    except ValueError:
        raise ApiError(400, "invalid JSON body") from None
    if not isinstance(b, dict):
        raise ApiError(400, "invalid JSON body")
    return b


def _s(b: dict, key: str) -> str:
    v = b.get(key)
    return v if isinstance(v, str) else ""


def _with_cookie(request: Request, sid: str) -> JSONResponse:
    # A successful sign-in replaces the browser's session: the one it carried is revoked, so a preview opened
    # under that account (bound to it, previews.session_ref) does not stay authorized after an account switch.
    store = deps_of(request)["store"]
    for name in {cookie_name(deps_of(request)["settings"].public_url), COOKIE}:
        old = request.cookies.get(name)
        if old and old != sid:
            accounts.sign_out(store, old)
    resp = JSONResponse({}, headers={"Cache-Control": "no-store"})
    url = deps_of(request)["settings"].public_url
    secure = url.lower().startswith("https://")
    resp.set_cookie(cookie_name(url), sid, max_age=MAX_AGE, httponly=True, samesite="strict", secure=secure, path="/")
    return resp


@router.post("/signin")
async def signin(request: Request):
    b = await _body(request)
    sid = await _offload(accounts.sign_in, deps_of(request)["store"], _s(b, "handle"), _s(b, "password"),
                         time.time())
    if sid is None:
        return err(401, "wrong handle or password")
    return _with_cookie(request, sid)


@router.post("/signout")
async def signout(request: Request):
    settings = deps_of(request)["settings"]
    sid, _ = request_sid(deps_of(request)["store"], settings, request)
    if sid:
        accounts.sign_out(deps_of(request)["store"], sid)
    resp = JSONResponse({}, headers={"Cache-Control": "no-store"})
    name = cookie_name(settings.public_url)
    resp.delete_cookie(name, path="/", httponly=True, samesite="strict", secure=name != COOKIE)
    if name != COOKIE:  # also clear a leftover pre-migration plain `sid`
        resp.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")
    return resp


@router.get("/invites/{code}")
async def invite_info(request: Request, code: str):
    info = accounts.invite_info(deps_of(request)["store"], code, time.time())
    if not info:
        return err(404, "not found")
    return {"handle": info["handle"], "email": info["email"] or ""}


@router.post("/register")
async def register(request: Request):
    store = deps_of(request)["store"]
    b = await _body(request)
    code, pw, now = _s(b, "code"), _s(b, "password"), time.time()
    info = accounts.invite_info(store, code, now)
    if not info:
        return err(404, "not found")
    if len(pw) < accounts.MIN_PW:
        return err(400, f"password must be at least {accounts.MIN_PW} characters")
    try:
        await _offload(accounts.redeem, store, code, pw, now)
    except ValueError:
        return err(404, "not found")
    sid = await _offload(accounts.sign_in, store, info["handle"], pw, now)
    if sid is None:
        return err(401, "wrong handle or password")
    return _with_cookie(request, sid)


def _operator(store, member: str) -> bool:
    try:
        return bool(store.query("SELECT 1 FROM operators WHERE member=?", (member,)))
    except Exception:  # table not there yet: nobody is an operator
        return False


@router.get("/me")
async def me(request: Request):
    who = need_session(request)
    store = deps_of(request)["store"]
    row = store.query("SELECT email FROM members WHERE id=?", (who.member,))
    ws = store.query("SELECT name FROM workspaces WHERE id=?", (who.workspace,))
    return {"handle": who.handle, "email": (row[0]["email"] if row else None) or "", "role": who.role,
            "workspace": ws[0]["name"] if ws else who.workspace, "workspace_id": who.workspace,
            "operator": _operator(store, who.member)}


def _valid_email(e: str) -> bool:
    return (0 < len(e) <= 254 and e.count("@") == 1 and not e.startswith("@") and not e.endswith("@")
            and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in e))


def invite_email(b: dict) -> str | None:
    """The optional `email` of an invite body: None when absent or blank, 400 when present and invalid."""
    v = b.get("email")
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if not isinstance(v, str) or not _valid_email(v.strip()):
        raise ApiError(400, "enter a valid email address")
    return v.strip()


@router.put("/me/email")
async def me_email(request: Request):
    who = need_session(request)
    if who.role != "admin":  # the email becomes GIT_AUTHOR_EMAIL: members get it via invite, init or an admin
        raise ApiError(403, "only an admin can change an email address")
    store = deps_of(request)["store"]
    email = _s(await _body(request), "email").strip()
    if not _valid_email(email):
        raise ApiError(400, "enter a valid email address")
    try:
        members.set_email(store, who.member, email)
    except ValueError as e:
        raise ApiError(400, str(e)) from None
    audit(store, who.member, who.workspace, "member.email", who.member)  # never the address
    return await me(request)


@router.post("/me/password")
async def me_password(request: Request):
    """Change your own password (any member). Every other web session ends; this browser stays signed in
    on a fresh session id, so a copy of its old cookie stops working too.

    Passwords are never logged, audited or echoed: the audit row names only the member.
    """
    who = need_session(request)
    store, settings = deps_of(request)["store"], deps_of(request)["settings"]
    b = await _body(request)
    current, new, confirm = _s(b, "current"), _s(b, "password"), _s(b, "confirm")
    if not current:
        raise ApiError(400, "enter your current password")
    if len(new) < accounts.MIN_PW:
        raise ApiError(400, f"password must be at least {accounts.MIN_PW} characters")
    if new != confirm:
        raise ApiError(400, "the new passwords don't match")
    try:
        new.encode("utf-8")
    except UnicodeEncodeError:  # a lone surrogate: scrypt can't take it
        raise ApiError(400, "the new password has characters that can't be used") from None
    old_sid, _ = request_sid(store, settings, request)  # the session need_session just accepted
    if not old_sid:
        raise ApiError(401, "unauthorized")
    outcome, sid = await _offload(accounts.change_password, store, who.member, current, new, old_sid,
                                  None, who.workspace)  # None: the clock starts in the worker, after the queue
    # Whatever the outcome, the old sid may have been revoked meanwhile (a competing sign-in or change):
    # never re-issue it as `__Host-sid` over the cookie that request set (common.reissue_host_cookie).
    request.state.migrate_sid = None
    if outcome == "wait":
        raise ApiError(429, f"too many wrong passwords: try again in {accounts.WAIT // 60} minutes")
    if outcome == "wrong":
        raise ApiError(403, "current password is wrong")
    if outcome != "ok" or not sid:
        raise ApiError(409, "your session or account changed meanwhile: reload and try again")
    resp = JSONResponse({}, headers={"Cache-Control": "no-store"})
    url = settings.public_url
    name = cookie_name(url)
    resp.set_cookie(name, sid, max_age=MAX_AGE, httponly=True, samesite="strict",
                    secure=url.lower().startswith("https://"), path="/")
    if name != COOKIE:  # a leftover pre-migration plain `sid` now names a deleted session
        resp.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")
    return resp


@router.get("/tokens")
async def tokens(request: Request):
    who = need_session(request)
    return [{"id": t["id"], "name": t["name"] or "", "created": t["created"], "last_used": t["last_used"]}
            for t in auth.list_tokens(deps_of(request)["store"], who.member)]


@router.post("/tokens")
async def token_create(request: Request):
    who = need_session(request)
    name = _s(await _body(request), "name").strip()
    if not name:
        raise ApiError(400, "name required")
    token = auth.create_token(deps_of(request)["store"], who.workspace, who.role, who.member, name)
    url = deps_of(request)["settings"].public_url
    return {"token": token, "env": f"SUPERLITE_CLOUD_URL={url}\nSUPERLITE_CLOUD_TOKEN={token}"}


@router.post("/tokens/{token_id}/revoke")
async def token_revoke(request: Request, token_id: str):
    who = need_session(request)
    store = deps_of(request)["store"]
    if token_id not in {t["id"] for t in auth.list_tokens(store, who.member)}:  # own tokens only
        return err(404, "not found")
    auth.revoke_token(store, token_id)
    return {}


def _target(store, who, member_id: str) -> dict:
    rows = store.query("SELECT id, workspace, role, locked, removed FROM members WHERE id=?", (member_id,))
    if not rows or rows[0]["workspace"] != who.workspace or rows[0]["removed"]:
        raise ApiError(404, "not found")
    return rows[0]


def _not_operator(store, who, member_id: str) -> None:
    """Only an operator may lock, remove or re-invite an operator: else a workspace admin could reset
    the operator's password through an invite and sign in with cross-workspace power."""
    if _operator(store, member_id) and not _operator(store, who.member):
        raise ApiError(403, "forbidden")


@router.get("/teammates")
async def teammates(request: Request):
    """Handles only, for any signed-in member: who a run can be shared with or given to."""
    who = need_session(request)
    rows = deps_of(request)["store"].query(
        "SELECT handle FROM members WHERE workspace=? AND locked=0 AND COALESCE(removed,0)=0 ORDER BY handle",
        (who.workspace,))
    return [r["handle"] for r in rows]


@router.get("/members")
async def members_list(request: Request):
    who = need_admin(request)
    return [{"id": m["id"], "handle": m["handle"], "email": m["email"] or "", "role": m["role"],
             "locked": bool(m["locked"]), **({"removed": True} if m["removed"] else {})}
            for m in members.admin_list(deps_of(request)["store"], who.workspace)]


@router.post("/members/{member_id}/lock")
@router.put("/members/{member_id}/lock")
async def member_lock(request: Request, member_id: str):
    who = need_admin(request)
    store = deps_of(request)["store"]
    _target(store, who, member_id)
    if member_id == who.member:
        raise ApiError(409, "you can't lock yourself")
    _not_operator(store, who, member_id)
    try:
        members.lock(store, member_id, keep_admin=True)
    except PermissionError as e:
        return err(409, str(e))
    audit(store, who.member, who.workspace, "member.lock", member_id)
    return {}


@router.post("/members/{member_id}/unlock")
async def member_unlock(request: Request, member_id: str):
    who = need_admin(request)
    store = deps_of(request)["store"]
    _target(store, who, member_id)
    _not_operator(store, who, member_id)
    members.unlock(store, member_id)
    audit(store, who.member, who.workspace, "member.unlock", member_id)
    return {}


@router.delete("/members/{member_id}")
async def member_remove(request: Request, member_id: str):
    who = need_admin(request)
    store = deps_of(request)["store"]
    _target(store, who, member_id)
    _not_operator(store, who, member_id)
    try:
        members.remove(store, member_id, who.member)
    except PermissionError as e:
        return err(409, str(e))
    audit(store, who.member, who.workspace, "member.remove", member_id)
    return {}


@router.put("/members/{member_id}/role")
async def member_role(request: Request, member_id: str):
    who = need_admin(request)
    store = deps_of(request)["store"]
    _target(store, who, member_id)
    _not_operator(store, who, member_id)
    role = _s(await _body(request), "role")
    if role not in members.ROLES:
        raise ApiError(400, "role must be admin or member")
    try:  # the last-admin check and the write happen under one lock and transaction
        members.set_role(store, member_id, role, keep_admin=True)
    except PermissionError as e:
        raise ApiError(409, str(e)) from None
    audit(store, who.member, who.workspace, f"member.role.{role}", member_id)
    return {}


@router.put("/members/{member_id}/email")
async def member_email(request: Request, member_id: str):
    who = need_admin(request)
    store = deps_of(request)["store"]
    _target(store, who, member_id)
    _not_operator(store, who, member_id)
    email = _s(await _body(request), "email").strip()
    if not _valid_email(email):
        raise ApiError(400, "enter a valid email address")
    try:
        members.set_email(store, member_id, email)
    except ValueError as e:
        raise ApiError(400, str(e)) from None
    audit(store, who.member, who.workspace, "member.email", member_id)  # never the address
    return {}


@router.get("/invites")
async def invites_list(request: Request):
    who = need_admin(request)
    return accounts.list_invites(deps_of(request)["store"], who.workspace, time.time())


@router.post("/invites")
async def invite_create(request: Request):
    who = need_admin(request)
    store = deps_of(request)["store"]
    body = await _body(request)
    ref = _s(body, "member").strip().lower()
    email = invite_email(body)  # before any write
    rows = store.query("SELECT id, workspace, removed FROM members WHERE id=? OR handle=?", (ref, ref))
    if rows:
        if rows[0]["workspace"] != who.workspace or rows[0]["removed"]:
            raise ApiError(404, "not found")
        mid = rows[0]["id"]
        _not_operator(store, who, mid)
        if email is not None:
            try:
                members.set_email(store, mid, email)
            except ValueError as e:
                raise ApiError(400, str(e)) from None
            audit(store, who.member, who.workspace, "member.email", mid)  # never the address
    else:
        try:
            mid = members.create_member(store, who.workspace, ref, email, "member")
        except HandleTaken:
            raise ApiError(409, "handle taken") from None
        except ValueError as e:
            raise ApiError(400, str(e)) from None
    try:
        code = accounts.create_invite(store, mid, time.time(), actor=who.member)
    except Forbidden:
        raise ApiError(403, "forbidden") from None
    # `row`: how the pending list names this invite, so the page can tell it from an older one
    return {"code": code, "url": f"/register?code={code}", "row": accounts.invite_row(code)}


@router.delete("/invites/{code}")
async def invite_cancel(request: Request, code: str):
    who = need_admin(request)
    store = deps_of(request)["store"]
    rows = store.query("SELECT member FROM invites WHERE workspace=? AND used=0 AND code_hash IN (?,?)",
                       (who.workspace, code, accounts._sha(code)))
    if not accounts.cancel_invite(store, who.workspace, code):
        return err(404, "not found")
    audit(store, who.member, who.workspace, "invite.cancel", rows[0]["member"] if rows else "")  # never the code
    return {}
