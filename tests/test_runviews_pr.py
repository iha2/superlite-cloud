import json

import pytest

from slcloud import runviews

GOOD = {
    "github": "https://github.com/o/r/pull/7",
    "bitbucket": "https://bitbucket.org/ws/repo/pull-requests/3",
}


@pytest.mark.parametrize("host", sorted(GOOD))
def test_summary_exposes_pr_url(host):
    assert runviews._pr_result(json.dumps({"pr_url": GOOD[host], "x": 1})) == {"pr_url": GOOD[host]}


def test_summary_exposes_bitbucket_pr_url():
    url = GOOD["bitbucket"]
    assert runviews._pr_result({"pr_url": url}) == {"pr_url": url}


@pytest.mark.parametrize("bad", [
    "https://evil.com/https://bitbucket.org/", "http://bitbucket.org/a/b", "javascript:alert(1)",
    "https://gitlab.com/a/b/-/merge_requests/1", "https://bitbucket.org.evil.com/x",
    "https://bitbucket.org@evil.com/x", "https://github.com@evil.com/x", 5, None,
])
def test_summary_drops_other_hosts(bad):
    assert runviews._pr_result(json.dumps({"pr_url": bad})) is None


def _row(owner):
    return {"id": "t1", "name": "fix", "owner": owner, "started_by": owner, "workspace": "w1", "repo": "",
            "agent": "claude", "status": "done", "created": "", "updated": "",
            "result": json.dumps({"pr_url": GOOD["github"]})}


def test_summary_hides_pr_without_view_access():
    from slcloud.auth import Principal
    who = Principal("w1", "member", "m2", "bob")
    d = runviews._summary(None, who, _row("m1"), {"m1": "ada", "m2": "bob"}, {})
    assert d["access"] == "none" and "result" not in d
    assert GOOD["github"] not in json.dumps(d)


@pytest.mark.parametrize("level", ["view", "edit"])
def test_summary_shows_pr_with_view_access(level):
    from slcloud.auth import Principal
    who = Principal("w1", "member", "m2", "bob")
    d = runviews._summary(None, who, _row("m1"), {"m1": "ada", "m2": "bob"}, {"t1": level})
    assert d["access"] == level and d["result"] == {"pr_url": GOOD["github"]}


def test_summary_owner_sees_pr():
    from slcloud.auth import Principal
    who = Principal("w1", "member", "m1", "ada")
    d = runviews._summary(None, who, _row("m1"), {"m1": "ada"}, {})
    assert d["result"] == {"pr_url": GOOD["github"]}


from test_runviews import env, setstatus, sub  # noqa: E402,F401  (env is a fixture)


@pytest.mark.parametrize("url,kept", [
    ("javascript:alert(1)", False), ("https://evil.example/x", False),
    ("https://github.com@evil.com/x", False), (GOOD["github"], True), (GOOD["bitbucket"], True),
])
def test_view_run_detail_origin_checks_pr_url(env, url, kept):
    st, eng, ids, who, _ = env
    t = sub(eng, ids["chris"])
    setstatus(st, t, "done", result=json.dumps({"pr_url": url, "fetch": "git fetch x"}))
    d = runviews.view_run(st, who["chris"], "login_fix")
    assert d["result"]["fetch"] == "git fetch x"
    assert (d["result"].get("pr_url") == url) is kept and ("pr_url" in d["result"]) is kept
    assert url not in json.dumps(d) or kept
