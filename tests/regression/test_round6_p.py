"""PR #10 round 6, Python side: operator checks, cross-connection last admin, webhook delivery state,
shared_with_me on run summaries, one proxy client."""
import asyncio
import socket
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from slcloud import app as slapp
from slcloud import auth, errors, members, migrate, operator, runviews, webhooks, webproxy
from slcloud.auth import Principal
from slcloud.config import Settings
from slcloud.store import Store


def _enrolled(st, mid):
    st.exec("UPDATE members SET password='scrypt$x' WHERE id=?", (mid,))
    return mid


@pytest.fixture
def ops(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    ws = auth.create_workspace(st, "demo")
    op = _enrolled(st, members.create_member(st, ws, "boss", "b@x.io", "admin"))
    operator.bootstrap(st, op)
    other = auth.create_workspace(st, "spare")
    sam = _enrolled(st, members.create_member(st, other, "sam", "s@x.io", "admin"))
    operator.grant(st, sam, op)
    return st, ws, op, other, sam


def _lock_unlock(st, mid):
    members.lock(st, mid)
    members.unlock(st, mid)
    assert st.query("SELECT password, locked FROM members WHERE id=?", (mid,)) == [{"password": None, "locked": 0}]


# c4896876462: a locked-then-unlocked operator has no password and can't sign in


def test_revoke_ignores_unlocked_operator_without_password(ops):
    st, ws, op, other, sam = ops
    _lock_unlock(st, sam)
    with pytest.raises(errors.Conflict, match="last operator"):
        operator.revoke(st, op, op)
    assert operator.is_operator(st, op)


def test_delete_workspace_ignores_unlocked_operator_without_password(ops):
    """Nobody deletes their own workspace (check 20); the last-operator guard ignores an unusable one."""
    st, ws, op, other, sam = ops
    _lock_unlock(st, sam)
    with pytest.raises(errors.Conflict, match="own workspace"):
        operator.delete_workspace(st, ws, op)
    with pytest.raises(errors.Conflict, match="last operator"):
        operator.delete_workspace(st, ws, sam)
    st.exec("UPDATE members SET password='' WHERE id=?", (sam,))
    with pytest.raises(errors.Conflict, match="last operator"):
        operator.delete_workspace(st, ws, sam)
    _enrolled(st, sam)
    with pytest.raises(errors.Conflict, match="own workspace"):
        operator.delete_workspace(st, ws, op)
    operator.delete_workspace(st, ws, sam)


# c4896747668: the last-admin check on remove holds across connections


def test_remove_last_admin_across_two_stores(tmp_path, monkeypatch):
    path = str(tmp_path / "s.db")
    st = Store(path)
    ws = auth.create_workspace(st, "demo")
    a = members.create_member(st, ws, "ann", "a@x.io", "admin")
    b = members.create_member(st, ws, "bob", "b@x.io", "admin")
    s1, s2 = Store(path), Store(path)
    gate = threading.Barrier(2, timeout=1.5)
    real = members._heir

    def heir(store, m, by):  # both removals sit between the check and the writes
        try:
            gate.wait()
        except threading.BrokenBarrierError:
            pass
        return real(store, m, by)

    monkeypatch.setattr(members, "_heir", heir)
    errs = []

    def go(store, mid, by):
        try:
            members.remove(store, mid, by)
        except PermissionError as e:
            errs.append(e)

    ts = [threading.Thread(target=go, args=(s1, a, b)), threading.Thread(target=go, args=(s2, b, a))]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    left = st.query("SELECT id FROM members WHERE workspace=? AND role='admin' AND locked=0 AND removed=0", (ws,))
    assert len(left) == 1 and len(errs) == 1


# c4896747879: delivery results persist


def _resolver(host, port, proto=0):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


class _Resp:
    def __init__(self, code):
        self.status_code = code


class _Task:
    workspace, status, id = "demo", "done", "t_1"

    def public(self):
        return {"id": self.id, "status": self.status}


@pytest.fixture
def hooks(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    s.exec("INSERT INTO webhooks(id,workspace,url,secret,events) VALUES('h1','demo','https://hooks.example.com/x',"
           "'S','[]')")
    s.exec("INSERT INTO webhooks(id,workspace,url,secret,events) VALUES('h2','demo','https://down.example.com/x',"
           "'S','[]')")
    return s


def test_list_hooks_has_never_delivered_state(hooks):
    out = webhooks.list_hooks(hooks, "demo")
    assert [(h["last_status"], h["last_at"]) for h in out] == [(None, None), (None, None)]


def test_notifier_persists_delivery_results(hooks):
    def post(url, **kw):
        if kw["headers"]["Host"].startswith("down."):
            raise httpx.ConnectError("refused")
        return _Resp(503)

    webhooks.Notifier(hooks, post=post, resolve=_resolver)(_Task())
    out = {h["id"]: h for h in webhooks.list_hooks(hooks, "demo")}
    assert out["h1"]["last_status"] == 503 and isinstance(out["h1"]["last_at"], str) and out["h1"]["last_at"]
    assert out["h2"]["last_status"] is None and out["h2"]["last_at"]


def test_test_hook_persists_result(hooks):
    webhooks.test_hook(hooks, "demo", "h1", post=lambda url, **kw: _Resp(204), resolve=_resolver)
    h = webhooks.list_hooks(hooks, "demo")[0]
    assert h["last_status"] == 204 and h["last_at"]

    def boom(url, **kw):
        raise httpx.ConnectError("refused")

    assert webhooks.test_hook(hooks, "demo", "h1", post=boom, resolve=_resolver) == {"ok": False, "status": 0}
    h = webhooks.list_hooks(hooks, "demo")[0]
    assert h["last_status"] is None and h["last_at"]


def test_webhook_columns_migration_idempotent(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    assert migrate.has_column(s, "webhooks", "last_status") and migrate.has_column(s, "webhooks", "last_at")
    assert migrate.apply(s, str(tmp_path), "again") == []


# c4896747743: shared_with_me on each run summary


def test_shared_with_me_flag(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    ws = "w_ab12"
    st.exec("INSERT INTO workspaces(id,name,created) VALUES(?,?,?)", (ws, "test", "now"))
    ids = {h: members.create_member(st, ws, h, f"{h}@example.com", "admin" if h == "root" else "member")
           for h in ("chris", "root")}
    for i, owner in enumerate(("chris", "chris")):
        st.exec("INSERT INTO tasks(id,workspace,status,owner,name,created) VALUES(?,?,?,?,?,?)",
                (f"t_{i}", ws, "done", ids[owner], f"run{i}", f"2026-01-0{i + 1}"))
    st.exec("INSERT INTO run_shares(task,member,level,at) VALUES('t_0',?,'view','x')", (ids["root"],))
    root = Principal(ws, "admin", ids["root"], "root")
    for scope in ("team", "mine", "shared"):
        rows = {r["id"]: r for r in runviews.team_runs(st, root, scope)}
        assert all(r["access"] == "owner" for r in rows.values())
        assert all(r["shared_with_me"] == (i == "t_0") for i, r in rows.items())
    assert [r["id"] for r in runviews.team_runs(st, root, "shared")] == ["t_0"]
    chris = Principal(ws, "member", ids["chris"], "chris")
    assert all(r["shared_with_me"] is False for r in runviews.team_runs(st, chris, "team"))


# Round 6: one proxy client, closed at shutdown


class _Body(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"ok"


def test_proxy_reuses_one_client_and_closes_it(monkeypatch):
    made = []
    real = httpx.AsyncClient

    def factory(*a, **kw):
        c = real(transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=_Body())))
        made.append(c)
        return c

    monkeypatch.setattr(webproxy.httpx, "AsyncClient", factory)
    proxy = webproxy.make_proxy("http://web:3000")
    scope = {"type": "http", "method": "GET", "path": "/runs", "raw_path": b"/runs", "query_string": b"",
             "scheme": "http", "client": ("9.9.9.9", 1), "headers": []}

    async def run():
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        sent = []

        async def send(m):
            sent.append(m)

        await proxy(scope, receive, send)
        await proxy(scope, receive, send)
        assert [m["status"] for m in sent if m["type"] == "http.response.start"] == [200, 200]
        assert len(made) == 1 and not made[0].is_closed
        await proxy.aclose()
        assert made[0].is_closed

    asyncio.run(run())


def test_app_lifespan_closes_proxy_client(tmp_path, monkeypatch):
    closed = []

    async def stub(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"proxied"})

    async def aclose():
        closed.append(True)

    stub.aclose = aclose
    monkeypatch.setattr(webproxy, "make_proxy", lambda upstream, client=None: stub)
    s = Settings(data_dir=str(tmp_path / "d"), db_path=str(tmp_path / "d" / "x.db"),
                 work_dir=str(tmp_path / "w"), master_key="k", sandbox="process")
    with TestClient(slapp.build(s, runner=object())) as c:
        assert c.get("/signin").text == "proxied"
        assert closed == []
    assert closed == [True]
