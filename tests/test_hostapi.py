import urllib.error

import pytest

from slcloud import hostapi
from slcloud.errors import Rejected
from slcloud.githost_types import Account

GOOD = "ghp_good1234"


def fake(code=200, data=None, seen=None):
    def http(method, url, headers, body):
        if seen is not None:
            seen.append((method, url, headers, body))
        return code, {"login": "octo", "name": "Octo Cat"} if data is None else data
    return http


def test_validate_github_ok():
    seen = []
    a = hostapi.validate("github", GOOD, None, fake(seen=seen))
    assert a == Account("octo", "Octo Cat", [], None)
    assert seen[0][:2] == ("GET", "https://api.github.com/user")
    assert seen[0][2]["Authorization"] == f"Bearer {GOOD}"


def test_name_falls_back_to_login():
    a = hostapi.validate("github", GOOD, None, fake(data={"login": "octo", "name": None}))
    assert a.name == "octo"


def test_github_401_rejected():
    with pytest.raises(Rejected) as e:
        hostapi.validate("github", GOOD, None, fake(401, {}))
    assert str(e.value) == "github rejected the token (HTTP 401)"


def test_rejected_message_has_no_token():
    with pytest.raises(Rejected) as e:
        hostapi.validate("github", GOOD, None, fake(403, {}))
    assert GOOD not in str(e.value)


def test_unsupported_host():
    with pytest.raises(Rejected, match="unsupported host: gitlab"):
        hostapi.validate("gitlab", GOOD, None, fake())


def test_host_for_repo():
    assert hostapi.host_for_repo("https://github.com/o/r.git") == "github"
    assert hostapi.host_for_repo("git@github.com:o/r.git") == "github"
    assert hostapi.host_for_repo("ssh://git@github.com/o/r") == "github"
    assert hostapi.host_for_repo("https://gitlab.com/o/r") is None
    assert hostapi.host_for_repo("") is None


def test_owner_name_shorthand():
    assert hostapi.host_for_repo("o/r") == "github"


def test_urllib_http_unreachable(monkeypatch):
    def boom(*a, **k):
        raise urllib.error.URLError("nope")
    monkeypatch.setattr(hostapi.urllib.request, "urlopen", boom)
    with pytest.raises(Rejected) as e:
        hostapi.urllib_http("GET", "https://api.github.com/user", {"Authorization": f"Bearer {GOOD}"}, None)
    assert str(e.value) == "cannot reach api.github.com"
