import os
import subprocess
from types import SimpleNamespace

import pytest

from slcloud import files, filestore, rebuild
from slcloud.store import Store

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e.com",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e.com"}


def g(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, env=ENV, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    bare = str(tmp_path / "origin.git")
    work = str(tmp_path / "w")
    g("init", "-q", "--bare", "-b", "main", bare)
    g("init", "-q", "-b", "main", work)
    open(os.path.join(work, "a"), "w").write("1")
    g("add", ".", cwd=work)
    g("commit", "-qm", "one", cwd=work)
    g("checkout", "-qb", "login_fix", cwd=work)
    open(os.path.join(work, "b"), "w").write("2")
    g("add", ".", cwd=work)
    g("commit", "-qm", "two", cwd=work)
    g("push", "-q", bare, "main", "login_fix", cwd=work)
    cpath = str(tmp_path / "c.git")
    g("clone", "-q", "--bare", bare, cpath)
    g("update-ref", "-d", "refs/heads/login_fix", cwd=cpath)
    return SimpleNamespace(path=cpath), bare


def task(result, tid="t_1"):
    return SimpleNamespace(id=tid, result=result, repo="x")


def test_final_ref_wins(repo):
    cache, _ = repo
    sha = g("rev-parse", "main", cwd=cache.path)
    g("update-ref", files.final_ref("t_1"), sha, cwd=cache.path)
    assert rebuild.start_point(cache, task({"branch": "login_fix", "pushed": True})) == (sha, "final")


def test_branch_fallback(repo):
    cache, bare = repo
    want = g("rev-parse", "login_fix", cwd=bare)
    assert rebuild.start_point(cache, task({"branch": "login_fix", "pushed": True})) == (want, "branch")


def test_bad_branch_name_ignored(repo):
    cache, _ = repo
    for b in ("-x", "a b", "--upload-pack=x", "a..b", "", None, 5):
        assert rebuild.start_point(cache, task({"branch": b, "pushed": True})) == ("", "base")


def test_missing_branch_or_no_result(repo):
    cache, _ = repo
    assert rebuild.start_point(cache, task({"branch": "nope", "pushed": True})) == ("", "base")
    assert rebuild.start_point(cache, task(None)) == ("", "base")
    assert rebuild.start_point(cache, task({"branch": "login_fix"})) == ("", "base")


def test_was_pushed(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    assert rebuild.was_pushed(st, task(None)) is False
    assert rebuild.was_pushed(st, task({"pushed": True})) is True
    filestore.set_gate(st, "t_9", "b", "abc", True, [])
    assert rebuild.was_pushed(st, task(None, "t_9")) is True
    filestore.set_gate(st, "t_8", "b", "abc", False, [])
    assert rebuild.was_pushed(st, task({}, "t_8")) is False
