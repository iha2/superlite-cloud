"""Real-stack fixture: Python front door + `next start` on free ports, a temp data dir, fake keys only."""
from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "web"
SHOTS = ROOT / ".superlite" / "e2e" / "real"
FAKE_KEY = "sk-test-0123456789wxyzabcd"  # fake: never a real provider key
PASSWORD = "correct-horse-battery"
REPO_URL = "https://git.example.test/acme/demo"
PY_SERVER = f"""
import os, subprocess, uvicorn
from functools import partial
from slcloud import app, keytest, repos, setup
from slcloud.config import load_settings
original_test_key = keytest.test_key
def test_key(provider, key):
    return (True, "works") if key == {FAKE_KEY!r} else original_test_key(provider, key)
keytest.test_key = test_key
setup.make_router = partial(setup.make_router, test_key=test_key)
original_repo_check = repos.check
def check_repo(url):
    if repos.canonical(url) != {REPO_URL!r}:
        return original_repo_check(url)
    result = subprocess.run(["git", "ls-remote", "--symref", "--", os.environ["E2E_GIT_REPO"], "HEAD"],
                            capture_output=True, text=True, timeout=20)
    branch = next((line.split()[1].removeprefix("refs/heads/") for line in result.stdout.splitlines()
                   if line.startswith("ref: refs/heads/") and line.endswith("\\tHEAD")), None)
    return {{"read": result.returncode == 0, "push": None, "default_branch": branch,
            "error": None if result.returncode == 0 else "cannot read the repository"}}
repos.check = check_repo
uvicorn.run(app.build(load_settings(dict(os.environ))), host="127.0.0.1",
            port=int(os.environ["E2E_PORT"]), log_level="warning")
"""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait(url: str, what: str, proc: subprocess.Popen, timeout: float = 60) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            raise RuntimeError(f"{what} exited early with {proc.returncode}")
        try:
            urllib.request.urlopen(url, timeout=2).close()
            return
        except urllib.error.HTTPError:
            return  # it answered
        except OSError:
            time.sleep(0.3)
    raise RuntimeError(f"{what} did not come up at {url}")


class Stack:
    def __init__(self, tmp: Path, git_repo: Path):
        from cryptography.fernet import Fernet

        self.data = tmp / "data"
        self.py_port, self.web_port = _free_port(), _free_port()
        self.url = f"http://127.0.0.1:{self.py_port}"  # the only address a browser uses
        self.env = {
            **os.environ,
            "PYTHONPATH": str(ROOT / "src"),
            "SLCLOUD_DATA": str(self.data),
            "SLCLOUD_MASTER_KEY": Fernet.generate_key().decode(),
            "SLCLOUD_SANDBOX": "process",
            "SLCLOUD_URL": self.url,
            "SLCLOUD_WEB_URL": f"http://127.0.0.1:{self.web_port}",
            "E2E_PORT": str(self.py_port),
            "E2E_GIT_REPO": str(git_repo),
            # Worker clones use a local rewrite; checks are faked in the test server above.
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.file://{git_repo}.insteadOf",
            "GIT_CONFIG_VALUE_0": REPO_URL,
        }
        self.procs: list[subprocess.Popen] = []
        self._logs: list = []

    def _spawn(self, argv: list[str], env: dict, cwd: Path, name: str) -> subprocess.Popen:
        log = open(self.data.parent / f"{name}.log", "ab")
        self._logs.append(log)
        p = subprocess.Popen(argv, env=env, cwd=cwd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        self.procs.append(p)
        return p

    def cli(self, *args: str) -> str:
        r = subprocess.run([sys.executable, "-m", "slcloud", *args], env=self.env, capture_output=True,
                           text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        return r.stdout

    def start(self) -> None:
        self.data.mkdir(parents=True, exist_ok=True)
        py = self._spawn([sys.executable, "-c", PY_SERVER], self.env, ROOT, "python")
        web_env = {**os.environ, "SLCLOUD_INTERNAL_URL": self.url, "NEXT_TELEMETRY_DISABLED": "1"}
        node = self._spawn(["node", str(WEB / "node_modules/next/dist/bin/next"), "start", "-p", str(self.web_port),
                            "-H", "127.0.0.1"], web_env, WEB, "web")
        _wait(f"{self.url}/web/api/invites/none", "python", py)
        _wait(f"http://127.0.0.1:{self.web_port}/signin", "web", node)
        _wait(f"{self.url}/signin", "front door", py)

    def stop(self) -> None:
        for p in self.procs:
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGTERM)  # the group this fixture started, nothing else
                except ProcessLookupError:
                    pass
        for p in self.procs:
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait(timeout=5)
        self.procs.clear()

    def restart(self) -> None:
        self.stop()
        self.start()

    def close(self) -> None:
        self.stop()
        for f in self._logs:
            f.close()

    def first_admin(self, handle: str = "admin") -> str:
        """Create the first admin with the CLI and return its register link. No email: the UI sets it."""
        out = self.cli("init", "team", "--member", handle)
        code = re.search(r"invite: (\S+)", out).group(1)
        return f"{self.url}/register?code={code}"


def _git_repo(tmp: Path) -> Path:
    repo = tmp / "demo.git"
    work = tmp / "demo-work"
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"}
    for args in (["init", "-q", "-b", "main", str(work)],):
        subprocess.run(["git", *args], check=True, env=env)
    (work / "README.md").write_text("demo\n")
    subprocess.run(["git", "-C", str(work), "add", "."], check=True, env=env)
    subprocess.run(["git", "-C", str(work), "commit", "-q", "-m", "init"], check=True, env=env)
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(repo)], check=True, env=env)
    return repo


@pytest.fixture
def stack():
    if not (WEB / ".next" / "BUILD_ID").exists():
        pytest.skip("web/.next is not built: run `cd web && npm ci && npx next build`")
    pytest.importorskip("playwright.sync_api", reason="Playwright (Python) is not installed")
    with tempfile.TemporaryDirectory(prefix="slcloud-e2e-") as t:
        tmp = Path(t)
        s = Stack(tmp, _git_repo(tmp))
        try:
            s.start()
            yield s
        finally:
            s.close()  # also on failure: no server is left running


@pytest.fixture
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"Chromium is not installed for Playwright: {str(e).splitlines()[0]}")
        try:
            yield b
        finally:
            b.close()
