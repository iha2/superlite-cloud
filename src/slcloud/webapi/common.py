"""Shared pieces of the cookie JSON API: errors, the session principal and the origin check."""
from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from slcloud import accounts
from slcloud.auth import Principal

COOKIE = "sid"
UNSAFE = frozenset({"POST", "PUT", "DELETE", "PATCH"})


class ApiError(Exception):
    """Raised anywhere in a route; the route class turns it into `{"error": text}`."""

    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status, self.text = status, text


def err(status: int, text: str) -> JSONResponse:
    return JSONResponse({"error": text}, status_code=status, headers={"Cache-Control": "no-store"})


class JsonRoute(APIRoute):
    def get_route_handler(self) -> Callable:
        inner = super().get_route_handler()

        async def handler(request: Request):
            try:
                return await inner(request)
            except ApiError as e:
                return err(e.status, e.text)

        return handler


def deps_of(request: Request) -> dict:
    return request.state.webdeps


def session_who(request: Request) -> Principal | None:
    """The principal for the `sid` cookie, or None. A bearer header is never looked at."""
    d = deps_of(request)
    sid = request.cookies.get(COOKIE)
    if not sid:
        return None
    store = d["store"]
    member = accounts.session_member(store, sid, time.time())
    if not member:
        return None
    rows = store.query(
        "SELECT m.workspace, m.role, m.handle, m.locked, m.removed FROM members m WHERE m.id=? AND "
        "NOT EXISTS (SELECT 1 FROM workspaces w WHERE w.id=m.workspace AND w.deleted_at IS NOT NULL)", (member,))
    if not rows or rows[0]["locked"] or rows[0]["removed"]:
        return None
    r = rows[0]
    return Principal(workspace=r["workspace"], role=r["role"], member=member, handle=r["handle"])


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
