import pytest

from slcloud import oauth
from slcloud.config import load_settings
from slcloud.errors import Rejected

K = "k" * 32


def test_state_roundtrip():
    s = oauth.sign_state(K, "sid1", "github", 1000.0)
    assert oauth.check_state(K, s, "sid1", "github", 1100.0) is None


def test_state_bound_to_sid():
    s = oauth.sign_state(K, "sid1", "github", 1000.0)
    with pytest.raises(Rejected):
        oauth.check_state(K, s, "sid2", "github", 1001.0)


def test_state_bound_to_host():
    s = oauth.sign_state(K, "sid1", "github", 1000.0)
    with pytest.raises(Rejected):
        oauth.check_state(K, s, "sid1", "gitlab", 1001.0)


def test_state_wrong_secret():
    s = oauth.sign_state(K, "sid1", "github", 1000.0)
    with pytest.raises(Rejected):
        oauth.check_state("z" * 32, s, "sid1", "github", 1001.0)


@pytest.mark.parametrize("mut", [
    lambda s: s[:-2] + ("aa" if s[-2:] != "aa" else "bb"),
    lambda s: "x" + s[1:],
    lambda s: s.split(".")[0],
    lambda s: "",
    lambda s: "a.b.c",
    lambda s: "!!!." + s.split(".")[1],
])
def test_state_tamper(mut):
    s = oauth.sign_state(K, "sid1", "github", 1000.0)
    with pytest.raises(Rejected):
        oauth.check_state(K, mut(s), "sid1", "github", 1001.0)


def test_state_10min_expiry():
    s = oauth.sign_state(K, "sid1", "github", 1000.0)
    assert oauth.check_state(K, s, "sid1", "github", 1599.0) is None
    with pytest.raises(Rejected, match="state expired"):
        oauth.check_state(K, s, "sid1", "github", 1700.0)


def test_state_has_nonce_and_no_raw_sid():
    a = oauth.sign_state(K, "sid1", "github", 1000.0)
    assert a != oauth.sign_state(K, "sid1", "github", 1000.0)
    import base64
    body = a.split(".")[0]
    assert b"sid1" not in base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))


def test_authorize_url():
    assert oauth.authorize_url("cid", "http://localhost:8788", "S", "C") == (
        "https://github.com/login/oauth/authorize?client_id=cid&redirect_uri="
        "http%3A%2F%2Flocalhost%3A8788%2Fweb%2Fapi%2Fgit-hosts%2Fgithub%2Fcallback"
        "&scope=repo+read%3Auser&state=S&code_challenge=C&code_challenge_method=S256")


def test_exchange_posts_json_accept():
    seen = []

    def http(method, url, headers, body):
        seen.append((method, url, headers, body))
        return 200, {"access_token": "gho_abcd1234"}

    tok = oauth.exchange("CODE", "VER", "cid", "sec", "http://localhost:8788/", http)
    assert tok == "gho_abcd1234"
    m, url, h, b = seen[0]
    assert (m, url) == ("POST", "https://github.com/login/oauth/access_token")
    assert h["Accept"] == "application/json"
    assert b == {"client_id": "cid", "client_secret": "sec", "code": "CODE", "code_verifier": "VER",
                 "redirect_uri": "http://localhost:8788/web/api/git-hosts/github/callback"}


@pytest.mark.parametrize("resp", [
    (200, {"error": "bad_verification_code", "error_description": "bad CODE sec"}),
    (500, {}),
    (200, {}),
    (200, []),
])
def test_exchange_error_masked(resp):
    with pytest.raises(Rejected) as e:
        oauth.exchange("CODE", "VER", "cid", "sec", "http://x", lambda *a: resp)
    for secret in ("CODE", "sec", "VER"):
        assert secret not in str(e.value)


def test_exchange_http_exception_masked():
    def boom(*a):
        raise OSError("connect failed CODE sec")

    with pytest.raises(Rejected) as e:
        oauth.exchange("CODE", "VER", "cid", "sec", "http://x", boom)
    assert "CODE" not in str(e.value) and "sec" not in str(e.value)


def test_settings_github_client_from_env():
    base = {"SLCLOUD_MASTER_KEY": "m"}
    s = load_settings(base)
    assert s.github_client_id is None and s.github_client_secret is None
    s = load_settings({**base, "SLCLOUD_GITHUB_CLIENT_ID": "i", "SLCLOUD_GITHUB_CLIENT_SECRET": "s"})
    assert (s.github_client_id, s.github_client_secret) == ("i", "s")
