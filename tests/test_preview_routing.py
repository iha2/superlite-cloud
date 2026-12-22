import asyncio

import pytest

from slcloud import app as slapp
from slcloud.config import Settings
from slcloud.webauth import CUTOVER_KEY

HOST = "0123456789ab-3000.preview.localhost"


def _settings(tmp_path, **kw):
    return Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                    master_key="k", sandbox="process", **kw)


async def _call(app, scope):
    msgs = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(m):
        msgs.append(m)

    await app(scope, receive, send)
    return msgs


def _scope(host, client="9.9.9.9", path="/runs", typ="http"):
    return {"type": typ, "method": "GET", "path": path, "raw_path": path.encode(), "query_string": b"",
            "scheme": "http", "client": (client, 1), "headers": [(b"host", host.encode())]}


class _Spy:
    def __init__(self):
        self.calls = []

    async def __call__(self, scope, receive, send):
        self.calls.append(scope["path"])
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"spy"})


def _front(tmp_path, **kw):
    f = slapp.build(_settings(tmp_path, **kw))
    f.proxy, f.preview_app = _Spy(), _Spy()
    return f


def test_preview_host_goes_to_preview_app_not_web_proxy(tmp_path):
    f = _front(tmp_path)
    asyncio.run(_call(f, _scope(HOST)))
    asyncio.run(_call(f, _scope(HOST + ":8787")))
    assert f.preview_app.calls == ["/runs", "/runs"] and f.proxy.calls == []
    asyncio.run(_call(f, _scope("app.localhost")))
    assert f.proxy.calls == ["/runs"] and len(f.preview_app.calls) == 2


def test_sandbox_subnet_refused_everywhere(tmp_path):
    f = _front(tmp_path, sandbox_subnet="10.89.42.0/24")
    for host in (HOST, "app.localhost"):
        m = asyncio.run(_call(f, _scope(host, client="10.89.42.7")))
        assert m[0]["status"] == 403
    m = asyncio.run(_call(f, _scope(HOST, client="10.89.42.7", typ="websocket", path="/ws")))
    assert m == [{"type": "websocket.close", "code": 4403}]
    assert f.proxy.calls == [] and f.preview_app.calls == []
    asyncio.run(_call(f, _scope("app.localhost", client="10.89.43.7")))
    assert f.proxy.calls == ["/runs"]


def test_empty_subnet_refuses_nothing(tmp_path):
    f = _front(tmp_path)
    asyncio.run(_call(f, _scope("app.localhost", client="10.89.42.7")))
    assert f.proxy.calls == ["/runs"]


def test_preview_routes_mounted_and_cutover_stamped(tmp_path):
    f = slapp.build(_settings(tmp_path))
    store = f.state.store
    first = store.query("SELECT v FROM meta WHERE k=?", (CUTOVER_KEY,))[0]["v"]
    float(first)
    assert slapp.build(_settings(tmp_path)).state.store.query("SELECT v FROM meta WHERE k=?", (CUTOVER_KEY,))[0]["v"] == first
    m = asyncio.run(_call(f, _scope("app.localhost", path="/web/api/preview-auth")))
    assert m[0]["status"] == 400  # reached the handler: no host
    m = asyncio.run(_call(f, _scope("server", path="/internal/preview-ask")))
    assert m[0]["status"] == 404  # reached the handler: no domain


def test_sandbox_subnet_refuses_ipv4_mapped_client(tmp_path):
    f = _front(tmp_path, sandbox_subnet="10.89.42.0/24")
    m = asyncio.run(_call(f, _scope("app.localhost", client="::ffff:10.89.42.7")))
    assert m[0]["status"] == 403 and f.proxy.calls == []


def test_a_connection_from_the_servers_own_address_is_not_a_sandbox(tmp_path):
    # Rootless Podman's port forwarder connects from inside the server's network namespace to one of
    # its addresses, picked at random, so a browser on the host can arrive from the server's own
    # sandbox-side IP. A sandbox never has that address, so the guard lets it through.
    f = _front(tmp_path, sandbox_subnet="10.89.42.0/24")
    own = {**_scope("app.localhost", client="10.89.42.2"), "server": ("10.89.42.2", 8787)}
    asyncio.run(_call(f, own))
    assert f.proxy.calls == ["/runs"]
    other = {**_scope("app.localhost", client="10.89.42.7"), "server": ("10.89.42.2", 8787)}
    assert asyncio.run(_call(f, other))[0]["status"] == 403
    mapped = {**_scope("app.localhost", client="::ffff:10.89.42.2"), "server": ("10.89.42.2", 8787)}
    asyncio.run(_call(f, mapped))
    assert f.proxy.calls == ["/runs", "/runs"]
