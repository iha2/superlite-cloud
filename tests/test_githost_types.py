from slcloud.githost_types import PR, Account, RunCred


def test_runcred_repr_masks():
    r = RunCred("github", "ghp_good1234", "octo", "Octo Cat", "x-access-token")
    text = repr(r)
    assert "ghp_good1234" not in text
    assert "***1234" in text
    assert text == (
        "RunCred(host='github', token='***1234', login='octo', name='Octo Cat', "
        "username='x-access-token', email=None)"
    )


def test_runcred_email_defaults_none_and_is_last_field():
    r = RunCred("github", "ghp_good1234", "octo", "Octo Cat", "x-access-token")
    assert r.email is None
    r2 = RunCred("github", "ghp_good1234", "octo", "Octo Cat", "x-access-token", "a@b.c")
    assert r2.email == "a@b.c"


def test_account_fields():
    a = Account("octo", "Octo Cat", [], None)
    assert a.login == "octo"
    assert a.name == "Octo Cat"
    assert a.scopes == []
    assert a.expires_at is None


def test_pr_fields():
    p = PR("github", "https://github.com/o/r/pull/7", 7, False)
    assert p.number == 7
    assert p.host == "github"
    assert p.url == "https://github.com/o/r/pull/7"
    assert p.reused is False
