import io
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from repo_helpers import REPO, register_repo
from slcloud import accounts, auth, cli, inventory, members, runs, stream, webapi, webauth
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.errors import Forbidden
from slcloud.store import Store
from slcloud.webapi.common import session_who


PASSWORD = "correct horse battery"
SECRET = "sk-" + "a1b2c3d4e5f6g7h8i9j0"


@pytest.mark.parametrize("level", ["view", "edit", "owner"])
@pytest.mark.parametrize("route", ["cookie", "bearer"])
def test_shared_stream_is_unmasked_at_every_level(tmp_path, level, route):
    """View means full detail and live feed: no masking below owner, on either stream."""
    store = Store(str(tmp_path / "slcloud.db"))
    ws = auth.create_workspace(store, "team")
    owner = members.create_member(store, ws, "owner", "owner@example.com", "member")
    viewer = members.create_member(store, ws, "viewer", "viewer@example.com", "member")
    who = auth.Principal(ws, "member", owner if level == "owner" else viewer)
    owner_who = auth.Principal(ws, "member", owner)
    engine = Engine(store)
    register_repo(store, ws, owner)
    task = engine.submit(ws, REPO, "prompt", "claude", "main", owner=owner, name="run")
    if level != "owner":
        runs.share(store, owner_who, task.id, "viewer", level)
    for kind in ("text", "tool", "result", "question"):
        engine.add_event(task.id, kind, {"nested": [{"text": SECRET}]})
    store.exec("UPDATE tasks SET status='done' WHERE id=?", (task.id,))
    settings = Settings(str(tmp_path), str(tmp_path / "slcloud.db"), str(tmp_path / "work"),
                        "key", public_url="http://testserver")
    app = FastAPI()
    app.include_router(stream.make_router(store, engine, lambda: who))
    app.include_router(webapi.make_router({"store": store, "settings": settings, "engine": engine}))
    code = accounts.create_invite(store, who.member, time.time())
    accounts.redeem(store, code, PASSWORD, time.time())
    sid = accounts.sign_in(store, "owner" if level == "owner" else "viewer", PASSWORD, time.time())
    with TestClient(app) as client:
        if route == "cookie":
            client.cookies.set("sid", sid)
            response = client.get("/web/api/run-events", params={"ref": task.id})
        else:
            response = client.get(f"/api/runs/{task.id}/events")
    assert response.status_code == 200
    for kind in ("text", "tool", "result", "question"):
        assert f"event: {kind}" in response.text
    assert SECRET in response.text


def test_removed_member_cannot_authenticate_or_be_invited(tmp_path):
    store = Store(str(tmp_path / "slcloud.db"))
    ws = auth.create_workspace(store, "team")
    member = members.create_member(store, ws, "removed", "removed@example.com", "member")
    now = time.time()
    accounts.redeem(store, accounts.create_invite(store, member, now), PASSWORD, now)
    sid = accounts.sign_in(store, "removed", PASSWORD, now)
    invite = accounts.create_invite(store, member, now)
    token = auth.create_token(store, ws, "member", member)
    store.exec("UPDATE members SET removed=1, locked=0 WHERE id=?", (member,))
    assert accounts.sign_in(store, "removed", PASSWORD, now) is None
    assert accounts.invite_info(store, invite, now) is None
    with pytest.raises(ValueError):
        accounts.redeem(store, invite, PASSWORD, now)
    assert auth.check_token(store, token) is None
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [
        (b"cookie", f"sid={sid}".encode())]})
    request.state.webdeps = {"store": store}
    assert session_who(request) is None
    assert webauth.session_principal(store, None)(request) is None
    with pytest.raises(Forbidden):
        accounts.create_invite(store, member, now)
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["invite", "removed", "--email", "changed@example.com"],
                    env={"SLCLOUD_DATA": str(tmp_path)}, out=out, err=err,
                    server_running=lambda: False) == 2
    assert err.getvalue() == "no such member\n"
    assert "invite:" not in out.getvalue()
    assert store.query("SELECT email FROM members WHERE id=?", (member,))[0]["email"] == "removed@example.com"
    out, err = io.StringIO(), io.StringIO()
    assert cli.main(["token", "create", ws, "member", "--member", "removed"],
                    env={"SLCLOUD_DATA": str(tmp_path)}, out=out, err=err,
                    server_running=lambda: False) == 2
    assert err.getvalue() == "no such member\n"
    assert not out.getvalue()
    assert len(store.query("SELECT id FROM tokens WHERE member=?", (member,))) == 1


def test_inventory_refreshes_before_expiry(monkeypatch, tmp_path):
    now = [0.0]
    probes = []
    monkeypatch.setattr(inventory.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(inventory, "publish", lambda settings, runner: probes.append(now[0]))

    class Stop:
        def is_set(self):
            return now[0] > inventory.REFRESH_INTERVAL

        def wait(self, seconds):
            now[0] += 1

    inventory.maintain(SimpleNamespace(data_dir=str(tmp_path)), None, Stop())
    assert probes == [0, inventory.REFRESH_INTERVAL]
    assert inventory.REFRESH_INTERVAL < inventory.MAX_AGE
