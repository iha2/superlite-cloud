"""Housekeeping and publishing run beside the runs; a clone cut short is never reused."""
import contextlib
import os
import shutil
import subprocess
import threading
import time

import pytest

from repo_helpers import register_repo, serve_remote
from slcloud import files, filestore, previews, repocache, worker
from test_worker import branches, env, git, submit  # noqa: F401 - the fixture and helpers of the worker tests
from test_worker_files import cache_of, gated, penv  # noqa: F401

REPO2 = "https://github.com/acme/second"


def run_dir(env, tid):
    return os.path.join(env.deps.settings.work_dir, tid)


def marker(env, tid):
    return os.path.join(env.deps.settings.data_dir, "gitstate", tid, "cloning")


def out(env, tid):
    with open(os.path.join(run_dir(env, tid), "out.txt")) as f:
        return f.read()


def claude_calls(env):
    return (env.tmp / "claude.log").read_text().splitlines()


@pytest.fixture
def broken_create(env):
    """`session create` fails while the flag file exists."""
    env.deps.settings.retain_hours = 12
    flag = env.tmp / "break-create"
    flag.write_text("")
    cli = env.tmp / "fakecli.py"
    cli.write_text(f"import os, sys\nif sys.argv[2] == 'create' and os.path.exists({str(flag)!r}):\n"
                   "    sys.exit('cut short')\n" + cli.read_text())
    return flag


def cut_short(env, flag):
    t = submit(env, "Fix the login redirect", name="red")
    assert worker.run_task(t, env.deps).status == "failed"
    assert os.path.isdir(os.path.join(run_dir(env, t.id), ".git")) and os.path.isfile(marker(env, t.id))
    open(os.path.join(run_dir(env, t.id), ".git", "half"), "w").close()
    flag.unlink()
    return t


def test_half_clone_is_not_reused(env, broken_create):
    t = cut_short(env, broken_create)
    env.store.exec("UPDATE tasks SET session='s_abc' WHERE id=?", (t.id,))  # a session changes nothing
    env.eng.reopen(t.id, env.chris, "now add tests")
    r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", r.error
    assert not os.path.exists(os.path.join(run_dir(env, t.id), ".git", "half"))
    assert not os.path.exists(marker(env, t.id))
    assert "--resume" not in claude_calls(env)[-1]
    assert "Your instruction:\nnow add tests" in out(env, t.id)


def test_first_clone_cut_short_starts_over_with_the_answer(env, broken_create):
    t = cut_short(env, broken_create)
    env.store.exec("UPDATE tasks SET status='queued', answer='use pytest', session='s_abc' WHERE id=?",
                   (t.id,))
    r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", r.error
    assert not os.path.exists(os.path.join(run_dir(env, t.id), ".git", "half"))
    assert "--resume" not in claude_calls(env)[-1]
    got = out(env, t.id)
    assert got.startswith("Fix the login redirect") and "use pytest" in got


def test_marker_outlives_the_branch_record_and_goes_with_the_run(env):
    tid = "t_0123456789ab"
    worker._record_branch_before(env.deps, tid, "abc")
    open(marker(env, tid), "w").close()
    worker._drop_branch_before(env.deps, tid)
    assert os.path.isfile(marker(env, tid)) and worker._load_branch_before(env.deps, tid) is None
    worker._expire_retained(env.deps)  # no such run: deleted
    assert not os.path.exists(os.path.dirname(marker(env, tid)))


def test_unwritable_marker_fails_the_run(env):
    t = submit(env, "Fix it")
    os.makedirs(env.deps.settings.data_dir, exist_ok=True)
    with open(os.path.join(env.deps.settings.data_dir, "gitstate"), "w") as f:
        f.write("in the way")
    r = worker.run_task(t, env.deps)
    assert r.status == "failed" and "gitstate" in r.error
    assert not os.path.exists(run_dir(env, t.id))


def finished(env):
    env.deps.settings.retain_hours = 12
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    assert not os.path.exists(marker(env, t.id))
    return t


@pytest.mark.parametrize("branch", ["side", None])
def test_kept_checkout_on_other_branch_is_reused(env, branch):
    t = finished(env)
    if branch:
        git("checkout", "-q", "-b", branch, cwd=run_dir(env, t.id))
    wip = os.path.join(run_dir(env, t.id), "wip.txt")
    open(wip, "w").close()
    env.eng.reopen(t.id, env.chris, "more")
    worker.run_task(env.eng.claim(), env.deps)
    assert os.path.exists(wip)


def test_checkout_from_before_upgrade_is_reused(env):
    t = finished(env)
    shutil.rmtree(os.path.dirname(marker(env, t.id)), ignore_errors=True)  # no gitstate at all
    wip = os.path.join(run_dir(env, t.id), "wip.txt")
    open(wip, "w").close()
    env.eng.reopen(t.id, env.chris, "more")
    r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", r.error
    assert os.path.exists(wip) and "--resume" in claude_calls(env)[-1]


def publish_in_thread(env):
    got = []
    th = threading.Thread(target=lambda: got.append(worker.publish_pending(env.deps)), daemon=True)
    th.start()
    th.join(30)
    assert not th.is_alive(), "publish_pending waited for a busy cache"
    return got[0]


@pytest.mark.parametrize("ended", [False, True])
def test_busy_cache_is_skipped_then_published(penv, monkeypatch, ended):
    second = penv.tmp / "second.git"
    subprocess.run(["git", "clone", "-q", "--bare", penv.origin, str(second)], check=True)
    register_repo(penv.store, "w1", penv.chris, REPO2)
    serve_remote(monkeypatch, str(second), REPO2)
    a = gated(penv, "red")
    penv.eng.submit("w1", REPO2, "plan the other fix", "claude", "main", owner=penv.chris, name="blue")
    b = worker.run_task(penv.eng.claim(), penv.deps)
    assert b.status == "waiting", b.error
    filestore.request_publish(penv.store, a.id)
    filestore.request_publish(penv.store, b.id)
    if ended:  # a stale request of an ended run takes the cache lock too
        penv.eng.cancel("w1", a.id)
    assert cache_of(penv, a).path != cache_of(penv, b).path
    with repocache.cache_for(penv.deps.settings.data_dir, a.ws, a.repo).lock():
        assert publish_in_thread(penv) is True
        assert filestore.pending(penv.store) == [a.id]
        assert filestore.get(penv.store, b.id)["state"] == "ready"
    assert publish_in_thread(penv) is (not ended)
    assert filestore.pending(penv.store) == []


def test_upkeep_keeps_its_timers(env, monkeypatch):
    now, calls = [1000.0], []
    env.deps.clock = lambda: now[0]
    monkeypatch.setattr(worker, "_cleanup", lambda d: calls.append(now[0]))
    monkeypatch.setattr(worker, "publish_pending", lambda d: pytest.fail("upkeep does not publish"))
    env.eng.submit("w1", env.remote, "x", "claude", "main", owner=env.chris)
    for t in (1000.0, 1001.0, 1000.0 + env.deps.cleanup_every):
        now[0] = t
        assert worker.upkeep(env.deps) is None
    assert calls == [1000.0, 1000.0 + env.deps.cleanup_every] and env.deps.started
    assert env.store.query("SELECT status FROM tasks")[0]["status"] == "queued"


def test_loop_once_unchanged(env, monkeypatch):
    calls = []
    monkeypatch.setattr(worker, "upkeep", lambda d: calls.append("upkeep"), raising=False)
    monkeypatch.setattr(worker, "publish_pending", lambda d: calls.append("publish") or False)
    assert worker.loop_once(env.deps) is False
    env.eng.submit("w1", env.remote, "x", "claude", "main", owner=env.chris)
    assert worker.loop_once(env.deps) is True
    assert calls == ["upkeep", "publish"] * 2


class Leftovers:
    """A runner listing with sandboxes an earlier attempt left; `goes(name)` says if a removal works."""

    def __init__(self, env, monkeypatch, *boxes):
        self.boxes, self.tries, self.seen, self.goes = list(boxes), [], [], lambda name: True
        monkeypatch.setattr(env.deps.runner, "labelled", lambda: list(self.boxes))
        monkeypatch.setattr(env.deps.runner, "remove", self.remove)

    def remove(self, name):
        self.tries.append(name)
        for watch in self.seen:
            watch()
        if not self.goes(name):
            return False
        self.boxes = [b for b in self.boxes if b[0] != name]
        return True


def reopened(env):
    t = finished(env)
    env.eng.reopen(t.id, env.chris, "more")
    return env.eng.claim()


def row(env, tid):
    return env.store.query("SELECT * FROM tasks WHERE id=?", (tid,))[0]


def in_thread(env, t):
    got = []
    th = threading.Thread(target=lambda: got.append(worker.run_task(t, env.deps)), daemon=True)
    th.start()
    return th, got


def until(pred):
    end = time.monotonic() + 30
    while not pred():
        assert time.monotonic() < end, "condition not met in time"
        time.sleep(0.01)


def test_leftover_sandbox_is_removed_before_the_checkout_is_touched(env, monkeypatch):
    t = reopened(env)
    other = ("slcloud-other", "t_0123456789ab", "w-other")
    left = Leftovers(env, monkeypatch, ("slcloud-old", t.id, "w-old"), other)
    previews.record_sandbox(env.store, t.id, "slcloud-old")
    before, then = out(env, t.id), []
    left.seen.append(lambda: then.append((out(env, t.id), len(claude_calls(env)),
                                          os.path.exists(os.path.join(run_dir(env, t.id), "wip")))))
    calls = len(claude_calls(env))
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    assert left.tries == ["slcloud-old"] and left.boxes == [other]
    assert then == [(before, calls, False)]
    assert env.store.query("SELECT 1 FROM sandboxes WHERE container='slcloud-old'") == []


def test_stuck_leftover_delays_only_its_own_run(env, monkeypatch):
    monkeypatch.setattr(worker, "_LEFTOVER_PAUSE", 0.05, raising=False)
    t = reopened(env)
    left = Leftovers(env, monkeypatch, ("slcloud-old", t.id, "w-old"))
    other_done = threading.Event()
    left.goes = lambda name: other_done.is_set() and len(left.tries) >= 3
    calls = len(claude_calls(env))
    th, got = in_thread(env, t)
    until(lambda: left.tries)
    second = submit(env, "Fix it", name="blue")
    assert worker.run_task(second, env.deps).status == "done"
    assert th.is_alive() and len(claude_calls(env)) == calls + 1
    other_done.set()
    th.join(30)
    assert got[0].status == "done", got[0].error
    assert len(left.tries) >= 3


@pytest.mark.parametrize("how,hours", [("stays", 12), ("stays", 0), ("unlisted", 12)])
def test_leftover_that_never_goes_fails_the_run_and_keeps_everything(env, monkeypatch, how, hours):
    monkeypatch.setattr(worker, "_LEFTOVER_PAUSE", 0.05, raising=False)
    monkeypatch.setattr(worker, "_LEFTOVER_WAIT", 0.3, raising=False)
    t = reopened(env)
    env.deps.settings.retain_hours = hours
    left = Leftovers(env, monkeypatch, ("slcloud-old", t.id, "w-old"))
    left.goes = lambda name: False
    if how == "unlisted":
        def labelled():
            raise RuntimeError("docker ps failed")

        monkeypatch.setattr(env.deps.runner, "labelled", labelled)
    before, calls = out(env, t.id), len(claude_calls(env))
    r = worker.run_task(t, env.deps)
    assert r.status == "failed" and "previous sandbox could not be removed" in r.error
    assert "nudge" in r.error
    assert out(env, t.id) == before and len(claude_calls(env)) == calls
    saved = row(env, t.id)
    assert saved["session"] == "s_abc" and saved["retain_until"]  # kept for the nudge even with retention off
    if how == "stays":
        assert len(left.tries) > 1
    monkeypatch.setattr(env.deps.runner, "labelled", lambda: [])
    env.eng.reopen(t.id, env.chris, "again")
    again = worker.run_task(env.eng.claim(), env.deps)
    assert again.status == "done", again.error
    assert "--resume" in claude_calls(env)[-1]


@pytest.mark.parametrize("how", ["cancel", "stop"])
def test_cancel_and_stop_end_the_wait_at_once(env, monkeypatch, how):
    monkeypatch.setattr(worker, "_LEFTOVER_PAUSE", 40.0, raising=False)
    t = reopened(env)
    left = Leftovers(env, monkeypatch, ("slcloud-old", t.id, "w-old"))
    left.goes = lambda name: False
    before = out(env, t.id) if how == "stop" else None
    th, got = in_thread(env, t)
    until(lambda: left.tries)
    if how == "cancel":
        env.eng.cancel("w1", t.id)
    else:
        worker.stop_attempts(env.deps)
    th.join(10)
    assert not th.is_alive() and left.tries == ["slcloud-old"]
    if how == "cancel":
        assert got[0].status == "cancelled"
    else:  # the record is stop_attempts' to write; the attempt itself may return before it
        assert (row(env, t.id)["status"], row(env, t.id)["error"]) == ("failed", worker.STOPPED)
        assert out(env, t.id) == before and row(env, t.id)["session"] == "s_abc"


def test_late_attempt_leaves_the_newer_attempts_sandbox(env, monkeypatch):
    t = reopened(env)
    env.store.exec("UPDATE tasks SET reopens=reopens+1 WHERE id=?", (t.id,))  # claimed again since
    left = Leftovers(env, monkeypatch, ("slcloud-new", t.id, "w-new"))
    before = out(env, t.id)
    assert worker.run_task(t, env.deps).status == "running"
    assert left.tries == [] and out(env, t.id) == before


@pytest.mark.parametrize("how,kept", [("cancelled", False), ("cancelled-waiting", False), ("failed", True),
                                      ("stopped", True), ("newer", True)])
def test_attempt_ended_at_the_leftovers_drops_the_branch_record_only_on_cancel(env, monkeypatch, how, kept):
    monkeypatch.setattr(worker, "_LEFTOVER_PAUSE", 0.05 if how == "failed" else 40.0)
    monkeypatch.setattr(worker, "_LEFTOVER_WAIT", 0.3 if how == "failed" else 60.0)
    t = reopened(env)
    worker._record_branch_before(env.deps, t.id, "abc")
    left = Leftovers(env, monkeypatch, ("slcloud-old", t.id, "w-old"))
    left.goes = lambda name: False
    if how == "cancelled":
        env.eng.cancel("w1", t.id)
    elif how == "newer":
        env.store.exec("UPDATE tasks SET reopens=reopens+1 WHERE id=?", (t.id,))
    th, _ = in_thread(env, t)
    if how in ("cancelled-waiting", "stopped"):
        until(lambda: left.tries)
        if how == "stopped":
            worker.stop_attempts(env.deps)
        else:
            env.eng.cancel("w1", t.id)
    th.join(30)
    assert not th.is_alive()
    assert worker._load_branch_before(env.deps, t.id) == ("abc" if kept else None)


@pytest.mark.parametrize("how", ["cancel", "stop", "newer"])
@pytest.mark.parametrize("during", ["listing", "removal"])
def test_run_over_while_the_runtime_answered_is_not_entered(env, monkeypatch, during, how):
    t = reopened(env)
    left = Leftovers(env, monkeypatch, ("slcloud-old", t.id, "w-old"))
    answering, release, entered = threading.Event(), threading.Event(), []

    def answer():
        answering.set()
        assert release.wait(30)

    def labelled():  # nothing left by the time the runtime answers
        answer()
        return []

    if during == "listing":
        monkeypatch.setattr(env.deps.runner, "labelled", labelled)
    else:
        left.seen.append(answer)
    monkeypatch.setattr(worker, "_run_task", lambda *a: entered.append(a))
    th, _ = in_thread(env, t)
    assert answering.wait(30)
    if how == "cancel":
        env.eng.cancel("w1", t.id)
    elif how == "stop":
        env.deps.closed.set()
    else:
        env.store.exec("UPDATE tasks SET reopens=reopens+1 WHERE id=?", (t.id,))
    release.set()
    th.join(30)
    assert not th.is_alive() and entered == []


def git_show(env, ref, path):
    return subprocess.run(["git", "-C", env.origin, "show", f"{ref}:{path}"], check=True,
                          capture_output=True, text=True).stdout


def cloned_by_the_old_version(env, base="main"):
    """What an upgrade finds: a checkout cloned by a worker that wrote no `cloning` marker and was
    killed before `session create`, its run recovered to be continued."""
    env.deps.settings.retain_hours = 12
    t = submit(env, "Fix the login redirect", name="red")
    cache = cache_of(env, t)
    cache.fetch()
    if base == "sha":
        base = cache.tip("main")
    cache.light_clone(base, run_dir(env, t.id))
    assert env.eng.recover(t.id, None, None) == "queued"
    return t


@pytest.mark.parametrize("base", ["main", "sha"])
def test_checkout_cut_short_before_the_upgrade_is_rebuilt(env, base):
    t = cloned_by_the_old_version(env, base)
    r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", r.error
    assert r.result["pushed"] and r.result["branch"] == "superlite/sessions/red"
    assert "superlite/sessions/red" in branches(env.origin)
    assert "Fix the login redirect" in git_show(env, "superlite/sessions/red", "out.txt")


@pytest.mark.parametrize("work", ["untracked", "edit", "commit", "stash"])
def test_checkout_without_a_session_branch_that_holds_work_is_kept(env, work):
    t = cloned_by_the_old_version(env)
    d = run_dir(env, t.id)
    with open(os.path.join(d, "a.txt" if work in ("edit", "stash") else "wip.txt"), "w") as f:
        f.write("the agent's work\n")
    if work == "commit":
        git("add", "-A", cwd=d)
        git("commit", "-q", "-m", "work", cwd=d)
    if work == "stash":
        git("stash", cwd=d)
    kept = os.path.join(d, ".git", "kept")
    open(kept, "w").close()
    worker.run_task(env.eng.claim(), env.deps)
    assert os.path.exists(kept)


def assert_first_start(env, t, r):
    assert r.status == "done", r.error
    sent = git_show(env, "superlite/sessions/red", "out.txt")
    assert sent.startswith("Fix the login redirect") and "superlite-cli preview" in sent
    assert "worker crashed" not in sent and "Your instruction" not in sent
    assert not [e for e in env.eng.events(t.id) if "rebuilt from the base" in str(e["data"])]


@pytest.mark.parametrize("left", ["nothing", "half"])
def test_first_clone_cut_short_by_a_crash_is_still_a_first_start(env, left):
    env.deps.settings.retain_hours = 12
    t = submit(env, "Fix the login redirect", name="red")
    worker._mark_cloning(env.deps, t.id)  # what a worker killed during the clone leaves
    if left == "half":
        os.makedirs(os.path.join(run_dir(env, t.id), ".git"))
    assert env.eng.recover(t.id, None, None) == "queued"
    assert_first_start(env, t, worker.run_task(env.eng.claim(), env.deps))


def stopped_in_light_clone(env, state):
    """A checkout the old worker was killed in between `clone --no-checkout` and the end of `checkout`."""
    env.deps.settings.retain_hours = 12
    t = submit(env, "Fix the login redirect", name="red")
    cache = cache_of(env, t)
    cache.fetch()
    d = run_dir(env, t.id)
    git("clone", "-q", "--shared", "--no-checkout", cache.path, d)
    if state in ("partial", "during"):
        with open(os.path.join(d, "a.txt"), "w") as f:
            f.write("a\n")
    if state == "during":
        open(os.path.join(d, ".git", "index.lock"), "w").close()
    if state == "index":  # written, and a file is missing all the same
        git("checkout", "-q", "main", cwd=d)
        os.remove(os.path.join(d, "a.txt"))
    assert env.eng.recover(t.id, None, None) == "queued"
    open(os.path.join(d, ".git", "kept"), "w").close()
    return t, d


@pytest.mark.parametrize("state", ["between", "partial", "during", "index"])
def test_checkout_cut_short_in_the_clone_is_rebuilt(env, state):
    t, d = stopped_in_light_clone(env, state)
    r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", r.error
    assert r.result["pushed"] and not os.path.exists(os.path.join(d, ".git", "kept"))
    assert git_show(env, "superlite/sessions/red", "a.txt") == "a\n"


def put(d, name, text):
    with open(os.path.join(d, name), "w") as f:
        f.write(text)


@pytest.mark.parametrize("work", ["changed", "untracked", "ignored", "staged", "stash", "commit",
                                  "other branch"])
def test_partial_checkout_that_holds_work_is_kept(env, work):
    t, d = stopped_in_light_clone(env, "between")
    if work in ("staged", "stash", "commit", "other branch"):
        git("checkout", "-q", "main", cwd=d)
    if work == "changed":
        put(d, "a.txt", "mine\n")
    if work == "untracked":
        put(d, "wip.txt", "mine\n")
    if work == "ignored":
        put(d, os.path.join(".git", "info", "exclude"), "wip.txt\n")
        put(d, "wip.txt", "mine\n")
    if work == "staged":
        put(d, "wip.txt", "mine\n")
        git("add", "wip.txt", cwd=d)
        os.remove(os.path.join(d, "wip.txt"))
    if work == "stash":
        put(d, "a.txt", "mine\n")
        git("stash", cwd=d)
        os.remove(os.path.join(d, "a.txt"))
    if work == "commit":
        git("commit", "-q", "--allow-empty", "-m", "work", cwd=d)
        os.remove(os.path.join(d, "a.txt"))
    if work == "other branch":  # no trace in the reflog but checkouts
        git("checkout", "-q", "-b", "superlite/sessions/mine", cwd=d)
        os.remove(os.path.join(d, "a.txt"))
    worker.run_task(env.eng.claim(), env.deps)
    assert os.path.exists(os.path.join(d, ".git", "kept"))


def test_files_deleted_on_purpose_stay_deleted(env):
    t, d = stopped_in_light_clone(env, "between")
    git("checkout", "-q", "main", cwd=d)
    git("checkout", "-q", "-b", "superlite/sessions/red", cwd=d)
    os.remove(os.path.join(d, "a.txt"))
    r = worker.run_task(env.eng.claim(), env.deps)
    assert r.status == "done", r.error
    assert os.path.exists(os.path.join(d, ".git", "kept"))
    with pytest.raises(subprocess.CalledProcessError):
        git_show(env, "superlite/sessions/red", "a.txt")


@pytest.mark.parametrize("asked_again", [True, False])
def test_publish_of_a_run_that_paused_again_meanwhile(penv, monkeypatch, asked_again):
    t = gated(penv, "red")
    old = filestore.get(penv.store, t.id)["sha"]
    filestore.request_publish(penv.store, t.id)
    real, resumed = repocache.RepoCache.try_lock, []

    @contextlib.contextmanager
    def try_lock(self):
        if not resumed:  # the run resumes and pauses again just before the publisher has the cache
            resumed.append(True)
            penv.eng.respond("w1", t.id, "plan more")
            r = worker.run_task(penv.eng.claim(), penv.deps)
            assert r.status == "waiting", r.error
            if asked_again:
                filestore.request_publish(penv.store, t.id)
        with real(self) as held:
            yield held

    monkeypatch.setattr(repocache.RepoCache, "try_lock", try_lock)
    assert worker.publish_pending(penv.deps) is asked_again
    cache, row = cache_of(penv, t), filestore.get(penv.store, t.id)
    new = sha_of(cache.path, files.gate_ref(t.id))
    assert new != old and row["sha"] == new
    if asked_again:
        assert row["pushed"] is True and sha_of(penv.origin, "superlite/sessions/red") == new
    else:  # nobody asked for this gate
        assert row["state"] == "gated" and "superlite/sessions/red" not in branches(penv.origin)
    filestore.request_publish(penv.store, t.id)  # the next publish still passes its lease
    worker.publish_pending(penv.deps)
    assert filestore.get(penv.store, t.id)["pushed"] is True
    assert sha_of(penv.origin, "superlite/sessions/red") == new


def sha_of(repo, ref):
    return subprocess.run(["git", "-C", repo, "rev-parse", ref], check=True,
                          capture_output=True, text=True).stdout.strip()


@pytest.mark.parametrize("asked_again", [True, False])
def test_an_ended_runs_cleanup_spares_a_newer_pause(penv, monkeypatch, asked_again):
    t = gated(penv, "red")
    filestore.request_publish(penv.store, t.id)
    penv.store.exec("UPDATE tasks SET status='failed', error='boom' WHERE id=?", (t.id,))  # gate row left behind
    real, resumed = repocache.RepoCache.try_lock, []

    @contextlib.contextmanager
    def try_lock(self):
        if not resumed:  # nudged and paused again just before the publisher has the cache
            resumed.append(True)
            penv.eng.reopen(t.id, penv.chris, "plan more")
            r = worker.run_task(penv.eng.claim(), penv.deps)
            assert r.status == "waiting", r.error
            if asked_again:
                filestore.request_publish(penv.store, t.id)
        with real(self) as held:
            yield held

    monkeypatch.setattr(repocache.RepoCache, "try_lock", try_lock)
    worker.publish_pending(penv.deps)
    row = filestore.get(penv.store, t.id)
    assert row is not None and row["sha"] == sha_of(cache_of(penv, t).path, files.gate_ref(t.id))
    assert worker.publish_pending(penv.deps) is asked_again


def watching(env, monkeypatch, sweep):
    env.deps.settings.require_pr = True
    monkeypatch.setattr(worker, "_cleanup", lambda d: None)
    monkeypatch.setattr(worker.prwatch, "sweep", sweep)


def test_sweep_never_blocks_upkeep(env, monkeypatch):
    now, release, looks = [1000.0], threading.Event(), []
    env.deps.clock = lambda: now[0]
    watching(env, monkeypatch, lambda *a: (looks.append(a[-1]), release.wait(30)))
    worker.upkeep(env.deps)
    now[0] += 120
    worker.upkeep(env.deps)  # the first look still runs: no second one beside it
    assert env.deps.watcher.is_alive()
    release.set()
    env.deps.watcher.join(30)
    worker.upkeep(env.deps)
    env.deps.watcher.join(30)
    assert looks == [1000.0, 1120.0]


def test_slot_free_while_watching(env, monkeypatch):
    release = threading.Event()
    watching(env, monkeypatch, lambda *a: release.wait(30))
    env.deps.settings.require_pr = True
    env.eng.submit("w1", env.remote, "x", "claude", "main", owner=env.chris)
    claimed = []
    monkeypatch.setattr(worker, "run_task", lambda t, d: claimed.append(t.id))
    assert worker.loop_once(env.deps) is True and claimed and env.deps.watcher.is_alive()
    release.set()


def test_no_look_with_adversary_off(env, monkeypatch):
    watching(env, monkeypatch, lambda *a: pytest.fail("not called"))
    env.deps.settings.adversary = False
    worker.upkeep(env.deps)
    assert env.deps.watcher is None
