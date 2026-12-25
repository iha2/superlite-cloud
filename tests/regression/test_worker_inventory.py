"""Worker inventory and isolated E2E key validation regressions."""
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import app as slapp
from slcloud import capacity, inventory, pool, recovery, webapi, worker
from slcloud.config import Settings
from slcloud.sandbox import JobResult
from slcloud.webapi import operator_routes


def _settings(root):
    return Settings(data_dir=str(root), db_path=str(root / "db"), work_dir=str(root / "work"),
                    master_key="test", sandbox="docker", worker_image="custom-sandbox:v1")


class Runner:
    def __init__(self):
        self.jobs = []
        self.empty_versions = set()

    def run(self, job):
        self.jobs.append(job)
        name = job.command[0]
        if name == "gemini":
            return JobResult(127, "", "", False)
        if name in self.empty_versions:
            return JobResult(0, "", "", False)
        return JobResult(0, f"{name} sandbox-version\n", "", False)


class _OneSlot:
    def __init__(self, size):
        self.thread = None

    def __len__(self):
        return int(bool(self.thread and self.thread.is_alive()))

    def wait_free(self, timeout):
        if self.thread:
            self.thread.join(timeout)
        return not (self.thread and self.thread.is_alive())

    def run(self, task, fn):
        self.thread = threading.Thread(target=fn, args=(task,), daemon=True)
        self.thread.start()

    def drain(self, timeout):
        return self.wait_free(timeout)


def test_sandbox_inventory_and_unavailable_state(tmp_path, monkeypatch):
    settings, runner = _settings(tmp_path), Runner()
    assert operator_routes._installed(settings.data_dir) is None
    inventory.publish(settings, runner)
    assert [j.command for j in runner.jobs] == [
        ["claude", "--version"], ["codex", "--version"], ["gemini", "--version"],
        ["cursor-agent", "--version"]]
    assert all(j.image == "custom-sandbox:v1" and not j.env for j in runner.jobs)
    versions = operator_routes._installed(settings.data_dir)
    assert versions == {"claude": "claude sandbox-version", "codex": "codex sandbox-version",
                        "gemini": None, "cursor": "cursor-agent sandbox-version"}
    now = time.time()
    monkeypatch.setattr(inventory.time, "time", lambda: now + inventory.MAX_AGE + 1)
    assert operator_routes._installed(settings.data_dir) is None


def test_bad_or_failed_report_is_never_fresh(tmp_path):
    settings, runner = _settings(tmp_path), Runner()
    inventory.publish(settings, runner)
    path = tmp_path / "worker-inventory.json"
    before = path.read_text()
    runner.run = lambda job: JobResult(125, "", "daemon unavailable", False)
    try:
        inventory.publish(settings, runner)
    except RuntimeError:
        pass
    else:
        raise AssertionError("sandbox failure should not publish an inventory")
    assert path.read_text() == before
    path.write_text(json.dumps({"at": time.time(), "versions": {"claude": "fake"}}))
    assert inventory.read(str(tmp_path)) is None
    path.write_text("{")
    assert inventory.read(str(tmp_path)) is None


def test_empty_successful_version_output_still_means_installed(tmp_path):
    settings, runner = _settings(tmp_path), Runner()
    runner.empty_versions.add("claude")
    inventory.publish(settings, runner)
    versions = inventory.read(settings.data_dir)
    assert versions["claude"] == ""
    assert versions["gemini"] is None


def test_inventory_worker_probes_on_startup_and_on_request(tmp_path, monkeypatch):
    monkeypatch.setattr(inventory, "REQUEST_POLL", 0.01)
    settings, runner = _settings(tmp_path), Runner()
    stop = threading.Event()
    thread = threading.Thread(target=inventory.maintain, args=(settings, runner, stop))
    thread.start()
    try:
        deadline = time.monotonic() + 2
        while len(runner.jobs) < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(runner.jobs) == 4
        report_path = tmp_path / "worker-inventory.json"
        report = json.loads(report_path.read_text())
        report["at"] = time.time() - inventory.MAX_AGE - 1
        report_path.write_text(json.dumps(report))
        inventory.request(settings.data_dir)
        deadline = time.monotonic() + 2
        while len(runner.jobs) < 8 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(runner.jobs) == 8
        time.sleep(0.05)
        assert len(runner.jobs) == 8
    finally:
        stop.set()
        thread.join(timeout=2)
    assert not thread.is_alive()


def test_worker_publishes_inventory_while_running_task(tmp_path, monkeypatch):
    settings, runner = _settings(tmp_path), Runner()
    done, published = threading.Event(), []
    if os.environ.get("SUPERLITE_REAL") != "1":  # the other tasks' modules
        monkeypatch.setattr(capacity, "limit", lambda n, m: (2, "test"))
        monkeypatch.setattr(pool, "Pool", _OneSlot)
        for mod, name, value in ((worker, "stop_attempts", []), (worker, "upkeep", None),
                                 (recovery, "recover", []), (recovery, "remove_own", True)):
            monkeypatch.setattr(mod, name, lambda *a, _v=value: _v, raising=False)
    else:
        runner.machine, runner.labelled, runner.remove = lambda: None, lambda: [], lambda name: True

    def busy_task(task, deps):
        deadline = time.monotonic() + 30
        while inventory.read(settings.data_dir) is None and time.monotonic() < deadline:
            time.sleep(0.01)
        published.append(inventory.read(settings.data_dir))
        done.set()

    monkeypatch.setattr(worker, "run_task", busy_task)
    store, _, engine, _ = slapp._parts(settings, runner)
    engine.submit("ws", "https://example.com/a/b", "go", "claude", "main", owner="me")
    deadline = time.monotonic() + 30
    slapp.run_worker(settings, runner=runner, poll=0.01,
                     stop=lambda: done.is_set() or time.monotonic() > deadline)
    assert published[0]["cursor"] == "cursor-agent sandbox-version"


def test_tokens_use_worker_report_not_server_commands(tmp_path, monkeypatch):
    settings, runner = _settings(tmp_path), Runner()
    who = SimpleNamespace(member="member")
    op = SimpleNamespace(is_operator=lambda store, member: False)
    keys = SimpleNamespace(list_factory_tokens=lambda store, vault: [{"provider": "anthropic", "tail": "1234"}])
    real_mod = operator_routes._mod
    monkeypatch.setattr(operator_routes, "need_session", lambda request: who)
    monkeypatch.setattr(operator_routes, "_mod", lambda name: {"operator": op, "keys": keys}.get(name)
                        or real_mod(name))
    app = FastAPI()
    app.include_router(webapi.make_router({"store": None, "vault": None, "settings": settings}))
    with TestClient(app) as client:
        rows = client.get("/web/api/agent-tokens").json()
        assert all(not r["ready"] and r["hint"] == "worker inventory unavailable" for r in rows)
        assert (tmp_path / "worker-inventory.request").exists()
        inventory.publish(settings, runner)
        monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("server must not probe local commands")))
        rows = {r["agent"]: r for r in client.get("/web/api/agent-tokens").json()}
        assert rows["claude"]["ready"] and rows["claude"]["version"] == "claude sandbox-version"
        assert rows["claude"]["masked"] is None
        assert not rows["gemini"]["installed"] and "not installed" in rows["gemini"]["hint"]
        assert rows["cursor"]["version"] == "cursor-agent sandbox-version"
        runner.empty_versions.add("claude")
        inventory.publish(settings, runner)
        rows = {r["agent"]: r for r in client.get("/web/api/agent-tokens").json()}
        assert rows["claude"]["installed"] and rows["claude"]["version"] is None

        request_path = tmp_path / "worker-inventory.request"
        request_path.unlink(missing_ok=True)
        path = tmp_path / "worker-inventory.json"
        data = json.loads(path.read_text())
        data["at"] = time.time() - inventory.MAX_AGE - 1
        path.write_text(json.dumps(data))

        def publish_after_request():
            deadline = time.monotonic() + 2
            while not request_path.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            if request_path.exists():
                inventory.publish(settings, runner)

        refresh = threading.Thread(target=publish_after_request)
        refresh.start()
        rows = {r["agent"]: r for r in client.get("/web/api/agent-tokens").json()}
        refresh.join(timeout=2)
        assert not refresh.is_alive()
        assert not rows["claude"]["installed"] and rows["claude"]["hint"] == "worker inventory unavailable"
        assert operator_routes._installed(settings.data_dir)["claude"] == ""


def test_e2e_stub_is_only_in_server_process():
    path = Path(__file__).resolve().parents[1] / "e2e" / "conftest.py"
    spec = importlib.util.spec_from_file_location("e2e_fixture", path)
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    code = """
import sys
from slcloud import app, keytest, setup
import uvicorn
keytest.test_key = lambda provider, key: (False, "original")
def run(application, **kwargs):
    from slcloud import keytest, setup
    assert keytest.test_key("openai", FAKE) == (True, "works")
    assert keytest.test_key("openai", FAKE + "x") == (False, "original")
    assert setup.make_router.keywords["test_key"]("openai", FAKE) == (True, "works")
    assert setup.make_router.keywords["test_key"]("openai", "other") == (False, "original")
app.build = lambda settings: None
uvicorn.run = run
exec(SERVER)
"""
    env = {**os.environ, "SLCLOUD_MASTER_KEY": "test", "E2E_PORT": "1"}
    source = f"FAKE = {fixture.FAKE_KEY!r}\nSERVER = {fixture.PY_SERVER!r}\n" + code
    result = subprocess.run([sys.executable, "-c", source], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
