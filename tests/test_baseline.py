import base64
import threading
import time
from http import client as http_client
from types import SimpleNamespace

import pytest

from slcloud import baseline, repos
from slcloud.errors import Blocked, NotFound, Rejected
from slcloud.githost_types import RunCred
from slcloud.githosts import GitCreds
from slcloud.store import Store
from slcloud.vault import Vault
from slcloud.webapi.common import check_base

REPO = "https://github.com/acme/web"
TOKEN = "ghp_" + "s3cretT0ken" * 3


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    if "start_branch" not in [r["name"] for r in s.query("PRAGMA table_info(repos)")]:
        s.exec("ALTER TABLE repos ADD COLUMN start_branch TEXT")
    s.exec("INSERT INTO members(id,workspace,handle,email,role) VALUES('m1','w1','ada','ada@x.io','admin')")
    return s


@pytest.fixture
def vault(store):
    return Vault(store, "master")


def add_token(store, vault, token=TOKEN, host="github", email=None):
    GitCreds(store, vault, lambda *a: SimpleNamespace(login="ada", name="Ada", expires_at=None)).save(
        "m1", host, token, email)


def add_keys(vault, *providers):
    for p in providers:
        vault.set("w1", p, "key-" + p)


@pytest.fixture
def ready(store, vault):
    add_token(store, vault)
    add_keys(vault, "anthropic")
    return store, vault


class Host:
    """Fake git host: status per kind of request, or raise when down."""

    def __init__(self, push=200, repo=200, branches=("develop", "main"), body=None, down=False, branch_code=None):
        self.push, self.repo, self.branches, self.down, self.branch_code = push, repo, branches, down, branch_code
        self.body = {"default_branch": "main"} if body is None else body
        self.calls = []

    def __call__(self, method, url, headers, body):
        assert method == "GET" and body is None
        self.calls.append((url, headers))
        if self.down:
            raise Rejected("cannot reach github.com")
        if "info/refs" in url:
            return self.push, {}
        if "/branches/" in url:
            name = url.rsplit("/branches/", 1)[1]
            return self.branch_code or (200 if name in self.branches else 404), {}
        return self.repo, self.body


def submit(store, vault, http, *, repo="acme/web", agent="claude", base="HEAD", adversary=True):
    return baseline.for_submit(store, vault, "w1", "m1", repo, agent, base, adversary=adversary, http=http)


def codes(problems):
    return [p.code for p in problems]


def test_all_problems_at_once(store, vault):
    add_token(store, vault)
    store.exec("UPDATE members SET email=NULL")
    _, found = submit(store, vault, Host(push=403), agent="codex", base="nope")
    assert sorted(codes(found)) == sorted(["read_only", "base_missing", "no_email", "no_key", "no_adversary_key"])
    assert all(p.blocks and p.what and p.fix for p in found)
    assert "5 problems" in str(Blocked(found)) and Blocked(found).problems == found


def test_claude_without_key_is_one_problem(store, vault):
    add_token(store, vault)
    assert codes(submit(store, vault, Host())[1]) == ["no_key"]


def test_clean_run_and_adversary_off(store, vault):
    add_token(store, vault)
    add_keys(vault, "openai")
    assert submit(store, vault, Host(), agent="codex", adversary=False) == ("main", [])


def test_read_only_403(ready):
    _, found = submit(*ready, Host(push=403))
    assert codes(found) == ["read_only"] and "Contents: write" in found[0].fix


def test_token_rejected_401(ready):
    for host in (Host(push=401), Host(repo=401)):
        assert codes(submit(*ready, host)[1]) == ["token_rejected"]


def test_no_token_and_undecryptable(store, vault):
    add_keys(vault, "anthropic")
    _, found = submit(store, vault, Host())
    assert codes(found) == ["no_token"] and "ada" in found[0].what
    add_token(store, vault)
    store.exec("UPDATE git_credentials SET ciphertext='junk'")
    assert codes(submit(store, vault, Host())[1]) == ["token_rejected"]


@pytest.mark.parametrize("host", [Host(down=True), Host(push=500), Host(repo=429),
                                  Host(repo=403, body={"message": "API rate limit exceeded"}),
                                  Host(branch_code=503)])
def test_host_down_is_unreachable(ready, host):
    store, vault = ready
    store.exec("UPDATE members SET email=NULL")
    _, found = submit(store, vault, host)
    assert sorted(codes(found)) == ["no_email", "unreachable"]
    assert all(p.blocks for p in found) and "few minutes" in str(Blocked(found))


def test_no_branch_check_after_unreachable(ready):
    host = Host(repo=500)
    submit(*ready, host, base="develop")
    assert not any("/branches/" in u for u, _ in host.calls)


def test_repo_403_and_404(ready):
    _, found = submit(*ready, Host(push=403, repo=403))
    assert codes(found) == ["no_access"] and "SSO" in found[0].fix and found[0].blocks
    assert codes(submit(*ready, Host(push=404, repo=404))[1]) == ["repo_missing"]


def test_other_host_refused(ready):
    host = Host()
    _, found = submit(*ready, host, repo="https://gitlab.com/acme/web")
    assert codes(found) == ["host"] and found[0].what == "gitlab.com is not supported: no PR can be opened there"
    assert host.calls == []


def test_archived(ready):
    assert codes(submit(*ready, Host(push=403, body={"archived": True, "default_branch": "main"}))[1]) == ["archived"]


def test_branch_order(ready):
    store, vault = ready
    assert submit(store, vault, Host()) == ("main", [])
    assert submit(store, vault, Host(), base="") == ("main", [])
    repos.add_repo(store, "w1", REPO, "m1")
    repos.set_start_branch(store, "w1", "acme/web", "develop")
    assert submit(store, vault, Host()) == ("develop", [])
    assert submit(store, vault, Host(branches=("main", "develop", "fix")), base="fix") == ("fix", [])


def test_missing_develop_never_falls_back(ready):
    store, vault = ready
    repos.add_repo(store, "w1", REPO, "m1")
    repos.set_start_branch(store, "w1", REPO, "develop")
    base, found = submit(store, vault, Host(branches=("main",)))
    assert base == "develop" and codes(found) == ["base_missing"] and "develop" in found[0].what


def test_no_default_branch(ready):
    assert codes(submit(*ready, Host(body={}))[1]) == ["base_missing"]


def test_branch_with_slash_and_odd_characters_is_quoted(ready):
    host = Host(branches=("feature%2Fa%23b%3Fc",))
    assert submit(*ready, host, base="feature/a#b?c") == ("feature/a#b?c", [])
    assert host.calls[-1][0] == "https://api.github.com/repos/acme/web/branches/feature%2Fa%23b%3Fc"


@pytest.mark.parametrize("bad", ["-x", "a b", "a\nb", "a..b", "HEAD"])
def test_branch_name_validated(ready, bad):
    store, vault = ready
    repos.add_repo(store, "w1", REPO, "m1")
    with pytest.raises(Rejected):
        repos.set_start_branch(store, "w1", REPO, bad)
    if bad != "HEAD":
        host = Host()
        assert codes(submit(store, vault, host, base=bad)[1]) == ["bad_branch"]
        assert not any("/branches/" in u for u, _ in host.calls)


def test_set_start_branch(store):
    with pytest.raises(NotFound):
        repos.set_start_branch(store, "w1", REPO, "develop")
    repos.add_repo(store, "w1", REPO, "m1")
    for clear in (None, ""):
        repos.set_start_branch(store, "w1", REPO, "develop")
        assert repos.list_repos(store, "w1")[0]["start_branch"] == "develop"
        repos.set_start_branch(store, "w1", REPO + ".git", clear)
        assert repos.list_repos(store, "w1")[0].get("start_branch") is None


def test_fine_grained_token_warns_only(store, vault):
    add_token(store, vault, "github_pat_" + "a" * 30)
    add_keys(vault, "anthropic")
    base, found = submit(store, vault, Host())
    assert base == "main" and codes(found) == ["pr_unconfirmed"] and not found[0].blocks


def test_bitbucket(store, vault):
    add_token(store, vault, host="bitbucket", email="ada@atl.io")
    add_keys(vault, "anthropic")
    host = Host(body={"mainbranch": {"name": "main"}})
    base, found = submit(store, vault, host, repo="git@bitbucket.org:acme/web.git")
    assert base == "main" and codes(found) == ["pr_unconfirmed"]
    urls = [u for u, _ in host.calls]
    assert urls == ["https://bitbucket.org/acme/web.git/info/refs?service=git-receive-pack",
                    "https://api.bitbucket.org/2.0/repositories/acme/web",
                    "https://api.bitbucket.org/2.0/repositories/acme/web/refs/branches/main"]
    assert host.calls[1][1]["Authorization"] == "Basic " + base64.b64encode(f"ada@atl.io:{TOKEN}".encode()).decode()


def test_removed_starter(ready):
    store, vault = ready
    store.exec("DELETE FROM git_credentials")
    cols = [r["name"] for r in store.query("PRAGMA table_info(members)")]
    assert "removed_email" in cols
    store.exec("UPDATE members SET removed=1, removed_email=email, email=NULL")
    task = SimpleNamespace(ws="w1", repo=REPO, agent="claude", base="main", started_by="m1", owner="m2")
    found = baseline.for_run(store, vault, task, adversary=True, http=Host())
    assert codes(found) == ["no_token"] and "ada" in found[0].what


def test_for_run_uses_the_task_base(ready):
    store, vault = ready
    repos.add_repo(store, "w1", REPO, "m1")
    repos.set_start_branch(store, "w1", REPO, "nope")
    task = SimpleNamespace(ws="w1", repo=REPO, agent="claude", base="HEAD", started_by=None, owner="m1")
    assert baseline.for_run(store, vault, task, adversary=True, http=Host()) == []


def cred(token=TOKEN):
    return RunCred("github", token, "ada", "Ada", "x-access-token")


def test_token_access_some_and_none(store):
    def http(method, url, headers, body):
        return (403 if "/ro" in url else 200), {}

    assert baseline.token_access(store, "w1", cred(), http) == (True, "not checked yet")
    repos.add_repo(store, "w1", "https://bitbucket.org/acme/other", "m1")
    assert baseline.token_access(store, "w1", cred(), http) == (True, "not checked yet")
    repos.add_repo(store, "w1", "https://github.com/acme/ro1", "m1")
    assert baseline.token_access(store, "w1", cred(), http) == (False, "This token can read acme/ro1 but not push")
    repos.add_repo(store, "w1", REPO, "m1")
    assert baseline.token_access(store, "w1", cred(), http) == (True, "This token can read acme/ro1 but not push")
    ok, why = baseline.token_access(store, "w1", cred(), Host(down=True))
    assert not ok and "few minutes" in why
    assert baseline.token_access(store, "w1", cred(), Host()) == (True, "")


def test_token_access_asks_until_one_accepts(store):
    for i in range(25):
        repos.add_repo(store, "w1", f"https://github.com/acme/r{i:02}", "m1")
    host = Host()
    assert baseline.token_access(store, "w1", cred(), host) == (True, "")
    assert len(host.calls) == 25
    host = Host(push=403)
    assert baseline.token_access(store, "w1", cred(), host)[0] is False and len(host.calls) == 25


def test_no_token_in_any_text(ready):
    store, vault = ready
    seen = []
    for host in (Host(push=401), Host(push=403), Host(repo=403), Host(down=True), Host(branches=())):
        seen.append(baseline.text(submit(store, vault, host, base="x")[1]))
        repos.add_repo(store, "w1", REPO, "m1")
        seen.append(baseline.token_access(store, "w1", cred(), host)[1])
    assert TOKEN not in "".join(seen)


def test_renamed_branch_redirect_is_missing(ready):
    """GitHub redirects a renamed branch to the new one; that must not pass for the old name."""
    def http(method, url, headers, body):
        if "/branches/develop" in url:
            return 200, {"name": "main"}
        return 200, {"default_branch": "main"}

    assert codes(submit(*ready, http, base="develop")[1]) == ["base_missing"]


def test_garbled_answer_is_unreachable(ready):
    def http(*a):
        raise http_client.IncompleteRead(b"")

    assert codes(submit(*ready, http)[1]) == ["unreachable"]


def test_token_access_does_not_refuse_on_a_sample(store):
    """A writable repo past the first 20 is still found."""
    for i in range(25):
        repos.add_repo(store, "w1", f"https://github.com/acme/r{i:02}", "m1")

    def http(method, url, headers, body):
        return (200 if "/r24.git" in url else 403), {}

    ok, note = baseline.token_access(store, "w1", cred(), http)
    assert ok and "not push" in note


FORMS = ["acme/web", "https://github.com/Acme/Web.git", "git@github.com:acme/web",
         "ssh://git@github.com/ACME/web.git", REPO + "/"]


@pytest.mark.parametrize("form", FORMS)
def test_start_branch_matches_every_form_of_the_repo(ready, form):
    store, vault = ready
    repos.add_repo(store, "w1", "git@github.com:Acme/web.git", "m1")
    repos.set_start_branch(store, "w1", form, "develop")
    assert submit(store, vault, Host(), repo=form)[0] == "develop"
    assert submit(store, vault, Host(), repo=REPO)[0] == "develop"
    assert check_base(store, vault, SimpleNamespace(require_pr=False), None, "w1", "m1", form,
                      "claude", "HEAD") == ("develop", [])
    repos.set_start_branch(store, "w1", form, None)
    assert submit(store, vault, Host(), repo=REPO)[0] == "main"


def test_two_old_rows_for_one_repo_a_set_branch_wins(ready):
    store, vault = ready
    repos.add_repo(store, "w1", REPO, "m1")
    repos.add_repo(store, "w1", "git@github.com:acme/web", "m1")
    store.exec("UPDATE repos SET start_branch='develop' WHERE url LIKE 'https%'")
    assert submit(store, vault, Host(), repo="git@github.com:acme/web")[0] == "develop"
    assert {r["start_branch"] for r in repos.list_repos(store, "w1")} == {"develop"}
    repos.set_start_branch(store, "w1", "acme/web", None)
    assert submit(store, vault, Host(), repo=REPO)[0] == "main"


def test_other_hosts_keep_case_sensitive_paths(store):
    repos.add_repo(store, "w1", "https://git.example.com/Team/App", "m1")
    with pytest.raises(NotFound):
        repos.set_start_branch(store, "w1", "https://git.example.com/team/app", "develop")


@pytest.mark.parametrize("kw", [dict(push=301), dict(repo=301), dict(push=401, repo=301)])
def test_moved_repo_is_named_as_moved(ready, kw):
    found = submit(*ready, Host(**kw))[1]
    assert codes(found) == ["repo_moved"] and "has moved" in found[0].what and "new address" in found[0].fix


@pytest.mark.parametrize("kw", [dict(push=302), dict(push=401)])
def test_one_repo_does_not_reject_a_validated_token(store, kw):
    repos.add_repo(store, "w1", REPO, "m1")
    ok, note = baseline.token_access(store, "w1", cred(), Host(**kw))
    assert ok and "acme/web" in note and "rejected" not in note


def test_token_access_time_is_bounded(store, monkeypatch):
    monkeypatch.setattr(baseline, "CHECK_SECONDS", 0.2)
    for i in range(12):
        repos.add_repo(store, "w1", f"https://github.com/acme/r{i:02}", "m1")
    release = threading.Event()

    def http(*a):
        release.wait(5)
        return 403, {}

    began = time.monotonic()
    try:
        ok, note = baseline.token_access(store, "w1", cred(), http)
    finally:
        release.set()
    assert ok and "could not be confirmed in time" in note and time.monotonic() - began < 3


@pytest.mark.parametrize("other", [301, 401, None])
def test_token_access_denied_and_none_accepted_is_refused(store, other):
    repos.add_repo(store, "w1", "https://github.com/acme/ro", "m1")
    repos.add_repo(store, "w1", REPO, "m1")

    def http(method, url, headers, body):
        if "/ro.git" in url:
            return 403, {}
        if other is None:
            raise Rejected("cannot reach github.com")
        return other, {}

    ok, note = baseline.token_access(store, "w1", cred(), http)
    assert not ok and "acme/ro" in note


def test_token_access_names_every_read_only_repo_after_one_accepted(store):
    for i in range(12):
        repos.add_repo(store, "w1", f"https://github.com/acme/r{i:02}", "m1")

    def http(method, url, headers, body):
        return (403 if "/r11.git" in url else 200), {}

    assert baseline.token_access(store, "w1", cred(), http) == (True, "This token can read acme/r11 but not push")


def test_token_access_says_how_many_were_not_checked(store, monkeypatch):
    monkeypatch.setattr(baseline, "CHECK_SECONDS", 0.2)
    for i in range(12):
        repos.add_repo(store, "w1", f"https://github.com/acme/r{i:02}", "m1")
    release = threading.Event()

    def http(method, url, headers, body):
        if "/r00.git" not in url:
            release.wait(5)
        return 200, {}

    try:
        ok, note = baseline.token_access(store, "w1", cred(), http)
    finally:
        release.set()
    assert ok and "11 of 12 repos were not checked in time" in note


@pytest.mark.parametrize("location, address", [
    ("https://github.com/acme/new.git/info/refs?service=git-receive-pack", "https://github.com/acme/new"),
    ("https://evil.example/acme/new.git/info/refs?service=git-receive-pack", None),
    (None, None),
])
def test_moved_repo_of_an_existing_run_asks_for_a_new_run(ready, location, address):
    store, vault = ready
    task = SimpleNamespace(ws="w1", repo=REPO, agent="claude", base="main", started_by="m1", owner="m1")
    asked = []

    def http(method, url, headers, body):
        asked.append(url)
        return 301, {"location": location} if location else {}

    found = baseline.for_run(store, vault, task, adversary=True, http=http)
    assert codes(found) == ["repo_moved"] and found[0].blocks
    assert "cannot be changed" in found[0].fix and "start a new run" in found[0].fix
    assert (address in found[0].fix) if address else ("https://" not in found[0].fix)
    assert all("acme/web" in u for u in asked)
