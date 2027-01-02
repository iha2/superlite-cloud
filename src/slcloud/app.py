"""Wires the store, engine, worker, REST, setup page and MCP into one app."""

from __future__ import annotations

import contextlib
import ipaddress
import logging
import os
import re
import secrets
import shutil
import socket
import tempfile
import threading
import time
from datetime import datetime, timezone

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool

from . import accounts, auth, files, members, operator, preview, previews, setup, supervisor, webapi, webproxy
from .api import create_app
from .config import Settings
from .engine import Engine
from .errors import HandleTaken
from .mcp_server import build_mcp
from .sandbox import get_runner
from .store import Store
from .vault import Vault
from .webapi import preview_auth
from .webauth import CUTOVER_KEY
from .webhooks import Notifier
from .worker import Deps


def _parts(settings: Settings, runner=None):
    for d in (settings.data_dir, settings.work_dir):
        os.makedirs(d, exist_ok=True)
    store = Store(settings.db_path)
    vault = Vault(store, settings.master_key)
    engine = Engine(store, notify=Notifier(store))
    runner = runner or get_runner(settings.sandbox, settings.gvisor, network=settings.sandbox_network)
    deps = Deps(engine, vault, runner, settings)
    return store, vault, engine, deps


PAGE_EXACT = frozenset({"/", "/favicon.ico"})
PAGE_TREES = ("/signin", "/register", "/runs", "/repos", "/insights", "/tokens", "/members",
              "/operator", "/settings", "/setup", "/_next", "/brand")  # the path itself or anything below it
WEB_API = "/web/api"
log = logging.getLogger("slcloud")


def _under(path: str, tree: str) -> bool:
    return path == tree or path.startswith(tree + "/")


def _first_segments(app) -> set[str]:
    """The first path segment of every route an app serves, through included routers and mounts."""
    out: set[str] = set()
    todo = list(getattr(app, "routes", []))
    while todo:
        r = todo.pop()
        path = getattr(r, "path", None)
        if path:
            out.add(path.split("/")[1].lower())
        else:  # an included router, or the mount at "/"
            inner = getattr(r, "original_router", None) or getattr(r, "app", None)
            todo.extend(getattr(inner, "routes", []))
    return out


class _Front:
    """Routes /web/api to the cookie JSON app, pages and /_next to the web proxy, the rest to the bearer app.

    Before any of that: a request from the sandbox subnet is refused (agent code must not reach the API
    or a preview through the server), and a preview Host goes to the preview app, never to the web proxy.
    A browser asking for a page neither app knows also goes to the web proxy, for its not-found page.
    """

    def __init__(self, api: FastAPI, web: FastAPI, proxy=None, preview_app=None, preview_domain: str = "",
                 sandbox_subnet: str = ""):
        self.api, self.web, self.proxy = api, web, proxy
        self.preview_app, self.preview_domain = preview_app, preview_domain
        self.subnet = ipaddress.ip_network(sandbox_subnet, strict=False) if sandbox_subnet else None
        self.served = _first_segments(api) | _first_segments(web)

    def _is_unknown_page(self, scope) -> bool:
        """A browser navigation (GET, asks for HTML, no Authorization) to a path no Python app serves."""
        if scope.get("method") not in ("GET", "HEAD"):
            return False
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        if b"authorization" in headers or b"text/html" not in headers.get(b"accept", b""):
            return False
        path = scope["path"]
        if not path.startswith("/"):
            return False  # "*" or empty: not a page
        parts = path.split("/")[1:]
        if "\\" in path or "." in parts or ".." in parts or (parts[0] == "" and path != "/"):
            return False  # could resolve to an API path further on
        return parts[0].lower() not in self.served

    def _from_sandbox(self, scope) -> bool:
        if self.subnet is None:
            return False
        try:
            ip = ipaddress.ip_address((scope.get("client") or ("",))[0])
            ip = getattr(ip, "ipv4_mapped", None) or ip  # ::ffff:10.x must not slip past an IPv4 subnet
            return ip in self.subnet
        except ValueError:
            return False

    def _is_preview_host(self, scope) -> bool:
        if self.preview_app is None:
            return False
        for k, v in scope.get("headers", []):
            if k == b"host":
                return previews.parse_preview_host(v.decode("latin-1"), self.preview_domain) is not None
        return False

    def __getattr__(self, name):
        return getattr(self.api, name)

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket") and self._from_sandbox(scope):
            if scope["type"] == "websocket":
                return await send({"type": "websocket.close", "code": 4403})
            body = b"forbidden"
            await send({"type": "http.response.start", "status": 403, "headers": [
                (b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode())]})
            return await send({"type": "http.response.body", "body": body})
        if scope["type"] in ("http", "websocket") and self._is_preview_host(scope):
            return await self.preview_app(scope, receive, send)
        if scope["type"] == "http":
            path = scope["path"]
            if _under(path, WEB_API) or path == "/internal/preview-ask":
                return await self.web(scope, receive, send)
            if self.proxy is not None and (path in PAGE_EXACT or any(_under(path, t) for t in PAGE_TREES)
                                           or self._is_unknown_page(scope)):
                return await self.proxy(scope, receive, send)
        await self.api(scope, receive, send)


def _http(method: str, url: str, headers: dict, body: dict | None):
    from . import hostapi
    return hostapi.urllib_http(method, url, headers, body)  # looked up per call


def _git_host_router(store, vault):
    from . import githost_routes, hostapi
    from .githosts import GitCreds, repo_access

    creds = GitCreds(store, vault, lambda host, token, email: hostapi.validate(
        host, token, email, hostapi.urllib_http), access=repo_access(store, _http))

    def whoami() -> dict:
        p = auth.current_principal()
        rows = store.query("SELECT email FROM members WHERE id=?", (p.member,))
        return {"member": p.member, "role": p.role, "workspace": p.workspace,
                "email": rows[0]["email"] if rows else None}

    def record(member, workspace, action, host):
        from .webapi.common import audit
        audit(store, member, workspace, action, host)

    return githost_routes.make_router(creds, whoami, record)


def build(settings: Settings, runner=None) -> _Front:
    store, vault, engine, deps = _parts(settings, runner)
    app = create_app(settings, store, engine, auth.current_principal)
    app.include_router(setup.make_router(vault, settings, auth.current_principal))
    app.include_router(_git_host_router(store, vault))

    mcp = build_mcp(engine, store, settings)
    # Bearer auth guards every request; host-header rebinding checks would only reject proxies.
    from mcp.server.transport_security import TransportSecuritySettings

    mcp.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    mcp_app = mcp.streamable_http_app()  # serves /mcp
    app.mount("/", mcp_app)

    proxy = webproxy.make_proxy(settings.web_url)
    domain = previews.preview_domain(settings)
    resolve, announced, can_view, run_ref = preview.store_resolvers(store, settings)
    preview_app = preview.make_preview_app(domain, previews.preview_key(settings.master_key), settings.public_url,
                                           resolve, announced, can_view, run_ref=run_ref,
                                           session_ok=can_view.session_ok)  # type: ignore[attr-defined]
    # Stamp the session-cookie cutover now, not on the first plain-`sid` read: a lazy stamp would let a `sid`
    # planted by a preview page before that first read count as pre-cutover and be migrated to `__Host-sid`.
    # Same key and value format as webauth.request_sid (epoch seconds); an existing stamp is kept.
    store.exec("INSERT OR IGNORE INTO meta(k, v) VALUES(?, ?)", (CUTOVER_KEY, str(time.time())))

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        log.warning("master key is not in backups: store SLCLOUD_MASTER_KEY somewhere safe")
        await run_in_threadpool(files.sweep_bundle_build_refs, settings.data_dir)
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            for closable in (proxy, preview_app):
                close = getattr(closable, "aclose", None)  # pooled clients
                if close is not None:
                    await close()

    app.router.lifespan_context = lifespan
    app.add_middleware(auth.BearerMiddleware, store=store)
    app.state.store, app.state.engine, app.state.worker_deps = store, engine, deps

    web = FastAPI(title="slcloud web")
    web.include_router(webapi.make_router(
        {"store": store, "settings": settings, "engine": engine, "vault": vault, "http": _http}))
    # First in the list so /web/api/preview-auth is matched before anything broader under /web/api.
    web.router.routes[:0] = preview_auth.routes(store, settings)
    return _Front(app, web, proxy, preview_app, domain, settings.sandbox_subnet)


class BadWorkspaceName(ValueError):
    """A workspace name `slcloud init` may not use (it contains "/")."""


def init_workspace(settings: Settings, name: str, member: str | None = None) -> tuple[str, str]:
    """Create a workspace with its admin member. Returns (token, invite code).

    Handles are unique across all workspaces: with no `member` the handle is derived from the
    workspace name ("<name>-admin"); a handle already in use raises HandleTaken.
    """
    os.makedirs(settings.data_dir, exist_ok=True)
    store = Store(settings.db_path)
    if member is None:
        member = (re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-") or "ws") + "-admin"
    members.check_handle(member)  # before any write
    if members.handle_taken(store, member):
        raise HandleTaken(member)
    ws = None
    try:
        with store._lock:  # the web's rule: unique (any case) and no "/"; checked with the insert
            try:
                operator.check_new_workspace_name(store, name)  # Conflict (409) when taken
            except ValueError as e:
                raise BadWorkspaceName(str(e)) from None
            ws = auth.create_workspace(store, name)
        mid = members.create_member(store, ws, member, None, "admin")
        # Only the first workspace gets an automatic operator. Existing installations must
        # explicitly bootstrap an enrolled admin, even if they have no operators yet.
        with store._lock:
            db = store._db
            db.execute("BEGIN IMMEDIATE")
            try:
                first = db.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0] == 1
                if first and not db.execute("SELECT 1 FROM operators LIMIT 1").fetchone():
                    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    db.execute("INSERT INTO operators(member,granted_by,at) VALUES(?,?,?)", (mid, mid, now))
                    db.execute("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
                               (now, mid, None, "operator.bootstrap", mid, ""))
                db.commit()
            except BaseException:
                db.rollback()
                raise
        token = auth.create_token(store, ws, "admin", mid, "setup")
        return token, accounts.create_invite(store, mid, time.time())
    except BaseException:
        if ws is not None:  # leave no half-made workspace behind
            with store._lock:
                store.exec("DELETE FROM operators WHERE member IN (SELECT id FROM members WHERE workspace=?)", (ws,))
                for table in ("invites", "tokens", "members"):
                    store.exec(f"DELETE FROM {table} WHERE workspace=?", (ws,))
                store.exec("DELETE FROM workspaces WHERE id=?", (ws,))
        raise


def run_worker(settings: Settings, runner=None, poll: float = 2.0, stop=lambda: False) -> None:
    """Claim and run tasks until `stop()` is true or the process is interrupted."""
    from . import inventory

    *_, deps = _parts(settings, runner)
    inventory_stop = threading.Event()
    inventory_thread = threading.Thread(target=inventory.maintain, args=(settings, deps.runner, inventory_stop),
                                        daemon=True)
    inventory_thread.start()
    try:
        supervisor.serve(deps, poll, stop)
    except KeyboardInterrupt:
        pass
    finally:
        inventory_stop.set()


class _ProbeServer:
    """HTTPServer-like wrapper (serve_forever, server_address, shutdown, server_close) over uvicorn."""

    def __init__(self, app, tmp: str, port: int = 0):
        import uvicorn

        self._tmp = tmp
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", port))
        self._sock.listen(128)
        self.server_address = self._sock.getsockname()[:2]
        self._server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def serve_forever(self) -> None:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(
                    target=self._server.run, kwargs={"sockets": [self._sock]}, daemon=True)
                self._thread.start()
            t = self._thread
        t.join()

    def shutdown(self) -> None:
        self._server.should_exit = True
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(10)

    def server_close(self) -> None:
        self.shutdown()
        self._sock.close()
        shutil.rmtree(self._tmp, ignore_errors=True)


def probe_server(port: int = 0) -> _ProbeServer:
    """Zero-argument factory for the probe adapter: a throwaway app on 127.0.0.1 (port 0 = any free port)."""
    tmp = tempfile.mkdtemp(prefix="slcloud-probe-")
    settings = Settings(
        data_dir=tmp, db_path=os.path.join(tmp, "slcloud.db"), work_dir=os.path.join(tmp, "work"),
        master_key=secrets.token_urlsafe(32), sandbox="process")
    app = build(settings)
    store = app.state.store
    ws = auth.create_workspace(store, "probe")
    mid = members.create_member(store, ws, "probe", None, "admin")
    token = auth.create_token(store, ws, "admin", mid, "probe")
    return _ProbeServer(_ProbeAuth(app, token), tmp, port)


class _ProbeAuth:
    """Probe-only ASGI wrapper: adds a valid Bearer token to requests that carry no Authorization header."""

    def __init__(self, app, token: str):
        self.app = app
        self._auth = (b"authorization", f"Bearer {token}".encode())

    def __getattr__(self, name):
        return getattr(self.app, name)

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            headers = list(scope.get("headers", []))
            if not any(k.lower() == b"authorization" for k, _ in headers):
                scope = {**scope, "headers": headers + [self._auth]}
        await self.app(scope, receive, send)
