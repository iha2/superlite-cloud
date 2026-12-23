"""An attempt cut short (a stop, a crash, a busy database, a newer attempt) loses nothing of the run
and leaves nothing of its own behind. The interleavings are forced, never timed."""
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from slcloud import files, filestore, gitops, recovery, repocache, supervisor, worker
from slcloud.engine import CONTINUE
from slcloud.sandbox import state_root
from test_worker import branches, env, git, submit  # noqa: F401 - the fixture and helpers of the worker tests
from test_worker_files import _edit, cache_of, gated, penv  # noqa: F401
from test_worker_stop import join, nudged_and_claimed_again, row, taken_on_origin

NOTE = "Before approving, the user edited these files on the branch: README.md"
RED = "superlite/sessions/red"


@pytest.fixture(autouse=True)
def kept(env):
    env.deps.settings.retain_hours = 12


def nudge(env, t, text="go on"):
    env.deps.closed.clear()
    env.eng.reopen(t.id, env.chris, text)
    return worker.run_task(env.eng.claim(), env.deps)


def run_dir(env, t):
    return os.path.join(env.deps.settings.work_dir, t.id)


def prompts(env, t):
    """Everything the agent was sent, as the fake one wrote it down in its checkout."""
    with open(os.path.join(run_dir(env, t), "out.txt")) as f:
        return f.read()


def head(repo, ref):
    p = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "-q", ref], capture_output=True, text=True)
    return p.stdout.strip()


def resume(env, answer="approve"):
    env.eng.respond("w1", env.gate.id, answer)
    return worker.run_task(env.eng.claim(), env.deps)


def edited_gate(env):
    env.gate = gated(env)
    _edit(env, env.gate)
    return env.gate


def assert_edits_applied_and_named(env, t, r):
    assert r.status == "done", r.error
    assert prompts(env, t).count(NOTE) == 1
    assert subprocess.run(["git", "-C", env.origin, "show", f"{r.result['branch']}:README.md"],
                          capture_output=True, text=True).stdout == "edited text\n"
    assert filestore.get(env.store, t.id)["edits"] is None
    assert not head(cache_of(env, t).path, files.edits_ref(t.id))


# L1: the edits, their ref and the gate row


@pytest.mark.parametrize("cut", ["after the merge", "after the refs are dropped", "busy database"])
def test_a_resume_cut_short_applies_the_edits_on_the_next_attempt(penv, monkeypatch, cut):
    env = penv
    t = edited_gate(env)
    with pytest.MonkeyPatch.context() as block:
        if cut == "after the merge":
            real_sh = worker._Sandbox.sh

            def sh(self, command, extra=None):
                real_sh(self, command, extra)
                if "merge" in command:
                    worker.stop_attempts(env.deps)

            block.setattr(worker._Sandbox, "sh", sh)
        elif cut == "after the refs are dropped":
            real_drop = files.drop_refs

            def drop_refs(cache, tid):
                real_drop(cache, tid)
                worker.stop_attempts(env.deps)

            block.setattr(files, "drop_refs", drop_refs)
        else:
            def clear(store, tid):
                raise sqlite3.OperationalError("database is locked")

            block.setattr(filestore, "clear", clear)
        assert resume(env).status == "failed"
    assert_edits_applied_and_named(env, t, nudge(env, t))


def test_a_row_whose_edits_ref_was_dropped_unapplied_recovers(penv):
    """As an earlier worker left it: the publish of an ended run dropped the refs, not the row."""
    env = penv
    t = edited_gate(env)
    env.eng.respond("w1", t.id, "approve")
    env.eng.claim()
    env.eng.transition(t.id, "failed", error="boom")
    files.drop_refs(cache_of(env, t), t.id)
    assert filestore.get(env.store, t.id)["edits"] and not head(cache_of(env, t).path, files.edits_ref(t.id))
    assert_edits_applied_and_named(env, t, nudge(env, t))


def ended_with_a_publish_pending(env, how):
    """The user edited, asked for a publish and approved; the run ends before an attempt applies them."""
    t = edited_gate(env)
    filestore.request_publish(env.store, t.id)
    env.eng.respond("w1", t.id, "approve")
    env.eng.claim()
    if how == "third crash":
        env.store.exec("UPDATE tasks SET recoveries=2 WHERE id=?", (t.id,))
        assert env.eng.recover(t.id, None, "2999-01-01T00:00:00+00:00") == "failed"
    else:
        env.eng.transition(t.id, "failed", error=worker.STOPPED if how == "stopped" else "boom")
    assert worker.publish_pending(env.deps) is False
    assert filestore.pending(env.store) == [] and RED not in branches(env.origin)
    return t


@pytest.mark.parametrize("how", ["stopped", "failed", "third crash"])
def test_publishing_an_ended_run_keeps_the_edits_it_still_owes(penv, how):
    env = penv
    t = ended_with_a_publish_pending(env, how)
    assert filestore.get(env.store, t.id)["edits"] and head(cache_of(env, t).path, files.edits_ref(t.id))
    assert_edits_applied_and_named(env, t, nudge(env, t))


def test_kept_edits_are_dropped_and_said_so_when_the_checkout_is_gone(penv):
    env = penv
    t = ended_with_a_publish_pending(env, "failed")
    shutil.rmtree(run_dir(env, t))  # its retention passed
    r = nudge(env, t)
    assert r.status in ("done", "waiting"), r.error
    notes = [e["data"]["text"] for e in env.eng.events(t.id) if e["kind"] == "notice"]
    assert any("edits you pushed were not applied" in n for n in notes), notes
    row = filestore.get(env.store, t.id)
    assert (row is None or row["edits"] is None) and not head(cache_of(env, t).path, files.edits_ref(t.id))


def stop_before_the_prompt(env, block):
    """The stop lands after everything the resume did, before the agent is started."""
    def alive(deps, task, checkout, session):
        worker.stop_attempts(env.deps)
        return True

    block.setattr(worker, "_session_alive", alive)


def test_edits_applied_but_never_told_are_still_named(penv):
    env = penv
    t = edited_gate(env)
    with pytest.MonkeyPatch.context() as block:
        stop_before_the_prompt(env, block)
        assert resume(env).status == "failed"
    assert filestore.get(env.store, t.id) is None
    assert_edits_applied_and_named(env, t, nudge(env, t))


# L2: an answer no agent has had


def test_undelivered_instructions_accumulate_in_order(penv):
    env = penv
    env.gate = t = gated(env)
    with pytest.MonkeyPatch.context() as block:
        stop_before_the_prompt(env, block)
        assert resume(env, "approve but use postgres").error == worker.STOPPED
        assert nudge(env, t, "first").error == worker.STOPPED
    r = nudge(env, t, "second")
    assert r.status == "done", r.error
    assert prompts(env, t).endswith("approve but use postgres\n\nfirst\n\nsecond\n")


def test_an_agent_that_never_started_leaves_the_answer_owed(penv):
    env = penv
    env.gate = t = gated(env)
    claude = env.tmp / "bin" / "claude"
    works = claude.read_text()
    claude.write_text("#!/bin/sh\nexit 1\n")
    assert resume(env, "approve but use postgres").status == "failed"
    claude.write_text(works)
    assert nudge(env, t).status == "done"
    assert prompts(env, t).endswith("approve but use postgres\n\ngo on\n")


def test_a_delivered_answer_is_not_sent_again(penv, monkeypatch):
    env = penv
    env.gate = t = gated(env)
    received, real = threading.Event(), worker._announce

    def announce(task, deps, ev, secrets=()):
        real(task, deps, ev, secrets)
        if ev.get("kind") == "tool":  # the fake agent has read its prompt
            received.set()

    monkeypatch.setattr(worker, "_announce", announce)
    env.eng.respond("w1", t.id, "hang on to postgres")
    claimed = env.eng.claim()
    th = threading.Thread(target=worker.run_task, args=(claimed, env.deps), daemon=True)
    th.start()
    assert received.wait(30)
    assert row(env, t.id)["undelivered"] == 0  # recorded while the agent works, not only at the end
    worker.stop_attempts(env.deps)
    join(th)
    assert nudge(env, t).status == "done"
    assert prompts(env, t).count("postgres") == 1 and prompts(env, t).endswith("go on\n")


def test_engine_keeps_what_is_owed_through_crashes(env):
    eng = env.eng
    eng.worker_id = "w"
    t = submit(env, "Fix it", name="red")
    eng.transition(t.id, "waiting")
    eng.respond("w1", t.id, "use postgres")
    for _ in range(3):
        eng.claim()
        eng.recover(t.id, "w", None)
    assert row(env, t.id)["status"] == "failed" and CONTINUE in row(env, t.id)["answer"]
    assert eng.reopen(t.id, env.chris, "go on").answer == "use postgres\n\ngo on"
    eng.claim()
    env.store.exec("UPDATE tasks SET undelivered=0 WHERE id=?", (t.id,))  # an agent has had it
    eng.recover(t.id, "w", None)
    assert row(env, t.id)["undelivered"] == 0
    eng.claim()
    eng.transition(t.id, "failed", error="boom")
    assert eng.reopen(t.id, env.chris, "again").answer == "again"


# L3: the branch's tip before the run


def connected(env, monkeypatch):
    real = worker.git_identity

    def identity(deps, task, token_dir=None):
        _, gitenv, host = real(deps, task, token_dir)
        return SimpleNamespace(token="tok", name="chris", login="chris", email="chris@example.com", host=None), gitenv, host

    monkeypatch.setattr(worker, "git_identity", identity)
    monkeypatch.setattr(worker, "_hand_off", lambda *a: [])


def test_a_stop_before_the_branch_tip_is_recorded_still_records_it(env, monkeypatch):
    connected(env, monkeypatch)
    t = submit(env, "Fix it", name="red")
    created, proceed, waiting = threading.Event(), threading.Event(), threading.Event()
    real_sh, real_lock = worker._Sandbox.sh, repocache.RepoCache.lock

    def sh(self, command, extra=None):
        real_sh(self, command, extra)
        if "create" in command:
            created.set()
            assert proceed.wait(30)

    def lock(self):
        if proceed.is_set() and threading.current_thread() is not threading.main_thread():
            waiting.set()
        return real_lock(self)

    def attempt():
        with repocache.tracking(repocache.Gits(env.deps.closed)):  # as under serve: a stop refuses git
            worker.run_task(t, env.deps)

    with pytest.MonkeyPatch.context() as block:
        block.setattr(worker._Sandbox, "sh", sh)
        block.setattr(repocache.RepoCache, "lock", lock)
        th = threading.Thread(target=attempt, daemon=True)
        th.start()
        assert created.wait(30)
        with cache_of(env, t).lock():
            proceed.set()
            assert waiting.wait(30)
            worker.stop_attempts(env.deps)
        join(th)
    claude = env.tmp / "bin" / "claude"  # this time the agent pushes the branch itself
    claude.write_text(claude.read_text().replace(
        'text = "all done"', 'text = "all done"; import subprocess; subprocess.run("git add -A && git -c '
        f'user.name=a -c user.email=a@x commit -qm x && git push -q {env.origin} HEAD:{RED}", shell=True)', 1))
    r = nudge(env, t)
    assert r.status == "done", (r.status, r.error, env.eng.events(t.id)[-8:])
    assert worker._load_branch_before(env.deps, t.id) == ""
    assert (r.status, r.name, r.result["branch"]) == ("done", "red", RED), r.error


# L4: a push origin took and the worker never heard of


def cut_after_push(env, block):
    real, cut = repocache.RepoCache.push, []

    def push(self, *a, **kw):
        ok = real(self, *a, **kw)
        if ok and not cut:
            cut.append(1)
            worker.stop_attempts(env.deps)
            raise repocache.GitStopped("ended")
        return ok

    block.setattr(repocache.RepoCache, "push", push)


@pytest.mark.parametrize("moved", [False, True])
def test_a_hand_back_push_cut_after_origin_took_it(env, moved):
    t = submit(env, "Fix it", name="red")
    with pytest.MonkeyPatch.context() as block:
        cut_after_push(env, block)
        assert worker.run_task(t, env.deps).error == worker.STOPPED
    assert RED in branches(env.origin) and not worker._published(cache_of(env, t), t.id)
    if moved:  # someone builds on it: it is no longer what this run pushed
        other = str(env.tmp / "other")
        git("clone", "-q", "-b", RED, env.origin, other)
        git("commit", "-q", "--allow-empty", "-m", "theirs", cwd=other)
        git("push", "-q", "origin", RED, cwd=other)
    theirs = head(env.origin, RED)
    r = nudge(env, t)
    assert r.status == "done" and r.result["pushed"] is True, r.error
    if moved:
        assert r.name == "red_2" and head(env.origin, RED) == theirs
    else:
        assert r.name == "red" and branches(env.origin) == {"main", RED}
        assert head(env.origin, RED) == r.result["sha"]


@pytest.mark.parametrize("then", ["published again", "a newer gate published", "resumed"])
def test_a_publish_push_cut_after_origin_took_it(penv, then):
    env = penv
    env.gate = t = gated(env, name="red")
    filestore.request_publish(env.store, t.id)
    with pytest.MonkeyPatch.context() as block:
        cut_after_push(env, block)
        assert worker.publish_pending(env.deps) is False
    env.deps.closed.clear()
    assert RED in branches(env.origin) and filestore.get(env.store, t.id)["state"] == "pending"
    if then == "published again":
        assert worker.publish_pending(env.deps) is True
        assert filestore.get(env.store, t.id)["pushed"] is True
    elif then == "a newer gate published":
        assert resume(env, "plan it again").status == "waiting"
        filestore.request_publish(env.store, t.id)
        assert worker.publish_pending(env.deps) is True
        newer = filestore.get(env.store, t.id)
        assert newer["pushed"] is True and head(env.origin, RED) == newer["sha"]
    else:
        r = resume(env)
        assert (r.status, r.name, r.result["pushed"]) == ("done", "red", True), r.error


def test_a_cancelled_run_drops_its_push_record(env, monkeypatch):
    t = submit(env, "Fix it", name="red")
    real, seen = gitops.safe_hand_back, []

    def hand_back(*a, **kw):
        hb = real(*a, **kw)
        seen.append(os.path.isfile(worker._pushed_path(env.deps, t.id)))
        env.eng.cancel("w1", t.id)
        return hb

    monkeypatch.setattr(gitops, "safe_hand_back", hand_back)
    assert worker.run_task(t, env.deps).status == "cancelled"
    assert seen == [True] and not os.path.exists(worker._pushed_path(env.deps, t.id))


# M1: the hand back's temporary ref


def test_the_hand_back_ref_is_not_deleted_under_a_newer_attempt(env, monkeypatch):
    t = submit(env, "Fix it", name="red")
    cache, ref = cache_of(env, t), f"refs/runs/{t.id}"
    cache.fetch()
    git("-C", cache.path, "update-ref", ref, "main")
    guard, asked = worker._PushGuard(cache, lambda: None), threading.Event()
    real_lock, real_drop = repocache.RepoCache.lock, repocache.RepoCache.drop_ref

    def lock(self):
        if threading.current_thread() is not threading.main_thread():
            asked.set()
        return real_lock(self)

    def drop_ref(self, name):
        real_drop(self, name)
        asked.set()

    monkeypatch.setattr(repocache.RepoCache, "lock", lock)
    monkeypatch.setattr(repocache.RepoCache, "drop_ref", drop_ref)
    with cache.lock():  # the newer attempt, between its import and its push
        th = threading.Thread(target=guard.drop_ref, args=(ref,), daemon=True)
        th.start()
        assert asked.wait(30)
        assert head(cache.path, ref)
    join(th)
    assert not head(cache.path, ref)


def test_a_hand_back_ref_left_behind_does_not_block_the_next_gate(penv):
    env = penv
    env.eng.submit("w1", env.remote, "plan the login fix", "claude", "main", owner=env.chris, name="red")
    t = env.eng.claim()
    cache = cache_of(env, t)
    cache.fetch()
    git("-C", cache.path, "update-ref", f"refs/runs/{t.id}", "main")
    r = worker.run_task(t, env.deps)
    assert r.status == "waiting", r.error


# M2: a rename that cannot be undone


def failing_rename(env, block, others, persists):
    """Both ways of renaming the checkout's branch fail, and meanwhile another live run takes the old
    name; `persists` keeps git failing after that."""
    real, failed = worker._Sandbox.sh, []

    def sh(self, command, extra=None):
        if "rename" in command:
            if not others:
                others.append(env.eng.submit("w1", env.remote, "x", "claude", "main", owner=env.chris, name="red"))
            raise RuntimeError("refused")
        if command[:3] == ["git", "branch", "-m"] and (persists or not failed):
            failed.append(1)
            raise RuntimeError("refused")
        return real(self, command, extra)

    block.setattr(worker._Sandbox, "sh", sh)


@pytest.mark.parametrize("persists", [False, True])
def test_hand_back_uses_only_the_name_the_database_holds(env, persists):
    env.deps.settings.retain_hours = 0
    taken_on_origin(env)
    theirs = head(env.origin, RED)
    t = submit(env, "Fix it", name="red")
    with pytest.MonkeyPatch.context() as block:
        failing_rename(env, block, others := [], persists)
        r = worker.run_task(t, env.deps)
    assert others[0].name == "red" and r.name == "red_2"
    assert head(env.origin, RED) == theirs
    if not persists:
        assert (r.status, r.result["branch"], r.result["pushed"]) == ("done", RED + "-2", True), r.error
        return
    assert r.status == "failed" and "could not rename the session branch from red to red_2" in r.error
    assert os.path.isdir(run_dir(env, t)) and row(env, t.id)["retain_until"]
    env.eng.cancel("w1", others[0].id)
    r = nudge(env, t)
    assert (r.status, r.result["branch"], r.result["pushed"]) == ("done", RED + "-2", True), r.error


def test_a_resumed_rename_never_leaves_the_attempt_on_another_runs_name(env):
    taken_on_origin(env)
    t = submit(env, "Fix it", name="red")
    with pytest.MonkeyPatch.context() as block:
        real = worker._Sandbox.sh

        def sh(self, command, extra=None):
            if "rename" in command:
                worker.stop_attempts(env.deps)  # the database has red_2, the checkout red
            return real(self, command, extra)

        block.setattr(worker._Sandbox, "sh", sh)
        worker.run_task(t, env.deps)
    git("-C", env.origin, "update-ref", "-d", f"refs/heads/{RED}")  # nothing on origin guards `red` now
    with pytest.MonkeyPatch.context() as block:
        failing_rename(env, block, [], persists=True)
        r = nudge(env, t)
    assert r.status == "failed" and r.name == "red_2", r.result
    assert RED not in branches(env.origin) and os.path.isdir(run_dir(env, t))


# M3 and the other records: an older attempt writes and deletes nothing of a newer one


@pytest.mark.parametrize("newer", ["published", "pushed"])
def test_an_abandoned_attempt_keeps_the_newer_publish_marker(env, monkeypatch, newer):
    t = submit(env, "Fix it", name="red")
    cache, real, want = cache_of(env, t), gitops.safe_hand_back, []

    def hand_back(*a, **kw):
        hb = real(*a, **kw)
        nudged_and_claimed_again(env, t.id)
        with cache.lock():
            if newer == "published":
                git("-C", cache.path, "update-ref", worker._pub_ref(t.id), "main")
            else:  # pushed, not published: nothing to compare with but the push record
                newer_commit = files._git(cache, ["commit-tree", "main^{tree}", "-p", "main", "-m", "newer"])
                worker._record_push(env.deps, cache, t.id, newer_commit.stdout.strip(), RED)
        want.append(worker._published(cache, t.id))
        return hb

    monkeypatch.setattr(gitops, "safe_hand_back", hand_back)
    worker.run_task(t, env.deps)
    assert worker._published(cache, t.id) == want[0]


@pytest.mark.parametrize("record", ["cloning", "renaming"])
def test_an_older_attempt_keeps_the_newer_attempts_record(env, monkeypatch, record):
    if record == "renaming":
        taken_on_origin(env)
    t = submit(env, "Fix it", name="red")
    real = worker._Sandbox.sh
    path = (worker._cloning_path if record == "cloning" else worker._renaming_path)(env.deps, t.id)

    def sh(self, command, extra=None):
        real(self, command, extra)
        if ("create" if record == "cloning" else "rename") in command:
            nudged_and_claimed_again(env, t.id)
            if record == "cloning":
                worker._mark_cloning(env.deps, t.id)
            else:
                worker._record_renaming(env.deps, t.id, "newer")

    monkeypatch.setattr(worker._Sandbox, "sh", sh)
    worker.run_task(t, env.deps)
    assert os.path.exists(path)
    if record == "renaming":
        with open(path) as f:
            assert f.read() == "newer"


# P1: a merge of the edits cut after it wrote files and before HEAD moved

NEW = "docs/new.md"


def two_edits(env):
    """A gate whose edits change README.md and add docs/new.md."""
    env.gate = t = gated(env)
    cache = cache_of(env, t)
    gate = filestore.get(env.store, t.id)["sha"]
    for path, text in (("README.md", "edited text\n"), (NEW, "new text\n")):
        sha, edited = files.write_file(cache, t.id, gate, path, text)
        filestore.set_edits(env.store, t.id, sha, edited)
    return t


def cut_the_merge(env, t, upper=False):
    """git is killed by the filter of the last file it writes: the others are there, HEAD has not moved.
    With `upper`, a filter also changes the other files' content in the checkout."""
    checkout, flag = run_dir(env, t), env.tmp / "kill-once"
    script = env.tmp / "kill-git.sh"
    script.write_text(f"#!/bin/sh\nif [ -e {flag} ]; then rm {flag}; kill -9 $PPID; fi\nexec cat\n")
    script.chmod(0o755)
    flag.write_text("")
    git("config", "filter.cut.smudge", str(script), cwd=checkout)
    git("config", "filter.cut.clean", "cat", cwd=checkout)
    attributes = f"{NEW} filter=cut\n"
    if upper:
        git("config", "filter.up.smudge", "tr a-z A-Z", cwd=checkout)
        git("config", "filter.up.clean", "tr A-Z a-z", cwd=checkout)
        attributes += "README.md filter=up\n"
    os.makedirs(os.path.join(checkout, ".git", "info"), exist_ok=True)
    with open(os.path.join(checkout, ".git", "info", "attributes"), "a") as f:
        f.write(attributes)


def read(env, t, path):
    with open(os.path.join(run_dir(env, t), path)) as f:
        return f.read()


def write(env, t, path, text):
    with open(os.path.join(run_dir(env, t), path), "w") as f:
        f.write(text)


@pytest.mark.parametrize("state", ["whole", "half written", "filtered"])
def test_a_cut_merge_of_the_edits_is_finished(penv, state):
    env = penv
    t = two_edits(env)
    cut_the_merge(env, t, upper=state == "filtered")
    assert resume(env).status == "failed"
    readme = "EDITED TEXT\n" if state == "filtered" else "edited text\n"
    assert read(env, t, "README.md") == readme and not os.path.exists(os.path.join(run_dir(env, t), NEW))
    if state == "half written":
        write(env, t, "README.md", "edi")
        os.makedirs(os.path.join(run_dir(env, t), "docs"), exist_ok=True)
        write(env, t, NEW, "ne")
    write(env, t, "notes.txt", "mine\n")  # not a path the merge writes
    r = nudge(env, t)
    assert r.status == "done", r.error
    assert prompts(env, t).count("Before approving, the user edited these files") == 1
    assert (read(env, t, "README.md"), read(env, t, NEW)) == (readme, "new text\n")
    assert read(env, t, "notes.txt") == "mine\n"
    assert filestore.get(env.store, t.id)["edits"] is None


@pytest.mark.parametrize("where", ["changed", "added"])
def test_a_local_change_on_a_path_of_the_edits_is_never_undone(penv, where):
    env = penv
    t = two_edits(env)
    path = "README.md" if where == "changed" else NEW
    os.makedirs(os.path.join(run_dir(env, t), "docs"), exist_ok=True)
    write(env, t, path, "the agent's own\n")
    assert resume(env).status == "failed"
    assert nudge(env, t).status == "failed"
    assert read(env, t, path) == "the agent's own\n"


# P2: what another run may hold too is never taken as pushed by this run


def quiet_agent(env):
    """The fake agent leaves the checkout as it found it, so its run has no commit."""
    claude = env.tmp / "bin" / "claude"
    works = claude.read_text()
    claude.write_text(works.replace('open("out.txt", "a").write(prompt + "\\n")', "pass"))
    return lambda: claude.write_text(works)


@pytest.mark.parametrize("record", ["written now", "left by an earlier worker"])
def test_a_push_of_the_base_never_adopts_another_runs_branch(env, monkeypatch, record):
    b = submit(env, "Fix it", name="red")
    works = quiet_agent(env)
    with pytest.MonkeyPatch.context() as block:
        block.setattr(repocache.RepoCache, "push", lambda self, *a, **kw: False)  # origin refuses or is down
        r = worker.run_task(b, env.deps)
    assert r.status == "done" and r.result["pushed"] is False, r.error
    c = submit(env, "Fix it", name="red")
    assert worker.run_task(c, env.deps).result["branch"] == RED
    theirs = head(env.origin, RED)
    assert theirs == head(env.origin, "main")
    if record != "written now":
        worker._replace_file(worker._pushed_path(env.deps, b.id), f"{theirs} {RED}\n")
    works()
    r = nudge(env, b)
    assert (r.status, r.name) == ("done", "red_2"), r.error
    assert head(env.origin, RED) == theirs


def test_publishing_no_commit_never_takes_another_runs_branch(env):
    env.gate = t = submit(env, "plan it", name="red")
    works = quiet_agent(env)
    assert worker.run_task(t, env.deps).status == "waiting"
    git("-C", env.origin, "update-ref", f"refs/heads/{RED}", "main")  # another run's, at the same commit
    theirs = head(env.origin, RED)
    filestore.request_publish(env.store, t.id)
    assert worker.publish_pending(env.deps) is True
    assert filestore.get(env.store, t.id)["pushed"] is False
    works()
    r = resume(env)
    assert (r.status, r.name) == ("done", "red_2"), r.error
    assert head(env.origin, RED) == theirs


# P3: an exception that leaves the run for the supervisor to fail keeps its records


def test_a_run_that_could_not_be_recorded_keeps_its_branch(env, monkeypatch):
    env.eng.worker_id = env.deps.worker_id = "w"
    connected(env, monkeypatch)
    claude = env.tmp / "bin" / "claude"  # the agent pushes the branch itself, then asks to go on
    claude.write_text(claude.read_text().replace(
        'text = "Plan ready. Reply approve to start"',
        'text = "Plan ready. Reply approve to start"; import subprocess; subprocess.run("git add -A && git -c '
        f'user.name=a -c user.email=a@x commit -qm x && git push -q {env.origin} HEAD:{RED}", shell=True)', 1))
    t = submit(env, "plan it", name="red")

    def busy(*a, **kw):
        raise sqlite3.OperationalError("database is locked")

    with pytest.MonkeyPatch.context() as block:
        block.setattr(worker, "_move", busy)
        supervisor._attempt(t, env.deps, [])
    assert row(env, t.id)["status"] == "failed"
    assert worker._load_branch_before(env.deps, t.id) == ""
    r = nudge(env, t)
    assert (r.status, r.name, r.result["branch"]) == ("done", "red", RED), r.error


def test_a_stop_during_the_finalizer_keeps_the_checkout(env, monkeypatch):
    env.deps.settings.retain_hours = 0
    t = submit(env, "Fix it", name="red")

    def broke(task, deps, checkout, box):
        os.makedirs(checkout)
        raise RuntimeError("boom")

    monkeypatch.setattr(worker, "_run_task", broke)
    monkeypatch.setattr(worker, "_forget_unstarted", lambda *a: worker.stop_attempts(env.deps))
    with pytest.raises(RuntimeError):
        worker.run_task(t, env.deps)
    assert row(env, t.id)["error"] == worker.STOPPED and os.path.isdir(run_dir(env, t))


# Q1: the main thread never waits long for the database once it may have to stop


class Runs:
    def __init__(self, run):
        self.run = run

    def wait_free(self, seconds):
        return True

    def __len__(self):
        return 0


@pytest.mark.parametrize("write", ["unclaim", "fail"])
def test_a_busy_database_does_not_hold_up_a_stop(env, write):
    env.eng.worker_id = env.deps.worker_id = "gone"
    env.eng.submit("w1", env.remote, "Fix it", "claude", "main", owner=env.chris, name="red")
    other = sqlite3.connect(env.store.path, check_same_thread=False)
    signals, stranded, ran, real = [], [], [], env.eng.claim

    def claim():
        task = real()
        other.execute("BEGIN IMMEDIATE")  # someone else is writing
        if write == "unclaim":
            signals.append(15)
        return task

    def no_thread(task, attempt):
        ran.append(task)
        raise RuntimeError("can't start new thread")

    env.eng.claim = claim
    th = threading.Thread(target=supervisor._claim_loop, daemon=True,
                          args=(env.deps, Runs(no_thread), 1, 0.01, lambda: bool(ran), signals, stranded))
    th.start()
    try:
        th.join(10)  # far less than the database's own 30 s
        assert not th.is_alive()
    finally:
        other.rollback()
        join(th)
    tid = env.store.query("SELECT id FROM tasks")[0]["id"]
    assert row(env, tid)["status"] == "running"
    assert [name for name, status in recovery.recover(env.deps)] == ["red"]
    r = row(env, tid)
    assert (r["status"], r["recoveries"], r["reopens"] or 0, r["answer"], r["error"]) == ("queued", 0, 0, None, None)
    assert not [e for e in env.eng.events(tid) if e["kind"] == "notice"]


# Q2 and Q3: check and act in one


def test_an_older_attempt_leaves_the_newer_attempts_git_locks(env, monkeypatch):
    t = submit(env, "Fix it", name="red")
    assert worker.run_task(t, env.deps).status == "done"
    env.eng.reopen(t.id, env.chris, "more")
    claimed = env.eng.claim()
    git_dir = os.path.join(run_dir(env, t), ".git")
    lock, real, done = os.path.join(git_dir, "index.lock"), os.listdir, []

    def listdir(path="."):
        if path == git_dir and not done:  # after the ownership check, before the removal
            done.append(1)
            nudged_and_claimed_again(env, t.id)
            open(lock, "w").close()
        return real(path)

    monkeypatch.setattr(os, "listdir", listdir)
    worker.run_task(claimed, env.deps)
    assert done and os.path.exists(lock)


def test_an_older_attempt_never_deletes_the_newer_attempts_dirs(env, monkeypatch):
    t = submit(env, "Fix it", name="red")
    checkout, state = run_dir(env, t), state_root(run_dir(env, t))
    for d in (checkout, state):
        os.makedirs(d)
    real, done = shutil.rmtree, []

    def rmtree(path, *a, **kw):
        if not done and (path == checkout or os.path.basename(path).startswith(".trash-")):
            done.append(1)  # the newer attempt takes over just as the older one deletes
            nudged_and_claimed_again(env, t.id)
            for d in (checkout, state):
                os.makedirs(d, exist_ok=True)
                open(os.path.join(d, "newer"), "w").close()
        real(path, *a, **kw)

    monkeypatch.setattr(shutil, "rmtree", rmtree)
    worker.run_task(t, env.deps)
    assert done and os.path.exists(os.path.join(checkout, "newer")) and os.path.exists(os.path.join(state, "newer"))


def test_dirs_detached_and_never_deleted_are_swept(env, monkeypatch):
    t = submit(env, "Fix it", name="red")
    checkout = run_dir(env, t)
    os.makedirs(checkout)
    os.makedirs(state_root(checkout))

    def trash():
        roots = [env.deps.settings.work_dir, os.path.dirname(state_root(checkout))]
        return [n for root in roots for n in os.listdir(root) if n.startswith(".trash-")]

    with pytest.MonkeyPatch.context() as block:
        block.setattr(worker, "_drop_detached", lambda paths: None)  # the worker dies before the delete
        assert worker.run_task(t, env.deps).status == "done"
    assert len(trash()) >= 2
    worker.upkeep(env.deps)
    assert trash() == []


# S1: a branch the run itself handed back with no commits is still its own

QUIET = '''#!{py}
import json, os, sys
text = json.loads(sys.stdin.readline())["message"]["content"]
def say(obj):
    print(json.dumps(obj), flush=True)
os.makedirs(os.path.join(os.environ["HOME"], ".claude", "projects", "-work"), exist_ok=True)
open(os.path.join(os.environ["HOME"], ".claude", "projects", "-work", "s_abc.jsonl"), "a").close()
say({{"type": "user", "isReplay": True, "message": {{"role": "user", "content": text}}}})
plan = "plan it" in text
say({{"type": "result", "session_id": "s_abc", "is_error": False,
     "result": "Plan ready. Reply approve to start" if plan else "nothing to change"}})
'''


@pytest.mark.parametrize("own", [True, False])
def test_publishing_a_branch_handed_back_without_commits(env, own):
    (env.tmp / "bin" / "claude").write_text(QUIET.format(py=sys.executable))
    if own:
        t = submit(env, "Look around", name="red")
        r = worker.run_task(t, env.deps)
        assert r.status == "done" and r.result["pushed"] is True, r.error
        r = nudge(env, t, "plan it")
    else:  # another run's branch stands at the base under this run's name
        t = submit(env, "plan it", name="red")
        git("push", "-q", env.origin, f"main:{RED}", cwd=str(env.tmp / "seed"))
        r = worker.run_task(t, env.deps)
    assert r.status == "waiting", r.error
    assert head(env.origin, RED) == head(env.origin, "main")
    filestore.request_publish(env.store, t.id)
    assert worker.publish_pending(env.deps)
    assert bool(filestore.get(env.store, t.id)["pushed"]) is own
