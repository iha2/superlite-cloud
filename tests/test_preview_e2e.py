"""Worker -> preview event -> proxy, end to end against app.build() on a real socket (process sandbox)."""
import asyncio
import json
import os
import socket
import stat
import sys
import threading
import time
from urllib.parse import urlsplit

import httpx
import pytest
import uvicorn
import websockets
from starlette.applications import Starlette
from starlette.responses import HTMLResponse
from starlette.routing import Route, WebSocketRoute

from repo_helpers import register_repo, serve_remote
from slcloud import accounts, members, preview, previews
from slcloud import app as slapp
from slcloud.config import Settings
from slcloud.sandbox import ProcessRunner
from slcloud.vault import Vault
from slcloud.worker import loop_once
from test_e2e import FAKE_CLI, git

pytestmark = pytest.mark.slow

FAKE_CLAUDE = """#!{py}
import json, sys

def say(o):
    print(json.dumps(o), flush=True)

json.loads(sys.stdin.readline())
say({{"type": "assistant", "session_id": "s1", "message": {{"content": [
    {{"type": "tool_use", "name": "Bash", "input": {{"command": "superlite-cli preview 3000 web"}}}}]}}}})
say({{"type": "result", "session_id": "s1", "result": "all done", "is_error": False}})
"""


def _free_socket():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    return s, s.getsockname()[1]


def _serve(app, sock, **cfg):
    srv = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off", **cfg))
    t = threading.Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    return srv, t


@pytest.fixture(scope="module")
def upstream():
    """Stands in for the sandbox container: a counter page and a /ws echo."""
    hits = {"n": 0}

    async def page(request):
        hits["n"] += 1
        return HTMLResponse(f"<h1>Demo dev server</h1><p>hits {hits['n']}</p>")

    async def ws(sock):
        await sock.accept()
        try:
            while True:
                await sock.send_text("echo: " + await sock.receive_text())
        except Exception:
            pass

    sock, port = _free_socket()
    srv, t = _serve(Starlette(routes=[Route("/", page), WebSocketRoute("/ws", ws)]), sock)
    yield port
    srv.should_exit = True
    t.join(5)


class Browser:
    """httpx client that connects to loopback, keeps host-only cookies per host and follows redirects."""

    def __init__(self, port, blocked=(), local=None):
        self.port, self.jar, self.blocked, self.visited = port, {}, set(blocked), []
        # local: the client's own address, so a request can come from an address other than the server's
        self.c = httpx.Client(follow_redirects=False, transport=httpx.HTTPTransport(local_address=local))

    def get(self, url, follow=True):
        for _ in range(12):
            self.visited.append(url)
            u = urlsplit(url)
            h = {"host": u.netloc}
            if self.jar.get(u.hostname):
                h["cookie"] = "; ".join(f"{k}={v}" for k, v in self.jar[u.hostname].items())
            r = self.c.get(f"http://127.0.0.1:{self.port}{u.path or '/'}" + (f"?{u.query}" if u.query else ""),
                           headers=h)
            self.c.cookies.clear()  # only self.jar holds cookies (httpx's own jar ignores the Host header)
            for sc in r.headers.get_list("set-cookie"):
                k, _, v = sc.split(";")[0].partition("=")
                if k in self.blocked:
                    continue
                if "max-age=0" in sc.lower().replace(" ", ""):
                    self.jar.get(u.hostname, {}).pop(k, None)
                    continue
                self.jar.setdefault(u.hostname, {})[k] = v
            r.final_url = url
            if follow and r.status_code in (301, 302, 303):
                url = str(httpx.URL(url).join(r.headers["location"]))
                continue
            return r
        raise AssertionError("redirect loop")


def _make(tmp_path, monkeypatch, up_port, subnet=""):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    c = bin_ / "claude"
    c.write_text(FAKE_CLAUDE.format(py=sys.executable))
    c.chmod(c.stat().st_mode | stat.S_IEXEC)
    cli = tmp_path / "fakecli.py"
    cli.write_text(FAKE_CLI)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    seed = tmp_path / "seed"
    git("init", "-q", "-b", "main", str(seed))
    (seed / "a.txt").write_text("a")
    git("add", "-A", cwd=seed)
    git("commit", "-qm", "init", cwd=seed)
    remote = tmp_path / "remote.git"
    git("clone", "-q", "--bare", str(seed), str(remote))

    sock, port = _free_socket()
    st = Settings(data_dir=str(tmp_path / "d"), db_path=str(tmp_path / "d" / "slcloud.db"),
                  work_dir=str(tmp_path / "w"), master_key="k", sandbox="process",
                  public_url=f"http://localhost:{port}", preview_domain="preview.localhost",
                  sandbox_subnet=subnet)
    os.makedirs(st.data_dir, exist_ok=True)

    real = preview.store_resolvers

    def resolvers(store, settings):  # the only test seam: the container is a local upstream
        resolve, announced, can_view, run_ref = real(store, settings)
        return (lambda task, p: f"127.0.0.1:{up_port}" if resolve(task, p) else None,
                announced, can_view, run_ref)
    monkeypatch.setattr(preview, "store_resolvers", resolvers)

    app = slapp.build(st, runner=ProcessRunner())
    app.state.worker_deps.cli = [sys.executable, str(cli)]
    app.state.worker_deps.poll = 0.1
    slapp.init_workspace(st, "team", member="chris")
    slapp.init_workspace(st, "other", member="otto")
    store = app.state.store
    chris = store.query("SELECT id, workspace FROM members WHERE handle='chris'")[0]
    otto = store.query("SELECT id FROM members WHERE handle='otto'")[0]["id"]
    members.set_email(store, chris["id"], "chris@example.com")
    ws = chris["workspace"]
    url = register_repo(store, ws, chris["id"])
    serve_remote(monkeypatch, remote)
    Vault(store, "k").set(ws, "anthropic", "sk-dummy-1234")
    pat = members.create_member(store, ws, "pat", "pat@example.com", "member")
    for name, m in (("chris", chris["id"]), ("pat", pat), ("otto", otto)):
        store.exec("INSERT INTO web_sessions(sid_hash, member, expires) VALUES(?,?,?)",
                   (accounts._sha("sid-" + name), m, time.time() + 3600))
    t = app.state.engine.submit(ws, url, "serve it", "claude", "main",
                                owner=chris["id"], name="demo")
    assert loop_once(app.state.worker_deps)
    srv, th = _serve(app, sock)
    return app, store, t, port, (srv, th)


@pytest.fixture
def env(tmp_path, monkeypatch, upstream):
    app, store, t, port, (srv, th) = _make(tmp_path, monkeypatch, upstream)
    hexid = t.id.removeprefix("t_")
    yield type("E", (), dict(app=app, store=store, task=t, port=port, main=f"http://localhost:{port}",
                             host=f"{hexid}-3000.preview.localhost",
                             prev=f"http://{hexid}-3000.preview.localhost:{port}"))
    srv.should_exit = True
    th.join(5)


def signed_in(env, who="chris"):
    b = Browser(env.port)
    b.jar["localhost"] = {"sid": "sid-" + who}
    return b


def test_run_emits_one_preview_event_and_json(env):
    evs = [json.loads(r["data"]) for r in env.store.query(
        "SELECT data FROM events WHERE task=? AND kind='preview'", (env.task.id,))]
    assert len(evs) == 1 and evs[0]["port"] == 3000 and evs[0]["label"] == "web"
    assert evs[0]["url"] == env.prev + "/"
    assert previews.live_container(env.store, env.task.id) is None  # the turn ended
    r = signed_in(env).get(f"{env.main}/web/api/runs/chris/demo")
    assert r.status_code == 200
    assert r.json()["previews"] == [{"port": 3000, "label": "web", "url": env.prev + "/", "live": False}]


def test_viewer_gets_page_and_websocket_echo(env):
    previews.record_sandbox(env.store, env.task.id, "slcloud-up")
    b = signed_in(env, "pat")  # pat is not shared yet
    assert b.get(f"{env.prev}/").status_code == 404
    b = signed_in(env)
    r = b.get(f"{env.prev}/")
    assert r.status_code == 200 and "Demo dev server" in r.text
    cookie = f"slc_preview={b.jar[env.host]['slc_preview']}"

    async def go():
        async with websockets.connect(f"ws://{env.host}:{env.port}/ws", host="127.0.0.1", port=env.port,
                                      additional_headers={"Cookie": cookie}) as ws:
            await ws.send("ping")
            return await ws.recv()
    assert asyncio.run(go()) == "echo: ping"

    async def anon():
        async with websockets.connect(f"ws://{env.host}:{env.port}/ws", host="127.0.0.1", port=env.port) as ws:
            await ws.recv()
    with pytest.raises(Exception):
        asyncio.run(anon())


def test_signed_out_redirects_to_signin_and_outsider_404(env):
    previews.record_sandbox(env.store, env.task.id, "slcloud-up")
    r = Browser(env.port).get(f"{env.prev}/", follow=False)
    assert r.status_code == 302 and "/web/api/preview-auth" in r.headers["location"]
    r = Browser(env.port).get(r.headers["location"], follow=False)
    assert r.status_code == 302
    assert r.headers["location"].startswith(f"{env.main}/signin?next=")
    b = signed_in(env, "otto")
    r = b.get(f"{env.prev}/")
    assert r.status_code == 404 and "slc_preview" not in b.jar.get(env.host, {})


def test_signout_ends_preview_access_and_open_websockets(env, monkeypatch):
    from slcloud import preview
    monkeypatch.setattr(preview, "WS_RECHECK", 0.2)
    previews.record_sandbox(env.store, env.task.id, "slcloud-up")
    b = signed_in(env)
    assert b.get(f"{env.prev}/").status_code == 200
    cookie = f"slc_preview={b.jar[env.host]['slc_preview']}"

    async def go():
        async with websockets.connect(f"ws://{env.host}:{env.port}/ws", host="127.0.0.1", port=env.port,
                                      additional_headers={"Cookie": cookie}) as ws:
            await ws.send("ping")
            assert await ws.recv() == "echo: ping"
            accounts.sign_out(env.store, "sid-chris")  # what /web/api/signout does to the session
            with pytest.raises(websockets.ConnectionClosed) as e:
                await asyncio.wait_for(ws.recv(), 5)
            return e.value.rcvd.code
    assert asyncio.run(go()) == 4403
    r = b.get(f"{env.prev}/", follow=False)
    assert r.status_code == 302 and "/web/api/preview-auth" in r.headers["location"]


def test_signing_in_as_another_account_ends_the_old_preview_access(env):
    previews.record_sandbox(env.store, env.task.id, "slcloud-up")
    b = signed_in(env)
    assert b.get(f"{env.prev}/").status_code == 200
    pat = env.store.query("SELECT id FROM members WHERE handle='pat'")[0]["id"]
    env.store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password("pat password 123"), pat))
    r = b.c.post(f"http://127.0.0.1:{env.port}/web/api/signin", json={"handle": "pat", "password": "pat password 123"},
                 headers={"host": f"localhost:{env.port}", "origin": env.main, "cookie": "sid=sid-chris"})
    assert r.status_code == 200
    assert not env.store.query("SELECT 1 FROM web_sessions WHERE sid_hash=?", (accounts._sha("sid-chris"),))
    r = b.get(f"{env.prev}/", follow=False)  # chris's slc_preview cookie, now without its session
    assert r.status_code == 302 and "/web/api/preview-auth" in r.headers["location"]


def test_stopped_after_row_cleared(env):
    previews.record_sandbox(env.store, env.task.id, "slcloud-up")
    b = signed_in(env)
    assert b.get(f"{env.prev}/").status_code == 200
    previews.clear_sandbox(env.store, env.task.id, "slcloud-up")
    r = b.get(f"{env.prev}/")
    assert r.status_code == 503 and "Preview stopped" in r.text
    assert f"{env.main}/runs/chris/demo" in r.text and "0.0.0.0" in r.text
    assert b.get(f"{env.main}/web/api/runs/chris/demo").json()["previews"][0]["live"] is False


@pytest.mark.skipif(sys.platform != "linux", reason="binds 127.0.0.2, which only Linux routes by default")
def test_sandbox_subnet_client_refused(tmp_path, monkeypatch, upstream):
    app, store, t, port, (srv, th) = _make(tmp_path, monkeypatch, upstream, subnet="127.0.0.0/8")
    try:
        previews.record_sandbox(store, t.id, "slcloud-up")
        b = Browser(port, local="127.0.0.2")  # not 127.0.0.1: a connection from the server's own address is let through
        assert b.get(f"http://{t.id.removeprefix('t_')}-3000.preview.localhost:{port}/").status_code == 403
        assert b.get(f"http://localhost:{port}/web/api/runs").status_code == 403
    finally:
        srv.should_exit = True
        th.join(5)


# --- the handoff is bound to the browser that started it -----------------

def test_flow_sets_state_then_preview_cookie_and_clears_state(env):
    previews.record_sandbox(env.store, env.task.id, "slcloud-up")
    b = signed_in(env)
    assert b.get(f"{env.prev}/").status_code == 200
    assert "slc_preview" in b.jar[env.host] and "slc_preview_state" not in b.jar[env.host]
    assert not any("/__slcloud/start" in u for u in b.visited)  # no restart on the normal path


def _handoff_url(env, attacker):
    """The handoff URL the attacker's own browser is sent to (stop before its callback)."""
    url = f"{env.prev}/"
    for _ in range(4):
        r = attacker.get(url, follow=False)
        url = str(httpx.URL(url).join(r.headers["location"]))
        if "/__slcloud/auth?" in url:
            return url
    raise AssertionError("no handoff")


def test_attackers_handoff_url_does_not_sign_in_another_browser(env):
    previews.record_sandbox(env.store, env.task.id, "slcloud-up")
    link = _handoff_url(env, signed_in(env, "chris"))
    victim = Browser(env.port)  # signed out, never started a preview flow
    victim.get(link)
    assert "slc_preview" not in victim.jar.get(env.host, {})
    assert any(u.startswith(f"{env.main}/signin?next=") for u in victim.visited)  # restarted for the victim
    pat = signed_in(env, "pat")  # signed in as someone else: pat's own session decides (no view: 404)
    assert pat.get(link).status_code == 404 and "slc_preview" not in pat.jar.get(env.host, {})


def test_blocked_cookies_end_on_an_error_page_not_a_redirect_loop(env):
    previews.record_sandbox(env.store, env.task.id, "slcloud-up")
    b = signed_in(env)
    b.blocked = {"slc_preview_state"}
    r = b.get(f"{env.prev}/")
    assert r.status_code == 400 and "cookies" in r.text and r.headers["cache-control"] == "no-store"
    assert sum("/__slcloud/auth?" in u for u in b.visited) == 2
