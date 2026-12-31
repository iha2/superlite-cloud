import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer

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


BB = "ATATTgood9012"


def bb_fake(code=200, data=None, seen=None):
    def http(method, url, headers, body):
        if seen is not None:
            seen.append((method, url, headers, body))
        return code, {"username": "bb", "display_name": "Bee Bee"} if data is None else data
    return http


def test_bitbucket_needs_email():
    for email in (None, ""):
        with pytest.raises(Rejected) as e:
            hostapi.validate("bitbucket", BB, email, bb_fake())
        assert str(e.value) == "Bitbucket needs your Atlassian account email"


def test_bitbucket_basic_auth_header():
    import base64
    seen = []
    a = hostapi.validate("bitbucket", BB, "ada@x.io", bb_fake(seen=seen))
    assert a == Account("bb", "Bee Bee", [], None)
    assert seen[0][:2] == ("GET", "https://api.bitbucket.org/2.0/user")
    assert seen[0][2]["Authorization"] == "Basic " + base64.b64encode(f"ada@x.io:{BB}".encode()).decode()


def test_bitbucket_scope_403_message():
    with pytest.raises(Rejected) as e:
        hostapi.validate("bitbucket", BB, "ada@x.io", bb_fake(403, {"error": {"message": "Your credentials lack one or more required privilege scopes."}}))
    assert str(e.value) == ("bitbucket: token lacks a required scope (read:user:bitbucket, "
                            "read:repository:bitbucket, write:repository:bitbucket, "
                            "read:pullrequest:bitbucket, write:pullrequest:bitbucket)")


def test_bitbucket_401_rejected():
    with pytest.raises(Rejected) as e:
        hostapi.validate("bitbucket", BB, "ada@x.io", bb_fake(401, {}))
    assert str(e.value) == "bitbucket rejected the token (HTTP 401)"


def test_bitbucket_plain_403_rejected():
    with pytest.raises(Rejected) as e:
        hostapi.validate("bitbucket", BB, "ada@x.io", bb_fake(403, {}))
    assert str(e.value) == "bitbucket rejected the token (HTTP 403)"


def test_bitbucket_message_has_no_token():
    for code, data in ((401, {}), (403, {"error": {"message": f"scope {BB}"}}), (500, {})):
        with pytest.raises(Rejected) as e:
            hostapi.validate("bitbucket", BB, "ada@x.io", bb_fake(code, data))
        assert BB not in str(e.value)


def test_bitbucket_name_falls_back():
    a = hostapi.validate("bitbucket", BB, "ada@x.io", bb_fake(data={"username": "bb"}))
    assert a == Account("bb", "bb", [], None)
    a = hostapi.validate("bitbucket", BB, "ada@x.io", bb_fake(data={"nickname": "nn"}))
    assert a.login == "nn"


def test_host_for_repo_bitbucket():
    assert hostapi.host_for_repo("https://bitbucket.org/ws/r.git") == "bitbucket"
    assert hostapi.host_for_repo("git@bitbucket.org:ws/r.git") == "bitbucket"


def test_gitlab_still_unsupported():
    assert hostapi.host_for_repo("https://gitlab.com/o/r") is None
    with pytest.raises(Rejected, match="unsupported host: gitlab"):
        hostapi.validate("gitlab", BB, "ada@x.io", bb_fake())


def test_urllib_http_authorization_not_redirect_forwarded(monkeypatch):
    seen = {}

    def fake(req, timeout=None):
        seen["redirected"] = dict(req.headers)
        seen["unredirected"] = dict(req.unredirected_hdrs)
        raise urllib.error.URLError("stop")
    monkeypatch.setattr(hostapi.urllib.request, "urlopen", fake)
    with pytest.raises(Rejected):
        hostapi.urllib_http("GET", "https://api.bitbucket.org/2.0/user", {"Authorization": "Basic abc"}, None)
    assert "Authorization" not in seen["redirected"]
    assert seen["unredirected"] == {"Authorization": "Basic abc"}


@pytest.mark.parametrize("url,want", [
    ("https://github.com/acme/.github", "https://github.com/acme/.github.git"),
    ("https://github.com/-acme/-web", "https://github.com/-acme/-web.git"),
    ("git@bitbucket.org:ws/.config.git", "https://bitbucket.org/ws/.config.git"),
    ("ssh://git@github.com:22/acme/web", "https://github.com/acme/web.git"),
])
def test_push_url_leading_dots_hyphens_and_ports(url, want):
    assert hostapi.push_url(url) == want


@pytest.mark.parametrize("url", [
    "https://github.com/acme/.", "https://github.com/acme/..", "https://github.com/./web",
    "https://github.com/../web", "https://github.com/acme/we b", "https://github.com/acme/a/b",
    "https://github.com/acme/w@b",
])
def test_push_url_still_rejects_unsafe_segments(url):
    assert hostapi.push_url(url) is None


def test_credential_question_does_not_follow_a_redirect():
    asked = []

    class Moved(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_response(301 if self.path == "/old" else 200)
            self.send_header("Location", "/new")
            self.end_headers()

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Moved)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/old"
        assert hostapi.urllib_http("GET", url, hostapi.Direct(Authorization="Basic abc"), None) == (301, {"location": "/new"})
        assert asked == ["/old"]
    finally:
        server.shutdown()
        server.server_close()
