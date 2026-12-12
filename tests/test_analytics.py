import csv
import io
from types import SimpleNamespace

import pytest

from slcloud import analytics, migrate
from slcloud.store import Store

CHRIS = SimpleNamespace(workspace="w1", role="member", member="m_c", handle="chris")
PAT = SimpleNamespace(workspace="w1", role="admin", member="m_p", handle="pat")
OP = SimpleNamespace(workspace="w1", role="admin", member="m_op", handle="op")


@pytest.fixture
def st(tmp_path, monkeypatch):
    s = Store(str(tmp_path / "s.db"))
    migrate.apply(s, str(tmp_path), "t")
    for i, h, ws in (("m_c", "chris", "w1"), ("m_p", "pat", "w1"), ("m_z", "zed", "w2"), ("m_op", "op", "w1")):
        s.exec("INSERT INTO members(id,workspace,handle,email,role) VALUES(?,?,?,?,?)", (i, ws, h, h + "@x.io", "member"))
    monkeypatch.setattr(analytics, "_is_operator", lambda store, member: member == "m_op")
    rows = [("t1", "w1", "m_c", "a/b", "done", "2026-12-01T10:00:00Z", 10.0, 0.5, "gpt-5", 100, 10),
            ("t2", "w1", "m_c", "a/b", "failed", "2026-12-02T10:00:00Z", 5.0, None, "gpt-5", 50, 5),
            ("t3", "w1", "m_p", "a/c", "done", "2026-12-08T10:00:00Z", 20.0, 1.0, "claude", 200, 20),
            ("t4", "w2", "m_z", "z/z", "done", "2026-12-03T10:00:00Z", 1.0, 0.1, "claude", 1, 1)]
    for t, ws, sb, repo, out, ended, tm, cost, model, ti, to in rows:
        s.exec("INSERT INTO run_metrics(task,workspace,started_by,owner,agent,repo,outcome,created,ended,total_min,"
               "human_wait_min,pushed,tokens_in,tokens_out,cost_usd,model) VALUES(?,?,?,?,?,?,?,?,?,?,0,1,?,?,?,?)",
               (t, ws, sb, sb, "claude", repo, out, ended, ended, tm, ti, to, cost, model))
    return s


def ids(res):
    return [r["run_id"] for r in res["rows"]]


def test_role_scope(st):
    assert ids(analytics.query(st, CHRIS, None, None, None)) == ["t1", "t2"]
    assert ids(analytics.query(st, PAT, None, None, None)) == ["t1", "t2", "t3"]
    assert ids(analytics.query(st, OP, None, None, None)) == ["t1", "t2", "t3"]  # own workspace by default
    assert ids(analytics.query(st, OP, None, None, None, workspace="all")) == ["t1", "t2", "t3", "t4"]
    assert ids(analytics.query(st, OP, None, None, None, workspace="w2")) == ["t4"]
    assert analytics.query(st, OP, None, None, "workspace", workspace="all")["groups"][1]["key"] == "w2"
    assert analytics.query(st, CHRIS, None, None, "person")["groups"][0]["key"] == "chris"


def test_member_cannot_read_other_workspace(st):
    for ws in ("w2", "all"):
        with pytest.raises(analytics.Forbidden):
            analytics.query(st, CHRIS, None, None, None, workspace=ws)
    assert ids(analytics.query(st, CHRIS, None, None, None, workspace="w1")) == ["t1", "t2"]  # its own is fine


def test_admin_cannot_read_other_workspace(st):
    with pytest.raises(analytics.Forbidden):
        analytics.query(st, PAT, None, None, None, workspace="w2")
    with pytest.raises(analytics.Forbidden):
        analytics.query(st, PAT, None, None, None, workspace="all")
    assert ids(analytics.query(st, PAT, None, None, None, workspace="w1")) == ["t1", "t2", "t3"]


def test_limit_clamped(st):
    assert len(analytics.query(st, OP, None, None, None, workspace="all", limit=10**9)["rows"]) == 4
    assert len(analytics.query(st, OP, None, None, None, workspace="all", limit=1)["rows"]) == 1


def test_group_by_allowlist(st):
    for bad in ("started_by", "task; DROP TABLE run_metrics", "", "workspace"):
        with pytest.raises(analytics.BadRequest):
            analytics.query(st, PAT, None, None, bad)
    for ok in ("person", "agent", "repo", "model", "day", "week"):
        analytics.query(st, PAT, None, None, ok)
    g = analytics.query(st, PAT, "2026-12-01", "2026-12-11", "person")["groups"]
    assert g == [{"key": "chris", "runs": 2, "done": 1, "failed": 1, "cancelled": 0, "done_rate": 0.5,
                  "total_min": 15.0, "human_wait_min": 0, "cost_usd": 0.5, "tokens_in": 150, "tokens_out": 15,
                  "pushed": 2, "removed": False},
                 {"key": "pat", "runs": 1, "done": 1, "failed": 0, "cancelled": 0, "done_rate": 1.0,
                  "total_min": 20.0, "human_wait_min": 0, "cost_usd": 1.0, "tokens_in": 200, "tokens_out": 20,
                  "pushed": 1, "removed": False}]
    assert [x["key"] for x in analytics.query(st, PAT, None, None, "week")["groups"]] == ["2026-11-30", "2026-12-07"]
    assert [x["key"] for x in analytics.query(st, PAT, "2026-12-02", "2026-12-02", "day")["groups"]] == ["2026-12-02"]


def test_bad_inputs(st):
    for kw in ({"frm": "2026-13-01"}, {"to": "yesterday"}, {"frm": "2026-12-05", "to": "2026-12-01"},
               {"since": "abc"}, {"fmt": "xml"}, {"limit": 0}):
        a = dict(frm=None, to=None, group_by=None) | kw
        with pytest.raises(analytics.BadRequest):
            analytics.query(st, PAT, a.pop("frm"), a.pop("to"), a.pop("group_by"), **a)


def test_csv_injection(st):
    st.exec("UPDATE run_metrics SET repo='=HYPERLINK(\"x\")', model='@cmd', agent='+1,\"q\"' WHERE task='t1'")
    out = analytics.query(st, CHRIS, None, None, None, "csv")
    assert out.splitlines()[0].startswith("run_id,workspace,started_by")
    rows = list(csv.DictReader(io.StringIO(out)))
    assert rows[0]["repo"] == "'=HYPERLINK(\"x\")" and rows[0]["model"] == "'@cmd" and rows[0]["agent"] == "'+1,\"q\""
    assert rows[1]["cost_usd"] == "" and rows[1]["pushed"] == "True"
    st.exec("UPDATE run_metrics SET repo='-2+3' WHERE task='t3'")
    g = analytics.query(st, PAT, None, None, "repo", "csv")
    assert "'-2+3" in g and g.startswith("key,runs,done")


def test_since_cursor(st):
    r = analytics.query(st, OP, None, None, None, workspace="all", limit=2)
    assert ids(r) == ["t1", "t2"] and r["next"]
    r2 = analytics.query(st, OP, None, None, None, workspace="all", since=r["next"], limit=2)
    assert ids(r2) == ["t3", "t4"] and r2["next"] is None
    st.exec("INSERT INTO run_metrics(task,workspace,started_by,outcome,created,ended) VALUES('t5','w1','m_c','done','2026-12-09','2026-12-09')")
    assert ids(analytics.query(st, CHRIS, None, None, None, since="4")) == ["t5"]
    assert analytics.query(st, CHRIS, None, None, None, since="5")["rows"] == []


def test_person_groups_flag_removed_members(st):
    st.exec("UPDATE members SET removed=1, locked=1, email=NULL WHERE id='m_c'")
    g = {x["key"]: x for x in analytics.query(st, PAT, None, None, "person")["groups"]}
    assert g["chris"]["removed"] is True and g["pat"]["removed"] is False
