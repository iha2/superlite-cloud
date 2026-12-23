"""Web streams: run stream with levels, workspace status stream, nudge levels."""
import asyncio
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import members as real_members
from slcloud import repos, runs, stream
from slcloud.auth import Principal
from slcloud.engine import Engine
from slcloud.store import Store

REPO = "https://github.com/acme/app"


@pytest.fixture
def env(tmp_path, monkeypatch):
    st = Store(str(tmp_path / "s.db"))
    eng = Engine(st)
    ids = {h: real_members.create_member(st, "w_ab12", h, f"{h}@example.com", "member")
           for h in ("chris", "pat", "sam")}
    ids["other"] = real_members.create_member(st, "w_zz", "other", "other@example.com", "member")
    repos.add_repo(st, "w_ab12", REPO, ids["chris"])
    repos.add_repo(st, "w_zz", REPO, ids["other"])
    who = {h: Principal("w_ab12", "member", ids[h], h) for h in ("chris", "pat", "sam")}
    who["other"] = Principal("w_zz", "member", ids["other"], "other")
    run = eng.submit("w_ab12", REPO, "Fix the login redirect", "claude", "main", owner=ids["chris"])
    monkeypatch.setattr(stream.time, "sleep", lambda s: None)
    return st, eng, ids, who, run


def frames(resp, limit=50):
    async def run():
        out = []
        async for chunk in resp.body_iterator:
            out.append(chunk if isinstance(chunk, str) else chunk.decode())
            if len(out) >= limit:
                break
        return out
    return asyncio.run(run())


def test_bearer_sse_unchanged(env, monkeypatch):
    st, eng, ids, who, run = env
    st.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
            (run.id, "tool", json.dumps({"step": 14, "tool": "Edit", "target": "api.py"}), "x"))
    st.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
            (run.id, "status", json.dumps({"to": "done"}), "x"))
    st.exec("UPDATE tasks SET status='done' WHERE id=?", (run.id,))
    seen = []
    real = stream._get_run
    monkeypatch.setattr(stream, "_get_run", lambda s, w, r, need="owner": (seen.append(need), real(s, w, r, need=need))[1])
    app = FastAPI()
    app.include_router(stream.make_router(st, eng, lambda: who["chris"]))
    r = TestClient(app).get("/api/runs/login_fix/events")
    evs = [e for e in eng.events(run.id) if e["kind"] in ("tool", "status") and e["data"].get("to") != "queued"]
    assert 'id: %d\nevent: tool\ndata: {"run":"login_fix","step":14,"tool":"Edit","target":"api.py"}\n\n' % evs[0]["id"] in r.text
    assert r.text.endswith('data: {"run":"login_fix","to":"done"}\n\n')
    assert seen and set(seen) == {"view"}
    assert TestClient(app).get("/api/runs/nope/events").json() == {"error": "not found"}


def test_view_share_reads_stream(env):
    st, eng, ids, who, run = env
    r = stream.run_stream(eng, st, who["pat"], "chris/login_fix", 0)
    assert r.status_code == 404
    runs.share(st, who["chris"], "login_fix", "pat", "view")
    assert stream.run_stream(eng, st, who["pat"], "chris/login_fix", 0).status_code == 200


def test_unshare_closes_feed(env, monkeypatch):
    st, eng, ids, who, run = env
    runs.share(st, who["chris"], "login_fix", "pat", "view")
    ticks = []

    async def sleep(s):
        ticks.append(1)
        if len(ticks) == 1:
            runs.unshare(st, who["chris"], "login_fix", "pat")
    monkeypatch.setattr(stream.anyio, "sleep", sleep)
    resp = stream.run_stream(eng, st, who["pat"], "chris/login_fix", 10**9)
    assert frames(resp) == []
    assert len(ticks) == 1


def test_workspace_status_only(env):
    st, eng, ids, who, run = env
    eng.set_status(run.id, "running") if hasattr(eng, "set_status") else st.exec(
        "INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)", (run.id, "status", '{"to":"running"}', "x"))
    st.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)", (run.id, "tool", '{"step":1}', "x"))
    other = eng.submit("w_zz", REPO, "Other", "claude", "main", owner=ids["other"])
    st.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)", (other.id, "status", '{"to":"running"}', "x"))
    st.exec("UPDATE tasks SET started_by=? WHERE id=?", (ids["pat"], run.id))
    resp = stream.workspace_stream(eng, st, who["sam"], 0)
    out = frames(resp, limit=2)
    assert out and all(f.split("\n")[1] == "event: status" for f in out)
    datas = [json.loads(f.split("data: ")[1]) for f in out]
    assert all({"run", "ref", "owner_handle", "started_by", "to"} <= set(d) for d in datas)
    assert all(d["ref"] == "chris/login_fix" and d["owner_handle"] == "chris" for d in datas)
    assert {k: datas[-1][k] for k in ("run", "ref", "owner_handle", "started_by", "to")} == {
        "run": "login_fix", "ref": "chris/login_fix", "owner_handle": "chris", "started_by": "pat", "to": "running"}
    assert not any(d["run"] == "other" for d in datas)
    assert len(out) == 2


def test_workspace_stream_never_closes_itself(env):
    st, eng, ids, who, run = env
    t = {"v": 0.0}

    def sleep(s):
        t["v"] += 10
    out = list(stream._workspace_lines(st, who["sam"], 10**9, lambda c=iter(range(8)): next(c, None) is not None,
                                       sleep, clock=lambda: t["v"]))
    assert out and set(out) == {": keep-alive\n\n"}


def test_workspace_stream_closes_for_locked_member(env):
    st, eng, ids, who, run = env
    st.exec("UPDATE members SET locked=1 WHERE id=?", (ids["sam"],))
    assert frames(stream.workspace_stream(eng, st, who["sam"], 0)) == []


def test_nudge_needs_edit(env):
    st, eng, ids, who, run = env
    runs.share(st, who["chris"], "login_fix", "pat", "view")
    assert stream.nudge(eng, st, who["pat"], "chris/login_fix", "x") == (404, {"error": "not found"})
    runs.share(st, who["chris"], "login_fix", "pat", "edit")
    code, body = stream.nudge(eng, st, who["pat"], "chris/login_fix", "try the cache")
    assert code == 202 and body["status"] == "queued" and isinstance(body["id"], int)
    assert stream.nudge(eng, st, who["pat"], "chris/login_fix", "  ")[0] == 400
    st.exec("UPDATE tasks SET status='done' WHERE id=?", (run.id,))
    assert stream.nudge(eng, st, who["chris"], "login_fix", "x") == (202, {"id": None, "status": "reopened"})
    row = st.query("SELECT status, reopens FROM tasks WHERE id=?", (run.id,))[0]
    assert row["status"] == "queued" and row["reopens"] == 1
    st.exec("UPDATE tasks SET status='cancelled' WHERE id=?", (run.id,))
    assert stream.nudge(eng, st, who["chris"], "login_fix", "x") == (
        409, {"error": "login_fix was cancelled; cancelled runs are final"})
    assert stream.nudge(eng, st, who["other"], "chris/login_fix", "x")[0] == 404


def test_cookie_streams_close_when_their_session_is_gone(env):
    """A cookie stream whose web session was deleted (sign-out, password change) sends nothing more."""
    st, eng, ids, who, run = env
    st.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
            (run.id, "tool", json.dumps({"step": 1, "tool": "Edit", "target": "a.py"}), "x"))
    assert frames(stream.run_stream(eng, st, who["chris"], "login_fix", 0, session_ok=lambda: False)) == []
    assert frames(stream.workspace_stream(eng, st, who["chris"], 0, session_ok=lambda: False)) == []
    live = frames(stream.run_stream(eng, st, who["chris"], "login_fix", 0, session_ok=lambda: True), limit=3)
    assert any("event: tool" in f for f in live)  # the same stream with a live session still flows
