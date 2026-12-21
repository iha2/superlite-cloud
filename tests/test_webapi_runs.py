"""The cookie JSON run routes: levels, new run, refs with a slash, shares, give, delete."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from repo_helpers import REPO, register_repo
from slcloud import accounts, auth, members, webapi
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store

ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    engine = Engine(store)
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings, "engine": engine}))
    ws = auth.create_workspace(store, "acme")
    ids = {}
    for h, email in (("chris", "chris@example.com"), ("pat", "pat@example.com"), ("vic", "vic@example.com"),
                     ("ed", "ed@example.com"), ("noemail", None)):
        ids[h] = members.create_member(store, ws, h, email, "member")
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), ids[h]))
    ws2 = auth.create_workspace(store, "other")
    ids["eve"] = members.create_member(store, ws2, "eve", "eve@example.com", "member")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), ids["eve"]))
    register_repo(store, ws, ids["chris"], REPO)
    t = engine.submit(ws, REPO, "fix login", "claude", "main", owner=ids["chris"], name="login_fix")
    with TestClient(app, base_url="http://testserver") as c:
        yield c, store, engine, ws, ids, t


def login(c, handle):
    c.cookies.clear()
    assert c.post("/web/api/signin", json={"handle": handle, "password": PW}, headers=ORIGIN).status_code == 200
    return c


def share(c, ref, handle, level):
    login(c, "chris")
    r = c.put(f"/web/api/runs/{ref}/shares/{handle}", json={"level": level}, headers=ORIGIN)
    assert r.status_code == 200, r.text
    return r


def test_run_routes_levels(env):
    c, store, engine, ws, ids, t = env
    ref = "chris/login_fix"
    share(c, ref, "vic", "view")
    share(c, ref, "ed", "edit")
    # a teammate without a share: summary only on GET, 404 on everything that needs a level
    login(c, "pat")
    assert c.get(f"/web/api/runs/{ref}").json()["access"] == "none"
    assert "prompt" not in c.get(f"/web/api/runs/{ref}").json()
    for method, path, body in (("get", "plan", None), ("get", "files", None), ("get", "bundle", None),
                               ("get", "shares", None), ("get", "diff?path=a", None),
                               ("post", "respond", {"answer": "y"}), ("post", "cancel", {}),
                               ("post", "nudge", {"text": "hi"}), ("post", "give", {"to": "vic"}),
                               ("put", "shares/pat", {"level": "edit"}), ("delete", "shares/vic", None),
                               ("delete", "", None)):
        r = c.request(method, f"/web/api/runs/{ref}" + (f"/{path}" if path else ""), json=body, headers=ORIGIN)
        assert r.status_code == 404, (method, path, r.status_code)
    # view: reads yes, writes 404
    login(c, "vic")
    assert c.get(f"/web/api/runs/{ref}").json()["prompt"] == "fix login"
    assert c.get(f"/web/api/runs/{ref}/plan").json() == {"plans": []}
    for method, path, body in (("post", "respond", {"answer": "y"}), ("post", "cancel", {}),
                               ("post", "nudge", {"text": "hi"}), ("get", "shares", None),
                               ("delete", "", None)):
        r = c.request(method, f"/web/api/runs/{ref}/{path}".rstrip("/"), json=body, headers=ORIGIN)
        assert r.status_code == 404, (method, path)
    # edit: nudge and cancel work, share management and delete do not
    login(c, "ed")
    assert c.post(f"/web/api/runs/{ref}/nudge", json={"text": "try the cache"}, headers=ORIGIN).status_code == 202
    assert c.post(f"/web/api/runs/{ref}/nudge", json={"text": " "}, headers=ORIGIN).status_code == 400
    assert c.post(f"/web/api/runs/{ref}/respond", json={}, headers=ORIGIN).status_code == 400
    assert c.post(f"/web/api/runs/{ref}/respond", json={"answer": "y"}, headers=ORIGIN).status_code == 409  # not waiting
    assert c.get(f"/web/api/runs/{ref}/shares").status_code == 404
    assert c.delete(f"/web/api/runs/{ref}", headers=ORIGIN).status_code == 404
    assert c.post(f"/web/api/runs/{ref}/cancel", headers=ORIGIN).status_code == 202
    assert c.post(f"/web/api/runs/{ref}/cancel", headers=ORIGIN).status_code == 409
    # owner: shares list, delete once ended
    login(c, "chris")
    assert {s["handle"]: s["level"] for s in c.get(f"/web/api/runs/{ref}/shares").json()} == {"vic": "view", "ed": "edit"}
    assert c.delete(f"/web/api/runs/{ref}/shares/vic", headers=ORIGIN).status_code == 200
    assert c.put(f"/web/api/runs/{ref}/shares/ghost", json={"level": "view"}, headers=ORIGIN).status_code == 404
    assert c.put(f"/web/api/runs/{ref}/shares/pat", json={"level": "root"}, headers=ORIGIN).status_code == 400
    assert c.put(f"/web/api/runs/{ref}/shares/chris", json={"level": "view"}, headers=ORIGIN).status_code == 400
    assert c.delete(f"/web/api/runs/{ref}", headers=ORIGIN).status_code == 200
    assert c.get(f"/web/api/runs/{ref}").status_code == 404
    # another workspace sees nothing
    login(c, "eve")
    assert c.get(f"/web/api/runs/{ref}").status_code == 404


def test_live_run_delete_409_and_list(env):
    c, store, engine, ws, ids, t = env
    login(c, "chris")
    assert c.delete("/web/api/runs/chris/login_fix", headers=ORIGIN).status_code == 409
    assert [r["ref"] for r in c.get("/web/api/runs?scope=mine").json()] == ["chris/login_fix"]
    assert c.get("/web/api/runs?scope=bogus").status_code == 400
    login(c, "pat")
    assert c.get("/web/api/runs?scope=mine").json() == []
    assert len(c.get("/web/api/runs").json()) == 1


def test_new_run_requires_email(env):
    c, store, engine, ws, ids, t = env
    login(c, "noemail")
    r = c.post("/web/api/runs", json={"repo": REPO, "prompt": "do it"}, headers=ORIGIN)
    assert r.status_code == 400 and r.json() == {"error": members.NO_EMAIL_MSG}
    assert members.NO_EMAIL_MSG == (
        "add your email in Settings first (or an admin runs: slcloud member email <handle> <email>)")
    login(c, "pat")
    assert c.post("/web/api/runs", json={"repo": REPO}, headers=ORIGIN).status_code == 400
    r = c.post("/web/api/runs", json={"repo": REPO, "prompt": "do it", "name": "my_run",
                                      "orchestrator": "ai"}, headers=ORIGIN)
    new_id = store.query("SELECT id FROM tasks WHERE owner=? AND name='my_run'", (ids["pat"],))[0]["id"]
    assert r.status_code == 201 and r.json() == {"ref": new_id}
    assert c.post("/web/api/runs", json={"repo": REPO, "prompt": "x", "agent": "nope"},
                  headers=ORIGIN).status_code == 400
    r = c.post("/web/api/runs", json={"repo": "acme/app", "prompt": "do it", "name": "short_run"},
               headers=ORIGIN)
    assert r.status_code == 201
    assert store.query("SELECT repo FROM tasks WHERE name='short_run'")[0]["repo"] == "https://github.com/acme/app"
    assert c.get("/web/api/runs/pat/my_run").json()["owner_handle"] == "pat"


def test_ref_with_slash(env):
    c, *_ = env
    login(c, "chris")
    r = c.get("/web/api/runs/chris%2Flogin_fix")
    assert r.status_code == 200 and r.json()["ref"] == "chris/login_fix"
    assert c.get("/web/api/runs/chris/login_fix").json()["name"] == "login_fix"
    assert c.get("/web/api/runs/login_fix").status_code == 200
    assert c.post("/web/api/runs/chris%2Flogin_fix/nudge", json={"text": "hey"}, headers=ORIGIN).status_code == 202
    assert c.get("/web/api/runs/chris%2Fnope").status_code == 404


def test_auth_and_origin(env):
    c, *_ = env
    assert c.get("/web/api/runs").status_code == 401
    assert c.get("/web/api/events").status_code == 401
    assert c.get("/web/api/run-events?ref=chris/login_fix").status_code == 401
    login(c, "chris")
    assert c.post("/web/api/runs/chris/login_fix/cancel").status_code == 403
    assert c.delete("/web/api/runs/chris/login_fix").status_code == 403
    assert c.get("/web/api/run-events?ref=chris/nope").status_code == 404


def test_give(env):
    c, store, engine, ws, ids, t = env
    login(c, "chris")
    assert c.post("/web/api/runs/chris/login_fix/give", json={"to": "chris"}, headers=ORIGIN).status_code == 400
    assert c.post("/web/api/runs/chris/login_fix/give", json={"to": "ghost"}, headers=ORIGIN).status_code == 404
    r = c.post("/web/api/runs/chris/login_fix/give", json={"to": "pat"}, headers=ORIGIN)
    assert r.status_code == 200 and r.json() == {"ref": "pat/login_fix"}
    assert c.get("/web/api/runs/pat/login_fix").json()["access"] == "none"


def test_nudge_reopens_ended_run(env):
    c, store, engine, ws, ids, t = env
    ref = "chris/login_fix"
    store.exec("UPDATE tasks SET status='failed' WHERE id=?", (t.id,))
    login(c, "chris")
    calls = []
    engine.reopen = lambda tid, member, text: calls.append((tid, member, text))
    r = c.post(f"/web/api/runs/{ref}/nudge", json={"text": "again"}, headers=ORIGIN)
    assert r.status_code == 202 and r.json() == {"id": None, "status": "reopened"}
    assert calls == [(t.id, ids["chris"], "again")]
    store.exec("UPDATE tasks SET status='cancelled' WHERE id=?", (t.id,))
    r = c.post(f"/web/api/runs/{ref}/nudge", json={"text": "again"}, headers=ORIGIN)
    assert r.status_code == 409 and r.json() == {"error": "login_fix was cancelled; cancelled runs are final"}
