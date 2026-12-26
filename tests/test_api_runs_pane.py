"""Bearer routes for the superlite runs pane: GET /api/runs, GET /api/events (SSE), GET /api/runs/{ref}/plan."""
import json
import os
import subprocess
import time
from types import SimpleNamespace

import anyio
import pytest
from fastapi.testclient import TestClient

from repo_helpers import register_repo
from slcloud import auth, filestore, members, migrate, repocache, runs, stream
from slcloud import app as slapp
from slcloud.api import create_app
from slcloud.auth import Principal
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.store import Store

REPO = "https://github.com/acme/app"
WS, OTHER_WS = "w_ab12", "w_zz"
PUBLIC = "https://cloud.example.com"
STATUSES = {"queued", "running", "waiting", "done", "failed", "cancelled"}


@pytest.fixture
def env(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    migrate.apply(st, str(tmp_path), "t")
    for ws, name in ((WS, "acme"), (OTHER_WS, "zed")):
        st.exec("INSERT INTO workspaces(id,name,created) VALUES(?,?,?)", (ws, name, "now"))
    eng = Engine(st)
    ids = {h: members.create_member(st, WS, h, f"{h}@example.com", "admin" if h == "root" else "member")
           for h in ("chris", "pat", "sam", "root")}
    ids["other"] = members.create_member(st, OTHER_WS, "other", "other@example.com", "member")
    register_repo(st, WS, ids["root"], REPO)
    register_repo(st, OTHER_WS, ids["other"], REPO)
    who = {h: Principal(WS, "admin" if h == "root" else "member", ids[h], h) for h in ("chris", "pat", "sam", "root")}
    who["other"] = Principal(OTHER_WS, "member", ids["other"], "other")
    data = str(tmp_path / "data")
    os.makedirs(data)
    settings = Settings(data, str(tmp_path / "s.db"), str(tmp_path / "work"), "k", public_url=PUBLIC + "/")
    cur = {"p": who["pat"]}
    c = TestClient(create_app(settings, st, eng, lambda: cur["p"]))
    return SimpleNamespace(st=st, eng=eng, ids=ids, who=who, data=data, cur=cur, c=c)


def as_(e, handle):
    e.cur["p"] = e.who[handle]
    return e.c


def sub(e, owner, name, prompt="p"):
    return e.eng.submit(WS, REPO, prompt, "claude", "main", owner=e.ids[owner], name=name)


def stamp(e, t, updated, status=None, **cols):
    sets = ["updated=?"] + (["status=?"] if status else []) + [f"{k}=?" for k in cols]
    args = [updated] + ([status] if status else []) + list(cols.values())
    e.st.exec(f"UPDATE tasks SET {', '.join(sets)} WHERE id=?", (*args, t.id))


def status_event(e, t, to):
    e.st.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)", (t.id, "status", json.dumps({"to": to}), "x"))
    return e.st.query("SELECT MAX(id) AS id FROM events")[0]["id"]


# ---- GET /api/runs -------------------------------------------------------------------------------

def test_list_union_order_and_fields(env):
    e = env
    mine = sub(e, "pat", "pats")
    shared = sub(e, "sam", "sams", prompt="secret sam prompt")
    team = sub(e, "chris", "chriss", prompt="secret chris prompt")
    runs.share(e.st, e.who["sam"], "sams", "pat", "view")
    stamp(e, mine, "2026-12-14T10:00:00+00:00", "waiting", waiting_on="plan")
    stamp(e, shared, "2026-12-14T12:00:00+00:00", "running")
    stamp(e, team, "2026-12-14T11:00:00+00:00", "done")
    r = as_(e, "pat").get("/api/runs")
    assert r.status_code == 200
    rows = r.json()
    assert [x["ref"] for x in rows] == ["sam/sams", "chris/chriss", "pat/pats"]  # newest updated first
    assert len({x["id"] for x in rows}) == len(rows)  # each run once although it is in several scopes
    by = {x["ref"]: x for x in rows}
    for x in rows:
        assert x["status"] in STATUSES
        assert {"ref", "name", "status", "waiting_on", "owner_handle", "created", "updated", "repo", "url"} <= set(x)
        assert x["url"] == f"{PUBLIC}/runs/{x['ref']}"
    assert by["pat/pats"]["waiting_on"] == "plan" and by["pat/pats"]["access"] == "owner"
    assert by["sam/sams"]["shared_with_me"] is True and by["sam/sams"]["access"] == "view"
    assert by["sam/sams"]["owner_handle"] == "sam" and by["sam/sams"]["name"] == "sams"
    assert by["chris/chriss"]["access"] == "none"
    assert by["pat/pats"]["updated"] == "2026-12-14T10:00:00+00:00"
    assert by["pat/pats"]["repo"]


def test_list_header_is_current_event_id(env):
    e = env
    t = sub(e, "pat", "pats")
    last = status_event(e, t, "running")
    r = as_(e, "pat").get("/api/runs")
    assert r.headers["X-Last-Event-Id"] == str(last)
    assert int(r.headers["X-Last-Event-Id"]) == e.st.query("SELECT MAX(id) AS id FROM events")[0]["id"]


def test_list_then_stream_has_no_gap(env):
    e = env
    t = sub(e, "pat", "pats")
    status_event(e, t, "running")
    after = int(as_(e, "pat").get("/api/runs").headers["X-Last-Event-Id"])
    nxt = status_event(e, t, "done")
    out = frames(stream.workspace_stream(e.eng, e.st, e.who["pat"], after), limit=1)
    assert out[0].startswith(f"id: {nxt}\nevent: status\n")


def test_list_never_shows_another_workspace(env):
    e = env
    sub(e, "pat", "pats")
    e.eng.submit(OTHER_WS, REPO, "theirs", "claude", "main", owner=e.ids["other"], name="theirs")
    refs = [x["ref"] for x in as_(e, "pat").get("/api/runs").json()]
    assert refs == ["pat/pats"]
    assert [x["ref"] for x in as_(e, "other").get("/api/runs").json()] == ["other/theirs"]
    assert all(x["ref"] != "other/theirs" for x in as_(e, "root").get("/api/runs").json())


def test_list_unshared_run_is_summary_only(env):
    e = env
    t = sub(e, "chris", "chriss", prompt="secret chris prompt")
    stamp(e, t, "2026-12-14T11:00:00+00:00", "waiting", waiting_on="question", plan="THE PLAN")
    rows = as_(e, "pat").get("/api/runs").json()
    assert len(rows) == 1 and rows[0]["access"] == "none"
    body = json.dumps(rows)
    assert "secret" not in body and "THE PLAN" not in body and "prompt" not in rows[0]
    assert rows[0]["waiting_on"] is None  # detail needs a view share, like the web run view
    runs.share(e.st, e.who["chris"], "chriss", "pat", "view")
    assert as_(e, "pat").get("/api/runs").json()[0]["waiting_on"] == "question"


def test_list_does_not_mark_notices_seen(env):
    e = env
    t = sub(e, "pat", "pats")
    e.st.exec("INSERT INTO notices(member,task,text,at,seen) VALUES(?,?,?,?,0)", (e.ids["pat"], t.id, "hi", "x"))
    as_(e, "pat").get("/api/runs")
    assert e.st.query("SELECT seen FROM notices WHERE member=?", (e.ids["pat"],))[0]["seen"] == 0


# ---- GET /api/events -----------------------------------------------------------------------------

def frames(resp, limit=50):
    import asyncio

    async def run():
        out = []
        async for chunk in resp.body_iterator:
            out.append(chunk if isinstance(chunk, str) else chunk.decode())
            if len(out) >= limit:
                break
        return out
    return asyncio.run(run())


@pytest.fixture
def ending(env, monkeypatch):
    """The first idle tick of a workspace stream locks the caller, so the route's response ends."""
    real = anyio.sleep

    async def sleep(s):
        env.st.exec("UPDATE members SET locked=1 WHERE id=?", (env.cur["p"].member,))
        await real(0)
    monkeypatch.setattr(stream, "anyio", SimpleNamespace(to_thread=anyio.to_thread, sleep=sleep))
    return env


def parse(text):
    out = []
    for block in text.split("\n\n"):
        if block.startswith("id: "):
            lines = block.split("\n")
            out.append((int(lines[0][4:]), lines[1], json.loads(lines[2][6:])))
    return out


def test_events_first_frames(ending):
    e = ending
    t = sub(e, "chris", "chriss")
    a = status_event(e, t, "running")
    theirs = e.eng.submit(OTHER_WS, REPO, "x", "claude", "main", owner=e.ids["other"], name="theirs")
    status_event(e, theirs, "running")
    b = status_event(e, t, "done")
    r = as_(e, "pat").get("/api/events?after=0")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    got = [(i, d) for i, _, d in parse(r.text) if d["ref"] == "chris/chriss"]
    assert [i for i, _ in got][-2:] == [a, b]
    last = dict(got[-1][1])
    assert last.pop("updated") and last == {"run": "chriss", "ref": "chris/chriss", "owner_handle": "chris",
                                            "started_by": "chris", "to": "done", "status": "done", "waiting_on": None,
                                            "phase": "done", "needs_you": 0}
    assert all(d["run"] != "theirs" for _, _, d in parse(r.text))  # never another workspace


def test_events_last_event_id_beats_after(ending):
    e = ending
    t = sub(e, "pat", "pats")
    a = status_event(e, t, "running")
    b = status_event(e, t, "done")
    r = as_(e, "pat").get("/api/events?after=0", headers={"Last-Event-ID": str(a)})
    assert [i for i, _, _ in parse(r.text)] == [b]
    e.st.exec("UPDATE members SET locked=0 WHERE id=?", (e.ids["pat"],))
    r = as_(e, "pat").get(f"/api/events?after={a}")
    assert [i for i, _, _ in parse(r.text)] == [b]


def test_events_default_starts_now(ending):
    e = ending
    t = sub(e, "pat", "pats")
    status_event(e, t, "running")
    assert parse(as_(e, "pat").get("/api/events").text) == []


# ---- GET /api/runs/{ref}/plan --------------------------------------------------------------------

def _bare_commit(data_dir, task, files_):
    cache = repocache.cache_for(data_dir, task.ws, task.repo)
    os.makedirs(os.path.dirname(cache.path), exist_ok=True)
    subprocess.run(["git", "init", "--bare", "-q", cache.path], check=True)
    env = dict(os.environ, GIT_INDEX_FILE=os.path.join(data_dir, "idx"), GIT_AUTHOR_NAME="a",
               GIT_AUTHOR_EMAIL="a@a", GIT_COMMITTER_NAME="a", GIT_COMMITTER_EMAIL="a@a")
    for path, text in files_.items():
        blob = subprocess.run(["git", "-C", cache.path, "hash-object", "-w", "--stdin"], input=text.encode(),
                              capture_output=True, check=True).stdout.decode().strip()
        subprocess.run(["git", "-C", cache.path, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}"],
                       env=env, check=True)
    tree = subprocess.run(["git", "-C", cache.path, "write-tree"], env=env, capture_output=True, text=True,
                          check=True).stdout.strip()
    os.unlink(env["GIT_INDEX_FILE"])
    return subprocess.run(["git", "-C", cache.path, "commit-tree", tree, "-m", "x"], env=env, capture_output=True,
                          text=True, check=True).stdout.strip()


def test_plan_200_for_viewer_404_otherwise(env):
    e = env
    t = sub(e, "chris", "chriss")
    gate = _bare_commit(e.data, t, {"docs/plans/x.review.md": "# Review it\n"})
    filestore.set_gate_sha(e.st, t.id, gate, ["docs/plans/x.review.md"])
    r = as_(e, "chris").get("/api/runs/chriss/plan")
    assert r.status_code == 200
    assert r.json() == {"plans": [{"path": "docs/plans/x.review.md", "markdown": "# Review it\n", "kind": "review"}]}
    assert as_(e, "pat").get("/api/runs/chris/chriss/plan").status_code == 404  # unshared
    runs.share(e.st, e.who["chris"], "chriss", "pat", "view")
    assert as_(e, "pat").get("/api/runs/chris/chriss/plan").json()["plans"][0]["kind"] == "review"
    assert as_(e, "pat").get(f"/api/runs/{t.id}/plan").status_code == 200
    assert as_(e, "other").get("/api/runs/chris/chriss/plan").status_code == 404  # other workspace
    assert as_(e, "other").get(f"/api/runs/{t.id}/plan").status_code == 404
    assert as_(e, "chris").get("/api/runs/nope/plan").json() == {"error": "not found"}
    assert as_(e, "chris").get("/api/runs/nope/plan").status_code == 404


def test_plan_empty_when_no_files(env):
    e = env
    sub(e, "pat", "pats")
    assert as_(e, "pat").get("/api/runs/pats/plan").json() == {"plans": []}


# ---- 401 without a token -------------------------------------------------------------------------

@pytest.fixture
def real_app(tmp_path):
    s = Settings(data_dir=str(tmp_path / "d"), db_path=str(tmp_path / "d" / "x.db"),
                 work_dir=str(tmp_path / "w"), master_key="k", sandbox="process", web_url="http://127.0.0.1:9")
    a = slapp.build(s, runner=object())
    st = a.state.store
    ws = auth.create_workspace(st, "acme")
    mid = members.create_member(st, ws, "chris", "chris@example.com", "member")
    token = auth.create_token(st, ws, "member", mid, "t")
    with TestClient(a, follow_redirects=False) as c:
        yield c, token


@pytest.mark.parametrize("path", ["/api/runs", "/api/events", "/api/runs/chris/x/plan"])
def test_no_token_401(real_app, path):
    c, _ = real_app
    for h in ({}, {"Authorization": "Bearer slc_wrong"}):
        r = c.get(path, headers=h)
        assert r.status_code == 401 and r.json() == {"error": "unauthorized"}


def test_token_lists_and_plans(real_app):
    c, token = real_app
    h = {"Authorization": f"Bearer {token}"}
    r = c.get("/api/runs", headers=h)
    assert r.status_code == 200 and r.json() == [] and r.headers["X-Last-Event-Id"].isdigit()
    assert c.get("/api/runs/chris/x/plan", headers=h).status_code == 404


def test_workspace_frame_carries_status_waiting_on_updated(env):
    e = env
    mine = sub(e, "pat", "pats")
    theirs = sub(e, "chris", "chriss")
    stamp(e, mine, "2026-12-14T10:00:00+00:00", "waiting", waiting_on="plan")
    stamp(e, theirs, "2026-12-14T11:00:00+00:00", "waiting", waiting_on="question")
    status_event(e, mine, "waiting")
    status_event(e, theirs, "waiting")
    after = e.st.query("SELECT MAX(id) AS id FROM events")[0]["id"] - 2
    out = frames(stream.workspace_stream(e.eng, e.st, e.who["pat"], after), limit=2)
    d = {x[2]["run"]: x[2] for x in parse("".join(out))}
    assert d["pats"]["status"] == "waiting" and d["pats"]["to"] == "waiting"
    assert d["pats"]["waiting_on"] == "plan" and d["pats"]["updated"] == "2026-12-14T10:00:00+00:00"
    assert d["pats"]["ref"] == "pat/pats" and d["pats"]["owner_handle"] == "pat"
    assert d["chriss"]["waiting_on"] is None  # summary-only team run
    assert d["chriss"]["updated"] == "2026-12-14T11:00:00+00:00"
