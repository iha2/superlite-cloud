import threading

import pytest

from slcloud import repos
from slcloud.engine import Engine
from slcloud.errors import BadTransition, Conflict, NotFound
from slcloud.store import Store


@pytest.fixture
def eng():
    store = Store(":memory:")
    repos.add_repo(store, "w1", "https://g/r", "m_1")
    return Engine(store)


def sub(eng, name=None):
    return eng.submit("w1", "https://g/r.git", "add x", "claude", "HEAD", owner="m_1", name=name)


def end(eng, t, status="failed", **f):
    eng.claim()
    return eng.transition(t.id, status, **f)


def test_reopen_failed(eng):
    t = sub(eng)
    end(eng, t, "failed", error="boom", result={"k": 1})
    r = eng.reopen(t.id, "m_2", "fix the test")
    assert (r.status, r.answer, r.reopens, r.error, r.result, r.id, r.name) == \
        ("queued", "fix the test", 1, None, {"k": 1}, t.id, t.name)
    evs = eng.events(t.id)[-2:]
    assert [(e["kind"], e["data"]) for e in evs] == [
        ("status", {"to": "queued"}),
        ("reopened", {"from": "failed", "by": "m_2", "text": "fix the test", "error": "boom"})]


def test_reopen_clears_error(eng):
    t = sub(eng)
    end(eng, t, "failed", error="boom", result={"k": 1})
    r = eng.reopen(t.id, "m_1", "go")
    assert r.error is None and r.result == {"k": 1}


def test_reopen_increments(eng):
    t = sub(eng)
    end(eng, t, "done")
    assert eng.reopen(t.id, "m_1", "a").reopens == 1
    end(eng, t, "done")
    assert eng.reopen(t.id, "m_1", "b").reopens == 2


def test_reopen_running_raises(eng):
    t = sub(eng)
    eng.claim()
    with pytest.raises(BadTransition) as ei:
        eng.reopen(t.id, "m_1", "x")
    assert not isinstance(ei.value, Conflict)
    assert eng.get("w1", t.id).status == "running" and eng.get("w1", t.id).reopens == 0


def test_reopen_cancelled_conflict(eng):
    t = sub(eng, "login_fix")
    eng.cancel("w1", t.id)
    with pytest.raises(Conflict, match="login_fix was cancelled; cancelled runs are final"):
        eng.reopen(t.id, "m_1", "x")


def test_reopen_name_in_use(eng):
    a = sub(eng, "login_fix")
    end(eng, a, "done")
    sub(eng, "login_fix")  # a is not live, so the name is free for b
    with pytest.raises(Conflict, match="name in use"):
        eng.reopen(a.id, "m_1", "x")
    assert eng.get("w1", a.id).status == "done"


def test_reopen_cas_vs_delete(eng):
    t = sub(eng)
    end(eng, t, "done")
    n = len(eng.events(t.id))
    eng.store.exec("DELETE FROM tasks WHERE id=?", (t.id,))
    with pytest.raises(NotFound):
        eng.reopen(t.id, "m_1", "x")
    assert len(eng.events(t.id)) == n


def test_reopen_concurrent_one_wins(eng):
    t = sub(eng)
    end(eng, t, "done")
    out = []

    def go():
        try:
            out.append(eng.reopen(t.id, "m_1", "x"))
        except BadTransition as e:
            out.append(e)

    ths = [threading.Thread(target=go) for _ in range(2)]
    [x.start() for x in ths]
    [x.join() for x in ths]
    assert sum(1 for o in out if not isinstance(o, Exception)) == 1
    assert sum(1 for o in out if isinstance(o, BadTransition)) == 1
    assert eng.get("w1", t.id).reopens == 1
    assert [e["kind"] for e in eng.events(t.id)].count("reopened") == 1


def test_reopen_notifies(eng):
    seen = []
    eng.notify = lambda task: seen.append(task.status)
    t = sub(eng)
    end(eng, t, "done")
    seen.clear()
    eng.reopen(t.id, "m_1", "x")
    assert seen == ["queued"]


def test_reopened_event_redacts_text_keeps_answer(eng):
    """The feed shows the instruction redacted like a nudge; the agent still gets it whole."""
    t = sub(eng)
    end(eng, t, "done")
    key = "sk-ant-api03-" + "A" * 30
    r = eng.reopen(t.id, "m_1", f"use {key} now")
    assert r.answer == f"use {key} now"
    data = eng.events(t.id)[-1]["data"]
    assert key not in data["text"] and "[redacted]" in data["text"]
    assert "error" not in data  # a done run had no error to carry
