import pytest

from slcloud import repos
from slcloud.errors import NotFound, Rejected
from slcloud.store import Store


@pytest.fixture
def st(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    s.exec("INSERT INTO members(id,workspace,handle,email,role) VALUES('m1','demo','chris','c@x.io','admin')")
    return s


@pytest.mark.parametrize("bad", ["file:///etc/passwd", "ext::sh -c id", "-oProxyCommand=x", "http://x.io/a",
                                 "https://", "git@host:", "https://x.io/a b", "", "/local/path",
                                 "acme/app"])
def test_url_validated(st, bad):
    with pytest.raises(Rejected):
        repos.add_repo(st, "demo", bad, "m1")


@pytest.mark.parametrize("ok", ["https://github.com/acme/app", "git@github.com:acme/app.git"])
def test_url_accepted(st, ok):
    assert repos.add_repo(st, "demo", ok, "m1")["added_by"] == "chris"


def test_dedupe_trailing(st):
    a = repos.add_repo(st, "demo", "https://github.com/acme/app", "m1")
    b = repos.add_repo(st, "demo", "https://github.com/acme/app.git/", "m1")
    assert a == b == {"url": "https://github.com/acme/app", "added_by": "chris", "runs": 0,
                      "last_run": None, "source": "added", "default_branch": None,
                      "read_ok": None, "push_ok": None, "error": None, "live_runs": 0}
    assert len(repos.list_repos(st, "demo")) == 1
    repos.remove_repo(st, "demo", "https://github.com/acme/app.git")
    assert repos.list_repos(st, "demo") == []


def test_history_and_counts(st):
    for i, ws in enumerate(("demo", "demo", "other")):
        st.exec("INSERT INTO tasks(id,workspace,repo,status,owner,name,created) VALUES(?,?,?,'done','m1',?,?)",
                (f"t{i}", ws, "https://github.com/acme/app.git" if i else "https://github.com/acme/app", f"n{i}", f"2026-12-0{i+1}"))
    st.exec("INSERT INTO tasks(id,workspace,repo,status,owner,name,created) VALUES('t9','demo','https://x.io/old','done','m1','z','2026-01-01')")
    repos.add_repo(st, "demo", "https://github.com/acme/app", "m1")
    out = {r["url"]: r for r in repos.list_repos(st, "demo")}
    assert out["https://github.com/acme/app"]["runs"] == 2 and out["https://github.com/acme/app"]["source"] == "added"
    assert out["https://x.io/old"] == {"url": "https://x.io/old", "added_by": None, "runs": 1,
                                       "last_run": "2026-01-01", "source": "history", "live_runs": 0}


def test_scoped(st):
    repos.add_repo(st, "other", "https://github.com/acme/secret", "m1")
    assert repos.list_repos(st, "demo") == []
    with pytest.raises(NotFound):
        repos.remove_repo(st, "demo", "https://github.com/acme/secret")
    assert len(repos.list_repos(st, "other")) == 1


def test_remove_unknown(st):
    with pytest.raises(NotFound):
        repos.remove_repo(st, "demo", "https://nope")


# Accepted URL forms: each is stored in one stable canonical form, so the repo cache key stays the same.
@pytest.mark.parametrize("raw,want", [
    ("https://github.com/acme/app", "https://github.com/acme/app"),
    ("https://github.com/acme/app.git/", "https://github.com/acme/app"),
    ("git@github.com:acme/app.git", "git@github.com:acme/app"),
    ("git@git.internal:team/app", "git@git.internal:team/app"),
    ("https://git.internal:8443/team/app.git", "https://git.internal:8443/team/app"),
    ("ssh://git@host.io/acme/app.git", "ssh://git@host.io/acme/app"),
    ("ssh://host.io/acme/app", "ssh://host.io/acme/app"),
    ("ssh://git@host.io:2222/acme/app", "ssh://git@host.io:2222/acme/app"),
    ("ssh://deploy@host.io:2222/~/app.git/", "ssh://deploy@host.io:2222/~/app"),
    ("deploy@host.io:acme/app.git", "deploy@host.io:acme/app"),
    ("gitlab-user@git.internal:/srv/git/app.git", "gitlab-user@git.internal:/srv/git/app"),
])
def test_canonical_forms(raw, want):
    assert repos.canonical(raw) == want
    assert repos.canonical(want) == want  # stable


@pytest.mark.parametrize("bad", [
    "https://alice:secret@github.com/acme/app", "https://alice:@github.com/acme/app",
    "https://alice@github.com/acme/app.git", "  https://github_pat_abc123@github.com/acme/app  ",
    "ssh://alice:secret@host.io/acme/app", "ssh://host.io", "ssh://host.io/", "ssh://-oProxyCommand=x/a",
    "ssh://host.io:port/a", "ssh://host.io:22", "-u@host.io:a", "git@-oProxyCommand=x:a", "git@host.io:",
    "git@host.io:a b", "ssh://host.io/a b", "ssh://host.io/a\nb", "https://host.io/a\x00b", " -oFoo=x",
    "--upload-pack=x", "ssh://git@host.io/a/../b", "ftp://host.io/a", "git://host.io/a", "https://evil.io\\@host.io/a",
    "acme/app",
])
def test_canonical_refuses(bad):
    with pytest.raises(Rejected):
        repos.canonical(bad)


@pytest.mark.parametrize("url,host,port", [
    ("git@example.com:a/b", "example.com", 22),
    ("deploy@example.com:a/b", "example.com", 22),
    ("ssh://git@example.com/a/b", "example.com", 22),
    ("ssh://git@example.com:2222/a/b", "example.com", 2222),
    ("https://example.com/a/b", "example.com", 443),
    ("https://example.com:8443/a/b", "example.com", 8443),
])
def test_destination_host_and_port(monkeypatch, url, host, port):
    import socket
    seen = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda h, p, **k: seen.append((h, p)) or
                        [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", p))])
    assert repos._destination(url)[:2] == (host, port)
    assert seen == [(host, port)]


def test_check_ssh_url_keeps_port_and_pins_address(monkeypatch):
    import socket
    import subprocess
    monkeypatch.setattr(socket, "getaddrinfo", lambda h, p, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                                                                  ("93.184.216.34", p))])
    calls = []

    def run(args, **kw):
        calls.append((args, kw["env"]))
        return subprocess.CompletedProcess(args, 0, "ref: refs/heads/main\tHEAD\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    assert repos.check("ssh://deploy@git.internal:2222/team/app.git")["default_branch"] == "main"
    args, env = calls[0]
    assert "ssh://deploy@git.internal:2222/team/app" in args  # git passes -p 2222 itself
    assert "HostName=93.184.216.34" in env["GIT_SSH_COMMAND"] and "HostKeyAlias=git.internal" in env["GIT_SSH_COMMAND"]


def test_cache_key_same_across_forms():
    from slcloud import repocache
    a = repocache.cache_for("/d", "w", "ssh://git@h.io:2222/a/app.git")
    b = repocache.cache_for("/d", "w", "ssh://git@h.io:2222/a/app/")
    c = repocache.cache_for("/d", "w", "https://h.io/a/app.git")
    d = repocache.cache_for("/d", "w", "https://h.io/a/app")
    assert a.path == b.path and a.repo == "ssh://git@h.io:2222/a/app"
    assert c.path == d.path and c.repo == "https://h.io/a/app"


# superlite plugins up to 4.5 send "owner/name" from the git remote; submit expands it to GitHub.
@pytest.mark.parametrize("raw,want", [
    ("acme/app", "https://github.com/acme/app"),
    ("  acme/app.js  ", "https://github.com/acme/app.js"),
    ("_x/my-repo_1", "https://github.com/_x/my-repo_1"),
])
def test_expand_shorthand(raw, want):
    assert repos.expand_shorthand(raw) == want
    assert repos.canonical(repos.expand_shorthand(raw)) == want


@pytest.mark.parametrize("raw", [
    "https://github.com/acme/app", "git@github.com:acme/app.git", "ssh://host.io/acme/app",
    "acme", "acme/app/extra", "-x/app", "acme/", "/app", "a b/c", "", None,
])
def test_expand_shorthand_leaves_others(raw):
    assert repos.expand_shorthand(raw) == raw


@pytest.mark.parametrize("raw", ["../x", "acme/..", "../.."])
def test_expand_shorthand_dotdot_rejected(raw):
    assert repos.expand_shorthand(raw) == raw
    with pytest.raises(Rejected):
        repos.canonical(repos.expand_shorthand(raw))
