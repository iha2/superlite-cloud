import asyncio

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.requests import Request

from repo_helpers import register_repo
from slcloud import members, operator, runs, stream
from slcloud.auth import Principal
from slcloud.engine import Engine
from slcloud.store import Store


def setup_streams():
    store = Store(":memory:")
    engine = Engine(store)
    owner = members.create_member(store, "w_test", "owner", "owner@example.com", "member")
    admin = members.create_member(store, "w_test", "admin", "admin@example.com", "admin")
    who = Principal("w_test", "admin", admin, "admin")
    register_repo(store, "w_test", admin, "https://github.com/acme/app")
    task = engine.submit("w_test", "https://github.com/acme/app", "test", "claude", "main",
                         owner=owner, name="example")
    return store, engine, who, task


async def one_frame(response):
    try:
        return await asyncio.wait_for(anext(response.body_iterator), 2)
    finally:
        await response.body_iterator.aclose()


def test_workspace_default_starts_at_current_max_and_explicit_replay():
    store, engine, who, task = setup_streams()
    old = store.query("SELECT MAX(id) AS id FROM events")[0]["id"]
    live = stream.workspace_stream(engine, store, who, None)
    replay = stream.workspace_stream(engine, store, who, 0)
    after_old = stream.workspace_stream(engine, store, who, old)
    store.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
               (task.id, "status", '{"to":"running"}', "now"))
    new = store.query("SELECT MAX(id) AS id FROM events")[0]["id"]

    assert asyncio.run(one_frame(live)).startswith(f"id: {new}\n")
    assert asyncio.run(one_frame(replay)).startswith(f"id: {old}\n")
    assert asyncio.run(one_frame(after_old)).startswith(f"id: {new}\n")


def test_workspace_route_distinguishes_omitted_and_explicit_cursors(monkeypatch):
    from slcloud.webapi import runs as routes

    monkeypatch.setattr(routes, "need_session", lambda request: object())
    monkeypatch.setattr(routes, "deps_of", lambda request: {"engine": object(), "store": object()})
    monkeypatch.setattr(stream, "workspace_stream",
                        lambda engine, store, who, after, **kw: JSONResponse({"after": after}))
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as client:
        assert client.get("/events").json() == {"after": None}
        assert client.get("/events?after=0").json() == {"after": 0}
        assert client.get("/events?after=2", headers={"Last-Event-ID": "4"}).json() == {"after": 4}
        assert client.get("/events", headers={"Last-Event-ID": "0"}).json() == {"after": 0}
        assert client.get("/events", headers={"Last-Event-ID": "bad"}).json() == {"after": None}


def test_demoted_admin_cannot_read_buffered_events_but_share_still_works():
    store, engine, who, task = setup_streams()
    store.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)",
               (task.id, "tool", '{"secret":"private"}', "now"))
    response = stream.run_stream(engine, store, who, task.id, 0)

    async def consume():
        assert "event: status" in await anext(response.body_iterator)
        members.set_role(store, who.member, "member")
        assert [frame async for frame in response.body_iterator] == []

    asyncio.run(consume())
    owner = Principal("w_test", "member", task.owner, "owner")
    runs.share(store, owner, task.id, "admin", "view")
    assert "event: status" in asyncio.run(one_frame(stream.run_stream(engine, store, who, task.id, 0)))


def test_unshare_closes_idle_run_stream():
    store, engine, who, task = setup_streams()
    members.set_role(store, who.member, "member")
    owner = Principal("w_test", "member", task.owner, "owner")
    member = Principal("w_test", "member", who.member, "admin")
    runs.share(store, owner, task.id, "admin", "view")
    response = stream.run_stream(engine, store, member, task.id, 10**9)

    async def consume():
        pending = asyncio.create_task(anext(response.body_iterator, None))
        await asyncio.sleep(0.05)
        runs.unshare(store, owner, task.id, "admin")
        assert await asyncio.wait_for(pending, 2) is None

    asyncio.run(consume())


def test_idle_streams_release_anyio_worker_threads():
    class EmptyEngine:
        polls = 0

        def events(self, task_id, after=0):
            self.polls += 1
            return []

    async def check():
        import anyio

        engine = EmptyEngine()
        limiter = anyio.to_thread.current_default_thread_limiter()
        original = limiter.total_tokens
        limiter.total_tokens = 2
        streams = [stream.async_sse_lines(engine, "task", 0, lambda: True) for _ in range(10)]
        tasks = [asyncio.create_task(anext(lines)) for lines in streams]
        try:
            async def all_polled():
                while engine.polls < len(streams):
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(all_polled(), 2)
            assert await asyncio.wait_for(anyio.to_thread.run_sync(lambda: 42), 0.5) == 42
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            limiter.total_tokens = original

    asyncio.run(check())


def _op_request(store, who):
    import secrets
    import time
    from slcloud import accounts
    sid = secrets.token_urlsafe(16)
    store.exec("INSERT INTO web_sessions(sid_hash, member, expires) VALUES(?,?,?)",
               (accounts._sha(sid), who.member, time.time() + 3600))
    return Request({"type": "http", "method": "GET", "path": "/", "headers": [(b"cookie", f"sid={sid}".encode())]})


def test_operator_stream_closes_when_its_session_is_gone(monkeypatch):
    """adversary F1: a password change (or sign-out) elsewhere closes the operator's cookie stream too."""
    from slcloud.webapi import operator_routes

    store, engine, who, task = setup_streams()
    operator.bootstrap(store, who.member)
    monkeypatch.setattr(operator_routes, "_op_run", lambda request, name: ({"id": who.workspace}, who, who))
    monkeypatch.setattr(operator_routes, "deps_of", lambda request: {"store": store, "engine": engine})
    monkeypatch.setattr(stream.time, "sleep", lambda s: None)

    async def check():
        live = await operator_routes.op_run_events(_op_request(store, who), "ws", task.id, 0)
        assert await one_frame(live) is not None  # flows while the session lives
        request = _op_request(store, who)
        store.exec("DELETE FROM web_sessions WHERE member=?", (who.member,))
        gone = await operator_routes.op_run_events(request, "ws", task.id, 0)
        assert await asyncio.wait_for(anext(gone.body_iterator, None), 3) is None

    asyncio.run(check())


def test_operator_idle_streams_release_workers_and_close_on_revocation(monkeypatch):
    from slcloud.webapi import operator_routes
    import anyio

    store, engine, who, task = setup_streams()
    operator.bootstrap(store, who.member)
    monkeypatch.setattr(operator_routes, "_op_run",
                        lambda request, name: ({"id": who.workspace}, who, who))
    monkeypatch.setattr(operator_routes, "deps_of", lambda request: {"store": store, "engine": engine})
    request = _op_request(store, who)  # a cookie stream needs the web session it was opened with
    original_events = engine.events
    polls = []

    def events(task_id, after=0):
        polls.append(task_id)
        return original_events(task_id, after)

    monkeypatch.setattr(engine, "events", events)

    async def check():
        limiter = anyio.to_thread.current_default_thread_limiter()
        original = limiter.total_tokens
        limiter.total_tokens = 2
        responses = [await operator_routes.op_run_events(request, "ws", task.id, 10**9)
                     for _ in range(3)]
        tasks = [asyncio.create_task(anext(response.body_iterator, None)) for response in responses]
        try:
            async def all_polled():
                while len(polls) < len(tasks):
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(all_polled(), 3)
            assert await asyncio.wait_for(anyio.to_thread.run_sync(lambda: 42), 0.5) == 42
            store.exec("DELETE FROM operators WHERE member=?", (who.member,))
            assert await asyncio.wait_for(asyncio.gather(*tasks), 3) == [None] * len(tasks)
        finally:
            store.exec("DELETE FROM operators WHERE member=?", (who.member,))
            for pending in tasks:
                pending.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            limiter.total_tokens = original

    asyncio.run(check())
