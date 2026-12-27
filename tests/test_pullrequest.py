import pytest

from slcloud.githost_types import RunCred
from slcloud.pullrequest import hand_off

CRED = RunCred("github", "gho_secret1234", "ada-l", "Ada", "x-access-token", "a@x.io")
URL = "https://github.com/o/r"
BR = "superlite/sessions/s1"


class Fake:
    def __init__(self, pulls=None, post=(201, {"html_url": "https://github.com/o/r/pull/7", "number": 7}),
                 repo=(200, {"default_branch": "trunk"}), find_status=200):
        self.calls, self.pulls, self.post, self.repo, self.find_status = [], pulls or [], post, repo, find_status

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if method == "POST":
            return self.post
        if "/pulls?" in url:
            return self.find_status, self.pulls
        return self.repo


def run(cred=CRED, host="github", pushed=True, msg="", http=None, base="main", url=URL):
    return hand_off(cred, host, "ada", url, BR, base, pushed, msg, http or Fake())


def test_opens_pr():
    f = Fake()
    out = run(http=f)
    assert out == [("pr", {"host": "github", "url": "https://github.com/o/r/pull/7", "number": 7})]
    m, u, h, b = f.calls[-1]
    assert (m, u) == ("POST", "https://api.github.com/repos/o/r/pulls")
    assert h["Authorization"] == "Bearer gho_secret1234"
    assert b["head"] == BR and b["base"] == "main"
    assert "head=o:superlite%2Fsessions%2Fs1" in f.calls[0][1]


def test_reuse_existing_pr():
    f = Fake(pulls=[{"html_url": "https://github.com/o/r/pull/3", "number": 3}])
    assert run(http=f) == [("pr", {"host": "github", "url": "https://github.com/o/r/pull/3", "number": 3})]
    assert all(c[0] == "GET" for c in f.calls)


def test_base_head_resolves_default():
    f = Fake()
    run(http=f, base="HEAD")
    assert f.calls[-1][3]["base"] == "trunk"


def test_ssh_url_ok():
    f = Fake()
    assert run(http=f, url="git@github.com:o/r.git")[0][0] == "pr"


def test_no_cred_notice():
    assert run(cred=None) == [("notice", {"text": (
        "No GitHub credential for ada: pushed with worker credentials, no PR opened. "
        "Connect it in Settings \u2192 Git hosts.")})]


def test_unsupported_host_notice():
    for h in ("gitlab", None):
        assert run(host=h) == [("notice", {"text":
            "Repo host not supported for PRs yet: pushed with worker credentials, no PR opened."})]


def test_not_pushed_notice_masked():
    out = run(pushed=False, msg="remote: auth failed for gho_secret1234")
    text = out[0][1]["text"]
    assert out[0][0] == "notice" and "gho_secret1234" not in text
    assert text.startswith("Push with ada's GitHub credential failed (remote: auth failed for ***1234)")
    assert text.endswith("pushed with worker credentials, no PR opened.")


def test_pr_api_error_notice():
    f = Fake(post=(422, {"message": "Validation Failed"}))
    assert run(http=f) == [("notice", {"text": "Pushed as ada, but opening the PR failed (HTTP 422)."})]


def test_revoked_token_notice():
    f = Fake(find_status=401)
    assert run(http=f) == [("notice", {"text":
        "GitHub rejected ada's token: no PR opened. Reconnect it in Settings \u2192 Git hosts."})]


def test_http_exception_notice_no_token():
    def boom(*a):
        raise OSError("gho_secret1234 down")
    out = run(http=boom)
    assert out == [("notice", {"text": "Pushed as ada, but opening the PR failed."})]


def test_bad_repo_url_notice():
    out = run(url="https://github.com/onlyowner")
    assert out == [("notice", {"text": "Pushed as ada, but opening the PR failed."})]


# --- Bitbucket ---
import base64

BBCRED = RunCred("bitbucket", "ATATT3xsecret1234", "ada", "Ada", "x-bitbucket-api-token-auth", "ada@atl.io")
BBURL = "https://bitbucket.org/ws/r"
BBPR = {"links": {"html": {"href": "https://bitbucket.org/ws/r/pull-requests/5"}}, "id": 5}


class BBFake:
    def __init__(self, values=None, post=(201, BBPR), repo=(200, {"mainbranch": {"name": "trunk"}}), find_status=200):
        self.calls, self.values, self.post, self.repo, self.find_status = [], values or [], post, repo, find_status

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        if method == "POST":
            return self.post
        if "/pullrequests?" in url:
            return self.find_status, {"values": self.values}
        return self.repo


def bb(cred=BBCRED, **kw):
    return run(cred=cred, host="bitbucket", url=kw.pop("url", BBURL), **kw)


def test_bitbucket_creates_pr():
    f = BBFake()
    assert bb(http=f) == [("pr", {"host": "bitbucket", "url": "https://bitbucket.org/ws/r/pull-requests/5", "number": 5})]
    m, u, h, b = f.calls[-1]
    assert (m, u) == ("POST", "https://api.bitbucket.org/2.0/repositories/ws/r/pullrequests")
    assert b == {"title": f"superlite: {BR}", "description": "Opened by superlite-cloud for ada.",
                 "source": {"branch": {"name": BR}}, "destination": {"branch": {"name": "main"}}}


def test_bitbucket_reuses_open_pr():
    f = BBFake(values=[{"links": {"html": {"href": "https://bitbucket.org/ws/r/pull-requests/3"}}, "id": 3,
                        "source": {"repository": {"full_name": "ws/r"}}}])
    assert bb(http=f) == [("pr", {"host": "bitbucket", "url": "https://bitbucket.org/ws/r/pull-requests/3", "number": 3})]
    assert all(c[0] == "GET" for c in f.calls)
    from urllib.parse import quote
    assert quote(f'source.branch.name="{BR}" AND state="OPEN" AND source.repository.full_name="ws/r"',
                 safe="") in f.calls[0][1]


def test_bitbucket_fork_pr_same_branch_not_reused():
    fork = {"links": {"html": {"href": "https://bitbucket.org/ws/r/pull-requests/9"}}, "id": 9,
            "source": {"repository": {"full_name": "eve/r"}}}
    f = BBFake(values=[fork])
    assert bb(http=f) == [("pr", {"host": "bitbucket", "url": "https://bitbucket.org/ws/r/pull-requests/5", "number": 5})]
    assert f.calls[-1][0] == "POST"
    from urllib.parse import unquote
    assert 'source.repository.full_name="ws/r"' in unquote(f.calls[0][1])


def test_github_ssh_url_with_port_opens_pr():
    f = Fake()
    assert run(http=f, url="ssh://git@github.com:22/acme/web.git")[0][0] == "pr"
    assert f.calls[-1][1] == "https://api.github.com/repos/acme/web/pulls"
    assert "head=acme:" in f.calls[0][1]


def test_bitbucket_ssh_url_with_port_opens_pr():
    f = BBFake()
    assert bb(http=f, url="ssh://git@bitbucket.org:22/ws/r")[0][0] == "pr"
    assert f.calls[-1][1] == "https://api.bitbucket.org/2.0/repositories/ws/r/pullrequests"


def test_dot_repo_name_opens_pr():
    f = Fake()
    assert run(http=f, url="https://github.com/acme/.github")[0][0] == "pr"
    assert f.calls[-1][1] == "https://api.github.com/repos/acme/.github/pulls"


def test_bitbucket_head_resolves_mainbranch():
    f = BBFake()
    bb(http=f, base="HEAD")
    assert f.calls[-1][3]["destination"]["branch"]["name"] == "trunk"
    assert f.calls[1][1] == "https://api.bitbucket.org/2.0/repositories/ws/r"


def test_bitbucket_uses_basic_auth():
    f = BBFake()
    bb(http=f)
    want = "Basic " + base64.b64encode(b"ada@atl.io:ATATT3xsecret1234").decode()
    assert all(c[2]["Authorization"] == want for c in f.calls)


def test_bitbucket_401_notice():
    assert bb(http=BBFake(find_status=401)) == [("notice", {"text":
        "Bitbucket rejected ada's token: no PR opened. Reconnect it in Settings \u2192 Git hosts."})]


def test_bitbucket_no_cred_notice():
    assert bb(cred=None) == [("notice", {"text": (
        "No Bitbucket credential for ada: pushed with worker credentials, no PR opened. "
        "Connect it in Settings \u2192 Git hosts.")})]


def test_bitbucket_not_pushed_notice_masked():
    text = bb(pushed=False, msg="denied ATATT3xsecret1234")[0][1]["text"]
    assert "ATATT3xsecret1234" not in text and text.startswith("Push with ada's Bitbucket credential failed (denied ***1234)")


def test_bitbucket_ssh_url_and_error():
    assert bb(http=BBFake(), url="git@bitbucket.org:ws/r.git")[0][0] == "pr"
    assert bb(http=BBFake(post=(400, {}))) == [("notice", {"text": "Pushed as ada, but opening the PR failed (HTTP 400)."})]


def test_bitbucket_cred_on_github_url_rejected():
    assert bb(http=BBFake(), url=URL)[0][1]["text"] == "Pushed as ada, but opening the PR failed."


def test_gitlab_unsupported_notice():
    assert run(host="gitlab", cred=BBCRED) == [("notice", {"text":
        "Repo host not supported for PRs yet: pushed with worker credentials, no PR opened."})]


def test_github_unchanged():
    f = Fake()
    assert run(http=f)[0][0] == "pr"
    assert f.calls[0][2]["Authorization"] == "Bearer gho_secret1234"


def test_bitbucket_query_escapes_branch_quotes():
    from urllib.parse import unquote
    f = BBFake()
    from slcloud.pullrequest import open_pr
    open_pr(BBCRED, BBURL, 'x" OR state="MERGED', "main", "t", "b", f)
    q = unquote(f.calls[0][1])
    assert 'name="x\\" OR state=\\"MERGED"' in q


# ---- C11: truthful notices when nothing was pushed ----

def test_no_cred_not_pushed_notice():
    assert run(cred=None, pushed=False) == [("notice", {"text": (
        "No GitHub credential for ada: not pushed (handed back as a bundle), no PR opened. "
        "Connect it in Settings \u2192 Git hosts.")})]


def test_unsupported_host_not_pushed_notice():
    for h in ("gitlab", None):
        assert run(host=h, pushed=False) == [("notice", {"text":
            "Repo host not supported for PRs yet: not pushed (handed back as a bundle), no PR opened."})]


def test_bitbucket_no_cred_not_pushed_notice():
    assert bb(cred=None, pushed=False)[0][1]["text"].startswith(
        "No Bitbucket credential for ada: not pushed (handed back as a bundle), no PR opened.")


def test_member_push_failed_worker_push_landed():
    f = Fake()
    out = hand_off(CRED, "github", "ada", URL, BR, "main", False, "refused by origin", f, worker_pushed=True)
    assert out == [("notice", {"text": "Push with ada's GitHub credential failed (refused by origin): "
                                       "pushed with worker credentials, no PR opened."})]
    assert f.calls == []


def test_member_push_failed_worker_push_failed_too():
    out = hand_off(CRED, "github", "ada", URL, BR, "main", False, "refused by origin", Fake(), worker_pushed=False)
    assert out[0][1]["text"] == ("Push with ada's GitHub credential failed (refused by origin): "
                                 "not pushed (handed back as a bundle), no PR opened.")


@pytest.mark.parametrize("bitbucket", [False, True])
def test_another_runs_pull_request_is_never_reused(bitbucket):
    if bitbucket:
        url = BBPR["links"]["html"]["href"]
        found = {**BBPR, "source": {"repository": {"full_name": "ws/r"}}}
        cred, repo, http = BBCRED, BBURL, BBFake([found])
    else:
        url = "https://github.com/o/r/pull/7"
        cred, repo, http = CRED, URL, Fake([{"html_url": url, "number": 7}])
    out = hand_off(cred, cred.host, "ada", repo, BR, "main", True, "", http, others={url})
    assert out.pr is None and "another run" in out.failed
    assert not [c for c in http.calls if c[0] != "GET"]
