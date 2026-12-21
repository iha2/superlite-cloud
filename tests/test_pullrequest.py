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
