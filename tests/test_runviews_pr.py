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
