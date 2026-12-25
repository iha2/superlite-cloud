"""A purge runs in the worker's process. No write elsewhere may leave a run or a secret behind it."""
import threading
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.testclient import TestClient

from slcloud import accounts, auth, engine as engine_mod, errors, members, operator
from slcloud.api import create_app
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store
from slcloud.vault import Vault
from slcloud.webapi import common, product

REPO = "https://x.io/a/b"
LATER = "9999-01-01T00:00:00Z"
TABLES = ("tasks", "repos", "tokens", "keys", "webhooks", "members")


@pytest.fixture
def env(tmp_path):
    """The web process's store, the worker's own connection, and a workspace not yet deleted."""
    st = Store(str(tmp_path / "s.db"))
    worker = Store(st.path, migrate=False)
    ws = auth.create_workspace(st, "gone")
    return st, worker, ws


def delete(st, ws):
    st.exec("UPDATE workspaces SET deleted_at='2020-01-01T00:00:00Z', purge_at='2020-02-01T00:00:00Z' WHERE id=?",
            (ws,))


def purge(worker, ws):
    delete(worker, ws)
    assert operator.purge_due(worker, LATER) == ["gone"]


def left(st, ws):
    return {t: n for t in TABLES if (n := len(st.query(f"SELECT 1 FROM {t} WHERE workspace=?", (ws,))))}


def test_a_purge_between_the_check_and_the_new_run_leaves_nothing(env, monkeypatch):
    st, worker, ws = env
    delete(st, ws)
    real, purged, out = engine_mod.names.free_name, threading.Event(), []

    def purging():
        out.append(operator.purge_due(worker, LATER))
        purged.set()

    def free_name(name, taken):  # after the check, before the task row
        if not out and not purged.is_set():
            threading.Thread(target=purging, daemon=True).start()
            purged.wait(2)  # it ends this soon only if nothing holds the write lock
        return real(name, taken)

    monkeypatch.setattr(engine_mod.names, "free_name", free_name)
    try:
        Engine(st).submit(ws, REPO, "new", "claude", "main", owner="m")
    except errors.NotFound:
        pass
    assert purged.wait(40) and out == [["gone"]]
    assert left(st, ws) == {} and st.query("SELECT 1 FROM events") == []


WRITERS = {
    "run": lambda st, ws: Engine(st).submit(ws, REPO, "new", "claude", "main", owner="m"),
    "token": lambda st, ws: auth.create_token(st, ws, "admin", "m"),
    "key": lambda st, ws: Vault(st, "k").set(ws, "anthropic", "sk-ant-api03-abcdefgh"),
    "member": lambda st, ws: members.create_member(st, ws, "late", "late@x.io", "member"),
}


@pytest.mark.parametrize("state", ["marked", "purged"])
@pytest.mark.parametrize("write", WRITERS)
def test_nothing_is_added_to_a_workspace_marked_or_purged(env, write, state):
    st, worker, ws = env
    if state == "purged":
        purge(worker, ws)
    else:  # a purge cut after its mark
        delete(worker, ws)
        worker.exec("UPDATE workspaces SET purging='x' WHERE id=?", (ws,))
    with pytest.raises(errors.NotFound):
        WRITERS[write](st, ws)
    assert left(st, ws) == {}


@pytest.mark.parametrize("write", WRITERS)
def test_a_workspace_with_no_row_that_was_never_purged_is_accepted(env, write):
    st, worker, ws = env
    WRITERS[write](st, "w_never")
    assert left(st, "w_never")


@pytest.mark.parametrize("route", ["/api/webhooks", "/web/api/webhooks"])
def test_no_webhook_secret_is_stored_after_a_purge(env, monkeypatch, route):
    st, worker, ws = env
    settings = Settings("/d", "/d/x.db", "/d/work", "k")
    who = auth.Principal(ws, "admin", "m", "ada")
    if route == "/api/webhooks":
        app = create_app(settings, st, Engine(st), lambda: who)
    else:
        async def deps(request: Request):
            request.state.webdeps = {"store": st, "settings": settings}

        monkeypatch.setattr(product, "need_admin", lambda request: who)
        router = APIRouter(prefix="/web/api", route_class=common.JsonRoute, dependencies=[Depends(deps)])
        product.register(router, {"store": st, "settings": settings})
        app = FastAPI()
        app.include_router(router)
    purge(worker, ws)  # the request was authorized before this
    got = TestClient(app).post(route, json={"url": "https://hooks.example.com/x", "secret": "SIGNSECRET"})
    assert got.status_code == 404 and st.query("SELECT 1 FROM webhooks") == []


def test_no_session_is_stored_for_a_member_purged_during_sign_in(env, monkeypatch):
    st, worker, ws = env
    mid = members.create_member(st, ws, "pat", "p@x.io", "member")
    st.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password("correct horse battery"), mid))
    real = accounts.secrets.token_urlsafe

    import threading
    started = []

    def token_urlsafe(n):  # the last step before the session row
        monkeypatch.setattr(accounts.secrets, "token_urlsafe", real)
        t = threading.Thread(target=lambda: purge(worker, ws))  # sign-in holds the write transaction:
        t.start()  # the purge from another connection waits for it, then removes what it made
        started.append(t)
        return real(n)

    monkeypatch.setattr(accounts.secrets, "token_urlsafe", token_urlsafe)
    accounts.sign_in(st, "pat", "correct horse battery", 1000.0)
    started[0].join(30)
    assert st.query("SELECT 1 FROM web_sessions") == []
