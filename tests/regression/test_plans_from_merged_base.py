"""A run whose agent merges newer base commits into its branch lists only its own plans."""
import os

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
    seed = env.tmp / "seed"
    if how == "merge":
        _push_upstream(env, "later.txt")
    git("fetch", "-q", cache.path, sha, cwd=seed)
    git("merge", "-q", *{"merge": ["--no-edit"], "squash": ["--squash"], "fast-forward": ["--ff-only"]}[how],
        "FETCH_HEAD", cwd=seed)
    if how == "squash":
        git("commit", "-q", "-m", "squashed", cwd=seed)
    git("push", "-q", env.origin, "main", cwd=seed)
    with cache.lock():
        cache.fetch()
    assert _paths(env, task) == [PLAN]
    assert PLAN in runviews._plans_of(cache, done, sha)


def test_gate_is_recorded_when_origin_cannot_be_reached(penv, monkeypatch):  # noqa: F811
    task = gated(penv)

    def down(self):
        raise RuntimeError("origin unreachable")

    monkeypatch.setattr(worker.repocache.RepoCache, "fetch", down)
    _step(penv, task, "plan more", "waiting")
    assert filestore.get(penv.store, task.id)["plans"] == [PLAN]


@pytest.mark.parametrize("name,kind", [
    ("x.md", "machine"), ("x.review.md", "review"), ("x.feature.md", "feature"),
    ("x.proto.md", "other"), ("x.notes.md", "other"), ("x.report.md", "other"), ("notes.md", "machine")])
def test_plan_kind(name, kind):
    assert runviews.plan_kind("docs/plans/" + name) == kind
