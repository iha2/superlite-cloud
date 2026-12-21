"""Main-host side of run previews: the auth handoff redirect and Caddy's on-demand TLS `ask` check."""
from __future__ import annotations

import time
from urllib.parse import quote, urlencode, urlsplit

from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

from slcloud import webauth
from slcloud.preview import safe_to, store_resolvers
from slcloud.previews import (announced_ports, bare_host, parse_preview_host, preview_domain, preview_key,
                              sign)

HANDOFF_TTL = 60
_now = time.time


def routes(store, settings) -> list[Route]:
    domain = preview_domain(settings)
    key = preview_key(settings.master_key)
    who = webauth.session_principal(store, settings)
    can_view = store_resolvers(store, settings)[2]
    public = settings.public_url.rstrip("/")
    scheme = urlsplit(public).scheme or "http"

    async def preview_auth(request: Request) -> Response:
        host = (request.query_params.get("host") or "").strip().lower()
        parsed = parse_preview_host(host, domain) if host else None
        if parsed is None:
            return PlainTextResponse("Bad preview host", status_code=400)
        task_id = parsed[0]
        principal = who(request)
        if principal is None:
            here = request.url.path + ("?" + request.url.query if request.url.query else "")
            return RedirectResponse(f"{public}/signin?next={quote(here, safe='')}", 302)
        if not can_view(principal.member, task_id):
            return PlainTextResponse("Preview not found", status_code=404)
        token = sign(key, {"p": "handoff", "h": bare_host(host), "m": principal.member, "t": task_id},
                     HANDOFF_TTL, _now())
        qs = urlencode({"t": token, "to": safe_to(request.query_params.get("to"))})
        return RedirectResponse(f"{scheme}://{host}/__slcloud/auth?{qs}", 302)

    async def preview_ask(request: Request) -> Response:
        # Caddy asks directly; a request that came through a proxy is not Caddy.
        if "x-forwarded-for" in request.headers:
            return PlainTextResponse("forbidden", status_code=403)
        parsed = parse_preview_host(request.query_params.get("domain") or "", domain)
        if parsed is None or parsed[1] not in announced_ports(store, parsed[0]):
            return PlainTextResponse("no", status_code=404)
        return PlainTextResponse("ok")

    return [Route("/web/api/preview-auth", preview_auth, methods=["GET"]),
            Route("/internal/preview-ask", preview_ask, methods=["GET"])]
