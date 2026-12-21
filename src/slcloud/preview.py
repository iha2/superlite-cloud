"""Run previews: the Host-routed HTTP and websocket proxy, the preview-host auth callback and the
store-backed resolvers.

Every request is gated: a valid preview cookie (`__Host-slc_preview` on https) for this host and run, the web session it was
minted from still live, current view access on the run, an announced port and a live sandbox. The cookie
never reaches the upstream.
"""
from __future__ import annotations

import asyncio
import hmac
import html
import http.cookiejar
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from urllib.parse import quote, urlencode, urlsplit

import anyio
import httpx
import websockets
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from .previews import (announced_ports, bare_host, live_container, parse_preview_host, preview_key,
                       session_live, sign, verify)

COOKIE_TTL = 43200
WS_MAX_SIZE = 16 * 1024 * 1024  # largest upstream websocket message buffered for a viewer
WS_RECHECK = 5.0  # seconds between access rechecks on an open preview websocket
_now = time.time


def safe_to(to: str | None) -> str:
    """Only a same-origin absolute path survives; anything else becomes '/'."""
    if not to or not to.startswith("/") or to.startswith("//"):
        return "/"
    if "\\" in to or any(ord(c) < 32 or ord(c) == 127 for c in to):
        return "/"
    return to


def callback_app(domain: str, key: bytes, public_url: str = "") -> ASGIApp:
    """`/__slcloud/auth` on a preview host: trade a handoff token for the host-only cookie.

    The handoff must carry the nonce of this browser's state cookie (set when the preview host sent it to
    preview-auth), so a handoff URL minted for another browser never signs this one in (login CSRF).
    `/__slcloud/start` restarts the flow once with a fresh state; a second miss shows an error page."""
    public = public_url.rstrip("/")

    async def auth(request: Request) -> Response:
        host = bare_host(request.headers.get("host") or "")
        data = verify(key, request.query_params.get("t", ""), _now())
        parsed = parse_preview_host(host, domain)
        if (not data or parsed is None or data.get("p") != "handoff"
                or data.get("h") != host or data.get("t") != parsed[0]
                or not isinstance(data.get("m"), str) or not isinstance(data.get("s"), str)
                or not valid_nonce(data.get("n"))):
            return PlainTextResponse("Invalid or expired link", status_code=400)
        on_https, secure = _https_flags(request.scope, public)
        to = safe_to(request.query_params.get("to"))
        states = _cookie_values(request.scope, state_cookie_name(on_https))[:8]
        if not any(hmac.compare_digest(v.encode("latin-1"), data["n"].encode()) for v in states):
            # Not the browser that started this handoff (or its state cookie expired or was blocked).
            if data.get("r"):
                return HTMLResponse(_NO_STATE, status_code=400, headers={"cache-control": "no-store"})
            return RedirectResponse(f"{START_PATH}?to={quote(to, safe='')}", 302,
                                    headers={"cache-control": "no-store"})
        # "s" ties the cookie to the web session that made the handoff, so signing out ends preview access.
        value = sign(key, {"p": "cookie", "h": host, "m": data["m"], "t": data["t"], "s": data["s"]},
                     COOKIE_TTL, _now())
        resp = RedirectResponse(to, 302)
        # The name follows the same test as _proto, which the proxy uses to pick the name it reads.
        resp.set_cookie(preview_cookie_name(on_https), value, max_age=COOKIE_TTL, path="/", httponly=True,
                        samesite="lax", secure=secure)
        resp.delete_cookie(state_cookie_name(on_https), path="/", secure=secure, httponly=True, samesite="lax")
        return resp

    async def start(request: Request) -> Response:
        raw_host = (request.headers.get("host") or "").lower()
        if parse_preview_host(raw_host, domain) is None:
            return PlainTextResponse("Not found", status_code=404)
        on_https, secure = _https_flags(request.scope, public)
        loc, set_state = auth_start(public, raw_host, safe_to(request.query_params.get("to")), on_https,
                                    secure, _cookie_values(request.scope, state_cookie_name(on_https)), True)
        resp = RedirectResponse(loc, 302, headers={"cache-control": "no-store"})
        resp.raw_headers.append((b"set-cookie", set_state.encode("latin-1")))
        return resp

    inner = [Route(AUTH_PATH, auth, methods=["GET"]), Route(START_PATH, start, methods=["GET"])]

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        for r in inner:
            if r.matches(scope)[0].name == "FULL":
                return await r.handle(scope, receive, send)
        await PlainTextResponse("Not found", status_code=404)(scope, receive, send)

    return app


_NO_STATE = ('<!doctype html><meta charset="utf-8"><title>Preview sign-in failed</title>'
             '<h1>Preview sign-in failed</h1><p>This browser did not keep the preview sign-in cookie. '
             'Allow cookies for this site, then open the preview link again.</p>')


def _https_flags(scope: Scope, public_url: str) -> tuple[bool, bool]:
    """(client-facing https, mark cookies Secure). The name test matches _proto, which the proxy reads by."""
    on_https = _proto(scope, public_url) == "https"
    xfp = any(k.lower() == b"x-forwarded-proto" and v == b"https" for k, v in scope.get("headers", []))
    return on_https, on_https or xfp


def valid_nonce(n) -> bool:
    return isinstance(n, str) and _NONCE.fullmatch(n) is not None


def auth_start(public: str, raw_host: str, to: str, on_https: bool, secure: bool, existing: list[str],
               retry: bool = False) -> tuple[str, str]:
    """(preview-auth URL, Set-Cookie header) that send a browser to sign in to a preview host.

    The state cookie holds a random nonce that preview-auth signs into the handoff; an existing well-formed
    one is reused so two tabs opening the preview at once do not overwrite each other's state."""
    nonce = next((v for v in existing[:8] if valid_nonce(v)), None) or secrets.token_urlsafe(24)
    q = {"host": raw_host, "to": to, "n": nonce}
    if retry:
        q["r"] = "1"
    cookie = (f"{state_cookie_name(on_https)}={nonce}; HttpOnly; Max-Age={STATE_TTL}; Path=/; SameSite=lax"
              + ("; Secure" if secure else ""))
    return f"{public}/web/api/preview-auth?{urlencode(q, quote_via=quote)}", cookie


# --- websocket relay -----------------------------------------------------

_WS_COOKIE = re.compile(r"^\s*(__host-)?slc_preview(_state)?\s*=", re.I)
_WS_SKIP = {
    "host", "cookie", "connection", "upgrade", "origin", "sec-websocket-key",
    "sec-websocket-version", "sec-websocket-protocol", "sec-websocket-extensions",
}


def _proto(scope: Scope, public_url: str = "") -> str:
    """The client-facing scheme: https when the public URL is https (TLS ends at the edge proxy)."""
    if public_url.lower().startswith("https://") or scope.get("scheme") in ("https", "wss"):
        return "https"
    return "http"


def _ws_upstream_headers(scope: Scope, host_port: int, proto: str | None = None) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    cookies: list[str] = []
    drop = _WS_SKIP | DROP_IN | _named_in_connection(scope.get("headers", []))
    for k, v in scope.get("headers", []):
        k, v = k.decode("latin-1").lower(), v.decode("latin-1")
        if k == "cookie":
            cookies += [c for c in v.split(";") if c.strip() and not _WS_COOKIE.match(c)]
        elif k not in drop and not k.startswith("x-forwarded-"):
            out.append((k, v))
    if cookies:
        out.append(("cookie", ";".join(cookies).strip()))
    host = dict(scope.get("headers", [])).get(b"host", b"").decode("latin-1")
    out.append(("x-forwarded-host", host))
    out.append(("x-forwarded-proto", proto or _proto(scope)))
    return out


async def relay_ws(scope: Scope, receive: Receive, send: Send, upstream: str,
                   path_qs: str, host_port: int, proto: str | None = None,
                   still_ok: Callable[[], Awaitable[bool]] | None = None,
                   recheck: float | None = None) -> None:
    """Relay one websocket to the upstream. When `still_ok` is given it is awaited every `recheck`
    seconds (default WS_RECHECK); a False or an error closes the relay with 4403."""
    msg = await receive()
    if msg["type"] != "websocket.connect":
        return
    host, _, port = upstream.rpartition(":")
    if not path_qs.startswith("/"):
        path_qs = "/" + path_qs
    try:
        up = await websockets.connect(
            f"ws://localhost:{host_port}{path_qs}",
            host=host, port=int(port),
            subprotocols=[websockets.Subprotocol(p) for p in scope.get("subprotocols", [])] or None,
            additional_headers=_ws_upstream_headers(scope, host_port, proto),
            origin=None, compression=None, max_size=WS_MAX_SIZE, open_timeout=10,
        )
    except Exception:
        await send({"type": "websocket.accept"})
        await send({"type": "websocket.close", "code": 1011})
        return

    await send({"type": "websocket.accept", "subprotocol": up.subprotocol})

    async def client_to_up() -> None:
        while True:
            m = await receive()
            if m["type"] == "websocket.disconnect":
                await up.close(m.get("code") or 1000)
                return
            if m.get("text") is not None:
                await up.send(m["text"])
            elif m.get("bytes") is not None:
                await up.send(m["bytes"])

    async def up_to_client() -> None:
        try:
            async for data in up:
                if isinstance(data, str):
                    await send({"type": "websocket.send", "text": data})
                else:
                    await send({"type": "websocket.send", "bytes": bytes(data)})
        except websockets.ConnectionClosedError:
            pass
        code = up.close_code if up.close_code not in (None, 1005, 1006) else 1000
        if up.close_code == 1006:
            code = 1011
        await send({"type": "websocket.close", "code": code})

    async def watch() -> None:
        interval = WS_RECHECK if recheck is None else recheck
        while True:
            await asyncio.sleep(interval)
            try:
                ok = await still_ok()
            except Exception:
                ok = False
            if not ok:
                await send({"type": "websocket.close", "code": 4403})
                return

    tasks = [asyncio.create_task(client_to_up()), asyncio.create_task(up_to_client())]
    if still_ok is not None:
        tasks.append(asyncio.create_task(watch()))
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        # Shielded: when the relay itself is cancelled (server shutdown, client teardown) the
        # upstream must still get its close frame, or it holds the socket open.
        with anyio.CancelScope(shield=True):
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            with anyio.move_on_after(5):
                await up.close()


# --- http proxy ----------------------------------------------------------

COOKIE = "slc_preview"
HOST_COOKIE = "__Host-" + COOKIE
STATE_COOKIE = "slc_preview_state"
HOST_STATE_COOKIE = "__Host-" + STATE_COOKIE
STATE_TTL = 300
# compared lowercased: never forward any of these upstream nor let the upstream set one
COOKIES = frozenset({COOKIE, HOST_COOKIE.lower(), STATE_COOKIE, HOST_STATE_COOKIE.lower()})
_NONCE = re.compile(r"[A-Za-z0-9_-]{22,64}")


def preview_cookie_name(https: bool) -> str:
    """`__Host-slc_preview` on https, plain `slc_preview` on http.

    Why: a sibling preview's JS can set a parent-domain `slc_preview` holding the attacker's own valid
    token for a shared preview host, which would authorize the victim as the attacker. A browser only
    accepts a `__Host-` cookie from a Secure response with Path=/ and no Domain, so nothing else can plant
    it. The prefix needs Secure, so plain http keeps the unprefixed name (local only)."""
    return HOST_COOKIE if https else COOKIE


def state_cookie_name(https: bool) -> str:
    """The handoff state cookie; named by the same rule as the preview cookie, for the same reason."""
    return HOST_STATE_COOKIE if https else STATE_COOKIE


AUTH_PATH = "/__slcloud/auth"
START_PATH = "/__slcloud/start"
HOP = frozenset({"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
                 "trailer", "trailers", "transfer-encoding", "upgrade", "proxy-connection"})
DROP_IN = HOP | {"host", "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip"}
# Clear-Site-Data "cookies" clears cookies for the whole registrable domain, the app's __Host-sid
# included, so an untrusted dev server must never send it through the preview.
# Upstream caching headers are replaced: a reused response skips the session/ACL gate, so it must never sit in
# a shared cache (another viewer) nor be reused by the browser without revalidating (after sign-out).
CACHE_DROP = frozenset({"cache-control", "expires", "pragma"})
OUT_DROP = frozenset({"clear-site-data"}) | CACHE_DROP
# private: no shared cache keeps it; no-cache: every reuse revalidates through the gate (ETag/304 still work).
PROXY_CACHE = (b"cache-control", b"private, no-cache")


def _named_in_connection(headers) -> set[str]:
    out: set[str] = set()
    for k, v in headers:
        if k.lower() == b"connection":
            out |= {t.strip().lower() for t in v.decode("latin-1").split(",") if t.strip()}
    return out


def _hdr(scope: Scope, name: bytes) -> str:
    for k, v in scope["headers"]:
        if k.lower() == name:
            return v.decode("latin-1")
    return ""


def _cookie_values(scope: Scope, name_: str = COOKIE) -> list[str]:
    """Every value of the cookie `name_`, in order. On http, preview JS can set one for the parent
    domain, which the browser sends alongside (often before) the host-only one, so the caller tries each."""
    out = []
    for k, v in scope["headers"]:
        if k.lower() == b"cookie":
            for part in v.decode("latin-1").split(";"):
                name, _, val = part.strip().partition("=")
                if name == name_ and val:
                    out.append(val)
    return out


def _strip_cookie(value: bytes) -> bytes:
    parts = [p for p in value.decode("latin-1").split(";") if p.strip().partition("=")[0].strip().lower() not in COOKIES]
    return ";".join(parts).strip().encode("latin-1")


def _set_cookie_ok(value: bytes) -> bool:
    attrs = [a.strip().lower() for a in value.decode("latin-1").split(";")]
    if any(a.partition("=")[0].strip() == "domain" for a in attrs[1:]):
        return False  # cookie tossing onto the parent domain
    return attrs[0].partition("=")[0].strip() not in COOKIES


class _NoCookies(http.cookiejar.CookieJar):
    """A jar that keeps nothing: the pooled client is shared by every viewer and preview port."""

    def __init__(self) -> None:
        super().__init__(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))

    def set_cookie(self, cookie) -> None:  # noqa: D102 - belt and braces over the policy
        return None


_LOCAL = {"localhost", "127.0.0.1", "[::1]"}


def _rewrite_location(value: bytes, upstream: str, port: int, origin: str) -> bytes:
    """An absolute URL pointing at the upstream itself (localhost, loopback or the container on the
    proxied port) is moved onto the public preview origin; anything else is returned unchanged."""
    try:
        text = value.decode("latin-1")
        u = urlsplit(text.strip())
        if u.scheme.lower() not in ("http", "https", "") or not u.netloc or "@" in u.netloc:
            return value
        host, uport = (u.hostname or "").lower(), u.port
    except ValueError:
        return value
    if ":" in host:
        host = f"[{host}]"
    up_host = upstream.rpartition(":")[0].lower()
    if host not in _LOCAL and host != up_host:
        return value
    if uport != port and not (uport is None and port == 80):
        return value
    rest = u.path + ("?" + u.query if u.query else "") + ("#" + u.fragment if u.fragment else "")
    return (origin + rest).encode("latin-1")


async def _text(send: Send, status: int, body: str, ctype: str = "text/html; charset=utf-8") -> None:
    data = body.encode()
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", ctype.encode()), (b"content-length", str(len(data)).encode()),
        (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": data})


def make_preview_app(domain: str, key: bytes, public_url: str,
                     resolve: Callable[[str, int], str | None],
                     announced: Callable[[str], set[int]],
                     can_view: Callable[[str, str], bool],
                     client: httpx.AsyncClient | None = None,
                     run_ref: Callable[[str], str] | None = None,
                     session_ok: Callable[[str, str], bool] | None = None) -> ASGIApp:
    """`session_ok(member, ref)` says whether the web session a cookie was minted from is still live; it
    defaults to `can_view.session_ok` (set by store_resolvers). With neither, every cookie is refused."""
    public = public_url.rstrip("/")
    live = session_ok or getattr(can_view, "session_ok", None) or (lambda m, s: False)
    callback = callback_app(domain, key, public)
    own: list[httpx.AsyncClient] = []

    def _client() -> httpx.AsyncClient:
        if client is not None:
            return client
        if not own:
            own.append(httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=None), follow_redirects=False,
                                         cookies=_NoCookies()))
        return own[0]

    async def aclose() -> None:
        while own:
            await own.pop().aclose()

    async def deny(scope: Scope, send: Send, status: int, ws_code: int, tid: str = "") -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": ws_code})
        elif status == 503:
            ref = html.escape(quote(run_ref(tid) if run_ref else tid, safe="/"))
            await _text(send, 503, "<!doctype html><title>Preview stopped</title><h1>Preview stopped</h1>"
                        '<p>This run is not running, so nothing is listening on this port.</p>'
                        "<p>Dev servers must listen on 0.0.0.0, not only on localhost.</p>"
                        f'<p><a href="{html.escape(public)}/runs/{ref}">Open the run</a></p>')
        else:
            await _text(send, 404, "<!doctype html><title>Preview not found</title><h1>Preview not found</h1>")

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            return
        raw_host = _hdr(scope, b"host").lower()
        host = bare_host(raw_host)
        parsed = parse_preview_host(raw_host, domain)
        if parsed is None:
            return await deny(scope, send, 404, 4404)
        tid, port = parsed
        path = scope["path"]
        if scope["type"] == "http" and path in (AUTH_PATH, START_PATH):
            if callback is None:
                return await deny(scope, send, 404, 4404)
            return await callback(scope, receive, send)

        # On https only the __Host- name is read: an unprefixed one may be planted by a sibling preview.
        toks = _cookie_values(scope, preview_cookie_name(_proto(scope, public) == "https"))[:8]

        def cookie_claims() -> dict | None:
            # The first value that verifies for this host wins; a shadowing parent-domain cookie is skipped.
            for tok in toks:
                c = verify(key, tok, _now())
                # A cookie without "s" predates session binding and is treated as no cookie.
                if (c and c.get("p") == "cookie" and c.get("h") == host and c.get("t") == tid
                        and isinstance(c.get("m"), str) and isinstance(c.get("s"), str) and c["s"]):
                    return c
            return None

        async def session_live_(c: dict) -> bool:
            # The resolvers hit SQLite synchronously; keep them off the event loop.
            return await run_in_threadpool(live, c["m"], c["s"])

        async def allowed(member: str) -> bool:
            return (await run_in_threadpool(can_view, member, tid)
                    and port in await run_in_threadpool(announced, tid))

        claims = cookie_claims()
        if claims and not await session_live_(claims):
            claims = None  # signed out, expired or another account: same path as no cookie
        if not claims:
            if scope["type"] == "websocket":
                return await deny(scope, send, 404, 4401)
            # The raw path, as the proxy forwards it: the decoded one would turn %2F, %3F or %23 into
            # structure and land the viewer on another URL after sign-in. safe_to still guards it.
            to = "/" + (scope.get("raw_path") or path.encode()).decode("latin-1").lstrip("/")
            if scope.get("query_string"):
                to += "?" + scope["query_string"].decode("latin-1")
            on_https, secure = _https_flags(scope, public)
            loc, set_state = auth_start(public, raw_host, to, on_https, secure,
                                        _cookie_values(scope, state_cookie_name(on_https)))
            await send({"type": "http.response.start", "status": 302, "headers": [
                (b"location", loc.encode("latin-1")), (b"set-cookie", set_state.encode("latin-1")),
                (b"cache-control", b"no-store"), (b"content-length", b"0")]})
            return await send({"type": "http.response.body", "body": b""})
        if not await allowed(claims["m"]):
            return await deny(scope, send, 404, 4404)
        upstream = await run_in_threadpool(resolve, tid, port)
        if upstream is None:
            return await deny(scope, send, 503, 4404, tid)

        raw = scope.get("raw_path") or path.encode()
        if not raw.startswith(b"/"):
            raw = b"/" + raw
        qs = scope.get("query_string") or b""
        if scope["type"] == "websocket":
            pq = raw.decode("latin-1") + ("?" + qs.decode("latin-1") if qs else "")

            async def still_ok() -> bool:
                # Same checks as the HTTP path, so a revoked share, sign-out or expired cookie ends the socket.
                c = cookie_claims()
                return (bool(c) and c["m"] == claims["m"] and c["s"] == claims["s"]
                        and await session_live_(c) and await allowed(c["m"]))

            return await relay_ws(scope, receive, send, upstream, pq, port, _proto(scope, public),
                                  still_ok=still_ok)

        drop = DROP_IN | _named_in_connection(scope["headers"])
        headers: list[tuple[bytes, bytes]] = []
        for k, v in scope["headers"]:
            n = k.decode("latin-1").lower()
            if n in drop:
                continue
            if n == "cookie":
                v = _strip_cookie(v)
                if not v:
                    continue
            headers.append((k, v))
        headers += [(b"host", f"localhost:{port}".encode()), (b"x-forwarded-host", raw_host.encode("latin-1")),
                    (b"x-forwarded-proto", _proto(scope, public).encode())]
        client_ip = (scope.get("client") or ("", 0))[0]
        if client_ip:
            headers.append((b"x-forwarded-for", client_ip.encode()))

        # receive() is read by one task at a time: body() until the request body is done, then the watcher.
        body_done = anyio.Event()

        async def body():
            while True:
                msg = await receive()
                if msg["type"] == "http.disconnect":
                    # Raise, not return: a return would end the upstream body well-framed but truncated.
                    raise ClientDisconnect()
                if msg.get("body"):
                    yield msg["body"]
                if not msg.get("more_body"):
                    body_done.set()
                    return

        url = httpx.URL(f"http://{upstream}").copy_with(raw_path=raw + (b"?" + qs if qs else b""))
        # GET/HEAD carry a body only when the client framed one; a bare GET stays bodiless.
        has_body = (scope["method"] not in ("GET", "HEAD") or _hdr(scope, b"transfer-encoding")
                    or _hdr(scope, b"content-length").strip() not in ("", "0"))
        if not has_body:
            body_done.set()

        async def forward() -> None:
            started = False
            try:
                c = _client()
                # A bare Request, not c.build_request: the client's cookie jar must never be merged in.
                req = httpx.Request(scope["method"], url, headers=headers, content=body() if has_body else None)
                req.extensions["timeout"] = c.timeout.as_dict()
                resp = await c.send(req, stream=True)
                origin = f"{_proto(scope, public)}://{raw_host}"
                try:
                    out_drop = HOP | OUT_DROP | _named_in_connection(resp.headers.raw)
                    out = []
                    for k, v in resp.headers.raw:
                        n = k.decode("latin-1").lower()
                        if n in out_drop or (n == "set-cookie" and not _set_cookie_ok(v)):
                            continue
                        if n in ("location", "content-location"):
                            v = _rewrite_location(v, upstream, port, origin)
                        out.append((k, v))
                    out.append(PROXY_CACHE)
                    await send({"type": "http.response.start", "status": resp.status_code, "headers": out})
                    started = True
                    async for chunk in resp.aiter_raw():
                        await send({"type": "http.response.body", "body": chunk, "more_body": True})
                    await send({"type": "http.response.body", "body": b""})
                finally:
                    with anyio.CancelScope(shield=True):
                        await resp.aclose()
            except ClientDisconnect:
                return  # the client left mid-upload; the upstream request was aborted, nobody to answer
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if not started:
                    await deny(scope, send, 503, 4404, tid)
            except httpx.HTTPError:
                if not started:
                    await _text(send, 502, "preview upstream error", "text/plain; charset=utf-8")

        async def watch(scope_: anyio.CancelScope) -> None:
            # uvicorn's send() no-ops after a disconnect and never cancels the app, so an endless
            # upstream stream would hold its pool slot until the container dies. End it here.
            await body_done.wait()
            while (await receive())["type"] != "http.disconnect":
                pass
            scope_.cancel()

        async with anyio.create_task_group() as tg:
            tg.start_soon(watch, tg.cancel_scope)
            await forward()
            tg.cancel_scope.cancel()

    app.aclose = aclose  # type: ignore[attr-defined]
    return app


# --- store-backed resolvers ----------------------------------------------

def store_resolvers(store, settings):
    """(resolve, announced, can_view, run_ref) over the Store; see make_preview_app."""
    from .auth import Principal
    from .operator import is_operator
    from .runs import get_run

    def resolve(task: str, port: int) -> str | None:
        c = live_container(store, task)
        return f"{c}:{port}" if c else None

    def announced(task: str) -> set[int]:
        return announced_ports(store, task)

    key = preview_key(settings.master_key) if settings is not None else None

    def session_ok(member: str, ref: str) -> bool:
        # Signing out, expiry or a different account ends preview access (previews.session_ref).
        try:
            return key is not None and session_live(store, key, member, ref, _now())
        except Exception:
            return False

    def can_view(member: str, task: str) -> bool:
        try:
            rows = store.query(
                "SELECT m.workspace, m.role, m.handle, m.locked, m.removed FROM members m WHERE m.id=? AND "
                "NOT EXISTS (SELECT 1 FROM workspaces w WHERE w.id=m.workspace AND w.deleted_at IS NOT NULL)",
                (member,))
            if not rows or rows[0]["locked"] or rows[0]["removed"]:
                return False
            r = rows[0]
            who = Principal(workspace=r["workspace"], role=r["role"], member=member, handle=r["handle"])
            try:
                get_run(store, who, task, need="view")
                return True
            except Exception:
                pass
            # Operators view any workspace's runs (operator_routes._as_operator), so they open its previews too.
            if not is_operator(store, member):
                return False
            ws = store.query("SELECT workspace FROM tasks WHERE id=?", (task,))
            if not ws:
                return False
            get_run(store, Principal(workspace=ws[0]["workspace"], role="admin", member=member, handle=r["handle"]),
                    task, need="view")
            return True
        except Exception:
            return False

    def run_ref(task: str) -> str:
        rows = store.query("SELECT t.name, m.handle FROM tasks t LEFT JOIN members m ON m.id=t.owner "
                           "WHERE t.id=?", (task,))
        if rows and rows[0]["handle"]:
            return f"{rows[0]['handle']}/{rows[0]['name']}"
        return task

    can_view.session_ok = session_ok  # type: ignore[attr-defined]  # make_preview_app picks it up
    return resolve, announced, can_view, run_ref
