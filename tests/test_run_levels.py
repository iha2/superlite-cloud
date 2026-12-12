"""Each api, files and mcp call site states the level it needs on a run."""
import os
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from slcloud import filestore, members, migrate, repos, runs
from slcloud.api import create_app
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.mcp_server import tools
from slcloud.store import Store

WS = "w_ab12"
REPO = "https://github.com/acme/app"


@pytest.fixture
def env(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    migrate.apply(st, str(tmp_path), "t")
    eng = Engine(st)
    ids = {h: members.create_member(st, WS, h, f"{h}@example.com", "member") for h in ("chris", "pat", "sam")}
    repos.add_repo(st, WS, REPO, ids["chris"])
    cur = {"who": "pat"}

    def whoami():
        return SimpleNamespace(workspace=WS, role="member", member=ids[cur["who"]], handle=cur["who"])

    s = Settings(str(tmp_path), str(tmp_path / "s.db"), str(tmp_path / "w"), "k")
    c = TestClient(create_app(s, st, eng, whoami))
    t = eng.submit(WS, REPO, "p", "claude", "main", owner=ids["chris"], name="login_fix")
    return SimpleNamespace(st=st, eng=eng, ids=ids, cur=cur, c=c, t=t, s=s, whoami=whoami)


def waiting(e):
    e.st.exec("UPDATE tasks SET status='waiting', waiting_on='plan' WHERE id=?", (e.t.id,))


def share(e, level):
    runs.share(e.st, SimpleNamespace(workspace=WS, role="member", member=e.ids["chris"], handle="chris"),
               "login_fix", "pat", level)


def test_view_reads_edit_writes(env):
    e = env
    ref = "chris/login_fix"
    assert e.c.get(f"/api/tasks/{ref}").status_code == 404  # no share
    share(e, "view")
    assert e.c.get(f"/api/tasks/{ref}").status_code == 200
    assert e.c.get(f"/api/tasks/{e.t.id}").status_code == 200
    assert e.c.get(f"/api/tasks/{ref}/events").status_code == 200
    os.makedirs(os.path.join(e.s.data_dir, "bundles"))
    open(os.path.join(e.s.data_dir, "bundles", f"{e.t.id}.bundle"), "wb").write(b"x")
    assert e.c.get(f"/api/tasks/{ref}/bundle").status_code == 200
    waiting(e)
    assert e.c.post(f"/api/tasks/{ref}/respond", json={"answer": "approve"}).status_code == 404
    assert e.c.post(f"/api/tasks/{ref}/cancel").status_code == 404
    assert e.c.get(f"/api/runs/{ref}/attach").status_code == 404
    assert e.c.post(f"/api/tasks/{ref}/publish").status_code == 404
    assert e.c.post(f"/api/tasks/{ref}/files", json={"sha": "a" * 40}).status_code == 404
    assert e.c.post(f"/api/runs/{ref}/give", json={"email": "sam@example.com"}).status_code == 404
    assert e.eng.get(WS, e.t.id).status == "waiting"
    share(e, "edit")
    assert e.c.get(f"/api/runs/{ref}/attach").status_code == 200
    assert e.c.post(f"/api/tasks/{ref}/respond", json={"answer": "approve"}).json()["status"] == "queued"
    assert e.c.post(f"/api/tasks/{ref}/cancel").json()["status"] == "cancelled"
    # give stays owner-only, even with edit
    assert e.c.post(f"/api/runs/{ref}/give", json={"email": "sam@example.com"}).status_code == 404


def test_files_levels(env):
    e = env
    ref = "chris/login_fix"
    waiting(e)
    assert e.c.get(f"/api/tasks/{ref}/files").status_code == 404  # no share
    share(e, "view")
    assert e.c.get(f"/api/tasks/{ref}/files").status_code == 409  # visible, never published
    assert e.c.get(f"/api/tasks/{ref}/files/bundle").status_code == 409
    assert e.c.post(f"/api/tasks/{ref}/publish").status_code == 404
    assert e.c.post(f"/api/tasks/{ref}/files", content=b"x").status_code == 404
    assert filestore.get(e.st, e.t.id) is None
    share(e, "edit")
    assert e.c.post(f"/api/tasks/{ref}/publish").status_code == 202
    assert e.c.post(f"/api/tasks/{ref}/files", content=b"x").status_code == 409  # not ready, not 404


def test_mcp_levels(env):
    e = env
    tl = tools(e.eng, e.st, e.s, e.whoami)
    ref = e.t.id
    waiting(e)
    share(e, "view")
    assert tl["get_task"](ref)["id"] == ref
    assert tl["get_question"](ref) == {"question": None}
    assert tl["fetch_command"](ref) == {"error": "task is not done"}
    assert tl["respond"](ref, "approve") == {"error": "not found"}
    assert tl["cancel_task"](ref) == {"error": "not found"}
    assert tl["write_file"](ref, "a.md", "x") == {"error": "not found"}
    assert tl["give_run"](ref, "sam@example.com") == {"error": "not found"}
    share(e, "edit")
    assert tl["write_file"](ref, "a.md", "x") != {"error": "not found"}  # past the level gate
    assert tl["give_run"](ref, "sam@example.com") == {"error": "not found"}
    assert tl["respond"](ref, "approve")["status"] == "queued"
    assert tl["cancel_task"](ref)["status"] == "cancelled"
    assert e.eng.get(WS, ref).owner == e.ids["chris"]


def test_mcp_no_share_not_found(env):
    e = env
    tl = tools(e.eng, e.st, e.s, e.whoami)
    for name, args in (("get_task", ("x",)), ("respond", ("x", "a")), ("list_files", ("x",))):
        assert tl[name](e.t.id, *args[1:]) == {"error": "not found"}


def test_all_admin_only(env):
    e = env
    assert e.c.get("/api/tasks?all=1").status_code == 403
    assert e.c.get("/api/tasks").status_code == 200
