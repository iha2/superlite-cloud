"""Model keys per workspace and factory tokens (operator-set fallback); only a 4-char tail ever leaves."""
from __future__ import annotations

from datetime import datetime, timezone

from .errors import NotFound, Rejected
from .vault import PROVIDERS, _tail


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _provider(provider: str) -> str:
    if provider not in PROVIDERS:
        raise Rejected("unknown provider")
    return provider


def _secret(text: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise Rejected("key required")
    return text.strip()


def _audit(store, by: str, ws, action: str, provider: str) -> None:
    # target is the provider only: no secret or tail goes into an audit row
    store.exec("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
               (_now(), by, ws, action, provider, ""))


def _row(provider: str, tail: str, set_at: str | None, source: str, **extra) -> dict:
    return {"provider": provider, "tail": tail or "", "set_at": set_at, "source": source, **extra}


def list_model_keys(store, vault, workspace: str) -> list[dict]:
    return [_row(r["provider"], r["last4"], r["set_at"], "workspace") for r in vault.info(workspace)]


def set_model_key(store, vault, workspace: str, provider: str, key: str, by: str) -> dict:
    _provider(provider)
    key = _secret(key)
    vault.set(workspace, provider, key)
    _audit(store, by, workspace, "key.set", provider)
    return _row(provider, _tail(key), _set_at(vault, workspace, provider), "workspace")


def _set_at(vault, workspace: str, provider: str) -> str | None:
    return next((r["set_at"] for r in vault.info(workspace) if r["provider"] == provider), None)


def remove_model_key(store, vault, workspace: str, provider: str, by: str) -> None:
    _provider(provider)
    if not vault.delete(workspace, provider):
        raise NotFound("no such key")
    _audit(store, by, workspace, "key.remove", provider)


def list_factory_tokens(store, vault) -> list[dict]:
    rows = store.query("SELECT agent, last4, set_by, tested_at, ciphertext FROM factory_tokens ORDER BY agent")
    return [_row(r["agent"], r["last4"], r["tested_at"], "factory", set_by=r["set_by"]) for r in rows]


def set_factory_token(store, vault, provider: str, token: str, by: str) -> dict:
    _provider(provider)
    token = _secret(token)
    store.exec("INSERT INTO factory_tokens(agent,ciphertext,last4,set_by,tested_at) VALUES(?,?,?,?,?) "
               "ON CONFLICT(agent) DO UPDATE SET ciphertext=excluded.ciphertext, last4=excluded.last4, "
               "set_by=excluded.set_by, tested_at=excluded.tested_at",
               (provider, vault.seal(token), _tail(token), by, _now()))
    _audit(store, by, None, "factory_token.set", provider)
    return _row(provider, _tail(token), store.query(
        "SELECT tested_at FROM factory_tokens WHERE agent=?", (provider,))[0]["tested_at"], "factory")


def remove_factory_token(store, vault, provider: str, by: str) -> None:
    _provider(provider)
    if store.exec("DELETE FROM factory_tokens WHERE agent=?", (provider,)) < 1:
        raise NotFound("no such token")
    _audit(store, by, None, "factory_token.remove", provider)


def resolve_key(store, vault, workspace: str, provider: str) -> str | None:
    """The workspace's own key, else the operator's factory token, else None."""
    own = vault.get(workspace, provider)
    if own:
        return own
    rows = store.query("SELECT ciphertext FROM factory_tokens WHERE agent=?", (provider,))
    return vault.unseal(rows[0]["ciphertext"]) if rows else None
