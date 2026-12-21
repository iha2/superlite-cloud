"""Main-host side of run previews: the auth handoff redirect and Caddy's on-demand TLS `ask` check."""
from __future__ import annotations

import html
import time
from urllib.parse import quote, urlencode, urlsplit

from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route

from slcloud import accounts, webauth
from slcloud.preview import safe_to, store_resolvers
from slcloud.previews import (announced_ports, bare_host, parse_preview_host, preview_domain, preview_key,
                              session_ref, sign)

HANDOFF_TTL = 60
_now = time.time
# The session cookie is SameSite=Strict, so a browser withholds it on a redirect chain that began on another
# site (a preview link in Slack or email). One re-navigation from this page starts on the main host, where the
# cookie is sent; if that same-origin request still has no session, it goes to sign-in.
_BOUNCE = ('<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
           '<meta http-equiv="refresh" content="0;url={u}"><title>Opening preview</title>'
           '<p><a href="{u}">Continue to the preview</a></p>')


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
            if request.headers.get("sec-fetch-site", "").lower() in ("cross-site", "same-site"):
                return HTMLResponse(_BOUNCE.format(u=html.escape(here, quote=True)),
                                    headers={"cache-control": "no-store"})
            return RedirectResponse(f"{public}/signin?next={quote(here, safe='')}", 302)
        if not can_view(principal.member, task_id):
            return PlainTextResponse("Preview not found", status_code=404)
        sid, _ = webauth.request_sid(store, settings, request)
        if not sid:
            return PlainTextResponse("Preview not found", status_code=404)
        # "s" binds the preview cookie to this web session (a keyed hash, never the sid itself).
        token = sign(key, {"p": "handoff", "h": bare_host(host), "m": principal.member, "t": task_id,
                           "s": session_ref(key, accounts._sha(sid))}, HANDOFF_TTL, _now())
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
