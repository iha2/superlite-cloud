import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, analytics, auth, members, webapi
from slcloud.config import Settings
from slcloud.store import Store


@pytest.mark.parametrize("role,operator", [("member", False), ("admin", False), ("admin", True)])
def test_me_workspace_id_scopes_insights_analytics(tmp_path, role, operator):
    store = Store(str(tmp_path / "db"))
    workspace = auth.create_workspace(store, "all")
    other = auth.create_workspace(store, "other")
    member = members.create_member(store, workspace, "ada", "ada@example.com", role)
    if operator:
        store.exec("INSERT INTO operators(member,granted_by,at) VALUES(?,?,?)", (member, member, "now"))
    for tid, ws in (("local", workspace), ("foreign", other)):
        store.exec("INSERT INTO run_metrics(task,workspace,started_by,agent,created,ended,outcome) "
                   "VALUES(?,?,?,'claude','2026-01-01','2026-01-01','done')", (tid, ws, member))
    sid = "test-session"
    store.exec("INSERT INTO web_sessions(sid_hash,member,expires) VALUES(?,?,?)",
               (accounts._sha(sid), member, time.time() + 300))
    settings = Settings(str(tmp_path), str(tmp_path / "db"), str(tmp_path / "work"), "key",
                        public_url="http://testserver")
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings}))
    with TestClient(app, base_url="http://testserver", cookies={"sid": sid}) as client:
        me = client.get("/web/api/me").json()
        assert me["workspace"] == "all"
        assert me["workspace_id"] == workspace
        response = client.get("/web/api/analytics", params={"workspace": me["workspace_id"], "group_by": "agent"})
        assert response.status_code == 200
        assert response.json()["groups"][0]["runs"] == 1


def test_grouped_csv_limit_limits_groups_not_their_counts(tmp_path):
    store = Store(str(tmp_path / "db"))
    workspace = auth.create_workspace(store, "team")
    member = members.create_member(store, workspace, "ada", "ada@example.com", "admin")
    for tid, agent in (("one", "claude"), ("two", "claude"), ("three", "codex")):
        store.exec("INSERT INTO run_metrics(task,workspace,started_by,agent,created,ended,outcome) "
                   "VALUES(?,?,?,?,'2026-01-01','2026-01-01','done')", (tid, workspace, member, agent))
    who = auth.Principal(workspace, "admin", member)
    csv = analytics.query(store, who, None, None, "agent", "csv", limit=1)
    lines = csv.splitlines()
    assert len(lines) == 2
    assert lines[1].startswith("claude,2,")
    assert len(analytics.query(store, who, None, None, "agent", "csv").splitlines()) == 3
