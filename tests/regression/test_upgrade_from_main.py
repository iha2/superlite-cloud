"""PR #10: an install running origin/main upgrades to this branch without losing runs, logins, keys or tokens.

tests/fixtures/main_db/slcloud.db was written by main's own code (see the README there); every test copies
it to tmp and opens it with this branch's Store, which runs migrate.apply.
"""
import io
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from repo_helpers import serve_remote
from slcloud import accounts, auth, cli, keys, members, migrate, names, repocache, repos, worker
from slcloud import app as slapp
from slcloud.config import Settings
from slcloud.engine import Engine
from slcloud.sandbox import ProcessRunner
from slcloud.store import Store, _version
from slcloud.vault import Vault
from test_worker import FAKE_CLAUDE, FAKE_CLI, git

FIX = Path(__file__).resolve().parent.parent / "fixtures" / "main_db"
META = json.loads((FIX / "fixture.json").read_text())
MASTER = (FIX / "master_key").read_text().strip()
T, C, PW = META["tasks"], META["creds"], META["password"]
ACME = META["workspaces"]["acme"]
ORIGIN = {"Origin": "http://testserver"}
WEB, API = "https://github.com/acme/web", "git@github.com:acme/api"


def _raw(path, sql):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute(sql)]
    finally:
        db.close()


@pytest.fixture
def up(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    db = str(data / "slcloud.db")
    shutil.copy(FIX / "slcloud.db", db)
    before = SimpleNamespace(
        tasks={r["id"]: r for r in _raw(db, "SELECT id, workspace, status, name, owner, repo FROM tasks")},
        members={r["id"]: r for r in _raw(db, "SELECT id, workspace, handle, role, email FROM members")},
        tables={r["name"] for r in _raw(db, "SELECT name FROM sqlite_master WHERE type='table'")})
    store = Store(db)
    s = Settings(data_dir=str(data), db_path=db, work_dir=str(tmp_path / "work"), master_key=MASTER,
                 sandbox="process", public_url="http://testserver", web_url="http://127.0.0.1:9")
    return SimpleNamespace(store=store, data=data, db=db, before=before, settings=s, tmp=tmp_path,
                           ids={r["handle"]: m for m, r in before.members.items()})


@pytest.fixture
def client(up):
    with TestClient(slapp.build(up.settings, runner=object()), follow_redirects=False) as c:
        yield c


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_fixture_is_mains_schema(up):
    assert "meta" not in up.before.tables and "repos" not in up.before.tables  # really the old schema
    assert {r["status"] for r in up.before.tasks.values()} == {"queued", "running", "waiting", "done", "failed",
                                                               "cancelled"}


def test_backup_made_and_migration_idempotent(up):
    backups = sorted((up.data / "backups").glob("*.db"))  # reading a WAL-mode backup adds -wal/-shm
    assert len(backups) == 1
    old = _raw(str(backups[0]), "SELECT id, status FROM tasks")
    assert {r["id"]: r["status"] for r in old} == {k: v["status"] for k, v in up.before.tasks.items()}
    assert not _raw(str(backups[0]), "SELECT 1 FROM sqlite_master WHERE name IN ('meta','repos')")
    schema = _raw(up.db, "SELECT type, name, sql FROM sqlite_master ORDER BY name")
    rows = up.store.query("SELECT * FROM tasks ORDER BY id"), up.store.query("SELECT * FROM repos ORDER BY url")
    again = Store(up.db)
    assert migrate.apply(again, str(up.data), _version(), schema="") == []
    assert len(list((up.data / "backups").glob("*.db"))) == 1  # nothing left to do: no second backup
    assert _raw(up.db, "SELECT type, name, sql FROM sqlite_master ORDER BY name") == schema
    assert (again.query("SELECT * FROM tasks ORDER BY id"), again.query("SELECT * FROM repos ORDER BY url")) == rows


def test_members_keep_handle_role_workspace(up):
    now = {r["id"]: r for r in up.store.query("SELECT id, workspace, handle, role, email FROM members")}
    assert now == up.before.members
    sid = accounts.sign_in(up.store, "ada", PW, time.time())
    assert sid and accounts.session_member(up.store, sid, time.time()) == up.ids["ada"]
    for handle in ("ada", "bob", "cara", "dan"):
        p = auth.check_token(up.store, C[f"{handle}_token"])
        m = up.before.members[up.ids[handle]]
        assert p is not None, handle
        assert (p.member, p.handle, p.role, p.workspace) == (m["id"], m["handle"], m["role"], m["workspace"])


def test_bearer_tokens_authenticate(client):
    for handle in ("ada", "bob", "cara", "dan"):
        r = client.get("/api/me", headers=bearer(C[f"{handle}_token"]))
        assert r.status_code == 200, (handle, r.text)
    assert client.get("/api/me", headers=bearer("slc_" + "0" * 32)).status_code == 401


def test_vault_key_decrypts(up):
    vault = Vault(up.store, MASTER)
    assert vault.get(ACME, "anthropic") == "sk-ant-oldkey-9876"
    assert keys.resolve_key(up.store, vault, ACME, "anthropic") == "sk-ant-oldkey-9876"


def test_every_task_listed_same_status_name_owner(up, client):
    eng = Engine(up.store)
    for ws in {t["workspace"] for t in up.before.tasks.values()}:
        got = {t.id: (t.status, t.name, t.owner) for t in eng.list(ws)}
        assert got == {k: (v["status"], v["name"], v["owner"]) for k, v in up.before.tasks.items()
                       if v["workspace"] == ws}
    r = client.get("/api/tasks?all=1", headers=bearer(C["ada_token"]))
    assert r.status_code == 200
    assert {t["id"]: t["status"] for t in r.json()} == {
        k: v["status"] for k, v in up.before.tasks.items() if v["workspace"] == ACME}


def test_repos_canonical_once_per_repo(up):
    got = sorted((r["workspace"], r["url"]) for r in up.store.query("SELECT workspace, url FROM repos"))
    beta = up.before.tasks[T["beta_done"]]["workspace"]
    assert got == sorted([(ACME, API), (ACME, WEB), (beta, "git@github.com:beta/core")])
    listed = repos.list_repos(up.store, ACME)
    assert sorted(r["url"] for r in listed) == [API, WEB] and {r["source"] for r in listed} == {"added"}
    for r in up.store.query("SELECT id, workspace, repo FROM tasks"):
        assert r["repo"] == repos.canonical(r["repo"]) and not r["repo"].endswith(".git")
        old = up.before.tasks[r["id"]]["repo"]
        # the cache path a run uses is the same before and after: raw and canonical URLs share one cache
        assert repocache.cache_for(str(up.data), r["workspace"], r["repo"]).path == \
            repocache.cache_for(str(up.data), r["workspace"], old).path == \
            repocache.cache_path(str(up.data), r["workspace"], r["repo"])


def _bootstrap(up, handle, sub="bootstrap"):
    out, err = io.StringIO(), io.StringIO()
    return cli.main(["operator", sub, handle], env={"SLCLOUD_DATA": str(up.data)}, out=out, err=err)


def test_operator_bootstrap_for_first_admin(up, client):
    assert up.store.query("SELECT * FROM operators") == []  # an upgrade grants nobody
    sid = accounts.sign_in(up.store, "ada", PW, time.time())
    assert client.get("/web/api/me", cookies={"sid": sid}).json()["operator"] is False
    assert _bootstrap(up, "bob") == 2  # not an admin
    assert _bootstrap(up, "dan") == 2  # admin of beta, never enrolled
    assert _bootstrap(up, "ada", "add") == 0  # the plan's name; bootstrap is its alias
    assert up.store.query("SELECT member FROM operators") == [{"member": up.ids["ada"]}]
    assert _bootstrap(up, "ada") == 2  # only once
    assert _bootstrap(up, "ada", "add") == 2
    assert client.get("/web/api/me", cookies={"sid": sid}).json()["operator"] is True


def test_new_submit_on_existing_repo(up, client):
    for repo in ("https://github.com/acme/web.git", WEB, "git@github.com:acme/api.git"):
        r = client.post("/api/tasks", headers=bearer(C["ada_token"]), json={"repo": repo, "prompt": "more"})
        assert r.status_code == 200, r.text
        assert r.json()["repo"] == repos.canonical(repo)
    sid = accounts.sign_in(up.store, "ada", PW, time.time())
    r = client.post("/web/api/runs", cookies={"sid": sid}, headers=ORIGIN, json={"repo": WEB, "prompt": "web"})
    assert r.status_code == 201, r.text
    assert len(up.store.query("SELECT 1 FROM repos WHERE workspace=?", (ACME,))) == 2  # no new list entry


def test_web_api_for_admin(up, client):
    sid = accounts.sign_in(up.store, "ada", PW, time.time())
    r = client.get("/web/api/runs?scope=team", cookies={"sid": sid})
    assert r.status_code == 200, r.text
    handles = {m["id"]: m["handle"] for m in up.before.members.values()}
    want = {k: (v["status"], v["name"], handles[v["owner"]]) for k, v in up.before.tasks.items()
            if v["workspace"] == ACME}
    assert {x["id"]: (x["status"], x["name"], x["owner_handle"]) for x in r.json()} == want
    r = client.get("/web/api/repos", cookies={"sid": sid})
    assert r.status_code == 200, r.text
    body = r.json()
    urls = sorted(x["url"] for x in (body if isinstance(body, list) else body.get("repos", [])))
    assert urls == [API, WEB]
    r = client.get("/web/api/members", cookies={"sid": sid})
    assert r.status_code == 200, r.text
    body = r.json()
    got = {m["handle"]: (m["role"], m.get("email") or "") for m in
           (body if isinstance(body, list) else body.get("members", []))}
    assert got == {"ada": ("admin", "ada@example.com"), "bob": ("member", ""), "cara": ("member", "cara@example.com")}


@pytest.fixture
def worker_env(up, monkeypatch):
    origin, seed = up.tmp / "origin.git", up.tmp / "seed"
    git("init", "-q", "--bare", "-b", "main", str(origin))
    git("init", "-q", "-b", "main", str(seed))
    (seed / "a.txt").write_text("a\n")
    git("add", "-A", cwd=seed)
    git("commit", "-q", "-m", "init", cwd=seed)
    git("push", "-q", str(origin), "main", cwd=seed)
    bindir = up.tmp / "bin"
    bindir.mkdir()
    claude = bindir / "claude"
    claude.write_text(FAKE_CLAUDE.format(py=sys.executable, log=up.tmp / "claude.log"))
    claude.chmod(claude.stat().st_mode | stat.S_IEXEC)
    fakecli = up.tmp / "fakecli.py"
    fakecli.write_text(FAKE_CLI)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    serve_remote(monkeypatch, origin, WEB)
    eng = Engine(up.store)
    deps = worker.Deps(eng, Vault(up.store, MASTER), ProcessRunner(), up.settings, poll=0.1,
                       cli=[sys.executable, str(fakecli)])
    return SimpleNamespace(eng=eng, deps=deps, origin=str(origin))


def test_worker_queued_no_email_fails_then_waiting_resumes_to_done(up, worker_env, client):
    eng, deps = worker_env.eng, worker_env.deps
    # the checkout main's worker left for the waiting run (work_dir survives an upgrade)
    run_dir = Path(up.settings.work_dir) / T["plan"]
    git("clone", "-q", "-b", "main", worker_env.origin, str(run_dir))
    git("checkout", "-q", "-b", "superlite/sessions/" + names.slug("wait_plan"), cwd=run_dir)
    # and the agent state beside it, holding the session's transcript (a resume needs it)
    from slcloud.sandbox import state_root
    proj = Path(state_root(str(run_dir))) / ".claude" / "projects" / "-work"
    proj.mkdir(parents=True)
    (proj / "s_plan.jsonl").write_text("{}\n")
    t = eng.claim()
    assert t.id == T["queued"]  # bob's: the only queued run
    r = worker.run_task(t, deps)
    assert r.status == "failed" and "has no email" in (r.error or ""), r.error
    # approve the plan gate the way a client does, through the bearer API
    resp = client.post(f"/api/tasks/{T['plan']}/respond", headers=bearer(C["ada_token"]), json={"answer": "approve"})
    assert resp.status_code == 200, resp.text
    t = eng.claim()
    assert t.id == T["plan"]
    r = worker.run_task(t, deps)
    assert r.status == "done", r.error
    assert r.result and r.result.get("branch")
    heads = subprocess.run(["git", "-C", worker_env.origin, "for-each-ref", "--format=%(refname:short)",
                            "refs/heads"], capture_output=True, text=True).stdout.split()
    assert r.result["branch"] in heads
    calls = [json.loads(x) for x in open(up.tmp / "claude.log")]
    assert calls[-1][calls[-1].index("--resume") + 1] == "s_plan"  # resumed main's session, not restarted
    shown = subprocess.run(["git", "-C", worker_env.origin, "show", f"{r.result['branch']}:out.txt"],
                           capture_output=True, text=True).stdout
    assert shown.split() == ["approve"]  # the agent got the answer, not the original prompt again


def _old_cache(path):
    """A raw-URL cache main left behind, holding one run ref."""
    git("init", "-q", "--bare", "-b", "main", path)
    seed = path + ".seed"
    git("init", "-q", "-b", "main", seed)
    Path(seed, "a.txt").write_text("a\n")
    git("add", "-A", cwd=seed)
    git("commit", "-q", "-m", "init", cwd=seed)
    git("push", "-q", path, "main:refs/runs/t1/final", cwd=seed)
    shutil.rmtree(seed)


def _has_ref(path, ref):
    return subprocess.run(["git", "-C", path, "rev-parse", "-q", "--verify", ref],
                          capture_output=True).returncode == 0


def test_failed_cache_move_is_retried_and_never_evicted(tmp_path, monkeypatch):
    """F-R7-2: the canonical backfill commits before the cache move; a failed move used to be dropped,
    so the runs lost their refs and the raw-URL cache was evicted after 14 idle days."""
    data = tmp_path / "data"
    data.mkdir()
    db = str(data / "slcloud.db")
    shutil.copy(FIX / "slcloud.db", db)
    raw, canon = "https://github.com/acme/web.git", WEB
    old = repocache.cache_path(str(data), ACME, raw)
    new = repocache.cache_path(str(data), ACME, canon)
    os.makedirs(os.path.dirname(old))
    _old_cache(old)

    real_rename = os.rename

    def boom(a, b, *k, **kw):
        if str(a) == old:
            raise OSError("disk busy")
        return real_rename(a, b, *k, **kw)

    monkeypatch.setattr(os, "rename", boom)
    store = Store(db)
    assert _raw(db, "SELECT v FROM meta WHERE k='backfill.repo_canonical'") == [{"v": "done"}]
    assert os.path.isdir(old) and not os.path.exists(new)
    assert (ACME, raw, canon) in migrate.pending_cache_moves(store)

    # idle cleanup a month later keeps the un-moved cache: runs still reference its repo
    later = time.time() + 30 * 86400
    deps = SimpleNamespace(settings=SimpleNamespace(data_dir=str(data)), engine=SimpleNamespace(store=store),
                           clock=lambda: later)
    worker._cleanup(deps)
    assert os.path.isdir(old) and _has_ref(old, "refs/runs/t1/final")
    store._db.close()

    monkeypatch.setattr(os, "rename", real_rename)
    store = Store(db)  # restart: the move is retried
    assert not os.path.exists(old) and _has_ref(new, "refs/runs/t1/final")
    assert migrate.pending_cache_moves(store) == []
