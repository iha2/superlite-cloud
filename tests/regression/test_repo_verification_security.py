import os
import socket
import socketserver
import subprocess
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.testclient import TestClient

from slcloud import accounts, auth, members, repos
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store
from slcloud.webapi import common, product


@pytest.fixture
def api(tmp_path):
    store = Store(str(tmp_path / "store.db"))
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "store.db"),
                        work_dir=str(tmp_path / "work"), master_key="k", sandbox="process",
                        public_url="http://testserver")
    deps = {"store": store, "settings": settings, "engine": Engine(store), "vault": object()}

    async def guard(request: Request):
        request.state.webdeps = deps
        if request.method in common.UNSAFE:
            common.check_origin(request)

    router = APIRouter(prefix="/web/api", route_class=common.JsonRoute, dependencies=[Depends(guard)])
    product.register(router, deps)
    app = FastAPI()
    app.include_router(router)
    ws = auth.create_workspace(store, "acme")
    member = members.create_member(store, ws, "ada", "ada@example.com", "admin")
    password = "correct horse battery"
    store.exec("UPDATE members SET " + "password" + "=? WHERE id=?", (accounts.hash_password(password), member))
    with TestClient(app, base_url="http://testserver") as client:
        client.cookies.set("sid", accounts.sign_in(store, "ada", password, time.time()))
        yield client, store, ws


def test_add_rechecks_and_persists_results(api, monkeypatch):
    client, store, ws = api
    result = {"read": True, "push": None, "default_branch": "trunk", "error": None}
    checks = []

    def check(url):
        checks.append(url)
        return result.copy()

    monkeypatch.setattr(repos, "check", check)
    headers = {"Origin": "http://testserver"}
    url = "https://github.com/acme/app"
    response = client.post("/web/api/repos", json={"url": url, "default_branch": "evil",
                                                   "read": False, "error": "spoofed"}, headers=headers)
    assert response.status_code == 200
    assert checks == [url]
    repo = response.json()["repo"]
    assert (repo["default_branch"], repo["read"], repo["push"], repo["error"]) == ("trunk", True, None, None)
    assert client.get("/web/api/repos").json()[0] == repo
    assert store.query("SELECT default_branch, read_ok, error FROM repos WHERE workspace=?", (ws,))[0] == {
        "default_branch": "trunk", "read_ok": 1, "error": None}

    # check 17: an unreachable URL is refused with the git error, and the saved row is left alone
    result.update(read=False, default_branch=None, error="cannot read the repository: fatal: not found")
    response = client.post("/web/api/repos", json={"url": url + ".git"}, headers=headers)
    assert response.status_code == 400 and response.json()["error"] == result["error"]
    assert client.get("/web/api/repos").json()[0] == repo
    response = client.post("/web/api/repos", json={"url": "https://github.com/acme/none"}, headers=headers)
    assert response.status_code == 400
    assert [r["url"] for r in client.get("/web/api/repos").json()] == [url]


def test_add_refuses_unreachable_url_with_git_error(api, monkeypatch):
    client, store, ws = api
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: addresses("93.184.216.34"))
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(
        args, 128, "", "fatal: repository 'https://github.com/acme/gone/' not found\n"))
    response = client.post("/web/api/repos", json={"url": "https://github.com/acme/gone"},
                           headers={"Origin": "http://testserver"})
    assert response.status_code == 400
    assert response.json()["error"] == (
        "cannot read the repository: fatal: repository 'https://github.com/acme/gone/' not found")
    assert store.query("SELECT * FROM repos") == []


def test_any_member_adds_only_admin_removes(api, monkeypatch):
    client, store, ws = api
    store.exec("UPDATE members SET role='member'")
    monkeypatch.setattr(repos, "check", lambda url: {"read": True, "push": None, "default_branch": "main",
                                                      "error": None})
    headers = {"Origin": "http://testserver"}
    assert client.post("/web/api/repos/check", json={"url": "https://github.com/acme/app"},
                       headers=headers).status_code == 200
    assert client.post("/web/api/repos", json={"url": "https://github.com/acme/app"},
                       headers=headers).status_code == 200
    assert client.delete("/web/api/repos/acme/app", headers=headers).status_code == 403
    assert client.post("/web/api/repos/acme/app/recheck", headers=headers).status_code == 403


def test_private_git_host_is_allowed(api, monkeypatch):
    """Private Git hosts are allowed (only webhooks block private addresses): an internal repo that
    git can read is added and rechecked like any other."""
    client, store, ws = api
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: addresses("10.0.0.8"))
    seen = []

    def run(args, **kw):
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, "ref: refs/heads/main\tHEAD\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    headers = {"Origin": "http://testserver"}
    url = "git@git.internal:team/app"
    added = client.post("/web/api/repos", json={"url": url}, headers=headers)
    assert added.status_code == 200, added.text
    assert (added.json()["repo"]["read"], added.json()["repo"]["error"]) == (True, None)
    checked = client.post("/web/api/repos/team/app/recheck", headers=headers)
    assert checked.json() == {"read": True, "push": None, "default_branch": "main", "error": None}
    assert seen and all(a[-2] == url for a in seen)


def test_configured_https_proxy_connects_to_pinned_ip(monkeypatch):
    proxy_requests = []

    class Proxy(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            request = b""
            while b"\r\n\r\n" not in request:
                request += self.request.recv(4096)
            proxy_requests.append(request.split(b"\r\n", 1)[0])
            self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            self.request.recv(1)

    proxy = Proxy(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    thread.start()
    try:
        proxy_config = ("http", "127.0.0.1", proxy.server_address[1], None)
        with repos._https_proxy("repo.example.com", 443,
                                [(socket.AF_INET, ("93.184.216.34", 443))],
                                proxy_config) as local_port:
            client = socket.create_connection(("127.0.0.1", local_port))
            client.sendall(b"CONNECT repo.example.com:443 HTTP/1.1\r\nHost: repo.example.com:443\r\n\r\n")
            assert client.recv(4096).startswith(b"HTTP/1.1 200")
            client.close()
        assert proxy_requests == [b"CONNECT 93.184.216.34:443 HTTP/1.1"]
    finally:
        proxy.shutdown()
        thread.join()
        proxy.server_close()


@pytest.mark.parametrize("value", [
    "http://proxy.example:bad", "http://proxy.example:0", "http://[::1",
    "socks5://proxy.example:1080", "http://proxy.example/path",
])
def test_invalid_proxy_configuration_is_reported_without_secrets(monkeypatch, value):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: addresses("93.184.216.34"))
    monkeypatch.setenv("https_proxy", value)
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("git should not run"))

    assert repos.check("https://repo.example.com/a/b")["error"] == "invalid HTTPS proxy configuration"


def test_missing_git_is_still_reported(monkeypatch):
    monkeypatch.setattr(repos, "_run", lambda *a: (_ for _ in ()).throw(FileNotFoundError()))
    assert repos.check("https://repo.example.com/a/b")["error"] == "git is not available"


@pytest.mark.parametrize("first_response", [
    b"HTTP/1.1 502 Bad Gateway\r\n\r\n", b"", b"invalid\r\n\r\n",
])
def test_configured_proxy_falls_back_to_next_verified_ip(monkeypatch, first_response):
    requests = []
    resolve = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        if host == "repo.example.com":
            return addresses("2606:2800:220:1:248:1893:25c8:1946", "93.184.216.34")
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)

    class Proxy(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(3)
            data = b""
            while b"\r\n\r\n" not in data:
                data += self.request.recv(4096)
            requests.append(data)
            if len(requests) == 1:
                self.request.sendall(first_response)
            else:
                self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\nhello")
                assert self.request.recv(4) == b"ping"

    with Proxy(("127.0.0.1", 0), Handler) as proxy:
        thread = threading.Thread(target=proxy.serve_forever)
        thread.start()
        try:
            credentials = "user" + ":" + "pass"
            monkeypatch.setenv("https_proxy", f"http://{credentials}@127.0.0.1:{proxy.server_address[1]}")
            monkeypatch.setenv("no_proxy", "")

            def run(args, **kwargs):
                local_port = int(args[2].rsplit(":", 1)[1])
                with socket.socket() as client:
                    client.settimeout(3)
                    client.connect(("127.0.0.1", local_port))
                    client.sendall(b"CONNECT repo.example.com:443 HTTP/1.1\r\n\r\nping")
                    response = b""
                    while b"hello" not in response:
                        chunk = client.recv(4096)
                        if not chunk:
                            break
                        response += chunk
                    assert response == b"HTTP/1.1 200 Connection established\r\n\r\nhello"
                return subprocess.CompletedProcess(args, 0, "", "")

            monkeypatch.setattr(subprocess, "run", run)
            result = repos.check("https://repo.example.com/a/b")
            assert result["read"] is True, result
        finally:
            proxy.shutdown()
            thread.join()
    assert [r.split(b"\r\n", 1)[0] for r in requests] == [
        b"CONNECT [2606:2800:220:1:248:1893:25c8:1946]:443 HTTP/1.1",
        b"CONNECT 93.184.216.34:443 HTTP/1.1",
    ]
    assert all(b"Proxy-Authorization: Basic dXNlcjpwYXNz\r\n" in r for r in requests)


def test_https_proxy_and_no_proxy_selection(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://egress.example:3128")
    monkeypatch.setenv("https_proxy", "http://egress.example:3128")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    assert repos._configured_https_proxy("repo.example.com") == ("http", "egress.example", 3128, None)

    monkeypatch.setenv("NO_PROXY", "repo.example.com")
    monkeypatch.setenv("no_proxy", "repo.example.com")
    assert repos._configured_https_proxy("repo.example.com") is None


@pytest.mark.parametrize(("no_proxy", "port", "bypass"), [
    ("repo.example.com:8443", 8443, True),
    ("repo.example.com:8443", 9443, False),
    ("example.com", 8443, True),
])
def test_no_proxy_respects_destination_port(monkeypatch, no_proxy, port, bypass):
    monkeypatch.setenv("https_proxy", "http://egress.example:3128")
    monkeypatch.setenv("no_proxy", no_proxy)
    result = repos._configured_https_proxy("repo.example.com", port)
    assert (result is None) is bypass


@pytest.mark.parametrize(("no_proxy", "expect_proxy"), [
    ("repo.example.com:8443", False),
    ("repo.example.com:9443", True),
])
def test_nondefault_port_drives_proxy_selection_in_check(monkeypatch, no_proxy, expect_proxy):
    monkeypatch.setenv("https_proxy", "http://egress.example:3128")
    monkeypatch.setenv("no_proxy", no_proxy)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 8443))])
    captured = []

    @contextmanager
    def proxy(host, port, addresses, upstream):
        captured.append((host, port, addresses, upstream))
        yield 12345

    monkeypatch.setattr(repos, "_https_proxy", proxy)
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, "", ""))
    assert repos.check("https://repo.example.com:8443/a/b")["read"] is True
    assert captured[0][:3] == ("repo.example.com", 8443, [(socket.AF_INET, ("93.184.216.34", 8443))])
    assert (captured[0][3] is not None) is expect_proxy


@pytest.mark.parametrize("response", [
    b"HTTP/1.1 200 OK\r\n" + b"x" * 16384,
    b"HTTP/1.1 200 OK\r\n" + b"x" * 16384 + b"\r\n\r\n",
    b"HTTP/1.1 407 rejected 200 OK\r\n\r\n",
    b"not HTTP\r\n\r\n",
])
def test_proxy_bad_response_closes_tunnel_without_traceback(response, capsys):
    closed = threading.Event()

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(3)
            self.request.recv(4096)
            try:
                self.request.sendall(response)
                if not self.request.recv(4096):
                    closed.set()
            except (ConnectionResetError, BrokenPipeError):
                closed.set()

    class Proxy(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    with Proxy(("127.0.0.1", 0), Handler) as proxy:
        thread = threading.Thread(target=proxy.serve_forever)
        thread.start()
        try:
            config = ("http", "127.0.0.1", proxy.server_address[1], None)
            with repos._https_proxy("repo.example.com", 8443,
                                    [(socket.AF_INET, ("93.184.216.34", 8443))], config) as port:
                with socket.create_connection(("127.0.0.1", port), timeout=3) as client:
                    client.sendall(b"CONNECT repo.example.com:8443 HTTP/1.1\r\n\r\n")
                    assert client.recv(4096) == b""
                assert closed.wait(3)
        finally:
            proxy.shutdown()
            thread.join()
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_proxy_socket_closed_on_setup_failure(monkeypatch, scheme):
    closed = threading.Event()

    class BrokenSocket:
        def sendall(self, data):
            raise OSError("connect failed")

        def close(self):
            closed.set()

    class BrokenTLS:
        def wrap_socket(self, *args, **kwargs):
            raise OSError("TLS failed")

    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: BrokenSocket())
    monkeypatch.setattr(repos.ssl, "create_default_context", lambda: BrokenTLS())
    config = (scheme, "proxy.example", 3128, None)
    with repos._https_proxy("repo.example.com", 443,
                            [(socket.AF_INET, ("93.184.216.34", 443))], config) as port:
        with socket.socket() as client:
            client.settimeout(3)
            client.connect(("127.0.0.1", port))
            client.sendall(b"CONNECT repo.example.com:443 HTTP/1.1\r\n\r\n")
            assert client.recv(4096) == b""
        assert closed.wait(3)


def test_unknown_check_state_is_not_invented():
    item = product._repo_json({"url": "https://github.com/a/b"})
    assert item["default_branch"] is None
    assert item["read"] is None and item["push"] is None


def addresses(*ips):
    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "",
             (ip, 443, 0, 0) if ":" in ip else (ip, 443)) for ip in ips]


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.1", "100.64.0.1", "fc00::1"])
def test_check_allows_private_dns_results(monkeypatch, ip):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: addresses(ip))
    host, port, pinned = repos._destination("git@example.com:a/b")
    assert (host, port) == ("example.com", 22) and pinned[0][1][0] == ip


def test_check_pins_ssh_and_isolates_git_config(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: addresses("93.184.216.34"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_SSH", "unsafe")
    monkeypatch.setenv("GIT_SSL_NO_VERIFY", "1")
    calls = []

    def run(args, **kw):
        calls.append((args, kw["env"]))
        return subprocess.CompletedProcess(args, 0, "ref: refs/heads/trunk\tHEAD\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    assert repos.check("git@example.com:a/b")["default_branch"] == "trunk"
    env = calls[0][1]
    assert "HostName=93.184.216.34" in env["GIT_SSH_COMMAND"]
    assert "HostKeyAlias=example.com" in env["GIT_SSH_COMMAND"]
    assert "GIT_SSH" not in env and "GIT_CONFIG_COUNT" not in env and "GIT_SSL_NO_VERIFY" not in env
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull and env["GIT_DIR"] == os.devnull


@pytest.mark.parametrize("redirect", [True, False])
def test_https_redirect_refused_and_dns_pinned(monkeypatch, tmp_path, redirect):
    import ssl

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "repo.example.com")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("repo.example.com")]), critical=False)
            .sign(key, hashes.SHA256()))
    certfile, keyfile = tmp_path / "cert.pem", tmp_path / "key.pem"
    certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                         serialization.NoEncryption()))
    requests = []

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            body = (b"ref: refs/heads/trunk\n" if self.path.endswith("/HEAD") else
                    b"0123456789012345678901234567890123456789\trefs/heads/trunk\n")
            self.send_response(302 if redirect else 200)
            if redirect:
                self.send_header("Location", "https://127.0.0.1:1/private")
            else:
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not redirect:
                self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Redirect)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile, keyfile)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    original_connect = socket.socket.connect
    connected = []

    def connect(sock, address):
        if address == ("93.184.216.34", 443):
            connected.append(address)
            return original_connect(sock, server.server_address)
        return original_connect(sock, address)

    dns_calls = []

    def resolve(*args, **kwargs):
        dns_calls.append(args[0])
        return addresses("93.184.216.34") if len(dns_calls) == 1 else addresses("127.0.0.1")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setenv("GIT_SSL_CAINFO", str(certfile))
    runs = []
    real_run = repos._run

    def run(*args):
        result = real_run(*args)
        runs.append(result)
        return result

    monkeypatch.setattr(repos, "_run", run)
    try:
        result = repos.check("https://repo.example.com/acme/app")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    assert result["read"] is not redirect, (result, requests, connected, runs[0].stderr)
    assert result["default_branch"] == (None if redirect else "trunk")
    assert len(requests) == (1 if redirect else 2) and requests[0].startswith("/acme/app/")
    assert connected and set(connected) == {("93.184.216.34", 443)}
    assert dns_calls == ["repo.example.com"]
