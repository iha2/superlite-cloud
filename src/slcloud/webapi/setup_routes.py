"""Cookie twins of the bearer setup routes: GET /web/api/agents and GET /web/api/connect.

They return the same data as `GET /api/agents` and `GET /api/connect` in slcloud.setup, but they
authenticate with the `sid` cookie only. The bearer routes never see a cookie and these never see a
bearer header, so the two auth paths stay separate. The connect command carries a placeholder, never
the session id: the sid is a browser credential, not an API token."""
from __future__ import annotations

import subprocess

from fastapi import APIRouter, Request

from slcloud import connect, setup
from slcloud.errors import Rejected

from .common import ApiError, deps_of, need_session

router = APIRouter()
_run = subprocess.run  # tests swap this for a fake


def _line(argv: list[str]) -> str | None:
    try:
        p = _run(argv, capture_output=True, text=True, timeout=15)
    except Exception:
        return None
    if getattr(p, "returncode", 1) != 0:
        return None
    out = (p.stdout or "").strip().splitlines()
    return out[0].strip() if out else ""


def _info(name: str) -> dict:
    return {
        "name": name,
        "version": _line([name, "--version"]),
        "superlite": setup._superlite_version() if name == "claude" else None,
    }


@router.get("/agents")
def agents(request: Request):
    need_session(request)
    return [_info(n) for n in setup.AGENTS]


@router.get("/connect")
def connect_(request: Request, agent: str = "claude"):
    need_session(request)
    try:
        return {"command": connect.connect_command(agent, deps_of(request)["settings"].public_url,
                                                   "<your-token>")}
    except Rejected as e:
        raise ApiError(400, str(e)) from None
