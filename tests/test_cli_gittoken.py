import io

from slcloud import cli

URL = "http://h:8787"
TOKEN = "slc_ab"
GIT = "ghp_secret1234"


class Poster:
    def __init__(self, status=200, body=None):
        self.calls = []
        self.status = status
        self.body = body if body is not None else {}

    def __call__(self, method, url, token, body):
        self.calls.append((method, url, token, body))
        return self.status, self.body


def run(argv, post=None, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    env = {"SLCLOUD_URL": URL, "SLCLOUD_TOKEN": TOKEN, "HOME": "/nonexistent"}
    code = cli.main(argv, http=post or Poster(), env=env, stdin=io.StringIO(stdin), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_set_prints_last4_only():
    post = Poster(200, {"works": True, "last4": "1234", "login": "octo"})
    code, out, err = run(["git-token", "set", "github"], post, stdin=GIT + "\n")
    assert code == 0
    assert out == "github: saved (…1234, login octo)\n"
    assert err == ""
    assert GIT not in out + err and TOKEN not in out + err


def test_set_puts_token_only_to_api():
    post = Poster(200, {"works": True, "last4": "1234", "login": "octo"})
    run(["git-token", "set", "github"], post, stdin=GIT + "\n")
    assert post.calls == [("PUT", f"{URL}/api/git-hosts/github", TOKEN, {"token": GIT})]


def test_set_rejected_uses_server_message():
    post = Poster(200, {"works": False, "message": "github rejected the token (HTTP 401)"})
    code, out, err = run(["git-token", "set", "github"], post, stdin=GIT + "\n")
    assert code == 1
    assert err == "rejected: github rejected the token (HTTP 401)\n"
    assert out == ""
    assert GIT not in out + err


def test_not_saved_on_own_401():
    post = Poster(401, {})
    code, out, err = run(["git-token", "set", "github"], post, stdin=GIT + "\n")
    assert code == 1
    assert err == "not saved: HTTP 401 from SLCLOUD_URL\n"
    assert out == ""
    assert GIT not in out + err and TOKEN not in out + err


def test_set_no_token_on_stdin():
    post = Poster(200, {"works": True})
    code, out, err = run(["git-token", "set", "github"], post, stdin="\n")
    assert code == 1
    assert err == "no token on stdin\n"
    assert post.calls == []


def test_set_unsupported_host():
    post = Poster(200, {"works": True})
    code, out, err = run(["git-token", "set", "gitlab"], post, stdin=GIT + "\n")
    assert code == 1
    assert err == "unsupported host: gitlab\n"
    assert post.calls == []


def test_list_table():
    rows = [{"host": "github", "login": "octo", "last4": "1234", "source": "pat", "expires_at": None}]
    post = Poster(200, rows)
    code, out, err = run(["git-token", "list"], post)
    assert code == 0
    assert out == "github  octo  …1234  pat  -\n"
    assert post.calls == [("GET", f"{URL}/api/git-hosts", TOKEN, None)]


def test_list_empty():
    code, out, err = run(["git-token", "list"], Poster(200, []))
    assert code == 0
    assert out == "no git hosts connected\n"


def test_list_failed():
    code, out, err = run(["git-token", "list"], Poster(500, {}))
    assert code == 1
    assert err == "list failed: HTTP 500\n"
    assert out == ""


def test_remove():
    post = Poster(200, {})
    code, out, err = run(["git-token", "remove", "github"], post)
    assert code == 0
    assert out == "github: removed\n"
    assert post.calls == [("DELETE", f"{URL}/api/git-hosts/github", TOKEN, None)]


def test_remove_absent():
    code, out, err = run(["git-token", "remove", "github"], Poster(404, {}))
    assert code == 1
    assert err == "github: not connected\n"
    assert out == ""


def test_remove_other_failure():
    code, out, err = run(["git-token", "remove", "github"], Poster(500, {}))
    assert code == 1
    assert err == "github: not removed (HTTP 500)\n"


def test_remove_unsupported_host():
    post = Poster(200, {})
    code, out, err = run(["git-token", "remove", "gitlab"], post)
    assert code == 1
    assert err == "unsupported host: gitlab\n"
    assert post.calls == []


def test_usage_lists_git_token():
    assert "git-token set <host> [--email E]|list|remove <host>" in cli.USAGE


def test_bad_git_token_args_print_usage():
    for argv in (["git-token"], ["git-token", "set"], ["git-token", "list", "x"],
                 ["git-token", "remove", "github", "--email", "a@b"], ["git-token", "nope", "github"]):
        code, out, err = run(argv)
        assert code == 2, argv
        assert err == cli.USAGE + "\n" and out == "", argv


# --- bitbucket ---------------------------------------------------------------

import pytest

from slcloud import githosts

ATT = "ATATTgood9012"


@pytest.fixture
def bb(monkeypatch):
    monkeypatch.setattr(githosts, "HOSTS", ("github", "bitbucket"))


def test_set_bitbucket_sends_email(bb):
    post = Poster(200, {"works": True, "last4": "9012", "login": "bb"})
    code, out, err = run(["git-token", "set", "bitbucket", "--email", "ada@x.io"], post, stdin=ATT)
    assert code == 0
    assert post.calls == [("PUT", f"{URL}/api/git-hosts/bitbucket", TOKEN,
                           {"token": ATT, "email": "ada@x.io"})]
    assert out == "bitbucket: saved (…9012, login bb)\n"
    assert ATT not in out + err


def test_set_bitbucket_email_before_host(bb):
    post = Poster(200, {"works": True, "last4": "9012", "login": "bb"})
    code, _, _ = run(["git-token", "set", "--email", "ada@x.io", "bitbucket"], post, stdin=ATT)
    assert code == 0 and post.calls[0][3]["email"] == "ada@x.io"


def test_set_bitbucket_without_email_exits_2(bb):
    post = Poster()
    code, out, err = run(["git-token", "set", "bitbucket"], post, stdin=ATT)
    assert code == 2 and post.calls == []
    assert err == "git-token set bitbucket needs --email <atlassian email>\n"
    assert ATT not in out + err


def test_email_rejected_for_github(bb):
    post = Poster()
    code, _, err = run(["git-token", "set", "github", "--email", "a@x.io"], post, stdin=GIT)
    assert code == 2 and post.calls == []
    assert err == "--email is only for bitbucket\n"


def test_remove_bitbucket_and_no_email_flag_on_remove(bb):
    post = Poster(200, {})
    assert run(["git-token", "remove", "bitbucket"], post)[0] == 0
    assert run(["git-token", "remove", "bitbucket", "--email", "a@x.io"], post)[0] == 2


def test_usage_shows_email():
    code, _, err = run(["git-token"])
    assert code == 2 and "git-token set <host> [--email E]" in err
