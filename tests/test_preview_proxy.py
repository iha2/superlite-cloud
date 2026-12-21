import asyncio
import threading
import time
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import websockets
import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.responses import RedirectResponse
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from slcloud.preview import callback_app, make_preview_app, relay_ws, store_resolvers
from slcloud.previews import preview_key, sign, verify


DOMAIN = "preview.localhost"
TID = "t_0123456789ab"
HOST = "0123456789ab-3000.preview.localhost"
KEY = preview_key("master")
PUBLIC = "http://app.localhost:8787"


SREF = "sref-live"


def cookie(host=HOST, member="mem_1", tid=TID, ttl=3600, now=None, purpose="cookie", s=SREF):
    claims = {"p": purpose, "h": host, "m": member, "t": tid}
    if s is not None:
        claims["s"] = s
    return sign(KEY, claims, ttl, time.time() if now is None else now)


LIVE = {SREF}


def live_session(m, s):
    return s in LIVE


SEEN: dict = {}


async def echo(request):
    SEEN.update(headers=dict(request.headers), path=request.url.path, qs=request.url.query)
    return PlainTextResponse("hello")


async def setc(request):
    r = Response("x")
    r.raw_headers.append((b"set-cookie", b"a=1; Domain=preview.localhost"))
    r.raw_headers.append((b"set-cookie", b"b=2; Path=/"))
    r.raw_headers.append((b"set-cookie", b"slc_preview=evil; Path=/"))
    return r


async def big(request):
    async def gen():
        for _ in range(32):
            yield b"x" * 65536
    return StreamingResponse(gen(), media_type="application/octet-stream")


async def clear(request):
    r = Response("x")
    r.raw_headers.append((b"clear-site-data", b'"cookies", "storage"'))
    return r


async def cached(request):
    return Response("x", headers={"Cache-Control": "public, max-age=3600", "Expires": "Thu, 01 Jan 2099 00:00:00 GMT",
                                  "Pragma": "public", "ETag": '"v1"', "Last-Modified": "Mon, 01 Jan 2024 00:00:00 GMT"})


UPSTREAM = Starlette(routes=[Route("/", echo), Route("/p", echo), Route("/setc", setc), Route("/big", big),
                             Route("/clear", clear), Route("/cached", cached)])


def build(*, resolve=None, announced=None, can_view=None, upstream=UPSTREAM, run_ref=None, public=PUBLIC,
          session_ok=live_session):
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=upstream))
    return make_preview_app(
        DOMAIN, KEY, public,
        resolve or (lambda t, p: "127.0.0.1:41234"),
        announced or (lambda t: {3000}),
        can_view or (lambda m, t: True),
        client=client, run_ref=run_ref, session_ok=session_ok)


def get(app, path="/", host=HOST, cookies="auto", headers=None, name="slc_preview"):
    h = {"host": host, **(headers or {})}
    if cookies == "auto":
        cookies = cookie()
    if cookies:
        h["cookie"] = h.get("cookie", "") + f"{name}={cookies}"

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://x") as c:
            return await c.get(path, headers=h)
    return asyncio.run(go())


def test_no_cookie_redirects():
    r = get(build(), "/", cookies=None)
    assert r.status_code == 302
    loc = r.headers["location"]
    assert loc.startswith(f"{PUBLIC}/web/api/preview-auth?host={HOST}&to=%2F&n=")
    n = parse_qs(urlsplit(loc).query)["n"][0]
    sc = r.headers["set-cookie"]
    assert sc.startswith(f"slc_preview_state={n};") and len(n) >= 22
    assert "HttpOnly" in sc and "Max-Age=300" in sc and "Path=/" in sc and "samesite=lax" in sc.lower()
    assert "Domain" not in sc and "Secure" not in sc


@pytest.mark.parametrize("raw,want", [(b"/a%2Fb", "/a%2Fb?x=1"), (b"/search/a%3Fb", "/search/a%3Fb?x=1"),
                                      (b"/x%23y", "/x%23y?x=1"), (b"/100%25", "/100%25?x=1")])
def test_redirect_to_keeps_the_raw_path(raw, want):
    from urllib.parse import unquote
    sent = []

    async def go():
        async def send(m):
            sent.append(m)

        async def receive():
            return {"type": "http.disconnect"}
        scope = {"type": "http", "method": "GET", "path": unquote(raw.decode()), "raw_path": raw,
                 "query_string": b"x=1", "headers": [(b"host", HOST.encode())], "scheme": "http"}
        await build()(scope, receive, send)
    asyncio.run(go())
    loc = dict(sent[0]["headers"])[b"location"].decode()
    assert parse_qs(urlsplit(loc).query)["to"] == [want]


def test_redirect_to_is_local_path():
    sent = []

    async def go():
        async def send(m):
            sent.append(m)

        async def receive():
            return {"type": "http.disconnect"}
        scope = {"type": "http", "method": "GET", "path": "//evil.com/a", "raw_path": b"//evil.com/a",
                 "query_string": b"b=1", "headers": [(b"host", HOST.encode())], "scheme": "http"}
        await build()(scope, receive, send)
    asyncio.run(go())
    loc = dict(sent[0]["headers"])[b"location"].decode()
    assert sent[0]["status"] == 302
    assert parse_qs(urlsplit(loc).query)["to"] == ["/evil.com/a?b=1"]


def test_cookie_other_host():
    r = get(build(), cookies=cookie(host="0123456789ab-4000.preview.localhost"))
    assert r.status_code == 302


def test_cookie_other_task_or_expired():
    assert get(build(), cookies=cookie(tid="t_aaaaaaaaaaaa")).status_code == 302
    assert get(build(), cookies=cookie(now=time.time() - 7200)).status_code == 302


def test_shadowing_parent_domain_cookie_does_not_hide_the_valid_one():
    # Preview JS can set `slc_preview` for the parent domain; the browser sends it before ours.
    bad = cookie(host="0123456789ab-4000.preview.localhost")
    r = get(build(), cookies=None, headers={"cookie": f"slc_preview={bad}; slc_preview=junk; slc_preview={cookie()}"})
    assert r.status_code == 200


def test_handoff_token_is_not_a_cookie():
    assert get(build(), cookies=cookie(purpose="handoff")).status_code == 302


def test_no_view_404():
    views = iter([True, False])
    app = build(can_view=lambda m, t: next(views))
    assert get(app).status_code == 200
    r = get(app)
    assert r.status_code == 404 and "Preview not found" in r.text


def test_unannounced_404():
    r = get(build(announced=lambda t: {5173}))
    assert r.status_code == 404 and "Preview not found" in r.text


def test_foreign_host_404():
    assert get(build(), host="evil.com").status_code == 404


def test_stopped_503():
    r = get(build(resolve=lambda t, p: None))
    assert r.status_code == 503 and "Preview stopped" in r.text
    assert f'href="{PUBLIC}/runs/{TID}"' in r.text and "listen on 0.0.0.0" in r.text


def test_connect_error_503():
    def boom(request):
        raise httpx.ConnectError("nope")
    client = httpx.AsyncClient(transport=httpx.MockTransport(boom))
    app = make_preview_app(DOMAIN, KEY, PUBLIC, lambda t, p: "127.0.0.1:1", lambda t: {3000},
                           lambda m, t: True, client=client, session_ok=live_session)
    r = get(app)
    assert r.status_code == 503 and "Preview stopped" in r.text


def test_cookie_stripped_and_host_rewritten():
    SEEN.clear()
    r = get(build(), "/p?x=1", headers={"cookie": "a=1; ", "x-forwarded-host": "spoof"})
    assert r.status_code == 200
    h = SEEN["headers"]
    assert "slc_preview" not in h.get("cookie", "")
    assert "a=1" in h["cookie"]
    assert h["host"] == "localhost:3000"
    assert h["x-forwarded-host"] == HOST
    assert h["x-forwarded-proto"] == "http"
    assert SEEN["qs"] == "x=1"


def test_only_preview_cookie_removed_entirely():
    SEEN.clear()
    get(build())
    assert "cookie" not in SEEN["headers"]


def test_set_cookie_domain_dropped():
    r = get(build(), "/setc")
    sc = r.headers.get_list("set-cookie")
    assert sc == ["b=2; Path=/"]


def test_clear_site_data_dropped():
    r = get(build(), "/clear")
    assert r.status_code == 200 and "clear-site-data" not in r.headers


def test_upstream_caching_replaced_by_private_no_cache():
    # A reused response skips the session/ACL gate: a shared cache must never keep it, the browser must revalidate.
    r = get(build(), "/cached")
    assert r.status_code == 200
    assert r.headers.get_list("cache-control") == ["private, no-cache"]
    assert "expires" not in r.headers and "pragma" not in r.headers
    assert r.headers["etag"] == '"v1"' and r.headers["last-modified"] == "Mon, 01 Jan 2024 00:00:00 GMT"
    assert get(build(), "/").headers.get_list("cache-control") == ["private, no-cache"]


def test_streams_body():
    r = get(build(), "/big")
    assert r.status_code == 200 and len(r.content) == 32 * 65536


def _ws(app, host=HOST, ck="auto", name="slc_preview"):
    h = {"host": host}
    if ck == "auto":
        ck = cookie()
    if ck:
        h["cookie"] = f"{name}={ck}"
    return TestClient(app, base_url="http://x").websocket_connect("/ws?x=1", headers=h)


def _close_code(app, **kw):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as e:
        with _ws(app, **kw) as s:
            s.receive_text()
    return e.value.code


def test_ws_no_cookie_4401():
    assert _close_code(build(), ck=None) == 4401


def test_ws_no_view_4404():
    assert _close_code(build(can_view=lambda m, t: False)) == 4404


def test_ws_unannounced_4404():
    assert _close_code(build(announced=lambda t: set())) == 4404




def test_ws_relays_to_real_upstream():
    with Upstream(echo) as up:
        app = build(resolve=lambda t, p: f"127.0.0.1:{up.port}")
        with _ws(app) as s:
            s.send_text("hi")
            assert s.receive_text() == "hi"
        assert up.seen["path"] == "/ws?x=1"
        assert up.seen["headers"]["host"] == "localhost:3000"
        assert "slc_preview" not in str(up.seen["headers"])


def test_forwarded_proto_from_https_public_url():
    SEEN.clear()
    assert get(build(public="https://app.example.com"), name="__Host-slc_preview").status_code == 200
    assert SEEN["headers"]["x-forwarded-proto"] == "https"
    with Upstream(echo) as up:
        app = build(resolve=lambda t, p: f"127.0.0.1:{up.port}", public="https://app.example.com")
        with _ws(app, name="__Host-slc_preview") as s:
            s.send_text("hi")
            assert s.receive_text() == "hi"
        assert up.seen["headers"]["x-forwarded-proto"] == "https"


def _off_loop(calls, name, value):
    def f(*a):
        try:
            asyncio.get_running_loop()
            calls.append((name, "loop"))
        except RuntimeError:
            calls.append((name, "thread"))
        return value(*a) if callable(value) else value
    return f


def test_resolvers_run_off_event_loop():
    calls = []
    app = build(can_view=_off_loop(calls, "can_view", True), announced=_off_loop(calls, "announced", {3000}),
                resolve=_off_loop(calls, "resolve", "127.0.0.1:41234"))
    assert get(app).status_code == 200
    assert sorted(calls) == [("announced", "thread"), ("can_view", "thread"), ("resolve", "thread")]
    calls.clear()
    with Upstream(echo) as up:
        app = build(can_view=_off_loop(calls, "can_view", True), announced=_off_loop(calls, "announced", {3000}),
                    resolve=_off_loop(calls, "resolve", f"127.0.0.1:{up.port}"))
        with _ws(app) as s:
            s.send_text("hi")
            assert s.receive_text() == "hi"
    assert sorted(calls) == [("announced", "thread"), ("can_view", "thread"), ("resolve", "thread")]


def test_ws_stopped_closes():
    assert _close_code(build(resolve=lambda t, p: None)) == 4404


# --- relay_ws ---

class Upstream:
    """Real local websockets server running in its own thread and loop."""

    def __init__(self, handler, subprotocols=None):
        self.handler = handler
        self.subprotocols = subprotocols
        self.seen = {}
        self.closed = threading.Event()
        self.close_code = None
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        asyncio.set_event_loop(self.loop)

        async def h(ws):
            self.seen["headers"] = {k.lower(): v for k, v in ws.request.headers.items()}
            self.seen["path"] = ws.request.path
            self.seen["subprotocol"] = ws.subprotocol
            try:
                await self.handler(ws)
            finally:
                self.closed.set()

        async def main():
            self.server = await websockets.serve(
                h, "127.0.0.1", 0, subprotocols=self.subprotocols
            )
            self.port = self.server.sockets[0].getsockname()[1]
            self.ready.set()
            await self.server.wait_closed()

        self.loop.run_until_complete(main())

    def __enter__(self):
        self.thread.start()
        assert self.ready.wait(5)
        return self

    def __exit__(self, *a):
        self.loop.call_soon_threadsafe(self.server.close)
        self.thread.join(5)


async def echo(ws):
    async for m in ws:
        await ws.send(m)


async def echo(ws):
    async for m in ws:
        await ws.send(m)


def client_for(upstream, path_qs="/ws?x=1", host_port=3000):
    async def app(scope, receive, send):
        await relay_ws(scope, receive, send, upstream, path_qs, host_port)

    return TestClient(app)


def test_echo_text_and_bytes():
    with Upstream(echo) as up:
        with client_for(f"127.0.0.1:{up.port}").websocket_connect("/") as c:
            c.send_text("hi")
            assert c.receive_text() == "hi"
            c.send_bytes(b"\x00\x01")
            assert c.receive_bytes() == b"\x00\x01"
        assert up.seen["path"] == "/ws?x=1"


def test_subprotocol_passed():
    with Upstream(echo, subprotocols=["vite-hmr"]) as up:
        cl = client_for(f"127.0.0.1:{up.port}")
        with cl.websocket_connect("/", subprotocols=["vite-hmr"]) as c:
            assert c.accepted_subprotocol == "vite-hmr"
            c.send_text("a")
            assert c.receive_text() == "a"
        assert up.seen["subprotocol"] == "vite-hmr"


def test_upstream_down_closes_1011():
    cl = client_for("127.0.0.1:1")
    with cl.websocket_connect("/") as c:
        with pytest.raises(WebSocketDisconnect) as e:
            c.receive_text()
    assert e.value.code == 1011


def test_client_close_closes_upstream():
    with Upstream(echo) as up:
        with client_for(f"127.0.0.1:{up.port}").websocket_connect("/") as c:
            c.send_text("x")
            c.receive_text()
        assert up.closed.wait(20)  # returns on close; 5 s was tight under a loaded CI box


def test_cancelled_relay_still_closes_upstream():
    """A relay cancelled mid-stream (server shutdown, test client teardown) must still close upstream."""
    import anyio

    with Upstream(echo) as up:
        async def main():
            got = asyncio.Event()
            msgs = [{"type": "websocket.connect"}]

            async def receive():
                if msgs:
                    return msgs.pop(0)
                await asyncio.Event().wait()  # the client never says anything more

            async def send(m):
                if m["type"] == "websocket.accept":
                    got.set()

            scope = {"type": "websocket", "headers": [], "subprotocols": []}
            async with anyio.create_task_group() as tg:
                tg.start_soon(relay_ws, scope, receive, send, f"127.0.0.1:{up.port}", "/", 3000)
                await got.wait()
                await asyncio.sleep(0.05)
                tg.cancel_scope.cancel()

        asyncio.run(main())
        assert up.closed.wait(5)


def test_upstream_close_code_forwarded():
    async def closer(ws):
        await ws.close(4000, "bye")

    with Upstream(closer) as up:
        with client_for(f"127.0.0.1:{up.port}").websocket_connect("/") as c:
            with pytest.raises(WebSocketDisconnect) as e:
                c.receive_text()
    assert e.value.code == 4000


def test_no_cookie_forwarded():
    with Upstream(echo) as up:
        cl = client_for(f"127.0.0.1:{up.port}", host_port=3000)
        hdrs = {"cookie": "slc_preview=secret; theme=dark"}
        with cl.websocket_connect("/", headers=hdrs) as c:
            c.send_text("x")
            c.receive_text()
        h = up.seen["headers"]
        assert h["host"] == "localhost:3000"
        assert "slc_preview" not in h.get("cookie", "")
        assert "secret" not in str(h)
        assert "theme=dark" in h["cookie"]


def test_ws_drops_forwarding_and_connection_named_headers():
    from slcloud.preview import _ws_upstream_headers
    scope = {"type": "websocket", "scheme": "ws", "headers": [
        (b"host", HOST.encode()), (b"connection", b"Upgrade, X-Secret"), (b"x-secret", b"s"),
        (b"forwarded", b"for=1.2.3.4"), (b"x-real-ip", b"1.2.3.4"), (b"x-keep", b"k")]}
    names = [k for k, _ in _ws_upstream_headers(scope, 3000)]
    assert "forwarded" not in names and "x-real-ip" not in names and "x-secret" not in names
    assert "x-keep" in names


# --- callback_app ---

CB_HOST = "0123456789ab-3000.preview.localhost"


NONCE = "nonce-0123456789abcdefghij"
STATE = f"slc_preview_state={NONCE}; __Host-slc_preview_state={NONCE}"


def _cb(host=CB_HOST + ":8787", scheme="http", public="http://app.localhost:8787", state=STATE):
    return TestClient(callback_app(DOMAIN, KEY, public), base_url=f"{scheme}://{host}", follow_redirects=False,
                      headers={"cookie": state} if state else None)


def _handoff(host=CB_HOST, member="mem_1", p="handoff", ttl=60, tid=TID, s=SREF, n=NONCE, r=None):
    claims = {"p": p, "h": host, "m": member, "t": tid}
    if s is not None:
        claims["s"] = s
    if n is not None:
        claims["n"] = n
    if r is not None:
        claims["r"] = r
    return sign(KEY, claims, ttl, time.time())


def test_callback_sets_cookie():
    r = _cb().get("/__slcloud/auth", params={"t": _handoff(), "to": "/x?a=1"})
    assert r.status_code == 302 and r.headers["location"] == "/x?a=1"
    sc = r.headers["set-cookie"]
    assert sc.startswith("slc_preview=")
    assert "HttpOnly" in sc and "samesite=lax" in sc.lower() and "Path=/" in sc
    assert "Max-Age=43200" in sc and "Domain" not in sc and "Secure" not in sc
    d = verify(KEY, sc.split(";")[0].split("=", 1)[1], time.time())
    assert d == {"p": "cookie", "h": CB_HOST, "m": "mem_1", "t": TID, "s": SREF}


def test_callback_rejects_handoff_without_session_claim():
    assert _cb().get("/__slcloud/auth", params={"t": _handoff(s=None)}).status_code == 400


def test_callback_secure_on_https():
    r = _cb(scheme="https").get("/__slcloud/auth", params={"t": _handoff()})
    assert "Secure" in r.headers["set-cookie"]
    r = _cb(public="https://app.example.com").get("/__slcloud/auth", params={"t": _handoff()})
    assert "Secure" in r.headers["set-cookie"]


@pytest.mark.parametrize("to", ["//evil.com", "https://evil.com", "\\\\evil", "/\\evil", "x", ""])
def test_callback_to_must_be_path(to):
    r = _cb().get("/__slcloud/auth", params={"t": _handoff(), "to": to})
    assert r.status_code == 302 and r.headers["location"] == "/"


def test_callback_rejects():
    other = "0123456789ab-4000.preview.localhost"
    for t, host in ((_handoff(), other + ":8787"), (_handoff(ttl=-1), CB_HOST), ("nope", CB_HOST),
                    (_handoff(p="cookie"), CB_HOST), (_handoff(tid="t_aaaaaaaaaaaa"), CB_HOST)):
        r = _cb(host).get("/__slcloud/auth", params={"t": t})
        assert r.status_code == 400 and "set-cookie" not in r.headers


def test_callback_routed_through_app():
    r = TestClient(build(), base_url=f"http://{CB_HOST}", follow_redirects=False,
                   headers={"cookie": STATE}).get("/__slcloud/auth", params={"t": _handoff(), "to": "/p"})
    assert r.status_code == 302 and r.headers["location"] == "/p" and "slc_preview=" in r.headers["set-cookie"]


# --- store_resolvers ---

def test_store_resolvers(tmp_path):
    import json
    from slcloud import members as real_members
    from slcloud.engine import Engine
    from slcloud.previews import record_sandbox
    from slcloud.store import Store

    st = Store(str(tmp_path / "s.db"))
    eng = Engine(st)
    ids = {h: real_members.create_member(st, "w_ab12", h, f"{h}@example.com", "member") for h in ("chris", "pat", "sam")}
    ids["other"] = real_members.create_member(st, "w_zz", "other", "other@example.com", "member")
    from slcloud import repos, runs
    from slcloud.auth import Principal
    repos.add_repo(st, "w_ab12", "https://github.com/acme/app", ids["chris"])
    t = eng.submit("w_ab12", "https://github.com/acme/app", "Fix it", "claude", "main", owner=ids["chris"])
    runs.share(st, Principal("w_ab12", "member", ids["chris"], "chris"), t.id, "pat", "view")
    resolve, announced, can_view, run_ref = store_resolvers(st, None)

    assert resolve(t.id, 3000) is None
    record_sandbox(st, t.id, "slcloud-abc123")
    assert resolve(t.id, 3000) == "slcloud-abc123:3000"
    assert announced(t.id) == set()
    st.exec("INSERT INTO events(task, kind, data, at) VALUES(?,?,?,?)",
            (t.id, "preview", json.dumps({"port": 3000, "label": "app"}), "now"))
    assert announced(t.id) == {3000}

    assert can_view(ids["chris"], t.id) and can_view(ids["pat"], t.id)
    assert not can_view(ids["sam"], t.id) and not can_view(ids["other"], t.id)
    assert not can_view("m_nobody", t.id) and not can_view(ids["chris"], "t_nope")
    runs.unshare(st, Principal("w_ab12", "member", ids["chris"], "chris"), t.id, "pat")
    assert not can_view(ids["pat"], t.id)  # rechecked every call
    st.exec("UPDATE members SET locked=1 WHERE id=?", (ids["chris"],))
    assert not can_view(ids["chris"], t.id)
    assert run_ref(t.id) == f"chris/{t.name}" and run_ref("t_nope") == "t_nope"


def test_store_resolvers_operator_of_other_workspace(tmp_path):
    from slcloud import members as real_members, repos
    from slcloud.engine import Engine
    from slcloud.store import Store

    st = Store(str(tmp_path / "s.db"))
    owner = real_members.create_member(st, "w_ab12", "chris", "chris@example.com", "member")
    op = real_members.create_member(st, "w_op", "opal", "opal@example.com", "member")
    plain = real_members.create_member(st, "w_op", "olly", "olly@example.com", "member")
    st.exec("INSERT INTO operators(member,granted_by,at) VALUES(?,?,?)", (op, op, "now"))
    repos.add_repo(st, "w_ab12", "https://github.com/acme/app", owner)
    t = Engine(st).submit("w_ab12", "https://github.com/acme/app", "Fix it", "claude", "main", owner=owner)
    can_view = store_resolvers(st, None)[2]

    assert can_view(op, t.id) and not can_view(plain, t.id) and not can_view(op, "t_nope")
    st.exec("UPDATE members SET locked=1 WHERE id=?", (op,))
    assert not can_view(op, t.id)  # a locked operator is refused
    st.exec("UPDATE members SET locked=0 WHERE id=?", (op,))
    st.exec("DELETE FROM operators WHERE member=?", (op,))
    assert not can_view(op, t.id)  # rechecked every call: losing the role ends access


def test_operator_proxies_other_workspace_preview(tmp_path):
    import json
    from slcloud import members as real_members, repos
    from slcloud.engine import Engine
    from slcloud.previews import record_sandbox
    from slcloud.store import Store

    st = Store(str(tmp_path / "s.db"))
    owner = real_members.create_member(st, "w_ab12", "chris", "chris@example.com", "member")
    op = real_members.create_member(st, "w_op", "opal", "opal@example.com", "member")
    plain = real_members.create_member(st, "w_op", "olly", "olly@example.com", "member")
    st.exec("INSERT INTO operators(member,granted_by,at) VALUES(?,?,?)", (op, op, "now"))
    repos.add_repo(st, "w_ab12", "https://github.com/acme/app", owner)
    t = Engine(st).submit("w_ab12", "https://github.com/acme/app", "Fix it", "claude", "main", owner=owner)
    record_sandbox(st, t.id, "slcloud-abc123")
    st.exec("INSERT INTO events(task, kind, data, at) VALUES(?,?,?,?)",
            (t.id, "preview", json.dumps({"port": 3000}), "now"))
    from types import SimpleNamespace
    from slcloud import accounts
    from slcloud.previews import session_ref
    for m in (op, plain):
        st.exec("INSERT INTO web_sessions(sid_hash, member, expires) VALUES(?,?,?)",
                (accounts._sha("sid-" + m), m, time.time() + 3600))
    ref = {m: session_ref(KEY, accounts._sha("sid-" + m)) for m in (op, plain)}
    resolve, announced, can_view, run_ref = store_resolvers(st, SimpleNamespace(master_key="master"))
    assert resolve(t.id, 3000) == "slcloud-abc123:3000"
    host = f"{t.id.removeprefix('t_')}-3000.{DOMAIN}"
    app = build(resolve=resolve, announced=announced, can_view=can_view, run_ref=run_ref, session_ok=None)
    r = get(app, host=host, cookies=cookie(host=host, member=op, tid=t.id, s=ref[op]))
    assert r.status_code == 200 and r.text == "hello"
    assert get(app, host=host, cookies=cookie(host=host, member=plain, tid=t.id, s=ref[plain])).status_code == 404
    st.exec("DELETE FROM operators WHERE member=?", (op,))
    assert get(app, host=host, cookies=cookie(host=host, member=op, tid=t.id, s=ref[op])).status_code == 404


# --- upstream cookies never pool across viewers; upstream-local redirects are rewritten ---

def test_upstream_cookie_not_replayed_to_next_viewer():
    app = build()
    assert get(app, "/setc").headers.get_list("set-cookie") == ["b=2; Path=/"]
    SEEN.clear()
    get(app, "/p")
    assert "cookie" not in SEEN["headers"]


def test_own_client_keeps_no_cookies():
    from slcloud import preview as pv
    jar = pv._NoCookies()
    c = httpx.AsyncClient(cookies=jar)
    resp = httpx.Response(200, headers=[("set-cookie", "s=1; Path=/")],
                          request=httpx.Request("GET", "http://localhost:3000/"))
    c.cookies.extract_cookies(resp)
    assert len(c.cookies.jar) == 0


def _loc_app(location, public=PUBLIC, upstream="127.0.0.1:41234"):
    async def redir(request):
        return Response("", status_code=302, headers={"location": location, "content-location": location})
    return build(upstream=Starlette(routes=[Route("/r", redir)]), public=public,
                 resolve=lambda t, p: upstream)


@pytest.mark.parametrize("loc", [
    "http://localhost:3000/login?a=1#f", "http://127.0.0.1:3000/login?a=1#f",
    "https://localhost:3000/login?a=1#f", "http://[::1]:3000/login?a=1#f",
    "http://ctr_abc:3000/login?a=1#f",
])
def test_local_redirect_rewritten(loc):
    r = get(_loc_app(loc, upstream="ctr_abc:3000"), "/r", host=HOST + ":8787")
    assert r.status_code == 302
    assert r.headers["location"] == f"http://{HOST}:8787/login?a=1#f"
    assert r.headers["content-location"] == f"http://{HOST}:8787/login?a=1#f"


def test_local_redirect_uses_public_scheme():
    r = get(_loc_app("http://localhost:3000/x", public="https://app.example.com"), "/r", name="__Host-slc_preview")
    assert r.headers["location"] == f"https://{HOST}/x"


@pytest.mark.parametrize("loc", [
    "https://example.com/login", "/login?a=1", "login", "http://localhost:4000/login",
    "http://localhost/login", "//localhost:4000/x",
])
def test_other_redirects_untouched(loc):
    r = get(_loc_app(loc), "/r")
    assert r.headers["location"] == loc


# --- GET/HEAD bodies, websocket size limit, websocket access recheck ---

async def body_echo(request):
    b = await request.body()
    return PlainTextResponse(f"{request.method}|{request.headers.get('transfer-encoding', '')}|"
                             f"{request.headers.get('content-length', '')}|{b.decode()}")


BODY_UP = Starlette(routes=[Route("/b", body_echo, methods=["GET", "HEAD", "POST"])])


def _req(app, method, content=None, headers=None):
    h = {"host": HOST, "cookie": f"slc_preview={cookie()}", **(headers or {})}

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://x") as c:
            return await c.request(method, "/b", content=content, headers=h)
    return asyncio.run(go())


def test_get_with_body_is_forwarded():
    r = _req(build(upstream=BODY_UP), "GET", content=b"q=1")
    assert r.text == "GET||3|q=1"


def test_bodiless_get_sends_no_body_or_chunking():
    r = _req(build(upstream=BODY_UP), "GET")
    assert r.text == "GET|||"


def test_oversized_upstream_ws_message_closes_relay(monkeypatch):
    from slcloud import preview as pv
    monkeypatch.setattr(pv, "WS_MAX_SIZE", 1024)

    async def flood(ws):
        async for m in ws:
            await ws.send("x" * 4096 if m == "big" else m)

    with Upstream(flood) as up:
        app = build(resolve=lambda t, p: f"127.0.0.1:{up.port}")
        with pytest.raises(WebSocketDisconnect):
            with _ws(app) as s:
                s.send_text("big")
                s.receive_text()
        with _ws(app) as s:  # the server keeps working
            s.send_text("hi")
            assert s.receive_text() == "hi"


async def silent(ws):
    async for _ in ws:
        pass


def _held_close(app, monkeypatch, flip):
    from slcloud import preview as pv
    monkeypatch.setattr(pv, "WS_RECHECK", 0.05)
    with Upstream(silent) as up:
        a = build(resolve=lambda t, p: f"127.0.0.1:{up.port}", **app)
        t0 = time.time()
        with pytest.raises(WebSocketDisconnect) as e:
            with _ws(a) as s:
                flip()
                s.receive_text()
        assert time.time() - t0 < 5
        return e.value.code


def test_ws_share_revoked_mid_connection_closes(monkeypatch):
    ok = {"v": True}
    code = _held_close({"can_view": lambda m, t: ok["v"]}, monkeypatch, lambda: ok.update(v=False))
    assert code == 4403


def test_ws_port_unannounced_mid_connection_closes(monkeypatch):
    ports = {3000}
    assert _held_close({"announced": lambda t: set(ports)}, monkeypatch, ports.clear) == 4403


def test_ws_cookie_expiry_closes(monkeypatch):
    from slcloud import preview as pv
    real = time.time
    shift = {"v": 0.0}
    monkeypatch.setattr(pv, "_now", lambda: real() + shift["v"])
    assert _held_close({}, monkeypatch, lambda: shift.update(v=7200)) == 4403


def test_ws_stays_open_while_access_holds(monkeypatch):
    from slcloud import preview as pv
    monkeypatch.setattr(pv, "WS_RECHECK", 0.05)
    with Upstream(echo) as up:
        app = build(resolve=lambda t, p: f"127.0.0.1:{up.port}")
        with _ws(app) as s:
            time.sleep(0.4)
            s.send_text("still")
            assert s.receive_text() == "still"


# --- client disconnect ends the upstream request ---

class RawUpstream:
    """Raw TCP server in its own thread: records what it read and when the proxy side closed."""

    def __init__(self, handler):
        self.handler = handler
        self.data = b""
        self.closed = threading.Event()
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        asyncio.set_event_loop(self.loop)

        async def h(reader, writer):
            try:
                await self.handler(self, reader, writer)
            except (ConnectionError, OSError):
                pass
            finally:
                self.closed.set()
                writer.close()

        async def main():
            self.server = await asyncio.start_server(h, "127.0.0.1", 0)
            self.port = self.server.sockets[0].getsockname()[1]
            self.ready.set()
            async with self.server:
                await self.server.serve_forever()

        try:
            self.loop.run_until_complete(main())
        except asyncio.CancelledError:
            pass

    def __enter__(self):
        self.thread.start()
        assert self.ready.wait(5)
        return self

    def __exit__(self, *a):
        self.loop.call_soon_threadsafe(self.server.close)
        self.thread.join(5)


async def _sse_forever(up, reader, writer):
    while not (await reader.readuntil(b"\r\n\r\n")):
        pass
    writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ntransfer-encoding: chunked\r\n\r\n")
    while True:
        writer.write(b"c\r\ndata: tick\n\n\r\n")
        await writer.drain()
        if reader.at_eof():
            return
        try:
            await asyncio.wait_for(reader.read(1), 0.05)
        except asyncio.TimeoutError:
            continue
        if reader.at_eof():
            return


async def _read_all(up, reader, writer):
    while True:
        b = await reader.read(65536)
        if not b:
            return
        up.data += b
        if up.data.endswith(b"0\r\n\r\n"):
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nok")
            await writer.drain()


def _drive(up, messages, gone):
    """Run the preview app on a direct ASGI call; `messages` feeds receive(), then it waits on `gone`."""
    app = make_preview_app(DOMAIN, KEY, PUBLIC, lambda t, p: f"127.0.0.1:{up.port}",
                           lambda t: {3000}, lambda m, t: True, session_ok=live_session)
    scope = {"type": "http", "method": messages.pop(0), "path": "/", "raw_path": b"/", "query_string": b"",
             "headers": [(b"host", HOST.encode()), (b"cookie", f"slc_preview={cookie()}".encode()),
                         *messages.pop(0)],
             "client": ("1.2.3.4", 5), "scheme": "http"}
    sent = []

    async def go():
        ev = asyncio.Event()
        gone_ev = asyncio.Event()

        async def receive():
            if messages:
                return messages.pop(0)
            await ev.wait()
            return {"type": "http.disconnect"}

        async def send(m):
            if gone_ev.is_set():
                return  # uvicorn drops sends after the client left
            sent.append(m)
            if gone(sent):
                gone_ev.set()
                ev.set()

        if gone(sent):
            gone_ev.set()
            ev.set()
        task = asyncio.create_task(app(scope, receive, send))
        try:
            await asyncio.wait_for(asyncio.shield(task), 3)
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            ok = await asyncio.to_thread(up.closed.wait, 2)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await app.aclose()
            sent.append(("upstream_closed", ok))
    finished = asyncio.run(go())
    return finished, sent


def test_client_disconnect_mid_stream_closes_upstream():
    with RawUpstream(_sse_forever) as up:
        t0 = time.monotonic()
        finished, sent = _drive(up, ["GET", [], {"type": "http.request", "body": b"", "more_body": False}],
                                lambda s: any(m.get("body") for m in s if isinstance(m, dict)))
        assert ("upstream_closed", True) in sent
        assert finished and time.monotonic() - t0 < 3
        assert sent[0]["status"] == 200


def test_client_disconnect_mid_upload_aborts_upstream():
    with RawUpstream(_read_all) as up:
        finished, sent = _drive(
            up, ["POST", [(b"transfer-encoding", b"chunked")],
                 {"type": "http.request", "body": b"part1", "more_body": True}],
            lambda s: True)
        assert ("upstream_closed", True) in sent
        assert finished
        assert b"part1" in up.data and not up.data.endswith(b"0\r\n\r\n")
        assert not [m for m in sent if isinstance(m, dict)]  # no 502 after the client left


# --- preview access ends with the web session it came from ---

def _session_env(tmp_path):
    from types import SimpleNamespace
    from slcloud import accounts, members as real_members, repos
    from slcloud.engine import Engine
    from slcloud.previews import record_sandbox, session_ref
    from slcloud.store import Store

    st = Store(str(tmp_path / "s.db"))
    m = real_members.create_member(st, "w_ab12", "chris", "chris@example.com", "member")
    other = real_members.create_member(st, "w_ab12", "pat", "pat@example.com", "member")
    repos.add_repo(st, "w_ab12", "https://github.com/acme/app", m)
    t = Engine(st).submit("w_ab12", "https://github.com/acme/app", "Fix it", "claude", "main", owner=m)
    record_sandbox(st, t.id, "slcloud-abc123")
    import json
    st.exec("INSERT INTO events(task, kind, data, at) VALUES(?,?,?,?)",
            (t.id, "preview", json.dumps({"port": 3000}), "now"))
    for who in (m, other):
        st.exec("INSERT INTO web_sessions(sid_hash, member, expires) VALUES(?,?,?)",
                (accounts._sha("sid-" + who), who, time.time() + 3600))
    resolve, announced, can_view, run_ref = store_resolvers(st, SimpleNamespace(master_key="master"))
    host = f"{t.id.removeprefix('t_')}-3000.{DOMAIN}"
    e = SimpleNamespace(st=st, m=m, other=other, t=t, host=host, can_view=can_view, announced=announced,
                        ref=session_ref(KEY, accounts._sha("sid-" + m)),
                        other_ref=session_ref(KEY, accounts._sha("sid-" + other)), sid="sid-" + m)
    e.cookie = cookie(host=host, member=m, tid=t.id, s=e.ref)
    return e


def _to_handoff(r, host):
    return r.status_code == 302 and r.headers["location"].startswith(
        f"{PUBLIC}/web/api/preview-auth?host={quote(host, safe='')}")


def test_signout_ends_preview_access(tmp_path):
    from slcloud import accounts
    e = _session_env(tmp_path)
    app = build(announced=e.announced, can_view=e.can_view, session_ok=None)
    assert get(app, host=e.host, cookies=e.cookie).status_code == 200
    accounts.sign_out(e.st, e.sid)
    assert _to_handoff(get(app, host=e.host, cookies=e.cookie), e.host)


def test_session_expiry_ends_preview_access(tmp_path):
    from slcloud import accounts
    e = _session_env(tmp_path)
    app = build(announced=e.announced, can_view=e.can_view, session_ok=None)
    e.st.exec("UPDATE web_sessions SET expires=? WHERE sid_hash=?", (time.time() - 1, accounts._sha(e.sid)))
    assert _to_handoff(get(app, host=e.host, cookies=e.cookie), e.host)


def test_session_of_another_member_is_refused(tmp_path):
    e = _session_env(tmp_path)
    app = build(announced=e.announced, can_view=e.can_view, session_ok=None)
    # pat's live session reference on a cookie naming chris does not count
    forged = cookie(host=e.host, member=e.m, tid=e.t.id, s=e.other_ref)
    assert _to_handoff(get(app, host=e.host, cookies=forged), e.host)


def test_cookie_without_session_claim_is_no_cookie(tmp_path):
    e = _session_env(tmp_path)
    app = build(announced=e.announced, can_view=e.can_view, session_ok=None)
    assert _to_handoff(get(app, host=e.host, cookies=cookie(host=e.host, member=e.m, tid=e.t.id, s=None)),
                       e.host)
    assert _to_handoff(get(build(), cookies=cookie(s=None)), HOST)


def test_without_a_session_checker_every_cookie_is_refused():
    assert _to_handoff(get(build(session_ok=None)), HOST)


def test_cookie_never_contains_raw_sid(tmp_path):
    import base64
    from slcloud import accounts
    e = _session_env(tmp_path)
    body = base64.urlsafe_b64decode(e.cookie.split(".")[0] + "==").decode()
    assert e.sid not in body and accounts._sha(e.sid) not in body and e.ref in body


def test_ws_signout_mid_connection_closes(monkeypatch):
    live = {"v": True}
    code = _held_close({"session_ok": lambda m, s: live["v"]}, monkeypatch, lambda: live.update(v=False))
    assert code == 4403


def test_ws_handshake_after_signout_refused():
    assert _close_code(build(session_ok=lambda m, s: False)) == 4401


# --- __Host- prefix on https -------------------------------------------------

HTTPS_PUBLIC = "https://app.example.com"


def test_callback_sets_host_prefixed_cookie_on_https():
    for cb in (_cb(public=HTTPS_PUBLIC), _cb(scheme="https")):
        sc = cb.get("/__slcloud/auth", params={"t": _handoff()}).headers["set-cookie"]
        assert sc.startswith("__Host-slc_preview=")
        assert "Secure" in sc and "Path=/" in sc and "Domain" not in sc


def test_unprefixed_cookie_ignored_on_https():
    # Preview JS can plant a parent-domain `slc_preview`; on https only `__Host-slc_preview` is read.
    r = get(build(public=HTTPS_PUBLIC), cookies=None, headers={"cookie": f"slc_preview={cookie()}"})
    assert r.status_code == 302 and "/web/api/preview-auth?" in r.headers["location"]
    h = {"host": HOST, "cookie": f"slc_preview={cookie()}"}
    with pytest.raises(WebSocketDisconnect) as e:
        with TestClient(build(public=HTTPS_PUBLIC), base_url="http://x").websocket_connect("/ws", headers=h) as s:
            s.receive_text()
    assert e.value.code == 4401


def test_host_prefixed_cookie_works_on_https_and_both_names_stripped():
    SEEN.clear()
    ck = f"__Host-slc_preview={cookie()}; slc_preview=planted; __HOST-slc_preview=x; a=1"
    r = get(build(public=HTTPS_PUBLIC), "/p", cookies=None, headers={"cookie": ck})
    assert r.status_code == 200
    assert SEEN["headers"]["cookie"] == "a=1"
    with Upstream(echo) as up:
        app = build(resolve=lambda t, p: f"127.0.0.1:{up.port}", public=HTTPS_PUBLIC)
        with TestClient(app, base_url="http://x").websocket_connect("/ws", headers={"host": HOST, "cookie": ck}) as s:
            s.send_text("hi")
            assert s.receive_text() == "hi"
        assert "slc_preview" not in str(up.seen["headers"]) and "a=1" in up.seen["headers"]["cookie"]


def test_host_prefixed_cookie_not_read_on_http():
    r = get(build(), cookies=None, headers={"cookie": f"__Host-slc_preview={cookie()}"})
    assert r.status_code == 302
    SEEN.clear()
    assert get(build(), "/p", headers={"cookie": "__Host-slc_preview=x; a=1; "}).status_code == 200
    assert SEEN["headers"]["cookie"] == "a=1"


async def setc_host(request):
    r = Response("x")
    r.raw_headers.append((b"set-cookie", b"__Host-slc_preview=evil; Path=/; Secure"))
    r.raw_headers.append((b"set-cookie", b"__HOST-SLC_PREVIEW=evil; Path=/; Secure"))
    r.raw_headers.append((b"set-cookie", b"b=2; Path=/"))
    return r


def test_upstream_set_cookie_of_either_name_dropped():
    up = Starlette(routes=[Route("/", setc_host)])
    assert get(build(upstream=up, public=HTTPS_PUBLIC), cookies=None,
               headers={"cookie": f"__Host-slc_preview={cookie()}"}).headers.get_list("set-cookie") == ["b=2; Path=/"]


# --- handoff state: a handoff URL only signs in the browser that started it (no login CSRF) ---

def _set_cookies(r) -> dict:
    return {sc.split(";")[0].partition("=")[0]: sc for sc in r.headers.get_list("set-cookie")}


def test_callback_clears_state_cookie_after_success():
    sc = _set_cookies(_cb().get("/__slcloud/auth", params={"t": _handoff(), "to": "/x"}))
    assert "Max-Age=0" in sc["slc_preview_state"] and "slc_preview" in sc
    sc = _set_cookies(_cb(public="https://app.example.com").get("/__slcloud/auth", params={"t": _handoff()}))
    state = sc["__Host-slc_preview_state"]
    assert "Max-Age=0" in state and "Secure" in state and "Path=/" in state and "__Host-slc_preview" in sc


@pytest.mark.parametrize("state", [None, "slc_preview_state=other-nonce-0123456789abcdef",
                                   "slc_preview_state=" + NONCE[:-1], "other=" + NONCE])
def test_handoff_opened_in_another_browser_sets_no_preview_cookie(state):
    # An attacker's handoff URL (their nonce, their session) opened by a victim whose browser holds no or
    # another state cookie: restart the flow for the victim's own session instead.
    r = _cb(state=state).get("/__slcloud/auth", params={"t": _handoff(), "to": "/x?a=1"})
    assert r.status_code == 302 and "slc_preview=" not in r.headers.get("set-cookie", "")
    assert r.headers["location"] == "/__slcloud/start?to=" + quote("/x?a=1", safe="")


def test_on_https_only_the_host_prefixed_state_cookie_counts():
    cb = _cb(public="https://app.example.com", state=f"slc_preview_state={NONCE}")
    r = cb.get("/__slcloud/auth", params={"t": _handoff()})
    assert r.status_code == 302 and "slc_preview=" not in r.headers.get("set-cookie", "")


def test_handoff_without_nonce_is_invalid():
    r = _cb().get("/__slcloud/auth", params={"t": _handoff(n=None)})
    assert r.status_code == 400 and "set-cookie" not in r.headers


def test_second_state_miss_shows_error_not_another_redirect():
    r = _cb(state=None).get("/__slcloud/auth", params={"t": _handoff(r=1)})
    assert r.status_code == 400 and "location" not in r.headers and "set-cookie" not in r.headers
    assert r.headers["cache-control"] == "no-store" and "cookies" in r.text


def test_start_sets_fresh_state_and_marks_the_retry():
    r = _cb(state=None).get("/__slcloud/start", params={"to": "//evil.com"})
    assert r.status_code == 302 and r.headers["cache-control"] == "no-store"
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert r.headers["location"].startswith("http://app.localhost:8787/web/api/preview-auth?")
    assert q["host"] == [CB_HOST + ":8787"] and q["to"] == ["/"] and q["r"] == ["1"]
    assert r.headers["set-cookie"].startswith(f"slc_preview_state={q['n'][0]};")
    r = _cb(public="https://app.example.com", state=None).get("/__slcloud/start")
    sc = r.headers["set-cookie"]
    assert sc.startswith("__Host-slc_preview_state=") and "Secure" in sc and "Domain" not in sc


def test_start_reuses_a_live_state_nonce_so_parallel_tabs_agree():
    r = _cb().get("/__slcloud/start")
    assert parse_qs(urlsplit(r.headers["location"]).query)["n"] == [NONCE]
    r = get(build(), cookies=None, headers={"cookie": f"slc_preview_state={NONCE}"})
    assert parse_qs(urlsplit(r.headers["location"]).query)["n"] == [NONCE]


def test_start_on_foreign_host_404():
    assert _cb(host="evil.com").get("/__slcloud/start").status_code == 404


def test_start_routed_through_app():
    r = TestClient(build(), base_url=f"http://{CB_HOST}", follow_redirects=False).get("/__slcloud/start")
    assert r.status_code == 302 and "slc_preview_state=" in r.headers["set-cookie"]


def test_https_redirect_sets_host_prefixed_state_cookie():
    r = get(build(public=HTTPS_PUBLIC), cookies=None)
    sc = r.headers["set-cookie"]
    assert sc.startswith("__Host-slc_preview_state=") and "Secure" in sc and "Path=/" in sc
    assert "Domain" not in sc


def test_state_cookie_never_forwarded_upstream():
    SEEN.clear()
    ck = f"slc_preview_state=s1; __Host-slc_preview_state=s2; __HOST-SLC_PREVIEW_STATE=s3; a=1"
    assert get(build(), "/p", headers={"cookie": ck + "; "}).status_code == 200
    assert SEEN["headers"]["cookie"] == "a=1"
    with Upstream(echo) as up:
        app = build(resolve=lambda t, p: f"127.0.0.1:{up.port}")
        h = {"host": HOST, "cookie": f"{ck}; slc_preview={cookie()}"}
        with TestClient(app, base_url="http://x").websocket_connect("/ws", headers=h) as s:
            s.send_text("hi")
            assert s.receive_text() == "hi"
        assert "state" not in str(up.seen["headers"]) and "a=1" in up.seen["headers"]["cookie"]


async def setc_state(request):
    r = Response("x")
    r.raw_headers.append((b"set-cookie", b"slc_preview_state=evil; Path=/"))
    r.raw_headers.append((b"set-cookie", b"__Host-slc_preview_state=evil; Path=/; Secure"))
    r.raw_headers.append((b"set-cookie", b"b=2; Path=/"))
    return r


def test_upstream_cannot_set_the_state_cookie():
    up = Starlette(routes=[Route("/", setc_state)])
    assert get(build(upstream=up)).headers.get_list("set-cookie") == ["b=2; Path=/"]
