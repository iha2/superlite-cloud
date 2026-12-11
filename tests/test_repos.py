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
                                 "https://", "git@host:", "https://x.io/a b", "", "/local/path"])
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
