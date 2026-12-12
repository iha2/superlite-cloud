"""Blocking run operations must not stall other cookie API requests."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, auth, members, operator, repos, runviews, webapi
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store


@pytest.mark.parametrize("operation", [
    "create", "respond", "cancel", "operator_respond", "operator_cancel", "operator_plan",
])
def test_slow_run_operation_does_not_block_another_request(tmp_path, monkeypatch, operation):
    store = Store(str(tmp_path / "s.db"))
    engine = Engine(store)
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    workspace = auth.create_workspace(store, "acme")
    member = members.create_member(store, workspace, "ada", "ada@example.com", "admin")
    store.exec("UPDATE members SET password = ? WHERE id=?", (accounts.hash_password("correct horse battery"), member))
    operator.bootstrap(store, member)
    repos.add_repo(store, workspace, "https://github.com/acme/web", member)
    task = engine.submit(workspace, "https://github.com/acme/web", "fix it", "claude", "main",
                         owner=member, name="fix")
    if "respond" in operation:
        engine.transition(task.id, "running")
        engine.transition(task.id, "waiting")

    entered, release = Event(), Event()

    def wait():
        entered.set()
        assert release.wait(10), "test did not release blocking operation"

    if operation == "operator_plan":
        original = runviews.plan_docs

        def slow_plan(*args, **kwargs):
            wait()
            return original(*args, **kwargs)

        monkeypatch.setattr(runviews, "plan_docs", slow_plan)
    else:
        engine.notify = lambda task: wait()

    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings, "engine": engine}))
    origin = {"Origin": "http://testserver"}
    with TestClient(app, base_url="http://testserver") as client:
        assert client.post("/web/api/signin", json={"handle": "ada", "password": "correct horse battery"},
                           headers=origin).status_code == 200
        prefix = f"/web/api/operator/workspaces/{workspace}" if operation.startswith("operator_") else "/web/api"
        path = f"{prefix}/runs/ada/fix"
        if operation == "create":
            method, path, body, expected = (
                "POST", "/web/api/runs", {"repo": "https://github.com/acme/web", "prompt": "new"}, 201)
        elif "respond" in operation:
            method, path, body, expected = "POST", path + "/respond", {"answer": "yes"}, 202
        elif "cancel" in operation:
            method, path, body, expected = "POST", path + "/cancel", {}, 202
        else:
            method, path, body, expected = "GET", path + "/plan", None, 200

        with ThreadPoolExecutor(max_workers=2) as pool:
            slow = pool.submit(client.request, method, path, json=body, headers=origin)
            try:
                assert entered.wait(5), "run operation did not start"
                concurrent = pool.submit(client.get, "/web/api/runs")
                try:
                    response = concurrent.result(timeout=3)
                except TimeoutError:
                    pytest.fail("another request was blocked by the slow run operation")
                assert response.status_code == 200
            finally:
                release.set()
            assert slow.result(timeout=5).status_code == expected

    if operation in ("operator_cancel", "operator_respond"):
        action = "run.cancel" if operation == "operator_cancel" else "run.respond"
        assert len(store.query("SELECT 1 FROM audit WHERE action=? AND target=?", (action, task.id))) == 1
