import json
import os
import subprocess

from slcloud import files, repocache, reopen, worker
from test_worker import env, submit  # noqa: F401 - the fixture and helper of the worker tests


def run_dir(env, tid):
    return os.path.join(env.deps.settings.work_dir, tid)


def finish(env, retain):
    env.deps.settings.retain_hours = retain
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    return t, r


def reopen_run(env, t, text):
    env.eng.reopen(t.id, env.chris, text)
    return worker.run_task(env.eng.claim(), env.deps)


def count(env, tid):
    out = subprocess.run(["git", "-C", run_dir(env, tid), "rev-list", "--count", "HEAD"],
                         capture_output=True, text=True, check=True).stdout
    return int(out)


def test_reopen_resumes_retained(env):
    t, first = finish(env, 12)
    assert os.path.isdir(run_dir(env, t.id))
    r = reopen_run(env, t, "now add tests")
    assert r.status == "done", r.error
    calls = [json.loads(x) for x in open(env.tmp / "claude.log")]
    assert calls[1][calls[1].index("--resume") + 1] == "s_abc"
    out = open(os.path.join(run_dir(env, t.id), "out.txt")).read()
    assert "now add tests" in out.split("\n") and reopen.INTRO not in out
    assert r.name == first.name and r.result["branch"] == first.result["branch"]


def test_reopen_rebuild_from_final(env):
    t, first = finish(env, 0)
    assert not os.path.exists(run_dir(env, t.id))
    env.deps.settings.retain_hours = 12
    r = reopen_run(env, t, "now add tests")
    assert r.status == "done", r.error
    calls = [json.loads(x) for x in open(env.tmp / "claude.log")]
    assert "--resume" not in calls[1]
    out = open(os.path.join(run_dir(env, t.id), "out.txt")).read()
    assert reopen.INTRO in out and "Your instruction:\nnow add tests" in out
    assert count(env, t.id) == 3  # init, first run, this run: it started at the final commit
    assert r.result["branch"] == first.result["branch"]  # its own pushed branch is not renamed
    cache = repocache.cache_for(env.deps.settings.data_dir, "w1", env.remote)
    assert files._has(cache, files.final_ref(t.id))


def test_rebuild_fallback_base(env):
    t, first = finish(env, 0)
    cache = repocache.cache_for(env.deps.settings.data_dir, "w1", env.remote)
    cache.drop_ref(files.final_ref(t.id))
    env.store.exec("UPDATE tasks SET result=NULL WHERE id=?", (t.id,))
    env.deps.settings.retain_hours = 12
    r = reopen_run(env, t, "now add tests")
    assert r.status == "done", r.error
    assert ("notice", "rebuilt from the base; the final commit was gone") in [
        (e["kind"], (e["data"] or {}).get("text")) for e in env.eng.events(t.id)]
    assert count(env, t.id) == 2  # init + this run: it started at the pinned base
