import pytest
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import stream
from slcloud.store import Store
from slcloud.errors import BadTransition, Conflict, NotFound

EV = {"id": 418, "kind": "tool", "data": {"step": 14, "tool": "Edit", "target": "api.py"},
      "at": "2026-11-15T14:20:01Z"}
OLD = {"id": 417, "kind": "tool", "data": {"step": 13}, "at": "x"}


class FakeEngine:
    def __init__(self):
        self.nudges = []
        self.reopens = []
        self.reopen_error = None

    def reopen(self, task_id, member, text):
        if self.reopen_error is not None:
            raise self.reopen_error
        self.reopens.append((task_id, member, text))
        return SimpleNamespace(id=task_id, status="queued")

    def events(self, task_id, after=0):
        return [e for e in (OLD, EV) if e["id"] > after]

    def add_nudge(self, task_id, sender, text):
        self.nudges.append((task_id, sender, text))
        return 3


def lives(n):
    c = {"n": n}

    def alive():
        c["n"] -= 1
        return c["n"] >= 0
    return alive


def test_first_frame_shape():
    out = list(stream.sse_lines(FakeEngine(), "t_1", 417, lives(2), lambda s: None, run="login_fix"))
    assert out[0] == ('id: 418\nevent: tool\ndata: {"run":"login_fix","step":14,'
                      '"tool":"Edit","target":"api.py"}\n\n')


def test_replay_after_last_event_id():
    out = list(stream.sse_lines(FakeEngine(), "t_1", 417, lives(3), lambda s: None))
    assert len(out) == 1 and out[0].startswith("id: 418")
    assert not any("id: 417" in o for o in out)


def test_keepalive():
    t = {"v": 0.0}

    def sleep(s):
        t["v"] += 10

    out = list(stream.sse_lines(FakeEngine(), "t_1", 418, lives(8), sleep, clock=lambda: t["v"]))
    assert ": keep-alive\n\n" in out


def test_stream_ends_when_hidden():
    out = list(stream.sse_lines(FakeEngine(), "t_1", 0, lambda: False, lambda s: None))
    assert out == []


def client(monkeypatch, hidden=False):
    eng = FakeEngine()

    def get_run(store, who, ref, need="owner"):
        if hidden:
            raise NotFound(ref)
        return SimpleNamespace(id="t_1", name="login_fix")

    monkeypatch.setattr(stream, "_get_run", get_run)
    # stop the route's live loop after one pass
    monkeypatch.setattr(stream.time, "sleep", lambda s: None)
    app = FastAPI()
    who = SimpleNamespace(workspace="w", role="member", member="m_9f2c1a7e")
    store = Store(":memory:")
    store.exec("INSERT INTO members(id,workspace,handle,email,role,locked) VALUES('m_9f2c1a7e','w','pat','p@x.io','member',0)")
    store.exec("INSERT INTO notices(member,task,text,seen) VALUES('m_9f2c1a7e','t_1','a',0)")
    store.exec("INSERT INTO notices(member,task,text,seen) VALUES('m_9f2c1a7e','t_2','b',0)")
    app.include_router(stream.make_router(store, eng, lambda: who))
    c = TestClient(app)
    c.store = store
    return c, eng


def seen(c):
    return [r["seen"] for r in c.store.query("SELECT seen FROM notices ORDER BY id")]


def test_nudge_route(monkeypatch):
    c, eng = client(monkeypatch)
    r = c.post("/api/runs/login_fix/nudge", json={"text": "x"})
    assert r.status_code == 202 and r.json() == {"id": 3, "status": "queued"}
    assert eng.nudges == [("t_1", "m_9f2c1a7e", "x")]


def test_non_owner_404(monkeypatch):
    c, _ = client(monkeypatch, hidden=True)
    for r in (c.post("/api/runs/login_fix/nudge", json={"text": "x"}),
              c.get("/api/runs/login_fix/events")):
        assert r.status_code == 404 and r.json() == {"error": "not found"}


def test_watch_marks_only_that_run_seen(monkeypatch):
    c, _ = client(monkeypatch)
    monkeypatch.setattr(stream, "sse_lines", lambda *a, **k: iter(()))
    assert c.get("/api/runs/login_fix/events").status_code == 200
    assert seen(c) == [1, 0]


def test_nudge_marks_only_that_run_seen(monkeypatch):
    c, _ = client(monkeypatch)
    assert c.post("/api/runs/login_fix/nudge", json={"text": "x"}).status_code == 202
    assert seen(c) == [1, 0]


def test_hidden_run_marks_nothing(monkeypatch):
    c, _ = client(monkeypatch, hidden=True)
    c.get("/api/runs/login_fix/events")
    c.post("/api/runs/login_fix/nudge", json={"text": "x"})
    assert seen(c) == [0, 0]


class ScriptEngine:
    def __init__(self, evs):
        self.evs = evs

    def events(self, task_id, after=0):
        return [e for e in self.evs if e["id"] > after]


def _ev(i, kind, data):
    return {"id": i, "kind": kind, "data": data, "at": "x"}


def test_stream_closes_after_terminal_status():
    evs = [_ev(1, "tool", {"step": 1}), _ev(2, "result", {"text": "ok"}),
           _ev(3, "status", {"to": "done"})]
    out = list(stream.sse_lines(ScriptEngine(evs), "t_1", 0, lambda: True, lambda s: None))
    assert [o.split("\n")[1] for o in out] == ["event: tool", "event: result", "event: status"]


@pytest.mark.parametrize("to", ["done", "failed", "cancelled"])
def test_each_terminal_status_closes(to):
    out = list(stream.sse_lines(ScriptEngine([_ev(1, "status", {"to": to})]), "t_1", 0,
                                lambda: True, lambda s: None))
    assert len(out) == 1


def test_waiting_status_does_not_close():
    out = list(stream.sse_lines(ScriptEngine([_ev(1, "status", {"to": "waiting"})]), "t_1", 0,
                                lives(3), lambda s: None))
    assert len(out) == 1  # ended by alive(), not by the stream closing itself


def test_reopened_run_stays_open_after_replay():
    # history holds the old failed, then the reopen's queued and running: the run is live again
    evs = [_ev(1, "tool", {}), _ev(2, "status", {"to": "failed"}), _ev(3, "status", {"to": "queued"}),
           _ev(4, "reopened", {"from": "failed"}), _ev(5, "status", {"to": "running"})]
    eng = ScriptEngine(evs)
    polls = {"n": 0}

    def sleep(_):
        polls["n"] += 1
        if polls["n"] == 2:  # a live reply after the replay
            eng.evs.append(_ev(6, "result", {"text": "on it"}))

    out = list(stream.sse_lines(eng, "t_1", 0, lives(12), sleep, finished=lambda: False))
    assert [o.split("\n")[0] for o in out if o.startswith("id:")] == [f"id: {i}" for i in range(1, 7)]
    assert polls["n"] >= 3  # kept polling until alive() ended it, not closed by the old failed


def test_reopened_then_ended_again_closes():
    evs = [_ev(1, "status", {"to": "failed"}), _ev(2, "status", {"to": "queued"}),
           _ev(3, "status", {"to": "running"}), _ev(4, "status", {"to": "done"})]
    out = list(stream.sse_lines(ScriptEngine(evs), "t_1", 0, lambda: True, lambda s: None,
                                finished=lambda: False))
    assert len(out) == 4  # the latest status is terminal: it ends the stream


def test_replay_of_finished_run_sends_backlog_then_closes():
    evs = [_ev(1, "tool", {}), _ev(2, "status", {"to": "done"})]
    out = list(stream.sse_lines(ScriptEngine(evs), "t_1", 0, lambda: True, lambda s: None,
                                finished=lambda: True))
    assert len(out) == 2
    # Last-Event-ID past the end of a finished run: nothing to send, closes at once
    assert list(stream.sse_lines(ScriptEngine(evs), "t_1", 2, lambda: True, lambda s: None,
                                 finished=lambda: True)) == []


def test_events_route_closes_for_finished_run(monkeypatch):
    c, eng = client(monkeypatch)
    eng.events = lambda task_id, after=0: [e for e in (_ev(1, "status", {"to": "done"}),) if e["id"] > after]
    monkeypatch.setattr(stream, "_get_run",
                        lambda s, w, r, need="owner": SimpleNamespace(id="t_1", name="login_fix", status="done"))
    r = c.get("/api/runs/login_fix/events")
    assert r.status_code == 200 and r.text.count("event: status") == 1
    r = c.get("/api/runs/login_fix/events", headers={"Last-Event-ID": "1"})
    assert r.status_code == 200 and r.text == ""


def _with_status(monkeypatch, status):
    c, eng = client(monkeypatch)
    monkeypatch.setattr(stream, "_get_run", lambda st, w, ref, need="owner": SimpleNamespace(
        id="t_1", name="login_fix", status=status))
    return c, eng


def test_nudge_done_failed_reopens(monkeypatch):
    for status in ("done", "failed"):
        c, eng = _with_status(monkeypatch, status)
        r = c.post("/api/runs/login_fix/nudge", json={"text": " go on "})
        assert r.status_code == 202 and r.json() == {"id": None, "status": "reopened"}
        assert eng.reopens == [("t_1", "m_9f2c1a7e", "go on")] and eng.nudges == []
        assert seen(c) == [1, 0]


def test_nudge_cancelled_409(monkeypatch):
    c, eng = _with_status(monkeypatch, "cancelled")
    r = c.post("/api/runs/login_fix/nudge", json={"text": "x"})
    assert r.status_code == 409
    assert r.json() == {"error": "login_fix was cancelled; cancelled runs are final"}
    assert eng.nudges == [] and eng.reopens == []


def test_nudge_reopen_name_clash(monkeypatch):
    c, eng = _with_status(monkeypatch, "done")
    eng.reopen_error = Conflict("name in use")
    r = c.post("/api/runs/login_fix/nudge", json={"text": "x"})
    assert r.status_code == 409 and r.json() == {"error": "name in use"}


def test_nudge_reopen_race(monkeypatch):
    c, eng = _with_status(monkeypatch, "done")
    eng.reopen_error = BadTransition("status moved")
    r = c.post("/api/runs/login_fix/nudge", json={"text": "x"})
    assert r.status_code == 409 and r.json() == {"error": "login_fix is live again; refresh and retry"}
    assert seen(c) == [0, 0]
    eng.reopen_error = NotFound("t_1")
    assert c.post("/api/runs/login_fix/nudge", json={"text": "x"}).status_code == 404


def test_nudge_reopen_empty_text_400(monkeypatch):
    c, eng = _with_status(monkeypatch, "done")
    assert c.post("/api/runs/login_fix/nudge", json={"text": "  "}).status_code == 400
    assert eng.reopens == [] and eng.nudges == []


def test_alive_and_finished_pinned_to_task_id(monkeypatch):
    refs = []

    def get_run(store, who, ref, need="owner"):
        refs.append(ref)
        return SimpleNamespace(id="t_1", name="login_fix", status="running")

    captured = {}

    def fake_sse(engine, task_id, after, alive, sleep, **k):
        captured["alive"], captured["finished"] = alive, k["finished"]
        return iter(())

    monkeypatch.setattr(stream, "_get_run", get_run)
    monkeypatch.setattr(stream, "sse_lines", fake_sse)
    app = FastAPI()
    who = SimpleNamespace(workspace="w", role="member", member="m_9f2c1a7e")
    store = Store(":memory:")
    store.exec("INSERT INTO members(id,workspace,handle,email,role,locked) VALUES('m_9f2c1a7e','w','pat','p@x.io','member',0)")
    app.include_router(stream.make_router(store, FakeEngine(), lambda: who))
    assert TestClient(app).get("/api/runs/login_fix/events").status_code == 200
    refs.clear()
    assert captured["alive"]() is True
    captured["finished"]()
    assert refs == ["t_1", "t_1"]  # not the mutable name


def test_open_stream_closes_when_member_locked_or_removed(monkeypatch):
    captured = {}
    monkeypatch.setattr(stream, "_get_run",
                        lambda s, w, r, need="owner": SimpleNamespace(id="t_1", name="login_fix", status="running"))
    monkeypatch.setattr(stream, "sse_lines", lambda e, t, a, alive, sl, **k: captured.update(alive=alive) or iter(()))
    store = Store(":memory:")
    store.exec("INSERT INTO members(id,workspace,handle,email,role,locked) VALUES('m_9f2c1a7e','w','pat','p@x.io','member',0)")
    app = FastAPI()
    who = SimpleNamespace(workspace="w", role="member", member="m_9f2c1a7e")
    app.include_router(stream.make_router(store, FakeEngine(), lambda: who))
    assert TestClient(app).get("/api/runs/login_fix/events").status_code == 200
    assert captured["alive"]() is True
    store.exec("UPDATE members SET locked=1")  # the run stays; only the member is locked
    assert captured["alive"]() is False
    store.exec("UPDATE members SET locked=0")
    assert captured["alive"]() is True
    store.exec("DELETE FROM members")
    assert captured["alive"]() is False
