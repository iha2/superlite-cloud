"""Shared pieces of the cookie JSON API: errors, the session principal and the origin check."""
from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from slcloud import accounts, errors, hostapi, repos
from slcloud.auth import Principal
from slcloud.vault import Vault
from slcloud.webauth import cookie_name, request_sid

COOKIE = "sid"
UNSAFE = frozenset({"POST", "PUT", "DELETE", "PATCH"})


class ApiError(Exception):
    """Raised anywhere in a route; the route class turns it into `{"error": text}`."""

    def __init__(self, status: int, text: str, extra: dict | None = None):
        super().__init__(text)
        self.status, self.text, self.extra = status, text, extra or {}


def err(status: int, text: str, extra: dict | None = None) -> JSONResponse:
    return JSONResponse({"error": text, **(extra or {})}, status_code=status, headers={"Cache-Control": "no-store"})


def problems_of(e: Exception) -> dict:
    """The `problems` part of an error answer for a refused submit; nothing for any other error."""
    found = getattr(e, "problems", None)
    return {"problems": [{"code": p.code, "what": p.what, "fix": p.fix} for p in found]} if found else {}


def check_base(store, vault, settings, http, ws: str, member: str, repo: str, agent: str,
               base: str) -> tuple[str, list]:
    """(the base branch a new run would get, what stops or endangers it). Reads only; call off the event loop.
    Without require_pr there is nothing to check and only the repo's starting branch applies."""
    if not getattr(settings, "require_pr", False):
        if base in ("", "HEAD") and isinstance(repo, str):
            key = repos._key(repos.expand_shorthand(repo))
            for r in store.query("SELECT * FROM repos WHERE workspace=?", (ws,)):
                if repos._key(r["url"]) == key:
                    return r.get("start_branch") or base, []
        return base, []
    from slcloud import baseline
    return baseline.for_submit(store, vault or Vault(store, settings.master_key), ws, member, repo, agent, base,
                               adversary=getattr(settings, "adversary", True), http=http or hostapi.urllib_http)


def resolve_base(store, vault, settings, http, ws: str, member: str, repo: str, agent: str, base: str) -> str:
    """The base engine.submit gets; raises errors.Blocked with every problem when one of them blocks."""
    name, problems = check_base(store, vault, settings, http, ws, member, repo, agent, base)
    if any(p.blocks for p in problems):
        raise errors.Blocked(problems)
    return name


class JsonRoute(APIRoute):
    def get_route_handler(self) -> Callable:
        inner = super().get_route_handler()

        async def handler(request: Request):
            try:
                resp = await inner(request)
            except ApiError as e:
                resp = err(e.status, e.text, e.extra)
            reissue_host_cookie(request, resp)
            return resp

        return handler


def reissue_host_cookie(request: Request, resp) -> None:
    """Finish a migration (see webauth.request_sid): hand the session back as `__Host-sid`, drop plain `sid`."""
    sid = getattr(request.state, "migrate_sid", None)
    if not sid or request.url.path.endswith("/signout") or deps_of(request).get("settings") is None:
        return
    # Only a session that still exists: a competing sign-in or password change may have revoked it while
    # this request ran, and re-issuing it would overwrite the cookie that request just set.
    if not accounts.session_member(deps_of(request)["store"], sid, time.time()):
        return
    resp.set_cookie(cookie_name(deps_of(request)["settings"].public_url), sid, max_age=accounts.SESSION_TTL,
                    httponly=True, samesite="strict", secure=True, path="/")
    resp.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")


def deps_of(request: Request) -> dict:
    return request.state.webdeps


def session_who(request: Request) -> Principal | None:
    """The principal for the `sid` cookie, or None. A bearer header is never looked at."""
    d = deps_of(request)
    store = d["store"]
    sid, migrate = request_sid(store, d.get("settings"), request)
    if not sid:
        return None
    member = accounts.session_member(store, sid, time.time())
    if not member:
        return None
    rows = store.query(
        "SELECT m.workspace, m.role, m.handle, m.locked, m.removed FROM members m WHERE m.id=? AND "
        "NOT EXISTS (SELECT 1 FROM workspaces w WHERE w.id=m.workspace AND w.deleted_at IS NOT NULL)", (member,))
    if not rows or rows[0]["locked"] or rows[0]["removed"]:
        return None
    if migrate:
        request.state.migrate_sid = sid
    r = rows[0]
    return Principal(workspace=r["workspace"], role=r["role"], member=member, handle=r["handle"])


def session_check(store, settings, request: Request, who: Principal) -> Callable[[], bool]:
    """For a cookie event stream: a check that stays True while the web session it was opened with exists,
    is unexpired and belongs to `who`. Signing out, a password change or expiry deletes the session, and
    the stream's alive() then closes it."""
    sid, _ = request_sid(store, settings, request)
    if not sid:
        return lambda: False
    return lambda: accounts.session_member(store, sid, time.time()) == who.member


def need_session(request: Request) -> Principal:
    who = session_who(request)
    if who is None:
        raise ApiError(401, "unauthorized")
    return who


def need_admin(request: Request) -> Principal:
    who = need_session(request)
    if who.role != "admin":
        raise ApiError(403, "forbidden")
    return who


def check_origin(request: Request) -> None:
    if not accounts.origin_ok(request.headers.get("origin"), deps_of(request)["settings"].public_url):
        raise ApiError(403, "cross-site request refused")


def audit(store, actor: str, ws: str | None, action: str, target: str) -> None:
    """One audit row: who, what, target and when. Never pass a secret as the target."""
    store.exec("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
               (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), actor, ws, action, target, ""))
