"""Bearer REST routes for per-member git host credentials. Any role may manage its own."""
from __future__ import annotations

from fastapi import APIRouter, Body, Depends, HTTPException

from .errors import Rejected
from .vault import mask

HOSTS = ("github", "bitbucket")


def make_router(creds, whoami) -> APIRouter:
    """whoami yields a dict with "member" and optionally "email"."""
    router = APIRouter(prefix="/api/git-hosts")

    def check(host: str) -> None:
        if host not in HOSTS:
            raise HTTPException(404, f"unsupported host: {host}")

    @router.get("")
    def list_hosts(who: dict = Depends(whoami)):
        return creds.list(who["member"])

    @router.put("/{host}")
    def put_host(host: str, body: dict = Body(...), who: dict = Depends(whoami)):
        check(host)
        token = body.get("token")
        if not isinstance(token, str) or not token:
            raise HTTPException(422, "token is required")
        email = body.get("email") or who.get("email")
        if email is not None and not isinstance(email, str):
            raise HTTPException(422, "email must be text")
        try:
            r = creds.save(who["member"], host, token, email)
        except Rejected as e:
            return {"host": host, "login": None, "last4": None, "works": False,
                    "message": mask(str(e), [token])}
        return {"host": host, "login": r["login"], "last4": r["last4"], "works": True,
                "message": f"connected as {r['login']}"}

    @router.delete("/{host}")
    def delete_host(host: str, who: dict = Depends(whoami)):
        check(host)
        if not creds.delete(who["member"], host):
            raise HTTPException(404, f"no {host} credential")
        return {"host": host, "deleted": True}

    return router
