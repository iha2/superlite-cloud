"""The web proxy and the front app's routing: streaming, header hygiene, no open proxy."""

import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from slcloud import app as slapp
from slcloud import webproxy
from slcloud.config import Settings, load_settings


def _scope(path="/runs", method="GET", headers=(), query=b"", raw=None):
    return {"type": "http", "method": method, "path": path, "raw_path": raw or path.encode(),
            "query_string": query, "scheme": "http", "client": ("9.9.9.9", 1),
            "headers": [(k.encode(), v.encode()) for k, v in headers]}


async def _call(app, scope, body=b""):
    msgs, sent = [], []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(m):
        msgs.append(m)

    await app(scope, receive, send)
    return msgs


class _Body(httpx.AsyncByteStream):
    def __init__(self, data=b""):
        self.data = data

    async def __aiter__(self):
        yield self.data


def _resp(status=200, headers=None, content=b""):
    return httpx.Response(status, headers=headers, stream=_Body(content))


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _hdrs(msg):
    return {k.decode(): v.decode() for k, v in msg["headers"]}


def test_streams_and_headers():
    gate = asyncio.Event
    seen = {}

    class Stream(httpx.AsyncByteStream):
        def __init__(self, release):
            self.release = release

        async def __aiter__(self):
            yield b"one"
            seen["first_sent"] = True
            await self.release.wait()  # the proxy must have passed "one" on before this ends
            yield b"two"

    async def run():
        release = gate()
        got = []

        def handler(request):
            seen["req"] = request
            return httpx.Response(200, headers=[("set-cookie", "sid=evil"), ("set-cookie", "b=1"),
                                                ("connection", "x-secret"), ("x-secret", "1"),
                                                ("keep-alive", "1"), ("x-keep", "yes")],
                                  stream=Stream(release))

        proxy = webproxy.make_proxy("http://web:3000", _client(handler))

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(m):
            got.append(m)
            if m["type"] == "http.response.body" and m["body"] == b"one":
                assert "two" not in [x.get("body") for x in got]
                release.set()

        await proxy(_scope(), receive, send)
        return got

    msgs = asyncio.run(run())
    start = msgs[0]
    names = {k.decode().lower() for k, _ in start["headers"]}
    assert "set-cookie" not in names
    assert not names & {"connection", "keep-alive", "x-secret"}
    assert "x-keep" in names
    bodies = [m["body"] for m in msgs[1:] if m["body"]]
    assert bodies == [b"one", b"two"]


def test_security_headers():
    def handler(request):
        return _resp(200, {"cache-control": "public, max-age=9", "x-frame-options": "ALLOWALL"}, b"hi")

    proxy = webproxy.make_proxy("http://web:3000", _client(handler))
    page = asyncio.run(_call(proxy, _scope("/runs")))[0]
    h = _hdrs(page)
    assert h["cache-control"] == "no-store" and h["x-frame-options"] == "DENY"
    asset = asyncio.run(_call(proxy, _scope("/_next/static/a.js")))[0]
    h = _hdrs(asset)
    assert h["cache-control"] == "public, max-age=9" and h["x-frame-options"] == "DENY"


def test_upstream_down_is_502():
    def handler(request):
        raise httpx.ConnectError("down")

    proxy = webproxy.make_proxy("http://web:3000", _client(handler))
    msgs = asyncio.run(_call(proxy, _scope("/runs")))
    assert msgs[0]["status"] == 502 and msgs[1]["body"] == b"web app unavailable"
    assert _hdrs(msgs[0])["cache-control"] == "no-store"


def test_request_headers_filtered_and_target_fixed():
    seen = []

    def handler(request):
        seen.append(request)
        return _resp(204)

    proxy = webproxy.make_proxy("http://web:3000", _client(handler))
    asyncio.run(_call(proxy, _scope(
        "/runs", headers=[("authorization", "Bearer t"), ("cookie", "sid=a"), ("connection", "x-h, close"),
                          ("x-h", "1"), ("x-forwarded-for", "6.6.6.6"), ("host", "evil.com"),
                          ("x-keep", "1")], query=b"a=1&b=2")))
    r = seen[0]
    assert str(r.url) == "http://web:3000/runs?a=1&b=2"
    assert "authorization" not in r.headers and "x-h" not in r.headers and r.headers["connection"] != "x-h, close"
    assert r.headers["accept-encoding"] == "identity"
    assert r.headers["cookie"] == "sid=a" and r.headers["x-keep"] == "1"
    assert r.headers["x-forwarded-for"] == "9.9.9.9"
    assert r.headers["host"] == "web:3000"


@pytest.mark.parametrize("path,raw", [("//evil.com/x", b"//evil.com/x"), ("/@evil.com", b"/@evil.com"),
                                      ("/", b"http://evil.com/")])
def test_no_open_proxy(path, raw):
    seen = []

    def handler(request):
        seen.append(request)
        return _resp(204)

    proxy = webproxy.make_proxy("http://web:3000", _client(handler))
    asyncio.run(_call(proxy, _scope(path, raw=raw)))
    assert seen[0].url.host == "web" and seen[0].url.port == 3000


def test_post_body_forwarded():
    seen = []

    def handler(request):
        seen.append(request.content)
        return _resp(200)

    proxy = webproxy.make_proxy("http://web:3000", _client(handler))
    asyncio.run(_call(proxy, _scope("/signin", "POST"), body=b"x=1"))
    assert seen == [b"x=1"]


def _front(tmp_path, monkeypatch):
    hits = []

    async def stub(scope, receive, send):
        hits.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"proxied"})

    monkeypatch.setattr(webproxy, "make_proxy", lambda upstream, client=None: stub)
    s = Settings(data_dir=str(tmp_path / "d"), db_path=str(tmp_path / "d" / "x.db"),
                 work_dir=str(tmp_path / "w"), master_key="k", sandbox="process")
    return slapp.build(s, runner=object()), hits


def test_never_forwards_api(tmp_path, monkeypatch):
    app, hits = _front(tmp_path, monkeypatch)
    with TestClient(app) as c:
        assert c.get("/api/x").status_code == 401
        assert c.post("/mcp", json={}).status_code == 401
        assert c.get("/web/api/me").status_code == 401  # answered by Python, cookie contract
        assert c.get("/runsX").status_code == 401  # not a page path: bearer app
        assert hits == []
        for p in ("/", "/signin", "/runs/a/b", "/tokens", "/setup", "/_next/static/x.js", "/favicon.ico"):
            assert c.get(p).text == "proxied", p
        assert hits[0] == "/" and len(hits) == 7


def test_brand_routes_only_exact_path_and_children_to_web(tmp_path, monkeypatch):
    app, hits = _front(tmp_path, monkeypatch)
    with TestClient(app) as c:
        assert c.get("/brand").text == "proxied"
        assert c.get("/brand/orchestration.svg").text == "proxied"
        assert c.get("/brandx").status_code == 401
        assert c.get("/brandx/orchestration.svg").status_code == 401
    assert hits == ["/brand", "/brand/orchestration.svg"]


def test_web_urls_from_env():
    base = {"SLCLOUD_MASTER_KEY": "k"}
    s = load_settings(base)
    assert (s.web_url, s.internal_url) == ("http://web:3000", "http://server:8787")
    s = load_settings({**base, "SLCLOUD_WEB_URL": "http://w:1", "SLCLOUD_INTERNAL_URL": "http://s:2"})
    assert (s.web_url, s.internal_url) == ("http://w:1", "http://s:2")
