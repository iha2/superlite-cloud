import json
import os
import subprocess

import pytest

from repo_helpers import register_repo
from slcloud import files, filestore, members, migrate, repocache, runs, runviews
from slcloud.auth import Principal
from slcloud.engine import Engine
from slcloud.errors import NotFound
from slcloud.store import Store

REPO = "https://github.com/acme/app"
WS = "w_ab12"
KEY = "sk-" + "a1b2c3d4e5f6g7h8i9j0"


@pytest.fixture
def env(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    migrate.apply(st, str(tmp_path), "t")
    st.exec("INSERT INTO workspaces(id,name,created) VALUES(?,?,?)", (WS, "test", "now"))
    eng = Engine(st)
    ids = {h: members.create_member(st, WS, h, f"{h}@example.com", "admin" if h == "root" else "member")
           for h in ("chris", "pat", "root", "sam")}
    register_repo(st, WS, ids["root"], REPO)
    who = {h: Principal(WS, "admin" if h == "root" else "member", ids[h], h) for h in ids}
    return st, eng, ids, who, str(tmp_path)


def sub(eng, owner, prompt="Fix the login redirect"):
    return eng.submit(WS, REPO, prompt, "claude", "main", owner=owner, name="login_fix")


def setstatus(st, t, status, **cols):
    sets = ", ".join(["status=?"] + [f"{k}=?" for k in cols])
    st.exec(f"UPDATE tasks SET {sets} WHERE id=?", (status, *cols.values(), t.id))


def test_summary_has_no_prompt(env):
    st, eng, ids, who, _ = env
    t = sub(eng, ids["chris"], prompt=f"secret prompt {KEY}")
    setstatus(st, t, "waiting", plan="THE PLAN", result=json.dumps({"fetch": "git fetch x"}), error="boom")
    st.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)", (t.id, "tool", json.dumps({"step": 3, "tool": "Edit", "target": "src/a.py"}), "x"))
    d = runviews.view_run(st, who["pat"], "chris/login_fix")
    assert d["access"] == "none"
    assert set(d) == {"id", "name", "ref", "owner_handle", "started_by", "repo", "agent", "status", "step",
                      "doing", "created", "updated", "access", "phase", "needs_you"}
    assert d["ref"] == "chris/login_fix" and d["owner_handle"] == "chris" and d["started_by"] == "chris"
    assert "secret" not in json.dumps(d) and "THE PLAN" not in json.dumps(d)
    # by id too, and a view share opens the detail
    assert runviews.view_run(st, who["pat"], t.id)["access"] == "none"
    runs.share(st, who["chris"], "login_fix", "pat", "view")
    d = runviews.view_run(st, who["pat"], "chris/login_fix")
    assert d["access"] == "view" and d["plan"] == "THE PLAN" and "shares" not in d
    assert KEY not in d["prompt"] and d["result"] == {"fetch": "git fetch x"} and d["error"] == "boom"
    own = runviews.view_run(st, who["chris"], "login_fix")
    assert own["access"] == "owner" and own["shares"] == [{"handle": "pat", "level": "view"}]
    assert own["step"] == "3" and own["doing"] == "Edit src/a.py"


def test_view_other_workspace_and_missing(env):
    st, eng, ids, who, _ = env
    sub(eng, ids["chris"])
    out = Principal("w_zz", "member", "m_zz", "zed")
    for ref in ("chris/login_fix", "nope", "chris/nope", "ghost/x", ""):
        with pytest.raises(NotFound):
            runviews.view_run(st, out, ref)


def test_scopes(env):
    st, eng, ids, who, _ = env
    a = sub(eng, ids["chris"])
    b = eng.submit(WS, REPO, "p", "claude", "main", owner=ids["pat"], name="pats")
    c = eng.submit(WS, REPO, "p", "claude", "main", owner=ids["sam"], name="sams")
    runs.share(st, who["sam"], "sams", "pat", "edit")
    ref = lambda rows: sorted(r["ref"] for r in rows)
    assert ref(runviews.team_runs(st, who["pat"], "mine")) == ["pat/pats"]
    assert ref(runviews.team_runs(st, who["pat"], "shared")) == ["sam/sams"]
    team = runviews.team_runs(st, who["pat"], "team")
    assert ref(team) == ["chris/login_fix", "pat/pats", "sam/sams"]
    assert {r["ref"]: r["access"] for r in team} == {"chris/login_fix": "none", "pat/pats": "owner", "sam/sams": "edit"}
    assert ref(runviews.team_runs(st, Principal("w_zz", "admin", "m_z", "z"), "team")) == []
    with pytest.raises(ValueError):
        runviews.team_runs(st, who["pat"], "all")


def _bare_commit(data_dir, task, files_):
    cache = repocache.cache_for(data_dir, task.ws, task.repo)
    os.makedirs(os.path.dirname(cache.path), exist_ok=True)
    subprocess.run(["git", "init", "--bare", "-q", cache.path], check=True)
    env = dict(GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL="a@a", GIT_COMMITTER_NAME="a", GIT_COMMITTER_EMAIL="a@a")
    idx = os.path.join(data_dir, "idx")
    e = dict(os.environ, GIT_INDEX_FILE=idx, **env)
    for path, text in files_.items():
        blob = subprocess.run(["git", "-C", cache.path, "hash-object", "-w", "--stdin"], input=text.encode(),
                              capture_output=True, check=True).stdout.decode().strip()
        subprocess.run(["git", "-C", cache.path, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}"],
                       env=e, check=True)
    tr = subprocess.run(["git", "-C", cache.path, "write-tree"], env=e, capture_output=True, text=True, check=True).stdout.strip()
    os.unlink(idx)
    return subprocess.run(["git", "-C", cache.path, "commit-tree", tr, "-m", "x"], env=e, capture_output=True,
                          text=True, check=True).stdout.strip()


def test_plan_masked_capped(env):
    st, eng, ids, who, data = env
    t = sub(eng, ids["chris"])
    big = "é" * (200 * 1024)  # 400 KB in utf-8, cut mid-character must not break decoding
    plans = ["docs/plans/x.review.md", "docs/plans/x.feature.md", "docs/plans/x.md", "docs/plans/x.proto.md",
             "docs/plans/missing.md"]
    gate = _bare_commit(data, t, {"docs/plans/x.review.md": f"# Review {KEY}\n", "docs/plans/x.feature.md": big,
                                  "docs/plans/x.md": "# machine", "docs/plans/x.proto.md": "p"})
    filestore.set_gate_sha(st, t.id, gate, plans)
    with pytest.raises(NotFound):
        runviews.plan_docs(st, data, who["pat"], "chris/login_fix")
    runs.share(st, who["chris"], "login_fix", "pat", "view")
    docs = runviews.plan_docs(st, data, who["pat"], "chris/login_fix")
    assert [d["kind"] for d in docs] == ["review", "feature", "machine", "other"]
    assert KEY not in docs[0]["markdown"] and docs[0]["markdown"].startswith("# Review")
    assert len(docs[1]["markdown"].encode()) <= 256 * 1024 and docs[1]["markdown"].startswith("é")
    assert docs[0]["path"] == "docs/plans/x.review.md"
    # edits win over the gate commit
    edit = _edit_commit(data, t, gate, "docs/plans/x.md", "# edited")
    filestore.set_edits(st, t.id, edit, ["docs/plans/x.md"])
    assert runviews.plan_docs(st, data, who["chris"], "login_fix")[2]["markdown"] == "# edited"


def _edit_commit(data, t, parent, path, text):
    cache = repocache.cache_for(data, t.ws, t.repo)
    env = dict(os.environ, GIT_INDEX_FILE=os.path.join(data, "idx2"), GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL="a@a",
               GIT_COMMITTER_NAME="a", GIT_COMMITTER_EMAIL="a@a")
    run = lambda *a, inp=None: subprocess.run(["git", "-C", cache.path, *a], env=env, input=inp, capture_output=True,
                                              text=True, check=True).stdout.strip()
    run("read-tree", parent)
    blob = run("hash-object", "-w", "--stdin", inp=text)
    run("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
    return run("commit-tree", run("write-tree"), "-p", parent, "-m", "e")


def test_plan_docs_no_files(env):
    st, eng, ids, who, data = env
    sub(eng, ids["chris"])
    assert runviews.plan_docs(st, data, who["chris"], "login_fix") == []


def seed_children(st, t):
    st.exec("INSERT INTO events(task,kind,data,at) VALUES(?,?,?,?)", (t.id, "status", "{}", "x"))
    st.exec("INSERT INTO task_files(task_id,state,pushed,bundle,plans,updated) VALUES(?,?,0,'','[]','x')", (t.id, "ready"))
    st.exec("INSERT INTO run_metrics(task,workspace,owner,outcome) VALUES(?,?,?,?)", (t.id, WS, t.owner, "done"))


def test_delete_finished_keeps_metrics(env):
    st, eng, ids, who, _ = env
    t = sub(eng, ids["chris"])
    other = eng.submit(WS, REPO, "p", "claude", "main", owner=ids["pat"], name="pats")
    seed_children(st, t)
    seed_children(st, other)
    runs.share(st, who["chris"], "login_fix", "pat", "view")
    setstatus(st, t, "done")
    runviews.delete_run(st, who["chris"], "login_fix")
    q = lambda sql, *p: st.query(sql, p)[0]["n"]
    assert q("SELECT COUNT(*) n FROM tasks WHERE id=?", t.id) == 0
    assert q("SELECT COUNT(*) n FROM events WHERE task=? AND kind='status'", t.id) == 0
    assert q("SELECT COUNT(*) n FROM task_files WHERE task_id=?", t.id) == 0
    assert q("SELECT COUNT(*) n FROM run_shares") == 0
    assert q("SELECT COUNT(*) n FROM run_metrics WHERE task=?", t.id) == 1
    # the other run is untouched
    assert q("SELECT COUNT(*) n FROM tasks WHERE id=?", other.id) == 1
    assert q("SELECT COUNT(*) n FROM task_files WHERE task_id=?", other.id) == 1


@pytest.mark.parametrize("status", ["queued", "running", "waiting"])
def test_delete_live_conflicts(env, status):
    st, eng, ids, who, _ = env
    t = sub(eng, ids["chris"])
    setstatus(st, t, status)
    with pytest.raises(runviews.Conflict, match="run is still live"):
        runviews.delete_run(st, who["chris"], "login_fix")
    assert st.query("SELECT 1 FROM tasks WHERE id=?", (t.id,))


def test_delete_needs_owner_or_admin(env):
    st, eng, ids, who, _ = env
    t = sub(eng, ids["chris"])
    setstatus(st, t, "failed")
    runs.share(st, who["chris"], "login_fix", "pat", "edit")
    for p in ("pat", "sam"):
        with pytest.raises(NotFound):
            runviews.delete_run(st, who[p], "chris/login_fix")
    assert st.query("SELECT 1 FROM tasks WHERE id=?", (t.id,))
    runviews.delete_run(st, who["root"], "chris/login_fix")
    assert not st.query("SELECT 1 FROM tasks WHERE id=?", (t.id,))
    with pytest.raises(NotFound):
        runviews.delete_run(st, who["root"], "chris/login_fix")


BASE_PLANS = {"docs/plans/2026-12-10-old.md": "# old", "docs/plans/2026-12-14-mid.md": "# mid",
              "docs/plans/2026-12-15-other.md": "# other",
              "docs/plans/2026-12-16-defect-dashboard.feature.md": f"# Feature {KEY}",
              "docs/plans/2026-12-16-defect-dashboard.spec.md": "# Spec", "docs/plans/notes.md": "# undated",
              "docs/plans/sub/2026-12-17-nested.md": "# nested", "src/a.py": "x"}


def _waiting_on_plan(env, plan_text, prompt="Build the defect dashboard"):
    """A run whose plan docs were committed to its base; its gate commit adds no plan doc."""
    st, eng, ids, who, data = env
    t = sub(eng, ids["chris"], prompt=prompt)
    base = _bare_commit(data, t, BASE_PLANS)
    cache = repocache.cache_for(data, t.ws, t.repo)
    subprocess.run(["git", "-C", cache.path, "update-ref", files.artifact_base_ref(t.id), base], check=True)
    gate = _edit_commit(data, t, base, "src/a.py", "y")
    filestore.set_gate_sha(st, t.id, gate, [])
    setstatus(st, t, "waiting", waiting_on="plan", plan=plan_text)
    return t


def test_plan_docs_from_base_mentioned(env):
    st, eng, ids, who, data = env
    _waiting_on_plan(env, "Plan ready: see docs/plans/2026-12-16-defect-dashboard.feature.md and "
                          "2026-12-16-defect-dashboard.spec.md. Reply approve to start")
    docs = runviews.plan_docs(st, data, who["chris"], "login_fix")
    assert [d["path"] for d in docs] == ["docs/plans/2026-12-16-defect-dashboard.feature.md",
                                         "docs/plans/2026-12-16-defect-dashboard.spec.md"]
    assert KEY not in docs[0]["markdown"] and docs[0]["markdown"].startswith("# Feature")
    assert set(docs[0]) == {"path", "markdown", "kind"} and docs[0]["kind"] == "feature"


def test_plan_docs_from_base_prompt_mention(env):
    st, eng, ids, who, data = env
    _waiting_on_plan(env, "Plan ready. Reply approve to start",
                     prompt="Build docs/plans/2026-12-14-mid.md")
    assert [d["path"] for d in runviews.plan_docs(st, data, who["chris"], "login_fix")] == [
        "docs/plans/2026-12-14-mid.md"]


def test_plan_docs_from_base_newest_fallback(env):
    st, eng, ids, who, data = env
    _waiting_on_plan(env, "Plan ready. Reply approve to start")
    paths = [d["path"] for d in runviews.plan_docs(st, data, who["chris"], "login_fix")]
    assert paths == ["docs/plans/2026-12-16-defect-dashboard.feature.md",
                     "docs/plans/2026-12-16-defect-dashboard.spec.md", "docs/plans/2026-12-15-other.md"]


def test_plan_docs_base_only_while_waiting_on_plan(env):
    st, eng, ids, who, data = env
    t = _waiting_on_plan(env, "see docs/plans/2026-12-14-mid.md")
    setstatus(st, t, "waiting", waiting_on="question")
    assert runviews.plan_docs(st, data, who["chris"], "login_fix") == []


def test_delete_holds_the_write_lock_against_a_reopen_elsewhere(env, monkeypatch):
    """A reopen in another server process, landing while delete_run drops the artifacts, must not
    commit: the run would be reopened without its refs and bundles."""
    import sqlite3
    st, eng, ids, who, tmp = env
    t = sub(eng, ids["chris"])
    setstatus(st, t, "done")
    other = Store(st.path, migrate=False)
    other._db.execute("PRAGMA busy_timeout=200")
    real, seen = runviews._drop_run_artifacts_locked, []

    def reopen_elsewhere(*a, **k):
        try:
            Engine(other).reopen(t.id, ids["chris"], "again")
            seen.append("reopened")
        except sqlite3.OperationalError:
            seen.append("blocked")
        return real(*a, **k)

    monkeypatch.setattr(runviews, "_drop_run_artifacts_locked", reopen_elsewhere)
    runviews.delete_run(st, who["chris"], "login_fix")
    assert seen == ["blocked"]
    assert not st.query("SELECT 1 FROM tasks WHERE id=?", (t.id,))


def test_a_notice_on_a_finished_run_shows_in_its_detail_only(env):
    st, eng, ids, who, _ = env
    t = sub(eng, ids["chris"])
    setstatus(st, t, "done")
    before = runviews.view_run(st, who["chris"], "login_fix")
    eng.add_live_event(t.id, "notice", {"text": "The pull request was merged. No longer watching it."})
    after = runviews.view_run(st, who["chris"], "login_fix")
    assert after["last_event"] == eng.events(t.id)[-1]["id"] > before["last_event"]
    assert {**after, "last_event": 0} == {**before, "last_event": 0}  # `updated`, the lists' order, stays
