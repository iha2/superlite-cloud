"""Bearer REST routes for per-member git host credentials. Any role may manage its own."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request

from .errors import Rejected
from .vault import mask

HOSTS = ("github", "bitbucket")


NO_EMAIL = "Bitbucket needs your Atlassian account email"
NOT_OBJECT = "body must be a JSON object"


async def json_object(request: Request) -> dict:
    """The body as a JSON object; anything else is a fixed 422 that never echoes the submitted value."""
    try:
        body = json.loads(await request.body())
    except (ValueError, UnicodeDecodeError):
        body = None
    if not isinstance(body, dict):
        raise HTTPException(422, NOT_OBJECT)
    return body


def connected(saved: dict) -> str:
    """The message for a stored token: who it is, plus the access note when there is one."""
    note = saved.get("note")
    return f"connected as {saved['login']}" + (f". {note}" if note else "")


def make_router(creds, whoami, audit=None) -> APIRouter:
    """whoami yields a dict with "member" and optionally "email" and "workspace".

    audit(member, workspace, action, host) records a set or delete; it never sees the token or email.
    """
    router = APIRouter(prefix="/api/git-hosts")

    def check(host: str) -> None:
        if host not in HOSTS:
            raise HTTPException(404, f"unsupported host: {host}")

    @router.get("")
    def list_hosts(who: dict = Depends(whoami)):
        return creds.list(who["member"])

    @router.put("/{host}")
    def put_host(host: str, body: dict = Depends(json_object), who: dict = Depends(whoami)):
        check(host)
        token = body.get("token")
        token = token.strip() if isinstance(token, str) else None
        if not token:
            raise HTTPException(422, "token is required")
        email = body.get("email")
        if email is not None and not isinstance(email, str):
            raise HTTPException(422, "email must be text")
        if host == "bitbucket":  # the Atlassian email comes from the body, never the cloud account
            email = (email or "").strip()
            if not email:
                return {"host": host, "login": None, "last4": None, "works": False, "message": NO_EMAIL}
        else:  # GitHub commits as the member's cloud email; a body email is ignored
            email = who.get("email") or None
        try:
            r = creds.save(who["member"], host, token, email)
        except Rejected as e:
            return {"host": host, "login": None, "last4": None, "works": False,
                    "message": mask(str(e), [token])}
        if audit is not None:
            audit(who["member"], who.get("workspace"), "git-host.set", host)
        return {"host": host, "login": r["login"], "last4": r["last4"], "works": True,
                "message": connected(r)}

    @router.delete("/{host}")
    def delete_host(host: str, who: dict = Depends(whoami)):
        check(host)
        if not creds.delete(who["member"], host):
            raise HTTPException(404, f"no {host} credential")
        if audit is not None:
            audit(who["member"], who.get("workspace"), "git-host.delete", host)
        return {"host": host, "deleted": True}

    return router
