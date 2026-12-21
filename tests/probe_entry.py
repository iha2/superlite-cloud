"""Zero-argument serve factory for the probe adapter (plan: `serve=tests.probe_entry.build`).

`slcloud.app.build` needs a Settings, so the adapter cannot call it bare. This builds a throwaway app on a
temp data dir (process sandbox), seeds one member, one run with a `preview` event and a live `sandboxes`
row, and returns the HTTPServer-like wrapper the adapter drives. Requests without credentials get the
member's bearer token and web-session cookie, so both /api and /web/api routes are reachable.
"""
from __future__ import annotations

import secrets
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from slcloud import accounts, app as slapp, previews
from slcloud.config import load_settings

PROBE_REPO = "https://github.com/acme/web"


class _ProbeCreds(slapp._ProbeAuth):
    """_ProbeAuth plus a web-session cookie when the request carries no Cookie header."""

    def __init__(self, app, token: str, sid: str, cookie: str):
        super().__init__(app, token)
        self._cookie = (b"cookie", f"{cookie}={sid}".encode())

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            headers = list(scope.get("headers", []))
            if not any(k.lower() == b"cookie" for k, _ in headers):
                scope = {**scope, "headers": headers + [self._cookie]}
        await super().__call__(scope, receive, send)


class _NoPage(BaseHTTPRequestHandler):
    """Stand-in for the Next.js web server the front proxies pages to: every page is a 404."""

    def _reply(self):
        n = int(self.headers.get("Content-Length") or 0)
        while n > 0:  # read the body, or a large upload is reset and the proxy answers 502
            n -= len(self.rfile.read(min(n, 65536)) or b"\0" * n)
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = do_OPTIONS = _reply

    def log_message(self, *args):
        pass


def _stub_web() -> str:
    """Start the stand-in; without it page paths hit the unresolvable host `web` and answer a slow 502."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _NoPage)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"


def build(port: int = 0):
    tmp = tempfile.mkdtemp(prefix="slcloud-probe-")
    settings = load_settings({
        "SLCLOUD_DATA": tmp,
        "SLCLOUD_MASTER_KEY": secrets.token_urlsafe(32),
        "SLCLOUD_SANDBOX": "process",
        "SLCLOUD_SANDBOX_SUBNET": "10.89.42.0/24",
        "SLCLOUD_WEB_URL": _stub_web(),
    })
    app = slapp.build(settings)
    token, _invite = slapp.init_workspace(settings, "probe", member="probe")
    store = app.state.store
    mrow = store.query("SELECT id, workspace FROM members WHERE handle='probe'")[0]
    member, ws = mrow["id"], mrow["workspace"]
    task = app.state.engine.submit(ws, PROBE_REPO, "probe run", "claude", "main", owner=member, name="demo")
    app.state.engine.add_event(task.id, "preview", {"port": 3000, "label": "web"})
    previews.record_sandbox(store, task.id, "slcloud-probe-sandbox")
    sid = "probe-sid"
    store.exec("INSERT INTO web_sessions(sid_hash, member, expires) VALUES(?,?,?)",
               (accounts._sha(sid), member, time.time() + 3600))
    wrapped = _ProbeCreds(app, token, sid, "sid")
    return slapp._ProbeServer(wrapped, tmp, port)
