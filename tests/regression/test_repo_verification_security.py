import os
import socket
import subprocess
import threading
import time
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
from slcloud.errors import Rejected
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

    result.update(read=False, default_branch=None, error="cannot read the repository")
    response = client.post("/web/api/repos", json={"url": url + ".git"}, headers=headers)
    assert response.status_code == 200
    repo = response.json()["repo"]
    assert (repo["default_branch"], repo["read"], repo["error"]) == (None, False, result["error"])
    assert client.get("/web/api/repos").json()[0] == repo


def test_unknown_check_state_is_not_invented():
    item = product._repo_json({"url": "https://github.com/a/b"})
    assert item["default_branch"] is None
    assert item["read"] is None and item["push"] is None


def addresses(*ips):
    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "",
             (ip, 443, 0, 0) if ":" in ip else (ip, 443)) for ip in ips]


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "100.64.0.1",
                                 "192.0.0.8", "192.88.99.2", "224.0.0.1", "::1", "fc00::1",
                                 "::ffff:127.0.0.1"])
def test_check_rejects_non_global_dns_results(monkeypatch, ip):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: addresses("93.184.216.34", ip))
    with pytest.raises(Rejected):
        repos.check("https://example.com/a/b")
    with pytest.raises(Rejected):
        repos.check("git@example.com:a/b")


def test_check_pins_ssh_and_isolates_git_config(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: addresses("93.184.216.34"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_SSH", "unsafe")
    calls = []

    def run(args, **kw):
        calls.append((args, kw["env"]))
        return subprocess.CompletedProcess(args, 0, "ref: refs/heads/trunk\tHEAD\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    assert repos.check("git@example.com:a/b")["default_branch"] == "trunk"
    env = calls[0][1]
    assert "HostName=93.184.216.34" in env["GIT_SSH_COMMAND"]
    assert "HostKeyAlias=example.com" in env["GIT_SSH_COMMAND"]
    assert "GIT_SSH" not in env and "GIT_CONFIG_COUNT" not in env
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
