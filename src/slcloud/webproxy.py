"""Reverse proxy from the front app to the Next.js web app: streams both ways, never open.

The target is always the configured upstream plus the request's own path, so a request can
never choose the host. Hop-by-hop headers, `authorization` and client-supplied forwarding
headers are dropped on the way in; hop-by-hop headers and `set-cookie` on the way out.
"""

from __future__ import annotations

import httpx
from starlette.types import ASGIApp, Receive, Scope, Send

HOP = frozenset({"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
                 "trailer", "trailers", "transfer-encoding", "upgrade", "proxy-connection"})
DROP_IN = HOP | {"host", "authorization", "forwarded", "x-forwarded-for", "x-forwarded-host",
                 "x-forwarded-proto", "x-real-ip"}
DROP_OUT = HOP | {"set-cookie"}
SECURITY = {"cache-control": "no-store", "x-frame-options": "DENY"}


def _named_in_connection(headers: list[tuple[bytes, bytes]]) -> set[str]:
    out: set[str] = set()
    for k, v in headers:
        if k.lower() == b"connection":
            out |= {t.strip().lower() for t in v.decode("latin-1").split(",") if t.strip()}
    return out


def make_proxy(upstream: str, client: httpx.AsyncClient | None = None) -> ASGIApp:
    """The proxy app. Without `client` it makes one AsyncClient on first use and reuses it (connection
    pooling); `await app.aclose()` closes that client at shutdown, and a later request makes a new one."""
    base = httpx.URL(upstream.rstrip("/"))
    own: list[httpx.AsyncClient] = []

    def _client() -> httpx.AsyncClient:
        if client is not None:
            return client
        if not own:
            own.append(httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=None)))
        return own[0]

    async def aclose() -> None:
        while own:
            await own.pop().aclose()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        path = scope["path"]
        immutable = path.startswith("/_next/")  # hashed assets keep the web app's own caching
        c = _client()
        drop = DROP_IN | _named_in_connection(scope["headers"])
        headers = [(k, v) for k, v in scope["headers"] if k.decode("latin-1").lower() not in drop]
        if not any(k.lower() == b"accept-encoding" for k, _ in headers):
            headers.append((b"accept-encoding", b"identity"))  # bodies pass raw: never decode for a client that can't
        client_ip = (scope.get("client") or ("", 0))[0]
        if client_ip:
            headers.append((b"x-forwarded-for", client_ip.encode()))
        headers.append((b"x-forwarded-proto", scope.get("scheme", "http").encode()))

        async def body():
            while True:
                msg = await receive()
                if msg["type"] == "http.disconnect":
                    return
                if msg.get("body"):
                    yield msg["body"]
                if not msg.get("more_body"):
                    return

        raw = scope.get("raw_path") or path.encode()
        if not raw.startswith(b"/"):
            raw = b"/" + raw
        url = base.copy_with(raw_path=raw + (b"?" + scope["query_string"] if scope.get("query_string") else b""))
        started = False
        try:
            req = c.build_request(scope["method"], url, headers=headers,
                                  content=body() if scope["method"] not in ("GET", "HEAD") else None)
            resp = await c.send(req, stream=True)
            try:
                out_drop = DROP_OUT | {t for t in _named_in_connection(
                    [(k, v) for k, v in resp.headers.raw])}
                out = [(k, v) for k, v in resp.headers.raw if k.decode("latin-1").lower() not in out_drop]
                if not immutable:
                    out = [(k, v) for k, v in out if k.decode("latin-1").lower() not in SECURITY]
                    out += [(k.encode(), v.encode()) for k, v in SECURITY.items()]
                else:
                    out = [(k, v) for k, v in out if k.lower() != b"x-frame-options"]
                    out.append((b"x-frame-options", b"DENY"))
                await send({"type": "http.response.start", "status": resp.status_code, "headers": out})
                started = True
                async for chunk in resp.aiter_raw():
                    await send({"type": "http.response.body", "body": chunk, "more_body": True})
                await send({"type": "http.response.body", "body": b""})
            finally:
                await resp.aclose()
        except httpx.HTTPError:
            if started:
                return  # headers are out: the truncated body is the only signal left
            data = b"web app unavailable"
            await send({"type": "http.response.start", "status": 502, "headers": [
                (b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(data)).encode()),
                (b"cache-control", b"no-store"), (b"x-frame-options", b"DENY")]})
            await send({"type": "http.response.body", "body": data})

    app.aclose = aclose  # type: ignore[attr-defined]
    return app
