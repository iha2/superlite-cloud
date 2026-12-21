"""Run previews: host parsing, URLs, detection, signed tokens and the live-sandbox registry."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import urlsplit

# --- hosts ---------------------------------------------------------------

_LABEL = re.compile(r"^([0-9a-f]{12})-([1-9][0-9]{0,4})$")


def parse_preview_host(host: str, domain: str) -> tuple[str, int] | None:
    host = host.strip().lower()
    if host.count(":") > 1:
        return None
    if ":" in host:
        host, _, hp = host.partition(":")
        if not hp.isdigit():
            return None
    suffix = "." + domain.lower()
    if not host.endswith(suffix):
        return None
    m = _LABEL.match(host[: -len(suffix)])
    if not m:
        return None
    port = int(m.group(2))
    if not 1 <= port <= 65535:
        return None
    return "t_" + m.group(1), port


def preview_url(task_id: str, port: int, domain: str, scheme: str = "http",
                host_port: int | None = None) -> str:
    hp = f":{host_port}" if host_port else ""
    return f"{scheme}://{task_id.removeprefix('t_')}-{port}.{domain}{hp}/"


def _valid_port(port) -> bool:
    return type(port) is int and 1 <= port <= 65535


def previews_for(task_id: str, events: list[dict], live: bool, domain: str,
                 scheme: str = "http", host_port: int | None = None) -> list[dict]:
    found: dict[int, str] = {}
    for e in events:
        if not isinstance(e, dict) or e.get("kind") != "preview":
            continue
        d = e.get("data")
        if not isinstance(d, dict):
            continue
        port = d.get("port")
        if not _valid_port(port):
            continue
        found[port] = str(d.get("label") or "")
    return [{"port": p, "label": lb, "url": preview_url(task_id, p, domain, scheme, host_port),
             "live": live} for p, lb in found.items()]


def bare_host(host: str) -> str:
    """Canonical host claim: lowercased, any :port removed."""
    host = host.strip().lower()
    head, sep, tail = host.rpartition(":")
    return head if sep and tail.isdigit() else host


def preview_domain(settings) -> str:
    if settings.preview_domain:
        return settings.preview_domain
    return "preview." + (urlsplit(settings.public_url).hostname or "localhost").lower()


def url_template(settings) -> str:
    u = urlsplit(settings.public_url)
    port = f":{u.port}" if u.port else ""
    return f"{u.scheme or 'http'}://{{id}}-{{port}}.{preview_domain(settings)}{port}/"


# --- detection -----------------------------------------------------------

# Matches `superlite-cli preview <port> [label]` and the plugin's quoted-path form
# `bash "$SUPERLITE/.../superlite-cli" preview <port> [label]`, on any line. A CLI path held
# in a variable (`bash "$CLI" preview 3000`) is not recognised. The label ends at a shell separator
# or a redirect, including a file-descriptor digit after a space (`dashboard 2>&1` -> "dashboard",
# `v2>log` -> "v2"). The end is a lookahead, so `a;b` leaves `;` for the next announce.
_PATTERN = re.compile(
    r"(?:^|[\s;&|/])superlite-cli[\"']?\s+preview\s+([1-9][0-9]{0,4})(?![0-9])(?:\s+(.*?))??\s*(?=$|[;&|<>]|\s[0-9]+[<>])",
    re.M,
)
# Shell tool names by driver: Claude/Codex "Bash", Cursor its tool_call key, Gemini its ACP kind.
_BASH_TOOLS = {"bash", "shell", "run_shell_command", "command_execution", "shelltoolcall", "execute"}
_LABEL_MAX = 60


def _clean_label(raw):
    if not raw:
        return ""
    text = "".join(ch for ch in raw if unicodedata.category(ch)[0] != "C").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text[:_LABEL_MAX].strip()


def detect_previews(event: dict) -> list[tuple[int, str]]:
    """Every (port, label) announced by one Bash tool call, in order (`a; b` announces both)."""
    if not isinstance(event, dict) or event.get("kind") != "tool":
        return []
    tool = event.get("tool")
    if not isinstance(tool, str) or tool.lower() not in _BASH_TOOLS:
        return []
    target = event.get("target")
    if not isinstance(target, str):
        return []
    found = []
    for match in _PATTERN.finditer(target):
        port = int(match.group(1))
        if 1 <= port <= 65535:
            found.append((port, _clean_label(match.group(2))))
    return found


def detect_preview(event: dict) -> tuple[int, str] | None:
    """The first preview announced by one Bash tool call, or None."""
    found = detect_previews(event)
    return found[0] if found else None


# --- tokens --------------------------------------------------------------

_MAX = 4096


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def preview_key(master_key: str) -> bytes:
    return hmac.new(master_key.encode(), b"slc-preview", hashlib.sha256).digest()


def sign(key: bytes, payload: dict, ttl_s: int, now: float) -> str:
    body = {**payload, "exp": now + ttl_s}
    p = _b64(json.dumps(body, separators=(",", ":"), sort_keys=True).encode())
    return p + "." + _b64(hmac.new(key, p.encode("ascii"), hashlib.sha256).digest())


def verify(key: bytes, token: str, now: float) -> dict | None:
    try:
        if not isinstance(token, str) or len(token) > _MAX or not token.isascii():
            return None
        p, dot, s = token.partition(".")
        if not dot or not p or not s or "." in s:
            return None
        want = _b64(hmac.new(key, p.encode("ascii"), hashlib.sha256).digest())
        if not hmac.compare_digest(want.encode(), s.encode()):
            return None
        body = json.loads(_unb64(p))
        exp = body.pop("exp")
        if isinstance(exp, bool) or not isinstance(exp, (int, float)) or now >= exp:
            return None
        return body
    except Exception:
        return None


# --- live-sandbox registry -----------------------------------------------

def record_sandbox(store, task_id: str, container: str) -> None:
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    store.exec("INSERT OR REPLACE INTO sandboxes(task, container, started) VALUES(?,?,?)",
               (task_id, container, started))


def clear_all_sandboxes(store) -> None:
    """Drop every row; called at worker start, since only one worker owns sandboxes."""
    store.exec("DELETE FROM sandboxes")


def clear_sandbox(store, task_id: str, container: str) -> None:
    store.exec("DELETE FROM sandboxes WHERE task=? AND container=?", (task_id, container))


def live_container(store, task_id: str) -> str | None:
    rows = store.query("SELECT container FROM sandboxes WHERE task=?", (task_id,))
    return rows[0]["container"] if rows else None


def announced_ports(store, task_id: str) -> set[int]:
    ports: set[int] = set()
    for r in store.query("SELECT data FROM events WHERE task=? AND kind='preview'", (task_id,)):
        try:
            d = json.loads(r["data"])
        except (TypeError, ValueError):
            continue
        if isinstance(d, dict) and _valid_port(d.get("port")):
            ports.add(d["port"])
    return ports
