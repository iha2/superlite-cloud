"""F-R11-1: the runs list/detail/share routes run off the event loop, and team_runs needs O(1) queries."""
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, auth, members, repos, runs, runviews, webapi
from slcloud.auth import Principal
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store
from slcloud.webapi import runs as webruns

REPO = "https://github.com/acme/web"
PW = "correct horse battery"


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    engine = Engine(store)
    ws = auth.create_workspace(store, "acme")
    ids = {h: members.create_member(store, ws, h, f"{h}@example.com", "admin" if h == "root" else "member")
           for h in ("root", "chris", "pat", "sam")}
    for m in ids.values():
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    repos.add_repo(store, ws, REPO, ids["root"])
    who = {h: Principal(ws, "admin" if h == "root" else "member", ids[h], h) for h in ids}
    return store, engine, ws, ids, who, tmp_path


def _client(env, handle):
    store, engine, ws, _, _, tmp = env
    settings = Settings(data_dir=str(tmp), db_path=str(tmp / "s.db"), work_dir=str(tmp / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings, "engine": engine}))
    c = TestClient(app, base_url="http://testserver")
    c.__enter__()
    assert c.post("/web/api/signin", json={"handle": handle, "password": PW},
                  headers={"Origin": "http://testserver"}).status_code == 200
    return c


def _seed(store, ids, ws, n):
    for i in range(n):
        owner = ("chris", "pat", "sam")[i % 3]
        status = "running" if i % 5 == 0 else "done"
        store.exec("INSERT INTO tasks(id,workspace,status,owner,name,created) VALUES(?,?,?,?,?,?)",
                   (f"t_{i:03d}", ws, status, ids[owner], f"run{i}", f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}"))
    store.exec("INSERT INTO run_shares(task,member,level,at) VALUES('t_000',?,'view','x')", (ids["pat"],))
    store.exec("INSERT INTO run_shares(task,member,level,at) VALUES('t_002',?,'edit','x')", (ids["pat"],))


def _legacy(store, who, scope):
    """The pre-fix semantics: access via runs.access per row, shared via shares_of per row."""
    rows = store.query("SELECT * FROM tasks WHERE workspace=? ORDER BY created DESC, rowid DESC", (who.workspace,))
    handles = runviews._handles(store, who.workspace)
    if scope == "mine":
        rows = [r for r in rows if r["owner"] == who.member]
    elif scope == "shared":
        me = handles.get(who.member)
        rows = [r for r in rows if r["owner"] != who.member
                and any(s["handle"] == me for s in runs.shares_of(store, r["id"]))]
    mine = {r["task"] for r in store.query("SELECT task FROM run_shares WHERE member=?", (who.member,))}
    return [{**runviews._summary(store, who, r, handles),
             "access": runs.access(store, who, runs._task(r)), "shared_with_me": r["id"] in mine} for r in rows]


@pytest.mark.parametrize("scope", ["mine", "shared", "team"])
@pytest.mark.parametrize("handle", ["chris", "pat", "root", "sam"])
def test_same_output_as_per_row_access(env, handle, scope):
    store, _, ws, ids, who, _ = env
    _seed(store, ids, ws, 12)
    got = runviews.team_runs(store, who[handle], scope)
    assert got == _legacy(store, who[handle], scope)
    if scope == "team":
        acc = {r["id"]: r["access"] for r in got}
        if handle == "root":
            assert set(acc.values()) == {"owner"}
        if handle == "pat":
            assert acc["t_000"] == "view" and acc["t_002"] == "edit" and acc["t_003"] == "none"
            assert acc["t_001"] == "owner"


def test_query_count_does_not_scale_with_rows(env):
    store, _, ws, ids, who, _ = env
    counts = {}
    for n in (5, 50):
        store.exec("DELETE FROM run_shares")
        store.exec("DELETE FROM tasks")
        _seed(store, ids, ws, n)
        calls = []
        real = store.query
        store.query = lambda sql, params=(), _r=real: (calls.append(sql), _r(sql, params))[1]
        try:
            runviews.team_runs(store, who["pat"], "team")
            live = sum(1 for i in range(n) if i % 5 == 0)
            shared_calls = len(calls)
            runviews.team_runs(store, who["pat"], "shared")
        finally:
            del store.query
        counts[n] = shared_calls - live  # progress scan is one query per live run
    assert counts[5] == counts[50] <= 4
    assert shared_calls - live <= 4


@pytest.mark.parametrize("method,path,body", [
    ("GET", "/web/api/runs", None),
    ("GET", "/web/api/runs/chris/run0", None),
    ("GET", "/web/api/runs/chris/run0/shares", None),
    ("PUT", "/web/api/runs/chris/run0/shares/pat", {"level": "view"}),
    ("DELETE", "/web/api/runs/chris/run0/shares/pat", None),
])
def test_handlers_leave_the_event_loop(env, monkeypatch, method, path, body):
    store, _, ws, ids, who, _ = env
    _seed(store, ids, ws, 3)
    seen = {}
    real_session = webruns.need_session

    def session(request):
        seen["loop"] = threading.get_ident()
        return real_session(request)

    monkeypatch.setattr(webruns, "need_session", session)
    for mod, name in ((runviews, "team_runs"), (runviews, "view_run"), (runs, "get_run"),
                      (runs, "share"), (runs, "unshare")):
        real = getattr(mod, name)

        def spy(*a, _real=real, _name=name, **kw):
            seen.setdefault("work", {})[_name] = threading.get_ident()
            return _real(*a, **kw)

        monkeypatch.setattr(mod, name, spy)
    c = _client(env, "chris")
    try:
        r = c.request(method, path, json=body, headers={"Origin": "http://testserver"})
    finally:
        c.__exit__(None, None, None)
    assert r.status_code == 200, r.text
    assert seen["work"], "no domain call observed"
    assert all(t != seen["loop"] for t in seen["work"].values())
