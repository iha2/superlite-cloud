import os
import subprocess

import pytest
from test_worker import GIT_ENV, branches, env, git, submit  # noqa: F401  (env is a fixture)

from slcloud import files, filestore, repocache, worker

PLAN = "docs/plans/2026-11-24-login-fix.review.md"
BRANCH = "superlite/sessions/login-fix"


@pytest.fixture
def penv(env):
    claude = env.tmp / "bin" / "claude"
    src = claude.read_text().replace(
        'open("out.txt", "a")',
        'os.makedirs("docs/plans", exist_ok=True); open("' + PLAN + '", "w").write("# plan\\n"); '
        'open("out.txt", "a")')
    claude.write_text(src)
    return env


def gated(env, name="login_fix"):
    t = submit(env, "plan the login fix", name=name)
    r = worker.run_task(t, env.deps)
    assert r.status == "waiting", r.error
    return t


def cache_of(env, t):
    return repocache.cache_for(env.deps.settings.data_dir, t.ws, t.repo)


def origin_show(env, spec):
    return subprocess.run(["git", "-C", env.origin, "show", spec], capture_output=True,
                          text=True).stdout


def test_gate_commits_and_records_plans(penv):
    t = gated(penv)
    row = filestore.get(penv.store, t.id)
    assert row["state"] == "gated" and row["plans"] == [PLAN]
    cache = cache_of(penv, t)
    assert subprocess.run(["git", "-C", cache.path, "rev-parse", files.gate_ref(t.id)],
                          capture_output=True, text=True).stdout.strip() == row["sha"]
    assert PLAN in files.list_files(cache, row["sha"])
    evs = penv.eng.events(t.id)
    plan_i = max(i for i, e in enumerate(evs) if e["kind"] == "plan")
    assert evs[plan_i]["data"] == {"plans": [PLAN]}
    assert plan_i == len(evs) - 2 and evs[-1]["data"]["to"] == "waiting"


def test_gate_no_host_git_in_run_dir(penv, monkeypatch):
    real = subprocess.run
    seen = []

    def spy(argv, *a, **kw):
        if argv and argv[0] == "git":
            seen.append(kw.get("cwd"))
        return real(argv, *a, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    t = gated(penv)
    assert seen and os.path.join(penv.deps.settings.work_dir, t.id) not in seen


def test_publish_pushes_branch(penv):
    t = gated(penv)
    sha = filestore.get(penv.store, t.id)["sha"]
    filestore.request_publish(penv.store, t.id)
    assert worker.publish_pending(penv.deps) is True
    row = filestore.get(penv.store, t.id)
    assert row["state"] == "ready" and row["pushed"] is True and row["branch"] == BRANCH
    assert BRANCH in branches(penv.origin)
    assert origin_show(penv, f"{BRANCH}:out.txt")
    ev = [e for e in penv.eng.events(t.id) if e["kind"] == "published"][-1]
    assert ev["data"] == {"branch": BRANCH, "sha": sha, "pushed": True}
    assert worker.publish_pending(penv.deps) is False


def test_publish_bundle_fallback(penv):
    t = gated(penv)
    git("branch", BRANCH, "main", cwd=penv.origin)  # origin already holds the branch
    filestore.request_publish(penv.store, t.id)
    assert worker.publish_pending(penv.deps) is True
    row = filestore.get(penv.store, t.id)
    want = os.path.join(penv.deps.settings.data_dir, "bundles", f"{t.id}.gate.bundle")
    assert row["pushed"] is False and row["bundle"] == want and os.path.isfile(want)


def test_publish_before_claim(penv):
    t = gated(penv)
    penv.eng.submit("w1", penv.remote, "other", "claude", "main", owner=penv.chris)
    filestore.request_publish(penv.store, t.id)
    assert worker.loop_once(penv.deps) is True
    assert filestore.get(penv.store, t.id)["state"] == "ready"
    rows = penv.store.query("SELECT status FROM tasks WHERE id!=?", (t.id,))
    assert [r["status"] for r in rows] == ["queued"]


def _edit(penv, t):
    cache = cache_of(penv, t)
    gate = filestore.get(penv.store, t.id)["sha"]
    sha, edited = files.write_file(cache, t.id, gate, "README.md", "edited text\n")
    filestore.set_edits(penv.store, t.id, sha, edited)
    return edited


def test_resume_fast_forwards_edits(penv):
    t = gated(penv)
    edited = _edit(penv, t)
    assert edited == ["README.md"]
    penv.eng.respond("w1", t.id, "approve")
    r = worker.run_task(penv.eng.claim(), penv.deps)
    assert r.status == "done", r.error
    assert origin_show(penv, f"{r.result['branch']}:README.md") == "edited text\n"
    out = origin_show(penv, f"{r.result['branch']}:out.txt")
    assert worker.answer_for("approve", edited) in out
    final = filestore.get(penv.store, t.id)  # the gate row is gone; the handed-back commit replaces it
    assert final["sha"] == r.result["sha"] and final["edits"] is None
    cache = cache_of(penv, t)
    p = subprocess.run(["git", "-C", cache.path, "rev-parse", "-q", "--verify",
                        files.edits_ref(t.id)], capture_output=True)
    assert p.returncode != 0


def test_resume_without_edits_unchanged(penv):
    t = gated(penv)
    penv.eng.respond("w1", t.id, "approve")
    r = worker.run_task(penv.eng.claim(), penv.deps)
    assert r.status == "done", r.error
    out = origin_show(penv, f"{r.result['branch']}:out.txt")
    assert out.splitlines()[-1] == "approve"
    final = filestore.get(penv.store, t.id)
    assert final["sha"] == r.result["sha"] and final["edits"] is None


def test_handback_after_publish_keeps_name(penv):
    t = gated(penv)
    filestore.request_publish(penv.store, t.id)
    assert worker.publish_pending(penv.deps)
    penv.eng.respond("w1", t.id, "approve")
    r = worker.run_task(penv.eng.claim(), penv.deps)
    assert r.status == "done", r.error
    assert r.result["branch"] == BRANCH and r.result["pushed"] is True
    assert "superlite/sessions/login-fix-2" not in branches(penv.origin)


def test_answer_for():
    assert worker.answer_for("approve", []) == "approve"
    assert worker.answer_for("approve", ["README.md", "docs/plans/x.review.md"]) == (
        "approve\n\nBefore approving, the user edited these files on the branch: "
        "README.md, docs/plans/x.review.md. Reread them before you build.")


def test_second_gate_after_publish_keeps_name(penv):
    t = gated(penv)
    filestore.request_publish(penv.store, t.id)
    assert worker.publish_pending(penv.deps)
    penv.eng.respond("w1", t.id, "plan more")
    r = worker.run_task(penv.eng.claim(), penv.deps)
    assert r.status == "waiting", r.error
    filestore.request_publish(penv.store, t.id)
    assert worker.publish_pending(penv.deps)
    assert filestore.get(penv.store, t.id)["pushed"] is True
    penv.eng.respond("w1", t.id, "approve")
    r = worker.run_task(penv.eng.claim(), penv.deps)
    assert r.status == "done", r.error
    assert r.result["branch"] == BRANCH and r.result["pushed"] is True
    assert "superlite/sessions/login-fix-2" not in branches(penv.origin)


def _sha_of(cache, ref):
    p = subprocess.run(["git", "-C", cache.path, "rev-parse", "-q", "--verify", ref],
                       capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else ""


def test_resume_merges_recorded_edits_sha(penv):
    t = gated(penv)
    cache = cache_of(penv, t)
    gate = filestore.get(penv.store, t.id)["sha"]
    s1, c1 = files.write_file(cache, t.id, gate, "README.md", "first\n")
    filestore.set_edits(penv.store, t.id, s1, c1)
    files.write_file(cache, t.id, gate, "README.md", "stray second\n")  # ref ahead of the row
    penv.eng.respond("w1", t.id, "approve")
    r = worker.run_task(penv.eng.claim(), penv.deps)
    assert r.status == "done", r.error
    assert origin_show(penv, f"{r.result['branch']}:README.md") == "first\n"


def test_publish_skips_cancelled_run(penv):
    t = gated(penv)
    _edit(penv, t)
    filestore.request_publish(penv.store, t.id)
    penv.eng.transition(t.id, "cancelled")
    assert worker.publish_pending(penv.deps) is False
    assert BRANCH not in branches(penv.origin)
    assert not [e for e in penv.eng.events(t.id) if e["kind"] == "published"]
    assert filestore.get(penv.store, t.id) is None
    assert not _sha_of(cache_of(penv, t), files.edits_ref(t.id))


def test_publish_skips_approved_run_keeps_edits(penv):
    t = gated(penv)
    _edit(penv, t)
    filestore.request_publish(penv.store, t.id)
    penv.eng.respond("w1", t.id, "approve")
    assert worker.publish_pending(penv.deps) is False
    assert BRANCH not in branches(penv.origin)
    assert filestore.pending(penv.store) == []
    row = filestore.get(penv.store, t.id)
    assert row["state"] == "gated" and row["edits"]["files"] == ["README.md"]
    r = worker.run_task(penv.eng.claim(), penv.deps)
    assert r.status == "done", r.error
    assert origin_show(penv, f"{r.result['branch']}:README.md") == "edited text\n"


def test_publish_requires_waiting_inside_lock(penv, monkeypatch):
    t = gated(penv)
    filestore.request_publish(penv.store, t.id)
    real = worker.filestore.require_waiting

    def approve_then_check(store, tid):
        penv.eng.respond("w1", tid, "approve")  # approve lands just before the locked section
        return real(store, tid)
    monkeypatch.setattr(worker.filestore, "require_waiting", approve_then_check)
    assert worker.publish_pending(penv.deps) is False
    assert BRANCH not in branches(penv.origin)
    assert filestore.get(penv.store, t.id)["state"] != "ready"


@pytest.mark.parametrize("inside_lock", [False, True])
def test_publish_skips_question_wait(penv, monkeypatch, inside_lock):
    t = gated(penv)
    filestore.request_publish(penv.store, t.id)

    def ask():
        penv.eng.respond("w1", t.id, "answer")
        penv.eng.transition(t.id, "running")
        penv.eng.transition(t.id, "waiting", waiting_on="question")

    if inside_lock:
        real = worker.filestore.require_waiting

        def ask_then_check(store, tid):
            ask()
            return real(store, tid)
        monkeypatch.setattr(worker.filestore, "require_waiting", ask_then_check)
    else:
        ask()
    assert worker.publish_pending(penv.deps) is False
    assert BRANCH not in branches(penv.origin)
    assert filestore.get(penv.store, t.id)["state"] != "ready"
    assert not [e for e in penv.eng.events(t.id) if e["kind"] == "published"]


def test_fresh_path_drops_stale_edits_and_refs(penv):
    t = gated(penv)
    _edit(penv, t)
    cache = cache_of(penv, t)
    penv.eng.respond("w1", t.id, "approve")
    import shutil
    shutil.rmtree(os.path.join(penv.deps.settings.work_dir, t.id))  # checkout is gone
    r = worker.run_task(penv.eng.claim(), penv.deps)
    assert r.status in ("done", "waiting"), r.error  # the fake agent re-plans from the prompt
    row = filestore.get(penv.store, t.id)
    assert row is None or row["edits"] is None
    assert not _sha_of(cache, files.edits_ref(t.id))
    notes = [e["data"]["text"] for e in penv.eng.events(t.id) if e["kind"] == "notice"]
    assert any("not applied" in n for n in notes)


def test_marker_survives_row_not_pushed(penv, monkeypatch):
    t = gated(penv)
    cache = cache_of(penv, t)
    sha = filestore.get(penv.store, t.id)["sha"]
    subprocess.run(["git", "-C", cache.path, "update-ref", worker._pub_ref(t.id), sha], check=True)
    filestore.set_gate(penv.store, t.id, BRANCH, sha, False, [PLAN])  # row says not pushed
    seen = {}
    real = worker.gitops.safe_hand_back

    def spy(*a, **kw):
        seen["owned"] = a[4]
        return real(*a, **kw)
    monkeypatch.setattr(worker.gitops, "safe_hand_back", spy)
    penv.eng.respond("w1", t.id, "approve")
    r = worker.run_task(penv.eng.claim(), penv.deps)
    assert r.status == "done", r.error
    assert seen["owned"] == {t.name}


@pytest.mark.parametrize("why", ["resumed", "bad-repo"])
def test_a_request_for_a_newer_gate_is_not_marked_gated(penv, monkeypatch, why):
    """publish_pending judges a request it cannot serve; before it takes it off the list the run pauses
    at a new gate and a client asks to publish that one."""
    t = gated(penv)
    filestore.request_publish(penv.store, t.id)
    set_status = lambda s, w: penv.store.exec(  # noqa: E731
        "UPDATE tasks SET status=?, waiting_on=? WHERE id=?", (s, w, t.id))
    if why == "resumed":
        set_status("running", None)
    else:
        penv.store.exec("UPDATE tasks SET repo='not a repo' WHERE id=?", (t.id,))
    real, raced = filestore.mark_gated, []

    def mark_gated(*a, **kw):
        if not raced:
            raced.append(True)
            filestore.clear(penv.store, t.id)
            filestore.set_gate_sha(penv.store, t.id, "f" * 40, [PLAN])
            set_status("waiting", "plan")
            assert filestore.request_publish(penv.store, t.id) == "pending"
        return real(*a, **kw)

    monkeypatch.setattr(filestore, "mark_gated", mark_gated)
    worker.publish_pending(penv.deps)
    assert raced and filestore.get(penv.store, t.id)["state"] == "pending"
    assert not [e for e in penv.eng.events(t.id) if e["kind"] == "notice" and "published" in str(e["data"])]


def test_a_stale_request_is_still_marked_gated(penv):
    t = gated(penv)
    filestore.request_publish(penv.store, t.id)
    penv.store.exec("UPDATE tasks SET status='running', waiting_on=NULL WHERE id=?", (t.id,))
    assert worker.publish_pending(penv.deps) is False
    assert filestore.get(penv.store, t.id)["state"] == "gated"
