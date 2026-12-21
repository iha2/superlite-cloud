import contextlib
import os
import subprocess

import pytest

from slcloud import gitops, repocache

SECRET = "ghp_SECRETVALUE123"


def git(*a, cwd=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e.com")
    return subprocess.run(["git", *a], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def cache(tmp_path, monkeypatch):
    real = repocache._git

    def local(args, *a, **kw):
        if kw.get("protocols") == "https:ssh":
            kw["protocols"] = "file"
        return real(args, *a, **kw)

    monkeypatch.setattr(repocache, "_git", local)
    o = tmp_path / "origin.git"
    git("init", "-q", "--bare", "-b", "main", str(o))
    # origin refuses pushes unless the push env carries the marker (pre-receive hook)
    hook = o / "hooks" / "pre-receive"
    hook.write_text('#!/bin/sh\n[ "$SLTEST_TOKEN" = "ok" ] || { echo denied >&2; exit 1; }\n')
    hook.chmod(0o755)
    w = tmp_path / "w"
    git("init", "-q", "-b", "main", str(w))
    (w / "a.txt").write_text("1")
    git("add", ".", cwd=w)
    git("commit", "-qm", "one", cwd=w)
    c = repocache.cache_for(str(tmp_path / "data"), "w_ab12", str(o))
    c.fetch()
    git("-C", c.path, "fetch", str(w), "main:refs/runs/t1")
    return c


def test_push_uses_git_env(cache):
    assert cache.push("refs/runs/t1", "feat", env={"SLTEST_TOKEN": "ok"}) is True


def test_push_without_env_unchanged(cache):
    assert cache.push("refs/runs/t1", "feat") is False


def test_env_only_on_push_not_fetch(monkeypatch, cache):
    seen = []
    real = repocache._git

    def spy(args, *a, **kw):
        seen.append((args, kw.get("extra_env")))
        return real(args, *a, **kw)

    monkeypatch.setattr(repocache, "_git", spy)
    cache.fetch()
    cache.push("refs/runs/t1", "feat", env={"SLTEST_TOKEN": "ok"})
    for args, env in seen:
        assert (env is not None) == ("push" in args)


class Fake:
    def __init__(self):
        self.envs = []

    @contextlib.contextmanager
    def lock(self):
        yield

    def fetch(self):
        return set()

    def fetch_from(self, src, branch, into):
        return "a" * 40

    def push(self, ref, branch, expect="", env=None):
        self.envs.append(env)
        return True

    def tip(self, b):
        return ""

    def drop_ref(self, ref):
        pass


def _run(cache, logs, **kw):
    return gitops.safe_hand_back(cache, "/w/t_1", "n", "t_1", set(), lambda a, b: None,
                                 lambda: None, logs.append, "/tmp/b", **kw)


def test_default_unchanged():
    class Old(Fake):
        def push(self, ref, branch, expect=""):  # old signature: must not receive env
            self.envs.append("old")
            return True
    c = Old()
    assert _run(c, []).pushed is True and c.envs == ["old"]


def test_safe_hand_back_passes_env():
    c = Fake()
    _run(c, [], git_env={"GIT_CONFIG_VALUE_0": SECRET})
    assert c.envs == [{"GIT_CONFIG_VALUE_0": SECRET}]


def test_git_env_not_logged():
    c, logs = Fake(), []
    _run(c, logs, git_env={"GIT_CONFIG_VALUE_0": SECRET})
    assert not any(SECRET in m for m in logs)


def test_git_env_merges_existing_git_config(tmp_path, monkeypatch):
    from repo_helpers import serve_remote
    bare = tmp_path / "remote.git"
    git("init", "-q", "--bare", "-b", "main", str(bare))
    w = tmp_path / "w"
    git("init", "-q", "-b", "main", str(w))
    (w / "a.txt").write_text("1")
    git("add", ".", cwd=w)
    git("commit", "-qm", "one", cwd=w)
    url = serve_remote(monkeypatch, bare)  # url.<bare>.insteadOf lives in os.environ GIT_CONFIG_*
    c = repocache.cache_for(str(tmp_path / "data"), "w_ab12", url)
    c.fetch()
    git("-C", c.path, "fetch", str(w), "main:refs/runs/t1")
    helper_key = "credential.https://github.com.helper"
    env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": helper_key, "GIT_CONFIG_VALUE_0": "!true"}
    # the push reaches the rewritten local bare, so the existing insteadOf survived the merge
    assert c.push("refs/runs/t1", "feat", env=env) is True
    assert git("-C", str(bare), "rev-parse", "refs/heads/feat")
    # and the helper key is present alongside it
    got = repocache._git(["config", "--get", helper_key], extra_env=env).stdout.strip()
    assert got == "!true"
    merged = repocache._merge_git_config(dict(os.environ), env)
    n = int(os.environ["GIT_CONFIG_COUNT"])
    assert merged["GIT_CONFIG_COUNT"] == str(n + 1)
    assert merged["GIT_CONFIG_KEY_0"] == os.environ["GIT_CONFIG_KEY_0"]
    assert merged[f"GIT_CONFIG_KEY_{n}"] == helper_key


def test_serve_remote_accepts_extra_env(tmp_path, monkeypatch):
    from repo_helpers import serve_remote
    bare = tmp_path / "remote.git"
    git("init", "-q", "--bare", "-b", "main", str(bare))
    serve_remote(monkeypatch, bare)
    p = repocache._git(["var", "GIT_AUTHOR_IDENT"], extra_env={"GIT_AUTHOR_NAME": "zed", "GIT_AUTHOR_EMAIL": "z@e.com"})
    assert "zed" in p.stdout


# ---- C6: a refused member push retries with the worker's own credentials ----

@pytest.fixture
def revoking(tmp_path, monkeypatch):
    """A local origin that refuses the member's (revoked) credential but takes the worker push."""
    real = repocache._git

    def local(args, *a, **kw):
        if kw.get("protocols") == "https:ssh":
            kw["protocols"] = "file"
        return real(args, *a, **kw)

    monkeypatch.setattr(repocache, "_git", local)
    o = tmp_path / "origin.git"
    git("init", "-q", "--bare", "-b", "main", str(o))
    hook = o / "hooks" / "pre-receive"
    hook.write_text('#!/bin/sh\n[ "$SLTEST_TOKEN" = "revoked" ] && { echo revoked >&2; exit 1; }\nexit 0\n')
    hook.chmod(0o755)
    w = tmp_path / "w"
    git("init", "-q", "-b", "main", str(w))
    (w / "a.txt").write_text("1")
    git("add", ".", cwd=w)
    git("commit", "-qm", "one", cwd=w)
    git("branch", "superlite/sessions/n", cwd=w)  # the run's branch, as the sandbox commit leaves it
    return repocache.cache_for(str(tmp_path / "data"), "w_ab12", str(o)), str(w), str(o), tmp_path


def _real(c, w, tmp, **kw):
    logs = []
    hb = gitops.safe_hand_back(c, w, "n", "t_1", set(), lambda a, b: None, lambda: None, logs.append,
                               str(tmp / "bundles"), **kw)
    return hb, logs


def test_member_push_refused_retries_with_worker(revoking):
    c, w, o, tmp = revoking
    failed = []
    hb, logs = _real(c, w, tmp, git_env={"SLTEST_TOKEN": "revoked"}, member_push_failed=failed.append)
    assert hb.pushed is True and hb.bundle is None
    assert failed == ["refused by origin"]
    assert git("-C", o, "rev-parse", f"refs/heads/{hb.branch}")


def test_member_push_ok_no_failure_callback(revoking):
    c, w, o, tmp = revoking
    failed = []
    hb, _ = _real(c, w, tmp, git_env={"SLTEST_TOKEN": "fine"}, member_push_failed=failed.append)
    assert hb.pushed is True and failed == []


def test_member_and_worker_both_refused_bundle():
    class Refuse(Fake):
        def push(self, ref, branch, expect="", env=None):
            self.envs.append(env)
            return False

        def bundle(self, ref, out):
            return out
    c, failed = Refuse(), []
    hb = _run(c, [], git_env={"SLTEST_TOKEN": "x"}, member_push_failed=failed.append)
    assert hb.pushed is False and hb.bundle
    assert c.envs[-1] is None and c.envs[0] == {"SLTEST_TOKEN": "x"}
    assert failed == ["refused by origin"]


def test_no_git_env_no_worker_retry():
    class Refuse(Fake):
        def push(self, ref, branch, expect="", env=None):
            self.envs.append(env)
            return False

        def bundle(self, ref, out):
            return out
    c = Refuse()
    hb = _run(c, [])
    assert hb.pushed is False and c.envs == [None, None]
