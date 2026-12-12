"""F-R9-1 / F-R9-2: repo identity keeps path case; https credentials are refused, never stripped."""
import logging
from types import SimpleNamespace

import pytest

from slcloud import migrate, repocache, repos, worker
from slcloud.engine import Engine
from slcloud.errors import Rejected
from slcloud.store import Store

TOKEN = "https://ghp_secret@github.com/org/app"


@pytest.fixture
def st(tmp_path):
    return Store(str(tmp_path / "s.db"))


def test_key_lowercases_scheme_and_host_only():
    k = repos._key
    assert k("HTTPS://GitHub.COM/Org/App.git/") == k("https://github.com/Org/App") == "https://github.com/Org/App"
    assert k("https://github.com/Org/App") != k("https://github.com/org/app")
    assert k("git@HOST.io:Team/App") == "git@host.io:Team/App" != k("git@host.io:team/app")
    assert k("ssh://git@Host.io:2222/Team/App") == "ssh://git@host.io:2222/Team/App"
    assert k("ssh://git@host.io/Team/App") != k("ssh://git@host.io/team/app")


def test_submit_goes_to_the_exact_case_repo(st):
    upper, lower = "git@host.io:Team/App", "git@host.io:team/app"
    repos.add_repo(st, "w", upper, "m")
    repos.add_repo(st, "w", lower, "m")
    assert {r["url"] for r in repos.list_repos(st, "w")} == {upper, lower}
    eng = Engine(st, notify=lambda t: None)
    assert eng.submit("w", lower, "p", "claude", "HEAD", owner="m").repo == lower
    assert eng.submit("w", upper, "p", "claude", "HEAD", owner="m").repo == upper
    # host case and .git still match the listed one
    assert eng.submit("w", "git@HOST.io:Team/App.git", "p", "claude", "HEAD", owner="m").repo == upper
    # a path-case variant not on the list becomes its own entry, not a swap to another repo
    assert eng.submit("w", "git@host.io:TEAM/app", "p", "claude", "HEAD", owner="m").repo == "git@host.io:TEAM/app"
    assert len(repos.list_repos(st, "w")) == 3


def test_cache_paths_stay_distinct_per_path_case():
    a = repocache.cache_for("/d", "w", "git@host.io:Team/App")
    b = repocache.cache_for("/d", "w", "git@host.io:team/app")
    assert a.path != b.path
    assert repocache.cache_for("/d", "w", "git@host.io:Team/App.git").path == a.path


@pytest.mark.parametrize("url", [TOKEN, "https://alice@github.com/org/app.git", "https://u:p@github.com/org/app"])
def test_https_credentials_refused_everywhere(st, url):
    for call in (lambda: repos.canonical(url), lambda: repos.add_repo(st, "w", url, "m"),
                 lambda: repos.check(url),
                 lambda: Engine(st, notify=lambda t: None).submit("w", url, "p", "claude", "HEAD", owner="m")):
        with pytest.raises(Rejected) as e:
            call()
        if "u:p" not in url:
            assert "credentials in repo URLs are not supported" in str(e.value)
    assert repos.list_repos(st, "w") == []


def test_ssh_user_forms_still_accepted():
    assert repos.canonical("git@host.io:a/b.git") == "git@host.io:a/b"
    assert repos.canonical("ssh://deploy@host.io/a/b") == "ssh://deploy@host.io/a/b"


def test_run_time_check_gives_the_credentials_error():
    with pytest.raises(Rejected, match="credentials in repo URLs are not supported"):
        worker._check_repo(None, SimpleNamespace(repo=TOKEN))


def _upgrade(st, tmp_path):
    for k in ("backfill.repo_canonical", "backfill.repos"):
        st.exec("DELETE FROM meta WHERE k=?", (k,))
    return migrate.apply(st, str(tmp_path), "v-test")


def _task(st, tid, ws, repo):
    st.exec("INSERT INTO tasks(id,workspace,repo,status,owner,started_by,name) VALUES(?,?,?, 'done','m','m',?)",
            (tid, ws, repo, tid))


def test_migration_leaves_https_credential_rows_and_cache_remote(st, tmp_path, caplog):
    _task(st, "t1", "w", TOKEN)
    _task(st, "t2", "w", "https://github.com/org/web.git")
    with caplog.at_level(logging.WARNING, logger="slcloud.migrate"):
        _upgrade(st, tmp_path)
    rows = {r["id"]: r["repo"] for r in st.query("SELECT id, repo FROM tasks")}
    assert rows == {"t1": TOKEN, "t2": "https://github.com/org/web"}
    assert [r["url"] for r in st.query("SELECT url FROM repos")] == ["https://github.com/org/web"]
    assert not any(TOKEN in m for m in migrate.pending_cache_moves(st))  # no move would rewrite its remote
    msgs = " ".join(r.getMessage() for r in caplog.records)
    assert "carries https credentials" in msgs and "ghp_secret" not in msgs
    assert repocache.cache_key(TOKEN) == TOKEN  # the cache (and its remote) stay where they are


def test_migration_dedupe_keeps_case_distinct_repos(st, tmp_path):
    _task(st, "t1", "w", "git@host.io:Team/App")
    _task(st, "t2", "w", "git@host.io:team/app")
    _task(st, "t3", "w", "git@HOST.io:Team/App.git")  # same repo as t1
    _upgrade(st, tmp_path)
    got = [r["url"] for r in st.query("SELECT url FROM repos WHERE workspace='w'")]
    assert sorted(repos._key(u) for u in got) == ["git@host.io:Team/App", "git@host.io:team/app"]
