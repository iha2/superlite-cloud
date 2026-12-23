"""Worker wiring for per-user git host credentials: identity, token file, PR hand-off."""
import fcntl
import os
import re
import stat
import subprocess
import time

import pytest

from slcloud import githosts, gitops, hostapi, pullrequest, worker
from slcloud.githost_types import Account
from slcloud.sandbox import ProcessRunner
from test_worker import env, submit  # noqa: F401 - fixtures and helpers shared with test_worker

TOKEN = "ghp_secret1234abcd"


class Spy(ProcessRunner):
    """Records each job; `on_agent` runs when the agent (claude) job starts."""

    def __init__(self):
        super().__init__()
        self.jobs, self.on_agent, self.seen = [], None, {}

    def start(self, job, **kw):
        self.jobs.append(job)
        for m in job.mounts:
            if m.path == worker.GIT_TOKEN_DIR:
                f = os.path.join(m.host, "git-token")
                self.seen.setdefault("dir_mode", stat.S_IMODE(os.stat(m.host).st_mode))
                self.seen.setdefault("file_mode", stat.S_IMODE(os.stat(f).st_mode))
                self.seen.setdefault("content", open(f).read())
        if job.command and job.command[0] == "claude" and self.on_agent:
            self.on_agent(job)
        return super().start(job, **kw)


@pytest.fixture
def gh(env, monkeypatch):  # noqa: F811
    env.spy = env.deps.runner = Spy()
    env.hand_offs = []

    def fake_hand_off(cred, host, handle, repo_url, branch, base, pushed, push_msg, http):
        env.hand_offs.append(dict(cred=cred, host=host, handle=handle, branch=branch, base=base,
                                  pushed=pushed, http=http))
        if cred is None:
            return [("notice", {"text": f"No GitHub credential for {handle}"})]
        return [("pr", {"host": "github", "url": "https://github.com/acme/web/pull/7", "number": 7})]

    monkeypatch.setattr(pullrequest, "hand_off", fake_hand_off)
    real_hb = gitops.safe_hand_back

    def hb_local(*a, git_env=None, **k):
        # the push env would replace the test's local-remote git config: record it, never use it
        env.hb_env = git_env
        return real_hb(*a, **k)

    monkeypatch.setattr(gitops, "safe_hand_back", hb_local)
    env.creds = githosts.GitCreds(env.store, env.deps.vault,
                                  lambda h, t, e: Account("octo", "Octo Cat", [], None))
    return env


def connect(env, email=None):
    env.creds.save(env.chris, "github", TOKEN, email)


def tokdir(env, t):
    """The task's token dir: every attempt gets its own <task dir>/<attempt-id> inside it."""
    return os.path.join(env.deps.settings.data_dir, "gitcreds", t.id)


def attempt_token(env, t, text):
    """The attempt's token file named in `text`: <data_dir>/gitcreds/<task>/<32 hex>/git-token."""
    m = re.search(re.escape(tokdir(env, t)) + r"/([0-9a-f]{32})/git-token", text)
    assert m, text
    return m.group(0)


def cfg(job):
    n = int(job.env["GIT_CONFIG_COUNT"])
    return {job.env[f"GIT_CONFIG_KEY_{i}"]: job.env[f"GIT_CONFIG_VALUE_{i}"] for i in range(n)}


def test_sandbox_env_has_identity_without_cred(gh):
    t = submit(gh, "Fix the login redirect")
    assert worker.run_task(t, gh.deps).status == "done"
    c = cfg(gh.spy.jobs[-1])
    assert c["user.name"] == "chris" and c["user.email"] == "chris@example.com"
    assert not any(k.startswith("credential.") for k in c) and "GH_TOKEN" not in gh.spy.jobs[-1].env
    assert not gh.spy.seen


def test_sandbox_env_helper_with_cred(gh):
    connect(gh)
    t = submit(gh, "Fix the login redirect")
    assert worker.run_task(t, gh.deps).status == "done"
    job = [j for j in gh.spy.jobs if j.command[0] == "claude"][0]
    c = cfg(job)
    assert c["user.name"] == "Octo Cat" and c["user.email"] == "chris@example.com"
    helper = c["credential.https://github.com.helper"]
    assert attempt_token(gh, t, helper) and "x-access-token" in helper and TOKEN not in helper
    assert job.env["GH_TOKEN"] == TOKEN


def test_token_file_mount_ro(gh):
    connect(gh)
    t = submit(gh, "Fix the login redirect")
    worker.run_task(t, gh.deps)
    job = [j for j in gh.spy.jobs if j.command[0] == "claude"][0]
    m = [m for m in job.mounts if m.path == "/run/slcloud-git"]
    assert len(m) == 1 and m[0].read_only is True
    assert os.path.dirname(m[0].host) == tokdir(gh, t) and re.fullmatch(r"[0-9a-f]{32}", os.path.basename(m[0].host))
    assert worker.GIT_TOKEN_PATH == "/run/slcloud-git/git-token"
    assert gh.spy.seen == {"dir_mode": 0o700, "file_mode": 0o400, "content": TOKEN}


def test_token_dir_removed_after_run(gh, monkeypatch):
    connect(gh)
    t = submit(gh, "Fix the login redirect")
    assert worker.run_task(t, gh.deps).status == "done"
    assert not os.path.exists(tokdir(gh, t))
    # on error: the hand back blows up with the token in its message
    t2 = submit(gh, "Fix the signup")

    def boom(*a, **k):
        assert os.path.exists(tokdir(gh, t2))
        raise RuntimeError(f"push said {TOKEN}")

    monkeypatch.setattr(gitops, "safe_hand_back", boom)
    r = worker.run_task(t2, gh.deps)
    assert r.status == "failed"
    assert not os.path.exists(tokdir(gh, t2))
    assert TOKEN not in r.error and "boom" not in r.error


def test_secrets_include_git_token(gh, monkeypatch):
    connect(gh)
    t = submit(gh, "Fix the login redirect")
    monkeypatch.setattr(gitops, "safe_hand_back",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError(f"denied {TOKEN}")))
    r = worker.run_task(t, gh.deps)
    assert r.status == "failed" and TOKEN not in r.error and "denied" in r.error


def test_done_opens_pr_event_and_result_pr_url(gh):
    connect(gh)
    t = submit(gh, "Fix the login redirect")
    r = worker.run_task(t, gh.deps)
    assert r.status == "done", r.error
    assert r.result["pr_url"] == "https://github.com/acme/web/pull/7"
    prs = [e for e in gh.eng.events(t.id) if e["kind"] == "pr"]
    assert prs and prs[0]["data"]["number"] == 7
    h = gh.hand_offs[0]
    assert h["host"] == "github" and h["handle"] == "chris" and h["cred"].token == TOKEN
    assert h["base"] == "main" and h["pushed"] is True and callable(h["http"])
    assert TOKEN not in str(r.result)


def test_no_cred_notice(gh):
    t = submit(gh, "Fix the login redirect")
    r = worker.run_task(t, gh.deps)
    assert r.status == "done" and "pr_url" not in r.result
    notes = [e["data"]["text"] for e in gh.eng.events(t.id) if e["kind"] == "notice"]
    assert any("No GitHub credential for chris" in n for n in notes)
    assert gh.hand_offs[0]["cred"] is None and gh.hand_offs[0]["host"] == "github"


def test_hand_off_failure_does_not_fail_run(gh, monkeypatch):
    monkeypatch.setattr(pullrequest, "hand_off", lambda *a, **k: 1 / 0)
    r = worker.run_task(submit(gh, "Fix the login redirect"), gh.deps)
    assert r.status == "done" and "pr_url" not in r.result


def test_agent_already_pushed_branch(gh, monkeypatch):
    connect(gh)
    seen = {}

    def agent_pushes(job):
        br = subprocess.run(["git", "-C", job.workdir, "rev-parse", "--abbrev-ref", "HEAD"],
                            capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(["git", "-C", job.workdir, "push", "-q", gh.origin, f"HEAD:refs/heads/{br}"],
                       check=True, capture_output=True)
        seen["branch"] = br

    gh.spy.on_agent = agent_pushes
    real = gitops.safe_hand_back

    def spy_hb(cache, run_dir, name, task_id, own, rename, commit, log, bundle_dir, live=None,
               git_env=None, member_push_failed=None):
        seen.update(own=own, name=name, tip=cache.tip(seen["branch"]), git_env=git_env)
        return real(cache, run_dir, name, task_id, own, rename, commit, log, bundle_dir, live=live)

    monkeypatch.setattr(gitops, "safe_hand_back", spy_hb)
    t = submit(gh, "Fix the login redirect")
    r = worker.run_task(t, gh.deps)
    assert r.status == "done", r.error
    assert seen["tip"], "cache was fetched before hand back"
    assert seen["name"] in seen["own"]
    assert r.result["branch"] == seen["branch"] and r.result["pushed"] is True
    assert not [e for e in gh.eng.events(t.id) if e["kind"] == "rename"]
    gi = seen["git_env"]
    assert gi["GH_TOKEN"] == TOKEN
    assert attempt_token(gh, t, gi["GIT_CONFIG_VALUE_2"])


def test_git_identity_unsupported_host(gh):
    t = submit(gh, "Fix the login redirect")
    t.repo = "https://gitlab.com/acme/web"
    cred, e, host = worker.git_identity(gh.deps, t)
    assert cred is None and host is None and e["GIT_CONFIG_VALUE_0"] == "chris"


class _DockerLike:
    def workdir_for(self, workdir):
        return "/work"


def test_process_runner_helper_uses_host_token_path(gh):
    connect(gh)
    t = submit(gh, "Fix the login redirect")
    _, e, _ = worker.git_identity(gh.deps, t)  # ProcessRunner: no container, no /run mount
    host_file = attempt_token(gh, t, e["GIT_CONFIG_VALUE_2"])
    assert open(host_file).read() == TOKEN and worker.GIT_TOKEN_PATH not in e["GIT_CONFIG_VALUE_2"]
    gh.deps.runner = _DockerLike()
    _, e, _ = worker.git_identity(gh.deps, t)
    assert "/run/slcloud-git/git-token" in e["GIT_CONFIG_VALUE_2"] and host_file not in e["GIT_CONFIG_VALUE_2"]


def test_commit_author_uses_github_name(gh):
    connect(gh)
    t = submit(gh, "Fix the login redirect")
    r = worker.run_task(t, gh.deps)
    assert r.status == "done", r.error
    out = subprocess.run(["git", "-C", gh.origin, "log", "-1", "--format=%an <%ae>|%cn <%ce>", r.result["branch"]],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == "Octo Cat <chris@example.com>|superlite <superlite@localhost>"


def test_unreachable_origin_check_does_not_fail_run(gh, monkeypatch):
    connect(gh)
    t = submit(gh, "Fix the login redirect")

    real, calls = worker.repocache.RepoCache.fetch, []

    def down(self):
        calls.append(1)
        if gitops_started(t):  # only the pre-hand-back check, after the run started
            raise RuntimeError("origin unreachable")
        return real(self)

    gitops_started = lambda t: os.path.exists(tokdir(gh, t)) and gh.spy.jobs and any(  # noqa: E731
        j.command and j.command[0] == "claude" for j in gh.spy.jobs)
    monkeypatch.setattr(worker.repocache.RepoCache, "fetch", down)
    r = worker.run_task(t, gh.deps)
    assert r.status == "done", r.error
    assert not os.path.exists(tokdir(gh, t))


def test_odd_profile_name_does_not_fail_run(gh, monkeypatch):
    connect(gh)
    gh.creds = githosts.GitCreds(gh.store, gh.deps.vault, lambda h, t, e: Account("octo", "Bad\nName", [], None))
    gh.deps.gitcreds = gh.creds
    t = submit(gh, "Fix the login redirect")
    r = worker.run_task(t, gh.deps)
    assert r.status == "done", r.error


BB_TOKEN = "ATATTbbsecret1234567890abcd"


def bb_connect(env, atlassian="ada@atlassian.io"):
    env.creds.save(env.chris, "bitbucket", BB_TOKEN, atlassian)


def bb_task(env):
    t = submit(env, "Fix the login redirect")
    t.repo = "https://bitbucket.org/acme/web"
    return t


def test_bitbucket_run_gets_cred_and_env(gh):
    bb_connect(gh)
    t = bb_task(gh)
    cred, e, host = worker.git_identity(gh.deps, t)
    assert host == "bitbucket" and cred.host == "bitbucket" and cred.username == "x-bitbucket-api-token-auth"
    assert e["BKT_TOKEN"] == BB_TOKEN and e["BKT_USERNAME"] == "ada@atlassian.io"
    assert e["BKT_HOST"] == "https://bitbucket.org"
    n = int(e["GIT_CONFIG_COUNT"])
    c = {e[f"GIT_CONFIG_KEY_{i}"]: e[f"GIT_CONFIG_VALUE_{i}"] for i in range(n)}
    helper = c["credential.https://bitbucket.org.helper"]
    assert BB_TOKEN not in helper and "x-bitbucket-api-token-auth" in helper
    import shutil
    shutil.rmtree(tokdir(gh, t), ignore_errors=True)


def test_commit_email_is_member_email_for_bitbucket(gh):
    bb_connect(gh)
    t = bb_task(gh)
    cred, e, _ = worker.git_identity(gh.deps, t)
    n = int(e["GIT_CONFIG_COUNT"])
    c = {e[f"GIT_CONFIG_KEY_{i}"]: e[f"GIT_CONFIG_VALUE_{i}"] for i in range(n)}
    assert c["user.email"] == "chris@example.com" and cred.email == "ada@atlassian.io"
    import shutil
    shutil.rmtree(tokdir(gh, t), ignore_errors=True)


def test_bitbucket_author_override_keeps_factory_committer(gh, monkeypatch):
    bb_connect(gh)
    t = submit(gh, "Fix the login redirect")
    monkeypatch.setattr(hostapi, "host_for_repo", lambda url: "bitbucket")
    r = worker.run_task(t, gh.deps)
    assert r.status == "done", r.error
    out = subprocess.run(["git", "-C", gh.origin, "log", "-1", "--format=%an <%ae>|%cn <%ce>", r.result["branch"]],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out.endswith("<chris@example.com>|superlite <superlite@localhost>"), out


def test_github_commit_email_is_member_email(gh):
    """Spec: the commit email is the member's cloud email for every host, not the credential's."""
    connect(gh, email="other@example.com")
    t = submit(gh, "Fix the login redirect")
    r = worker.run_task(t, gh.deps)
    assert r.status == "done", r.error
    out = subprocess.run(["git", "-C", gh.origin, "log", "-1", "--format=%ae|%ce", r.result["branch"]],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == "chris@example.com|superlite@localhost"


def test_commit_email_follows_member_email_change(gh):
    from slcloud import members
    connect(gh, email="other@example.com")
    members.set_email(gh.store, gh.chris, "chris.new@example.com")
    t = submit(gh, "Fix the login redirect")
    r = worker.run_task(t, gh.deps)
    assert r.status == "done", r.error
    out = subprocess.run(["git", "-C", gh.origin, "log", "-1", "--format=%ae|%ce", r.result["branch"]],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert out == "chris.new@example.com|superlite@localhost"


def test_commit_email_falls_back_to_credential_email():
    class C:
        host, email = "github", "cred@example.com"
    assert worker._commit_email(C(), "") == "cred@example.com"
    assert worker._commit_email(C(), "m@example.com") == "m@example.com"
    assert worker._commit_email(None, "m@example.com") == "m@example.com"


def _stale(env, task_id, attempt="a" * 32, age=0, lock=True):
    d = os.path.join(env.deps.settings.data_dir, "gitcreds", task_id, attempt)
    os.makedirs(d, mode=0o700)
    if lock:
        open(os.path.join(d, "lock"), "w").close()
    with open(os.path.join(d, "git-token"), "w") as f:
        f.write(TOKEN)
    os.chmod(os.path.join(d, "git-token"), 0o400)
    if age:
        old = time.time() - age
        for p in os.listdir(d):
            os.utime(os.path.join(d, p), (old, old))
        os.utime(d, (old, old))
    return d


def test_worker_start_reaps_abandoned_token_dirs(gh):
    """A worker killed mid-run (OOM, SIGKILL) never reaches _run_task's finally, and its flock died
    with it: the sweep deletes every attempt dir whose lock it can take, and keeps one whose lock is
    held (a live attempt, here held by the test), whatever the task's DB status."""
    finished = submit(gh, "Done earlier")
    gh.eng.transition(finished.id, "cancelled")
    old = 11 * 60  # past the young-dir guard
    keep, gone = _stale(gh, finished.id, "b" * 32, age=old), _stale(gh, finished.id, age=old)
    orphan = _stale(gh, "no-such-task", age=old)
    fd = os.open(os.path.join(keep, "lock"), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert worker.loop_once(gh.deps) is False  # first loop: housekeeping, nothing queued
        assert not os.path.exists(gone) and not os.path.exists(os.path.dirname(orphan))
        assert os.path.exists(os.path.join(keep, "git-token"))
        assert stat.S_IMODE(os.stat(keep).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(os.path.join(keep, "git-token")).st_mode) == 0o400
    finally:
        os.close(fd)
    worker._reap_token_dirs(gh.deps)  # lock released: abandoned now
    assert not os.path.exists(os.path.dirname(keep))


def test_reaper_lockless_dir_kept_until_old(gh):
    """A dir with no lock file (an attempt between mkdir and taking its lock) is kept while young,
    and deleted once older than 10 minutes."""
    young = _stale(gh, "t-young", lock=False)
    old = _stale(gh, "t-old", lock=False, age=11 * 60)
    worker._reap_token_dirs(gh.deps)
    assert os.path.exists(os.path.join(young, "git-token")) and not os.path.exists(old)


def test_attempts_of_one_task_get_own_dirs(gh, monkeypatch):
    """Two attempts of one task (the first paused, the next claimed by another worker) each get a
    dir of their own: the first attempt's cleanup leaves the second's token in place."""
    connect(gh)
    t = submit(gh, "Fix the login redirect")
    seen, other = [], {}

    def hb(*a, git_env=None, **k):
        seen.append(attempt_token(gh, t, git_env["GIT_CONFIG_VALUE_2"]))
        if len(seen) == 1:  # while attempt 1 is still running, attempt 2 starts and writes its token
            cred, e, _ = worker.git_identity(gh.deps, t, token_dir=worker._attempt_dir(gh.deps, t.id))
            other["file"] = attempt_token(gh, t, e["GIT_CONFIG_VALUE_2"])
        raise RuntimeError("stop")

    monkeypatch.setattr(gitops, "safe_hand_back", hb)
    worker.run_task(t, gh.deps)
    assert seen and other["file"] != seen[0]
    assert not os.path.exists(os.path.dirname(seen[0]))
    assert open(other["file"]).read() == TOKEN


def test_attempt_holds_lock_during_run(gh, monkeypatch):
    """The attempt dir's lock is held for the whole run: the sweep running mid-run skips it."""
    connect(gh)
    t = submit(gh, "Fix the login redirect")
    seen = {}

    def hb(*a, git_env=None, **k):
        f = attempt_token(gh, t, git_env["GIT_CONFIG_VALUE_2"])
        worker._reap_token_dirs(gh.deps)
        seen["alive"] = os.path.exists(f)
        raise RuntimeError("stop")

    monkeypatch.setattr(gitops, "safe_hand_back", hb)
    worker.run_task(t, gh.deps)
    assert seen["alive"] is True
    assert not os.path.exists(tokdir(gh, t))


def test_bitbucket_token_in_secrets(gh, monkeypatch):
    bb_connect(gh)
    t = submit(gh, "Fix the login redirect")
    monkeypatch.setattr(hostapi, "host_for_repo", lambda url: "bitbucket")
    monkeypatch.setattr(gitops, "safe_hand_back",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError(f"denied {BB_TOKEN}")))
    r = worker.run_task(t, gh.deps)
    assert r.status == "failed" and BB_TOKEN not in r.error and "denied" in r.error
    assert not os.path.exists(tokdir(gh, t))


@pytest.mark.parametrize("url,want", [
    ("https://github.com/acme/web", "https://github.com/acme/web.git"),
    ("https://github.com/acme/web.git", "https://github.com/acme/web.git"),
    ("git@github.com:acme/web.git", "https://github.com/acme/web.git"),
    ("ssh://git@github.com/acme/web", "https://github.com/acme/web.git"),
    ("acme/web", "https://github.com/acme/web.git"),
    ("git@bitbucket.org:ws/r.git", "https://bitbucket.org/ws/r.git"),
    ("https://bitbucket.org/ws/r/", "https://bitbucket.org/ws/r.git"),
    ("https://gitlab.com/acme/web", None),
    ("https://github.com/acme/web/extra", None),
    ("https://github.com/acme/..", None),
])
def test_push_url_normalized(url, want):
    assert hostapi.push_url(url) == want


def agent_job(env):
    return [j for j in env.spy.jobs if j.command[0] == "claude"][0]


def test_connected_sandbox_pushes_to_host_and_names_repo(gh):
    connect(gh)
    t = submit(gh, "Fix the login redirect")
    assert worker.run_task(t, gh.deps).status == "done"
    job = agent_job(gh)
    assert cfg(job)["remote.origin.pushurl"] == "https://github.com/acme/web.git"
    assert job.env["GH_REPO"] == "acme/web"
    from types import SimpleNamespace
    assert cfg(SimpleNamespace(env=gh.hb_env))["remote.origin.pushurl"] == "https://github.com/acme/web.git"


def test_unconnected_sandbox_has_no_push_url_or_repo_vars(gh):
    t = submit(gh, "Fix the login redirect")
    assert worker.run_task(t, gh.deps).status == "done"
    job = agent_job(gh)
    assert "remote.origin.pushurl" not in cfg(job)
    assert not {"GH_REPO", "BKT_WORKSPACE", "BKT_REPO"} & set(job.env)
    assert "GIT_COMMITTER_NAME" not in job.env and gh.hb_env is None


def test_bitbucket_sandbox_names_workspace_and_repo(gh):
    bb_connect(gh)
    t = submit(gh, "Fix the login redirect")
    t.repo = "git@bitbucket.org:acme/web.git"
    cred, e, host = worker.git_identity(gh.deps, t)
    n = int(e["GIT_CONFIG_COUNT"])
    c = {e[f"GIT_CONFIG_KEY_{i}"]: e[f"GIT_CONFIG_VALUE_{i}"] for i in range(n)}
    assert c["remote.origin.pushurl"] == "https://bitbucket.org/acme/web.git"
    assert e["BKT_WORKSPACE"] == "acme" and e["BKT_REPO"] == "web" and "GH_REPO" not in e
    import shutil
    shutil.rmtree(tokdir(gh, t), ignore_errors=True)


def sha(repo, ref):
    return subprocess.run(["git", "-C", repo, "rev-parse", ref], capture_output=True, text=True,
                          check=True).stdout.strip()


def test_preexisting_branch_at_base_is_not_adopted(gh):
    connect(gh)
    main = sha(gh.origin, "main")
    subprocess.run(["git", "-C", gh.origin, "update-ref", "refs/heads/superlite/sessions/login-fix", main],
                   check=True)
    t = submit(gh, "Fix the login redirect")
    r = worker.run_task(t, gh.deps)
    assert r.status == "done", r.error
    assert r.result["branch"] != "superlite/sessions/login-fix"
    assert [e for e in gh.eng.events(t.id) if e["kind"] == "rename"]
    assert sha(gh.origin, "superlite/sessions/login-fix") == main


def test_preexisting_branch_the_agent_advanced_is_adopted(gh):
    connect(gh)
    main = sha(gh.origin, "main")
    subprocess.run(["git", "-C", gh.origin, "update-ref", "refs/heads/superlite/sessions/login-fix", main],
                   check=True)

    def agent_pushes(job):
        e = {**os.environ, **job.env}
        (open(os.path.join(job.workdir, "b.txt"), "w")).write("b\n")
        subprocess.run(["git", "-C", job.workdir, "add", "b.txt"], check=True, env=e)
        subprocess.run(["git", "-C", job.workdir, "commit", "-qm", "agent"], check=True, env=e)
        subprocess.run(["git", "-C", job.workdir, "push", "-q", gh.origin,
                        "HEAD:refs/heads/superlite/sessions/login-fix"], check=True, capture_output=True)

    gh.spy.on_agent = agent_pushes
    t = submit(gh, "Fix the login redirect")
    r = worker.run_task(t, gh.deps)
    assert r.status == "done", r.error
    assert r.result["branch"] == "superlite/sessions/login-fix"
    assert not [e for e in gh.eng.events(t.id) if e["kind"] == "rename"]


def test_agent_commit_in_sandbox_has_factory_committer(gh):
    connect(gh)

    def agent_commits(job):
        e = {**os.environ, **job.env}
        (open(os.path.join(job.workdir, "b.txt"), "w")).write("b\n")
        subprocess.run(["git", "-C", job.workdir, "add", "b.txt"], check=True, env=e)
        subprocess.run(["git", "-C", job.workdir, "commit", "-qm", "agent commit"], check=True, env=e)

    gh.spy.on_agent = agent_commits
    t = submit(gh, "Fix the login redirect")
    r = worker.run_task(t, gh.deps)
    assert r.status == "done", r.error
    out = subprocess.run(["git", "-C", gh.origin, "log", "--format=%s|%an <%ae>|%cn <%ce>", r.result["branch"]],
                         capture_output=True, text=True, check=True).stdout
    line = [ln for ln in out.splitlines() if ln.startswith("agent commit|")][0]
    assert line == "agent commit|Octo Cat <chris@example.com>|superlite <superlite@localhost>"


def test_agent_commit_author_ignores_inherited_git_author_env(gh, monkeypatch):
    # CI and some hosts export GIT_AUTHOR_*; the connected sandbox pins the member as author.
    monkeypatch.setenv("GIT_AUTHOR_NAME", "ci")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "ci@example.com")
    test_agent_commit_in_sandbox_has_factory_committer(gh)


def _notices(env, t):
    return [e["data"]["text"] for e in env.eng.events(t.id) if e["kind"] == "notice"]


def _assert_worker_fallback(env, t, r):
    assert r.status == "done", r.error
    assert "pr_url" not in r.result and not [e for e in env.eng.events(t.id) if e["kind"] == "pr"]
    assert env.hb_env is None and env.hand_offs[0]["cred"] is None  # pushed with worker credentials
    job = [j for j in env.spy.jobs if j.command[0] == "claude"][0]
    c = cfg(job)
    assert c["user.name"] == "chris" and not any(k.startswith("credential.") for k in c)
    assert "GH_TOKEN" not in job.env and not any(m.path == worker.GIT_TOKEN_DIR for m in job.mounts)
    notes = _notices(env, t)
    assert any("Could not use chris's GitHub credential" in n and "using worker credentials" in n
               for n in notes), notes
    assert not any(TOKEN in str(e["data"]) for e in env.eng.events(t.id))
    assert TOKEN not in str(r.result)


def test_undecryptable_credential_falls_back_to_worker_push(gh):
    """C6: a credential row the vault cannot unseal never fails a run that succeeds unconnected."""
    connect(gh)
    gh.store.exec("UPDATE git_credentials SET ciphertext='garbage' WHERE member=?", (gh.chris,))
    t = submit(gh, "Fix the login redirect")
    _assert_worker_fallback(gh, t, worker.run_task(t, gh.deps))


def test_token_file_write_failure_falls_back_to_worker_push(gh, monkeypatch):
    from slcloud import sandboxgit
    connect(gh)

    def nope(d, token):
        raise OSError(28, f"No space left on device: {token}")

    monkeypatch.setattr(sandboxgit, "write_token_file", nope)
    t = submit(gh, "Fix the login redirect")
    _assert_worker_fallback(gh, t, worker.run_task(t, gh.deps))


def _no_attempt_dir(deps, task_id):
    raise OSError(13, "Permission denied")


def test_credential_dir_failure_falls_back_to_worker_push(gh, monkeypatch):
    """C6: when the attempt's credential dir can't be created or locked, a connected run still
    succeeds unconnected with a notice."""
    connect(gh)
    monkeypatch.setattr(worker, "_locked_attempt", _no_attempt_dir)
    t = submit(gh, "Fix the login redirect")
    _assert_worker_fallback(gh, t, worker.run_task(t, gh.deps))


def test_credential_dir_failure_does_not_touch_unconnected_runs(gh, monkeypatch):
    """A run with no member credential never depends on the credential dir."""
    monkeypatch.setattr(worker, "_locked_attempt", _no_attempt_dir)
    t = submit(gh, "Fix the login redirect")
    r = worker.run_task(t, gh.deps)
    assert r.status == "done", r.error
    assert not any("Could not use" in n for n in _notices(gh, t))


def test_reaper_racing_attempt_lock_ends_with_valid_locked_dir(gh, monkeypatch):
    """C9: a sweep that deletes the attempt dir between creating its lock file and taking the flock
    (no age guard) must not leave the attempt holding a lock on an unlinked file."""
    monkeypatch.setattr(worker, "_LOCKLESS_AGE", -1)  # the sweep reaps any dir it can lock
    real, raced = fcntl.flock, []

    def flock(fd, op):
        if op == fcntl.LOCK_EX and not raced:  # the attempt's blocking lock: the sweep wins first
            raced.append(True)
            worker._reap_token_dirs(gh.deps)
        return real(fd, op)

    monkeypatch.setattr(fcntl, "flock", flock)
    d, fd = worker._locked_attempt(gh.deps, "t-race")
    try:
        assert raced and os.path.isdir(d)
        a, b = os.fstat(fd), os.stat(os.path.join(d, "lock"))
        assert (a.st_ino, a.st_dev) == (b.st_ino, b.st_dev)
        probe = os.open(os.path.join(d, "lock"), os.O_RDWR)
        try:
            with pytest.raises(OSError):
                real(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(probe)
    finally:
        worker._remove_attempt(d, fd)
    # a whole connected run under the same race still writes and mounts its token
    raced.clear()
    connect(gh)
    t = submit(gh, "Fix the login redirect")
    assert worker.run_task(t, gh.deps).status == "done"
    assert raced and gh.spy.seen["content"] == TOKEN


def test_reaper_keeps_young_dir_with_free_lock(gh):
    """Belt and braces: a dir younger than the lockless age is never reaped, even with a free lock."""
    young = _stale(gh, "t-young-locked")
    worker._reap_token_dirs(gh.deps)
    assert os.path.exists(os.path.join(young, "git-token"))


def _before_file(env, t):
    return os.path.join(env.deps.settings.data_dir, "gitstate", t.id, "branch-before")


def test_branch_pushed_before_a_question_is_adopted_after_resume(gh):
    """Attempt 1 pushes the session branch itself and pauses for a question; attempt 2 resumes
    without pushing. The pre-run state recorded on attempt 1 makes the hand back adopt the branch."""
    connect(gh)
    pushed = {}

    def agent_pushes_once(job):
        if pushed:
            return
        br = subprocess.run(["git", "-C", job.workdir, "rev-parse", "--abbrev-ref", "HEAD"],
                            capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(["git", "-C", job.workdir, "push", "-q", gh.origin, f"HEAD:refs/heads/{br}"],
                       check=True, capture_output=True)
        pushed["branch"] = br

    gh.spy.on_agent = agent_pushes_once
    gh.eng.submit("w1", gh.remote, "ask fix the login bug", "claude", "main", owner=gh.chris,
                  name="login_fix", orchestrator="human")
    t = gh.eng.claim()
    r = worker.run_task(t, gh.deps)
    assert (r.status, r.waiting_on) == ("waiting", "question"), r.error
    state = _before_file(gh, t)
    run_dir = os.path.join(gh.deps.settings.work_dir, t.id)
    assert os.path.isfile(state) and open(state).read() == ""  # absent before the run
    assert not os.path.realpath(state).startswith(os.path.realpath(run_dir) + os.sep)
    assert stat.S_IMODE(os.stat(os.path.dirname(state)).st_mode) == 0o700
    gh.eng.respond("w1", t.id, "mobile")
    r = worker.run_task(gh.eng.claim(), gh.deps)
    assert r.status == "done", r.error
    assert r.result["branch"] == pushed["branch"] and r.result["pushed"] is True
    assert not [e for e in gh.eng.events(t.id) if e["kind"] == "rename"]
    assert [h["branch"] for h in gh.hand_offs] == [pushed["branch"]]
    assert open(state).read() == ""  # kept: a done run can be reopened and must still own its branch


def test_resume_without_recorded_state_never_adopts(gh):
    """A resumed attempt with no recorded pre-run state stays conservative: unknown, never adopted."""
    connect(gh)
    pushed = {}

    def agent_pushes_once(job):
        if pushed:
            return
        br = subprocess.run(["git", "-C", job.workdir, "rev-parse", "--abbrev-ref", "HEAD"],
                            capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(["git", "-C", job.workdir, "push", "-q", gh.origin, f"HEAD:refs/heads/{br}"],
                       check=True, capture_output=True)
        pushed["branch"] = br

    gh.spy.on_agent = agent_pushes_once
    gh.eng.submit("w1", gh.remote, "ask fix the login bug", "claude", "main", owner=gh.chris,
                  name="login_fix", orchestrator="human")
    t = gh.eng.claim()
    assert worker.run_task(t, gh.deps).status == "waiting"
    os.remove(_before_file(gh, t))
    gh.eng.respond("w1", t.id, "mobile")
    r = worker.run_task(gh.eng.claim(), gh.deps)
    assert r.status == "done", r.error
    assert r.result["branch"] != pushed["branch"]
    assert [e for e in gh.eng.events(t.id) if e["kind"] == "rename"]


def test_before_state_kept_after_done_dropped_after_cancel(gh):
    """Done and failed runs can be reopened, so their pre-run record stays (the sweep drops it once
    the run is deleted); a cancelled run is final and drops it."""
    connect(gh)
    t = submit(gh, "Fix the login redirect")
    assert worker.run_task(t, gh.deps).status == "done"
    assert os.path.isfile(_before_file(gh, t))
    t2 = submit(gh, "Fix the signup page", name="other")
    os.makedirs(os.path.dirname(_before_file(gh, t2)))
    open(_before_file(gh, t2), "w").close()
    gh.eng.cancel("w1", t2.id)
    assert worker.run_task(t2, gh.deps).status == "cancelled"
    assert not os.path.exists(os.path.dirname(_before_file(gh, t2)))
