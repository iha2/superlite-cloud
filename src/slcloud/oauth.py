"""GitHub OAuth App web flow (PKCE S256): signed state and code exchange."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from urllib.parse import urlencode

from .errors import Rejected

STATE_TTL = 600.0
_AUTH = "https://github.com/login/oauth/authorize"
_TOKEN = "https://github.com/login/oauth/access_token"


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _mac(secret: str, body: str) -> str:
    return _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())


def _sid_hash(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


def sign_state(secret: str, sid: str, host: str, now: float) -> str:
    payload = {"sid_hash": _sid_hash(sid), "host": host, "exp": now + STATE_TTL,
               "nonce": secrets.token_hex(8)}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    return f"{body}.{_mac(secret, body)}"


def check_state(secret: str, state: str, sid: str, host: str, now: float) -> None:
    bad = Rejected("invalid state")
    parts = state.split(".") if isinstance(state, str) else []
    if len(parts) != 2:
        raise bad
    body, mac = parts
    if not hmac.compare_digest(mac.encode(), _mac(secret, body).encode()):
        raise bad
    try:
        p = json.loads(_unb64(body))
        exp = float(p["exp"])
        ok = hmac.compare_digest(str(p["sid_hash"]).encode(), _sid_hash(sid).encode()) and p["host"] == host
    except (ValueError, KeyError, TypeError):
        raise bad from None
    if not ok:
        raise bad
    if now >= exp:
        raise Rejected("state expired")


def _redirect(public_url: str) -> str:
    return f"{public_url.rstrip('/')}/web/api/git-hosts/github/callback"


def authorize_url(client_id: str, public_url: str, state: str, challenge: str) -> str:
    q = urlencode({"client_id": client_id, "redirect_uri": _redirect(public_url),
                   "scope": "repo read:user", "state": state,
                   "code_challenge": challenge, "code_challenge_method": "S256"})
    return f"{_AUTH}?{q}"


def exchange(code: str, verifier: str, client_id: str, client_secret: str, public_url: str, http) -> str:
    body = {"client_id": client_id, "client_secret": client_secret, "code": code,
            "code_verifier": verifier, "redirect_uri": _redirect(public_url)}
    try:
        status, data = http("POST", _TOKEN, {"Accept": "application/json"}, body)
    except Exception:
        raise Rejected("GitHub token exchange failed") from None
    if status >= 400:
        raise Rejected(f"GitHub token exchange failed (HTTP {status})")
    tok = data.get("access_token") if isinstance(data, dict) else None
    if not isinstance(tok, str) or not tok:
        err = data.get("error") if isinstance(data, dict) else None
        code_s = err if isinstance(err, str) and err.replace("_", "").isalnum() else "no token"
        raise Rejected(f"GitHub token exchange failed ({code_s})")
    return tok
