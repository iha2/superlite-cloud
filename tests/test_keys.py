"""Model keys and factory tokens: tails only, audit without secrets, allowlist, precedence."""
import pytest

from slcloud import keys
from slcloud.errors import NotFound, Rejected
from slcloud.store import Store
from slcloud.vault import Vault

SECRET = "sk-test-SECRETSECRET-x9Qz"
TOKEN = "sk-ant-FACTORYTOKEN-a1B2"


@pytest.fixture
def env(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    import slcloud.migrate as mig
    mig.apply(st, str(tmp_path), "0.0.0")
    return st, Vault(st, "master")


def test_never_echoed(env):
    st, v = env
    out = [keys.set_model_key(st, v, "demo", "openai", SECRET, "m1"),
           keys.set_factory_token(st, v, "anthropic", TOKEN, "op1"),
           keys.list_model_keys(st, v, "demo"), keys.list_factory_tokens(st, v)]
    assert out[0]["tail"] == "x9Qz" and out[0]["source"] == "workspace" and out[0]["set_at"]
    assert out[1]["tail"] == "a1B2" and out[1]["source"] == "factory"
    keys.remove_model_key(st, v, "demo", "openai", "m1")
    keys.remove_factory_token(st, v, "anthropic", "op1")
    out.append(st.query("SELECT * FROM audit"))
    assert len(out[-1]) == 4
    text = repr(out)
    for secret in (SECRET, TOKEN, "SECRETSECRET", "FACTORYTOKEN"):
        assert secret not in text
    for bad in ("", "  ", None):
        with pytest.raises(Rejected) as e:
            keys.set_model_key(st, v, "demo", "openai", bad, "m1")
        assert SECRET not in str(e.value)


def test_vault_delete(env):
    st, v = env
    v.set("w", "openai", SECRET)
    assert v.get("w", "openai") == SECRET
    assert v.delete("w", "openai") is True
    assert v.get("w", "openai") is None
    assert st.query("SELECT * FROM keys") == []
    assert v.delete("w", "openai") is False


def test_provider_allowlist(env):
    st, v = env
    for f in (lambda p: keys.set_model_key(st, v, "demo", p, SECRET, "m"),
              lambda p: keys.remove_model_key(st, v, "demo", p, "m"),
              lambda p: keys.set_factory_token(st, v, p, TOKEN, "o"),
              lambda p: keys.remove_factory_token(st, v, p, "o")):
        with pytest.raises(Rejected):
            f("evilcorp")
    assert keys.list_model_keys(st, v, "demo") == []


def test_precedence(env):
    st, v = env
    assert keys.resolve_key(st, v, "demo", "openai") is None
    keys.set_factory_token(st, v, "openai", TOKEN, "o")
    assert keys.resolve_key(st, v, "demo", "openai") == TOKEN
    keys.set_model_key(st, v, "demo", "openai", SECRET, "m")
    assert keys.resolve_key(st, v, "demo", "openai") == SECRET
    assert keys.resolve_key(st, v, "other", "openai") == TOKEN
    keys.remove_model_key(st, v, "demo", "openai", "m")
    assert keys.resolve_key(st, v, "demo", "openai") == TOKEN
    keys.remove_factory_token(st, v, "openai", "o")
    assert keys.resolve_key(st, v, "demo", "openai") is None


def test_remove_missing_and_scope(env):
    st, v = env
    with pytest.raises(NotFound):
        keys.remove_factory_token(st, v, "gemini", "o")
    keys.set_model_key(st, v, "demo", "gemini", SECRET, "m")
    with pytest.raises(NotFound):
        keys.remove_model_key(st, v, "other", "gemini", "m")
    assert keys.list_model_keys(st, v, "other") == []
    assert [r["provider"] for r in keys.list_model_keys(st, v, "demo")] == ["gemini"]
