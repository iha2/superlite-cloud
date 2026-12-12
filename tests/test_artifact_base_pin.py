import os
import shutil

import pytest

from test_worker import env, git, submit  # noqa: F401
from test_worker_files import PLAN, cache_of, gated, penv  # noqa: F401

from slcloud import files, filestore, runviews, worker
from slcloud.auth import Principal
from slcloud.webapi import runs as web_runs


@pytest.fixture(autouse=True)
def allow_local_repo(env, monkeypatch):
    from slcloud import repocache, repos

    monkeypatch.setattr(repos, "canonical", lambda url: url)
    git_command = repocache._git

    def local_git(args, cwd=None, check=True, *, protocols=None):
        return git_command(args, cwd, check, protocols="file:https:ssh" if protocols else None)

    monkeypatch.setattr(repocache, "_git", local_git)
    env.store.exec("INSERT INTO repos(workspace,url,name,added_by,checked_at) VALUES(?,?,?,?,?)",
                   ("w1", env.origin, "test", env.chris, ""))


def _sha(cache, ref):
    return files._git(cache, ["rev-parse", ref]).stdout.strip()


def test_base_survives_merge_gate_resume_and_final(penv):
    task = gated(penv)
    cache = cache_of(penv, task)
    pinned = _sha(cache, files.artifact_base_ref(task.id))
    gate = filestore.get(penv.store, task.id)["sha"]
    assert runviews._plans_of(cache, task, gate) == [PLAN]
    with cache.lock():
        cache.drop_ref(files.artifact_base_ref(task.id))
        assert runviews._plans_of(cache, task, gate) == [PLAN]
        files._git(cache, ["update-ref", files.artifact_base_ref(task.id), pinned])

    # Advance the configured branch to the gate, as happens when a PR is merged.
    git("push", penv.origin, f"{gate}:refs/heads/main", cwd=cache.path)
    with cache.lock():
        cache.fetch()

    art = web_runs._artifact(penv.store, task, cache)
    assert PLAN in [row["path"] for row in web_runs._artifact_files(cache, task, art)]
    assert "+# plan" in web_runs._artifact_diff(cache, task, art, PLAN).stdout

    penv.eng.respond("w1", task.id, "plan more")
    waiting = worker.run_task(penv.eng.claim(), penv.deps)
    assert waiting.status == "waiting", waiting.error
    assert filestore.get(penv.store, task.id)["plans"] == [PLAN]
    assert _sha(cache, files.artifact_base_ref(task.id)) == pinned

    penv.eng.respond("w1", task.id, "approve")
    done = worker.run_task(penv.eng.claim(), penv.deps)
    assert done.status == "done", done.error
    assert _sha(cache, files.artifact_base_ref(task.id)) == pinned
    assert filestore.get(penv.store, task.id)["plans"] == [PLAN]
    art = web_runs._artifact(penv.store, done, cache)
    assert PLAN in [row["path"] for row in web_runs._artifact_files(cache, done, art)]
    who = Principal("w1", "member", penv.chris, "chris")
    assert runviews.plan_docs(penv.store, penv.deps.settings.data_dir, who, task.id)[0]["path"] == PLAN
    filestore.clear(penv.store, task.id)
    assert runviews.plan_docs(penv.store, penv.deps.settings.data_dir, who, task.id)[0]["path"] == PLAN


def test_no_gate_run_pins_base_and_legacy_uses_configured_branch(env):
    task = submit(env, "finish without a gate")
    done = worker.run_task(task, env.deps)
    assert done.status == "done", done.error
    cache = cache_of(env, task)
    assert _sha(cache, files.artifact_base_ref(task.id)) == _sha(cache, "main")
    art = web_runs._artifact(env.store, done, cache)
    assert [row["path"] for row in web_runs._artifact_files(cache, done, art)] == ["out.txt"]
    with cache.lock():
        cache.drop_ref(files.artifact_base_ref(task.id))
    assert [row["path"] for row in web_runs._artifact_files(cache, done, art)] == ["out.txt"]


def test_missing_checkout_does_not_replace_pinned_base(penv):
    task = gated(penv)
    cache = cache_of(penv, task)
    pinned = _sha(cache, files.artifact_base_ref(task.id))
    gate = filestore.get(penv.store, task.id)["sha"]
    git("push", penv.origin, f"{gate}:refs/heads/main", cwd=cache.path)
    shutil.rmtree(os.path.join(penv.deps.settings.work_dir, task.id))
    penv.eng.respond("w1", task.id, "approve")
    waiting = worker.run_task(penv.eng.claim(), penv.deps)
    assert waiting.status == "waiting", waiting.error
    assert _sha(cache, files.artifact_base_ref(task.id)) == pinned
