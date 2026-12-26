import json

import pytest

from repo_helpers import register_repo
from slcloud import members, metrics, migrate, runs, runviews, stream, webhooks
from slcloud.auth import Principal
from slcloud.engine import Engine
from slcloud.store import Store

REPO = "https://github.com/acme/app"
WS = "w_ab12"
DOING = "PR open, adversary working"


@pytest.fixture
def env(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    migrate.apply(st, str(tmp_path), "t")
    st.exec("INSERT INTO workspaces(id,name,created) VALUES(?,?,?)", (WS, "test", "now"))
    ids = {h: members.create_member(st, WS, h, f"{h}@example.com", "member") for h in ("chris", "pat")}
    register_repo(st, WS, ids["chris"], REPO)
    who = {h: Principal(WS, "member", ids[h], h) for h in ids}
    return st, Engine(st), ids, who, str(tmp_path)


def sub(eng, ids, name="login_fix"):
    return eng.submit(WS, REPO, "p", "claude", "main", owner=ids["chris"], name=name)


def complete(st, eng, t):
    eng.claim()
    st.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
            (t.id, "tool", json.dumps({"step": 3, "tool": "Edit", "target": "a.py"}), "x"))
    assert eng.set_phase(t.id, "complete")


def test_doing_says_pr_open_adversary_working(env):
    st, eng, ids, who, _ = env
    t = sub(eng, ids)
    complete(st, eng, t)
    for row in (runs.live_runs(st, who["chris"])[0], runviews.view_run(st, who["chris"], "login_fix"),
                runviews.team_runs(st, who["chris"], "mine")[0], runviews.visible_runs(st, who["chris"])[0]):
        assert (row["doing"], str(row["step"]), row["phase"]) == (DOING, "3", "complete")
    # queued for another pass: not "working" yet
    eng.transition(t.id, "done")
    eng.reopen(t.id, "server", "comment", phase="complete")
    assert runs.live_runs(st, who["chris"])[0]["doing"] == "Edit a.py"


def _stream(st, who, after=0):
    out = []
    for frame in stream._workspace_lines(st, who, after, lambda: True, None):
        if frame is None:
            return out
        out.append(json.loads(frame.split("data: ", 1)[1]))


def test_summary_and_status_event_carry_phase_and_needs_you(env):
    st, eng, ids, who, _ = env
    t = sub(eng, ids)
    seen, last = [], 0
    for move in (lambda: None, eng.claim, lambda: eng.set_phase(t.id, "complete")):  # read as they happen
        move()
        seen += [(d["to"], d["phase"], d["needs_you"]) for d in _stream(st, who["chris"], last)]
        last = stream.latest_event_id(st)
    assert seen == [("queued", None, 0), ("running", "building", 0), ("running", "complete", 0)]
    eng.transition(t.id, "done", needs_you=2)
    assert [(d["to"], d["phase"], d["needs_you"]) for d in _stream(st, who["chris"], last)] == [("done", "done", 2)]
    for row in (runviews.view_run(st, who["chris"], "login_fix"), runviews.visible_runs(st, who["chris"])[0]):
        assert (row["phase"], row["needs_you"]) == ("done", 2)
    # the run stream passes the status data through
    frames = [f for f in stream.sse_lines(eng, t.id, 0, lambda: True, lambda s: None, finished=lambda: True) if f]
    assert '"phase":"complete"' in "".join(frames)


def test_phase_shows_where_status_does(env):
    st, eng, ids, who, _ = env
    t = sub(eng, ids)
    complete(st, eng, t)
    d = runviews.view_run(st, who["pat"], "chris/login_fix")
    assert (d["access"], d["status"], d["phase"], d["needs_you"], d["doing"]) == ("none", "running", "complete", 0, DOING)
    assert _stream(st, who["pat"])[-1]["phase"] == "complete"


def test_webhook_complete_event_once(env):
    st, _, ids, _, _ = env
    sent = []

    class R:
        status_code = 200

    def post(url, content, **kw):
        sent.append(json.loads(content)["task"]["phase"])
        return R()

    notifier = webhooks.Notifier(st, post=post, resolve=lambda *a, **k: [(None, None, None, None, ("93.184.216.34", 0))])
    st.exec("INSERT INTO webhooks(id,workspace,url,secret,events) VALUES('h1',?,'https://h.example.com/x','s',?)",
            (WS, json.dumps(["run.complete"])))
    eng = Engine(st, notify=notifier)
    t = sub(eng, ids)
    complete(st, eng, t)
    eng.transition(t.id, "done")
    assert sent == ["complete"]


def test_repeated_running_event_keeps_metrics(env):
    st, eng, ids, _, _ = env
    t = sub(eng, ids)
    complete(st, eng, t)
    eng.transition(t.id, "done")
    ids_ = [r["id"] for r in st.query("SELECT id FROM events WHERE task=? AND kind='status' ORDER BY id", (t.id,))]
    assert len(ids_) == 4  # queued, running (building), running (complete), done
    for eid, minute in zip(ids_, (0, 1, 4, 9)):
        st.exec("UPDATE events SET at=? WHERE id=?", (f"2026-01-01T00:0{minute}:00+00:00", eid))
    metrics.record_run(st, t.id, None)
    row = st.query("SELECT queued_min, running_min, waiting_min FROM run_metrics WHERE task=?", (t.id,))[0]
    assert (row["queued_min"], row["running_min"], row["waiting_min"]) == (1, 8, 0)


def test_delete_run_drops_pr_row(env):
    st, eng, ids, who, data = env
    t = sub(eng, ids)
    eng.claim()
    eng.transition(t.id, "done")
    st.exec("INSERT INTO pull_requests(task) VALUES(?)", (t.id,))
    st.exec("INSERT INTO pull_requests(task) VALUES('t_other')")
    runviews.delete_run(st, who["chris"], t.id, data)
    assert [r["task"] for r in st.query("SELECT task FROM pull_requests")] == ["t_other"]
