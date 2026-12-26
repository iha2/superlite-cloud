"""A run whose agent merges newer base commits into its branch lists only its own plans."""
import os
import subprocess
from types import SimpleNamespace

import pytest
from test_worker import env, git  # noqa: F401  (env is a fixture)
from test_worker_files import PLAN, cache_of, gated, penv  # noqa: F401

from slcloud import files, filestore, runviews, worker
from slcloud.auth import Principal

OTHER = "docs/plans/2026-12-23-other.feature.md"


def _push_upstream(env, path=OTHER, text="# other\n"):
    """Another run's work lands on origin's main."""
    seed = env.tmp / "seed"
    f = seed / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    git("add", "-A", cwd=seed)
    git("commit", "-q", "-m", f"upstream {path}", cwd=seed)
    git("push", "-q", env.origin, "main", cwd=seed)


def _merge_main(env, task):
    """What the agent does in its checkout; the server's cache is not refreshed by it."""
    run_dir = os.path.join(env.deps.settings.work_dir, task.id)
    git("fetch", "-q", env.origin, "main", cwd=run_dir)
    git("merge", "-q", "--no-edit", "FETCH_HEAD", cwd=run_dir)


def _paths(env, task):
    who = Principal("w1", "member", env.chris, "chris")
    return [d["path"] for d in runviews.plan_docs(env.store, env.deps.settings.data_dir, who, task.id)]


def _step(env, task, answer, status):
    env.eng.respond("w1", task.id, answer)
    out = worker.run_task(env.eng.claim(), env.deps)
    assert out.status == status, out.error
    return out


@pytest.fixture
def merged(penv):  # noqa: F811
    """A run waiting at its gate, whose branch holds newer main and that main's plan."""
    task = gated(penv)
    _push_upstream(penv)
    _merge_main(penv, task)
    _step(penv, task, "plan more", "waiting")
    cache = cache_of(penv, task)
    assert OTHER in files.list_files(cache, filestore.get(penv.store, task.id)["sha"])
    return penv, task, cache


def test_gate_final_and_listing_skip_plans_merged_from_base(merged):
    env, task, cache = merged  # noqa: F811
    assert filestore.get(env.store, task.id)["plans"] == [PLAN]
    assert [e for e in env.eng.events(task.id) if e["kind"] == "plan"][-1]["data"] == {"plans": [PLAN]}
    assert _paths(env, task) == [PLAN]

    done = _step(env, task, "approve", "done")
    assert filestore.get(env.store, task.id)["plans"] == [PLAN]
    assert _paths(env, task) == [PLAN]
    filestore.clear(env.store, task.id)  # no row: discovered from the handed-back commit
    assert runviews._plans_of(cache, done, done.result["sha"]) == [PLAN]
    assert _paths(env, task) == [PLAN]


def test_rows_recorded_with_the_base_plans_are_filtered_when_read(merged):
    env, task, _ = merged  # noqa: F811
    sha = filestore.get(env.store, task.id)["sha"]
    filestore.set_gate_sha(env.store, task.id, sha, [OTHER, PLAN])
    assert _paths(env, task) == [PLAN]


def test_a_base_plan_the_run_changed_is_its_own(merged):
    env, task, _ = merged  # noqa: F811
    with open(os.path.join(env.deps.settings.work_dir, task.id, OTHER), "a") as f:
        f.write("changed by the run\n")
    _step(env, task, "plan again", "waiting")
    assert _paths(env, task) == [PLAN, OTHER]


@pytest.mark.parametrize("how", ["merge", "squash", "fast-forward"])
def test_own_plans_stay_after_the_pr_is_merged(merged, how):
    env, task, cache = merged  # noqa: F811
    done = _step(env, task, "approve", "done")
    sha = done.result["sha"]
    _merge_pr(env, cache, sha, how)
    with cache.lock():
        cache.fetch()
    assert _paths(env, task) == [PLAN]
    assert runviews._plans_of(cache, done, sha) == [PLAN]


def _merge_pr(env, cache, sha, how):
    """The run's pull request lands on origin's main."""
    seed = env.tmp / "seed"
    if how == "merge":
        _push_upstream(env, "later.txt")
    git("fetch", "-q", cache.path, sha, cwd=seed)
    git("merge", "-q", *{"merge": ["--no-edit"], "squash": ["--squash"], "fast-forward": ["--ff-only"]}[how],
        "FETCH_HEAD", cwd=seed)
    if how == "squash":
        git("commit", "-q", "-m", "squashed", cwd=seed)
    git("push", "-q", env.origin, "main", cwd=seed)


@pytest.mark.parametrize("how", ["merge", "squash", "fast-forward"])
def test_own_plans_stay_when_the_merged_pr_comes_back_with_main(merged, how):
    env, task, cache = merged  # noqa: F811
    _merge_pr(env, cache, filestore.get(env.store, task.id)["sha"], how)
    _push_upstream(env, "docs/plans/2026-12-24-third.md")
    _merge_main(env, task)
    _step(env, task, "plan more", "waiting")
    assert filestore.get(env.store, task.id)["plans"] == [PLAN]
    assert _paths(env, task) == [PLAN]
    done = _step(env, task, "approve", "done")
    assert _paths(env, task) == [PLAN]
    assert runviews._plans_of(cache, done, done.result["sha"]) == [PLAN]


def _gate_plans(cache, task, sha, fresh=True):
    """What a gate at `sha` records; not fresh: origin could not be reached."""
    with cache.lock():
        if fresh:
            cache.fetch()
        plans = files.own_plans(cache, task.id, task.base, sha, record=True, fresh=fresh)
        files._git(cache, ["update-ref", files.artifact_ref(task.id, sha), sha])
    return plans


@pytest.mark.parametrize("fresh", [True, False])
def test_a_gate_on_a_commit_of_the_base_claims_nothing(penv, fresh):  # noqa: F811
    """The agent fast-forwards to main, stops there, and merges main again later."""
    task = gated(penv)
    cache = cache_of(penv, task)
    seed = penv.tmp / "seed"
    head = lambda: files._git(cache, ["rev-parse", "main"]).stdout.strip()  # noqa: E731
    _push_upstream(penv)
    with cache.lock():
        cache.fetch()
    assert _gate_plans(cache, task, head(), fresh) == []
    git("checkout", "-q", "-b", "work", cwd=seed)
    (seed / "mine.txt").write_text("x")
    git("add", "-A", cwd=seed)
    git("commit", "-q", "-m", "mine", cwd=seed)
    git("checkout", "-q", "main", cwd=seed)
    _push_upstream(penv, "docs/plans/2026-12-24-third.md")
    git("checkout", "-q", "work", cwd=seed)
    git("merge", "-q", "--no-edit", "main", cwd=seed)
    git("push", "-q", penv.origin, "work", cwd=seed)
    with cache.lock():
        cache.fetch()
    assert _gate_plans(cache, task, cache.tip("work")) == []


def test_a_base_plan_put_back_to_its_clone_time_text_is_the_runs_change(env):  # noqa: F811
    old = "docs/plans/2026-12-01-old.md"
    _push_upstream(env, old, "# first\n")
    task = gated(env)
    _push_upstream(env, old, "# second\n")
    _merge_main(env, task)
    with open(os.path.join(env.deps.settings.work_dir, task.id, old), "w") as f:
        f.write("# first\n")
    _step(env, task, "plan more", "waiting")
    assert filestore.get(env.store, task.id)["plans"] == [old]
    assert _paths(env, task) == [old]


def test_gate_is_recorded_when_origin_cannot_be_reached(penv, monkeypatch):  # noqa: F811
    task = gated(penv)

    def down(self):
        raise RuntimeError("origin unreachable")

    monkeypatch.setattr(worker.repocache.RepoCache, "fetch", down)
    _step(penv, task, "plan more", "waiting")
    assert filestore.get(penv.store, task.id)["plans"] == [PLAN]


def test_a_base_plan_edit_the_run_took_back_is_not_its_own(merged):
    env, task, _ = merged  # noqa: F811
    path = os.path.join(env.deps.settings.work_dir, task.id, OTHER)
    for text, plans in (("# mine\n", [PLAN, OTHER]), ("# other\n", [PLAN])):
        with open(path, "w") as f:
            f.write(text)
        _step(env, task, "plan again", "waiting")
        assert filestore.get(env.store, task.id)["plans"] == plans
        assert _paths(env, task) == plans


def test_plans_of_main_are_not_the_runs_when_its_base_is_another_branch(penv):  # noqa: F811
    seed = penv.tmp / "seed"
    git("checkout", "-q", "-b", "feature", cwd=seed)
    _push_upstream(penv, "docs/plans/2026-12-02-feature.md")
    git("push", "-q", penv.origin, "feature", cwd=seed)
    task = penv.eng.submit("w1", penv.remote, "plan the login fix", "claude", "feature", owner=penv.chris,
                           name="login_fix")
    first = worker.run_task(penv.eng.claim(), penv.deps)
    assert first.status == "waiting", first.error
    git("checkout", "-q", "main", cwd=seed)
    _push_upstream(penv)
    _merge_main(penv, task)
    _step(penv, task, "plan more", "waiting")
    assert filestore.get(penv.store, task.id)["plans"] == [PLAN]
    assert _paths(penv, task) == [PLAN]


@pytest.mark.parametrize("newer", ["main", "feature"])
def test_a_plan_put_back_to_the_text_of_an_older_branch_is_the_runs_change(penv, newer):  # noqa: F811
    """`newer` took in the other branch and changed its plan; the run merges it and restores the old text."""
    seed, old, older = penv.tmp / "seed", "docs/plans/2026-12-01-old.md", "feature" if newer == "main" else "main"
    git("branch", "feature", cwd=seed)
    git("checkout", "-q", older, cwd=seed)
    if newer == "main":
        _push_upstream(penv, old, "# first\n")  # on the run's base before it starts
    git("push", "-q", penv.origin, "feature", cwd=seed)
    task = penv.eng.submit("w1", penv.remote, "plan the login fix", "claude", "feature", owner=penv.chris,
                           name="login_fix")
    first = worker.run_task(penv.eng.claim(), penv.deps)
    assert first.status == "waiting", first.error
    if newer == "feature":
        _push_upstream(penv, old, "# first\n")
    git("checkout", "-q", newer, cwd=seed)
    git("merge", "-q", "--no-ff", "--no-edit", older, cwd=seed)
    _push_upstream(penv, old, "# second\n")
    git("push", "-q", penv.origin, newer, cwd=seed)
    run_dir = os.path.join(penv.deps.settings.work_dir, task.id)
    git("fetch", "-q", penv.origin, newer, cwd=run_dir)
    git("merge", "-q", "--no-edit", "FETCH_HEAD", cwd=run_dir)
    with open(os.path.join(run_dir, old), "w") as f:
        f.write("# first\n")
    _step(penv, task, "plan more", "waiting")
    assert filestore.get(penv.store, task.id)["plans"] == [PLAN, old]
    assert _paths(penv, task) == [PLAN, old]


def test_a_hand_back_that_could_not_fetch_saves_no_base(penv, monkeypatch):  # noqa: F811
    task = gated(penv)
    _push_upstream(penv)
    _merge_main(penv, task)
    cache = cache_of(penv, task)

    def down(self):
        raise RuntimeError("origin unreachable")

    with monkeypatch.context() as m:
        m.setattr(worker.repocache.RepoCache, "fetch", down)  # the push still works
        done = _step(penv, task, "approve", "done")
    assert done.result["pushed"] is True
    with cache.lock():
        cache.fetch()
    assert _paths(penv, task) == [PLAN]


def test_a_timeout_before_the_history_walk_keeps_the_recorded_plans(penv, monkeypatch):  # noqa: F811
    task = gated(penv)
    real = files._git

    def slow(cache, args, **kw):
        if args[0] == "merge-base":
            raise subprocess.TimeoutExpired("git", 120)
        return real(cache, args, **kw)

    monkeypatch.setattr(files, "_git", slow)
    assert _paths(penv, task) == [PLAN]


def _mark_reopened(env, task):
    env.store.exec("INSERT INTO events(task,kind,data,at) VALUES(?,'reopened','{}','x')", (task.id,))


def _forget_saved(cache, task):
    """Leave the refs as a version before this rule left them."""
    refs = files._git(cache, ["for-each-ref", "--format=%(refname)", f"refs/artifacts/{task.id}/"]).stdout.split()
    for ref in refs:
        if ref != files.artifact_base_ref(task.id):
            cache.drop_ref(ref)


@pytest.mark.parametrize("known,plans", [
    ("final", [PLAN]),  # finished once before this rule
    ("pushed", [PLAN]),  # finished twice before it: the final ref holds the second commit only
    (None, [])])  # limit: merged and brought back before the run recorded it
def test_a_run_finished_earlier_keeps_its_plans_when_reopened_after_its_pr(penv, monkeypatch, known, plans):  # noqa: F811
    from test_worker import submit
    task = submit(penv, "build the login fix")
    done = worker.run_task(task, penv.deps)
    assert done.status == "done", done.error
    cache, sha, seed = cache_of(penv, task), done.result["sha"], penv.tmp / "seed"
    _forget_saved(cache, task)
    if known != "final":
        cache.drop_ref(files.final_ref(task.id))
    if known != "pushed":
        worker._drop_pushed(penv.deps, task.id)
    _merge_pr(penv, cache, sha, "squash")
    git("checkout", "-q", "-b", "again", sha, cwd=seed)  # reopened: the agent merges main and goes on
    git("merge", "-q", "--no-edit", "main", cwd=seed)
    git("commit", "-q", "--allow-empty", "-m", "more", cwd=seed)
    git("push", "-q", penv.origin, "again", cwd=seed)
    with cache.lock():
        cache.fetch()
    monkeypatch.setattr(worker, "_current", lambda *a: True)
    again = SimpleNamespace(sha=cache.tip("again"), branch="again", pushed=True, bundle="")
    worker._keep_final(done, penv.deps, cache, again, {"fetched": True})
    assert files._ref_sha(cache, files.final_ref(task.id)) == again.sha
    pushed = files.pushed_commits(penv.deps.settings.data_dir, task.id)
    assert runviews._plans_of(cache, done, again.sha, pushed) == plans
    if known == "pushed":
        _forget_saved(cache, task)
    filestore.set_gate_sha(penv.store, task.id, again.sha, [PLAN])
    _mark_reopened(penv, task)
    assert _paths(penv, task) == [PLAN]  # a row that filtering would empty is kept


def test_a_run_reopened_without_changes_keeps_its_plans_after_a_fast_forward_merge(penv, monkeypatch):  # noqa: F811
    from test_worker import submit
    done = worker.run_task(submit(penv, "build the login fix"), penv.deps)
    assert done.status == "done", done.error
    cache, sha = cache_of(penv, done), done.result["sha"]
    _forget_saved(cache, done)
    worker._drop_pushed(penv.deps, done.id)
    _merge_pr(penv, cache, sha, "fast-forward")
    with cache.lock():
        cache.fetch()
    monkeypatch.setattr(worker, "_current", lambda *a: True)
    again = SimpleNamespace(sha=sha, branch="again", pushed=True, bundle="")
    worker._keep_final(done, penv.deps, cache, again, {"fetched": True})
    assert runviews._plans_of(cache, done, sha) == [PLAN]
    assert _paths(penv, done) == [PLAN]


@pytest.mark.parametrize("error", [OSError("disk"), subprocess.TimeoutExpired("git", 120)])
@pytest.mark.parametrize("step", ["rev-parse", "update-ref"])
def test_failing_to_keep_the_earlier_final_still_records_the_new_one(penv, monkeypatch, step, error):  # noqa: F811
    task = gated(penv)
    cache, sha = cache_of(penv, task), filestore.get(penv.store, task.id)["sha"]
    cache_ref = files.final_ref(task.id)
    files._git(cache, ["update-ref", cache_ref, files.artifact_base_ref(task.id)])
    old = files._ref_sha(cache, cache_ref)
    real = files._git

    def broken(cache, args, **kw):
        if args[0] == step and args[-1] in (cache_ref, old):
            raise error
        return real(cache, args, **kw)

    monkeypatch.setattr(files, "_git", broken)
    box = {}
    monkeypatch.setattr(worker, "_current", lambda *a: True)
    hb = SimpleNamespace(sha=sha, branch="b", pushed=True, bundle="")
    worker._keep_final(task, penv.deps, cache, hb, box)
    monkeypatch.undo()
    assert files._ref_sha(cache, cache_ref) == sha
    assert box["changed"] > 0  # it went on to the plans and the row


def test_a_commit_the_worker_pushed_is_the_runs_after_a_fast_forward_merge(penv):  # noqa: F811
    """Known only from the worker's log of pushes when it is recorded again."""
    task = gated(penv)
    cache, sha = cache_of(penv, task), filestore.get(penv.store, task.id)["sha"]
    _forget_saved(cache, task)
    _merge_pr(penv, cache, sha, "fast-forward")
    with cache.lock():
        cache.fetch()
    assert files.own_plans(cache, task.id, task.base, sha, record=True, fresh=True, pushed=[sha]) == [PLAN]


@pytest.mark.parametrize("how", ["merge", "squash"])
def test_an_old_row_of_a_reopened_run_is_never_filtered_to_nothing(merged, how):
    """No pin, and its first commit forgotten: the run finished again after its pull request merged."""
    env, task, cache = merged  # noqa: F811
    sha, seed = filestore.get(env.store, task.id)["sha"], env.tmp / "seed"
    _forget_saved(cache, task)
    cache.drop_ref(files.artifact_base_ref(task.id))
    _merge_pr(env, cache, sha, how)
    git("checkout", "-q", "-b", "again", sha, cwd=seed)
    git("merge", "-q", "--no-ff", "--no-edit", "main", cwd=seed)
    git("push", "-q", env.origin, "again", cwd=seed)
    with cache.lock():
        cache.fetch()
    filestore.set_gate_sha(env.store, task.id, cache.tip("again"), [PLAN])
    worker._drop_pushed(env.deps, task.id)
    _mark_reopened(env, task)
    assert _paths(env, task) == [PLAN]


@pytest.mark.parametrize("pinned,again", [
    (True, None), (False, None), (True, "crashed"), (True, "reopened")])  # reopened: its first commit is logged
def test_an_old_row_of_a_run_that_wrote_no_plan_lists_none(env, pinned, again):  # noqa: F811
    task = gated(env)
    _push_upstream(env)
    _merge_main(env, task)
    _step(env, task, "plan more", "waiting")
    cache = cache_of(env, task)
    _forget_saved(cache, task)
    if not pinned:
        cache.drop_ref(files.artifact_base_ref(task.id))
    env.store.exec("UPDATE tasks SET waiting_on='question' WHERE id=?", (task.id,))  # no look at the base's plans
    if again:
        env.store.exec("UPDATE tasks SET reopens=1 WHERE id=?", (task.id,))  # counts crash recoveries too
    if again == "reopened":
        _mark_reopened(env, task)
        path = files.pushed_path(env.deps.settings.data_dir, task.id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(files._git(cache, ["rev-parse", files.gate_ref(task.id) + "~1"]).stdout.strip() + " b\n")
    filestore.set_gate_sha(env.store, task.id, filestore.get(env.store, task.id)["sha"], [OTHER])
    assert _paths(env, task) == []


@pytest.mark.parametrize("how,back,plans", [
    (None, False, [PLAN]), ("merge", False, [PLAN]), ("squash", False, [PLAN]),
    ("merge", True, [PLAN]), ("squash", True, [PLAN]),
    ("fast-forward", False, [OTHER, PLAN])])  # limit: the base's line holds the run's commits
def test_rows_of_runs_without_a_pinned_base_are_filtered(merged, how, back, plans):
    """Runs from before clone-time pins, also with their pull request merged and main merged back."""
    env, task, cache = merged  # noqa: F811
    sha, seed = filestore.get(env.store, task.id)["sha"], env.tmp / "seed"
    _forget_saved(cache, task)
    cache.drop_ref(files.artifact_base_ref(task.id))
    if how:
        _merge_pr(env, cache, sha, how)
    if back:
        files._git(cache, ["update-ref", files.artifact_ref(task.id, sha), sha])  # its earlier gate
        git("checkout", "-q", "-b", "again", sha, cwd=seed)
        git("merge", "-q", "--no-ff", "--no-edit", "main", cwd=seed)
        git("push", "-q", env.origin, "again", cwd=seed)
    with cache.lock():
        cache.fetch()
    sha = cache.tip("again") if back else sha
    filestore.set_gate_sha(env.store, task.id, sha, [OTHER, PLAN])
    assert _paths(env, task) == plans
    if how != "fast-forward":
        assert runviews._plans_of(cache, task, sha) == plans


def test_a_run_without_a_pin_whose_base_branch_is_gone_uses_the_default_branch(merged):
    env, task, cache = merged  # noqa: F811
    sha = filestore.get(env.store, task.id)["sha"]
    _forget_saved(cache, task)
    cache.drop_ref(files.artifact_base_ref(task.id))
    assert files.own_plans(cache, task.id, "deleted", sha, [OTHER, PLAN]) == [PLAN]


def test_limit_a_plan_pushed_straight_to_the_base_counts_as_the_bases(penv):  # noqa: F811
    task = gated(penv)
    run_dir = os.path.join(penv.deps.settings.work_dir, task.id)
    with open(os.path.join(run_dir, "docs/plans/2026-12-25-direct.md"), "w") as f:
        f.write("# direct\n")
    git("add", "-A", cwd=run_dir)
    git("commit", "-q", "-m", "direct", cwd=run_dir)
    git("push", "-q", penv.origin, "HEAD:main", cwd=run_dir)
    _step(penv, task, "plan more", "waiting")
    assert _paths(penv, task) == [PLAN]


def test_limit_an_old_row_stays_as_it_is_after_a_fast_forward_merge(merged):
    env, task, cache = merged  # noqa: F811
    sha = filestore.get(env.store, task.id)["sha"]
    _forget_saved(cache, task)
    filestore.set_gate_sha(env.store, task.id, sha, [OTHER, PLAN])
    _merge_pr(env, cache, sha, "fast-forward")
    with cache.lock():
        cache.fetch()
    assert _paths(env, task) == [OTHER, PLAN]


@pytest.mark.parametrize("error", [RuntimeError("git rev-list failed"), subprocess.TimeoutExpired("git", 120)])
def test_git_errors_lose_no_gate_final_or_request(penv, monkeypatch, error):  # noqa: F811
    task = gated(penv)
    real = files._git

    def broken(cache, args, **kw):
        if args[0] == "rev-list":
            raise error
        return real(cache, args, **kw)

    monkeypatch.setattr(files, "_git", broken)
    # _record_push reads a rev-list of its own, which is not what this is about
    monkeypatch.setattr(worker, "_record_push", lambda *a: None)
    _step(penv, task, "plan more", "waiting")
    assert filestore.get(penv.store, task.id)["plans"] == [PLAN]
    assert _paths(penv, task) == [PLAN]
    _step(penv, task, "approve", "done")
    assert filestore.get(penv.store, task.id)["plans"] == [PLAN]
    assert _paths(penv, task) == [PLAN]


@pytest.mark.parametrize("name,kind", [
    ("x.md", "machine"), ("x.review.md", "review"), ("x.feature.md", "feature"),
    ("x.proto.md", "other"), ("x.notes.md", "other"), ("x.report.md", "other"), ("notes.md", "machine")])
def test_plan_kind(name, kind):
    assert runviews.plan_kind("docs/plans/" + name) == kind
