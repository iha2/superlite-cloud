from types import SimpleNamespace

import pytest

from slcloud import members
from slcloud.errors import Rejected
from slcloud.githosts import GitCreds
from slcloud.store import Store
from slcloud.vault import Vault

TOK = "ghp_good1234"


def _validate(host, token, email):
    if token.startswith("bad"):
        raise Rejected(f"GitHub rejected {token}")
    return SimpleNamespace(login="octo", name="Octo Cat", expires_at=None)


@pytest.fixture
def env(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    for mid in ("m1", "m2"):  # bare member rows: save writes only for a present, not-removed member
        st.exec("INSERT INTO members(id,workspace,handle,email,role) VALUES(?,'w0',?,NULL,'member')", (mid, mid))
    return st, GitCreds(st, Vault(st, "master"), _validate)


def test_save_list_shape(env):
    _, gc = env
    assert gc.save("m1", "github", TOK) == {"host": "github", "login": "octo", "last4": "1234",
                                           "source": "pat", "expires_at": None}
    [row] = gc.list("m1")
    assert row["host"] == "github" and row["last4"] == "1234" and row["set_at"]
    assert set(row) == {"host", "login", "last4", "source", "expires_at", "set_at"}


def test_cross_member_isolation(env):
    _, gc = env
    gc.save("m1", "github", TOK)
    assert gc.list("m2") == [] and gc.for_run("m2", "github") is None
    assert gc.delete("m2", "github") is False
    assert gc.for_run("m1", "github").token == TOK


def test_bad_token_stores_nothing(env):
    st, gc = env
    with pytest.raises(Rejected) as e:
        gc.save("m1", "github", "bad_secret_9999")
    assert "bad_secret_9999" not in str(e.value)
    assert st.query("SELECT * FROM git_credentials") == []


def test_unsupported_host(env):
    _, gc = env
    with pytest.raises(Rejected, match="unsupported host: gitlab"):
        gc.save("m1", "gitlab", TOK)
    assert gc.for_run("m1", "gitlab") is None


def test_no_plaintext_in_db(env):
    st, gc = env
    gc.save("m1", "github", TOK)
    assert TOK not in repr(st.query("SELECT * FROM git_credentials"))


def test_upsert_replaces(env):
    _, gc = env
    gc.save("m1", "github", TOK)
    gc.save("m1", "github", "ghp_other5678")
    [row] = gc.list("m1")
    assert row["last4"] == "5678"
    assert gc.for_run("m1", "github").token == "ghp_other5678"


def test_source_oauth_kept(env):
    _, gc = env
    assert gc.save("m1", "github", TOK, source="oauth")["source"] == "oauth"
    assert gc.list("m1")[0]["source"] == "oauth"


def test_for_run_fills_identity(env):
    st, gc = env
    mid = members.create_member(st, "w1", "pat", "pat@example.com", "member")
    gc.save(mid, "github", TOK)
    c = gc.for_run(mid, "github")
    assert (c.host, c.login, c.name, c.username, c.email) == (
        "github", "octo", "Octo Cat", "x-access-token", "pat@example.com")
    gc.save(mid, "github", TOK, email="other@example.com")
    assert gc.for_run(mid, "github").email == "other@example.com"


def test_delete(env):
    _, gc = env
    gc.save("m1", "github", TOK)
    assert gc.delete("m1", "github") is True and gc.delete("m1", "github") is False


def test_member_removed_deletes_credentials(env):
    st, gc = env
    admin = members.create_member(st, "w1", "boss", "boss@example.com", "admin")
    mid = members.create_member(st, "w1", "pat", "pat@example.com", "member")
    gc.save(mid, "github", TOK)
    gc.save(admin, "github", TOK)
    members.remove(st, mid, admin)
    assert gc.list(mid) == [] and len(gc.list(admin)) == 1


def test_delete_all(env):
    _, gc = env
    gc.save("m1", "github", TOK)
    assert gc.delete_all("m1") == 1 and gc.list("m1") == []


def test_migrate_creates_git_credentials(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    assert st.query("SELECT name FROM sqlite_master WHERE name='git_credentials'")
    st.exec("DROP TABLE git_credentials")
    from slcloud import migrate
    migrate.apply(st, str(tmp_path), "9.9.9")
    assert st.query("SELECT name FROM sqlite_master WHERE name='git_credentials'")


def test_save_bitbucket_stores_email(env):
    st, gc = env
    out = gc.save("m1", "bitbucket", "ATATTgood9012", email="ada@x.io")
    assert out["host"] == "bitbucket"
    assert st.query("SELECT email FROM git_credentials WHERE member='m1' AND host='bitbucket'")[0]["email"] == "ada@x.io"


def test_for_run_bitbucket_username(env):
    st, gc = env
    mid = members.create_member(st, "w1", "pat", "pat@example.com", "member")
    gc.save(mid, "bitbucket", "ATATTgood9012", email="ada@x.io")
    c = gc.for_run(mid, "bitbucket")
    assert (c.host, c.token, c.username, c.email) == (
        "bitbucket", "ATATTgood9012", "x-bitbucket-api-token-auth", "ada@x.io")
    assert gc.for_run(mid, "github") is None


def test_bitbucket_cross_member_isolation(env):
    _, gc = env
    gc.save("m1", "bitbucket", "ATATTgood9012", email="ada@x.io")
    assert gc.for_run("m2", "bitbucket") is None and gc.list("m2") == []


def test_save_for_unknown_member_writes_nothing(env):
    st, gc = env
    with pytest.raises(Rejected, match="no such member"):
        gc.save("ghost", "github", TOK)
    assert st.query("SELECT * FROM git_credentials") == []


def test_save_for_removed_member_writes_nothing(env):
    st, gc = env
    admin = members.create_member(st, "w1", "boss", "boss@example.com", "admin")
    mid = members.create_member(st, "w1", "pat", "pat@example.com", "member")
    members.remove(st, mid, admin)
    with pytest.raises(Rejected, match="no such member"):
        gc.save(mid, "github", TOK)
    assert st.query("SELECT * FROM git_credentials") == []


def test_member_removed_while_validation_pending_writes_nothing(tmp_path):
    """C3: removal lands between the host check and the write; the credential must not come back."""
    st = Store(str(tmp_path / "s.db"))
    admin = members.create_member(st, "w1", "boss", "boss@example.com", "admin")
    mid = members.create_member(st, "w1", "pat", "pat@example.com", "member")

    def racing_validate(host, token, email):
        members.remove(st, mid, admin)
        return SimpleNamespace(login="octo", name="Octo Cat", expires_at=None)

    gc = GitCreds(st, Vault(st, "master"), racing_validate)
    with pytest.raises(Rejected, match="no such member"):
        gc.save(mid, "github", TOK)
    assert st.query("SELECT * FROM git_credentials") == [] and gc.for_run(mid, "github") is None
