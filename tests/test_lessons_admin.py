import pytest

from slcloud import learning
from slcloud.store import Store


@pytest.fixture
def s():
    return Store(":memory:")


def _insert(s, lid, ws, status, created):
    s.exec(
        "INSERT INTO lessons(id,workspace,text,proposed_by,status,created) VALUES(?,?,?,?,?,?)",
        (lid, ws, f"text {lid}", "chris", status, created),
    )


def test_all_statuses(s):
    _insert(s, "l1", "demo", "pending", "2026-12-11T09:00:00+00:00")
    _insert(s, "l2", "demo", "approved", "2026-12-11T10:00:00+00:00")
    _insert(s, "l3", "demo", "withdrawn", "2026-12-11T11:00:00+00:00")
    out = learning.all_lessons(s, "demo")
    assert [r["id"] for r in out] == ["l3", "l2", "l1"]
    assert [r["status"] for r in out] == ["withdrawn", "approved", "pending"]
    assert out[2] == {"id": "l1", "text": "text l1", "status": "pending", "by": "chris"}


def test_scoped(s):
    _insert(s, "l1", "demo", "pending", "2026-12-11T09:00:00+00:00")
    assert learning.all_lessons(s, "other") == []
    assert [r["id"] for r in learning.all_lessons(s, "demo")] == ["l1"]


def test_held_shows_as_pending(s):
    row = learning.propose(s, "demo", "chris", "keep tests fast")
    assert row["status"] == "held"
    assert s.query("SELECT status FROM lessons WHERE id=?", (row["id"],))[0]["status"] == "held"  # storage unchanged
    out = learning.all_lessons(s, "demo")
    assert [r["status"] for r in out] == ["pending"]
