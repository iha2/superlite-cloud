"""Webhook signing and task notifications."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import socket
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

from . import migrate
from .errors import NotFound, Rejected
from .store import Store


# task status -> the event name a hook subscribes to (statuses not listed use their own name)
_EVENT_OF = {"running": "started"}


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class Notifier:
    """Posts a signed task snapshot to each webhook of the task's workspace.

    Delivery follows the same policy as the Test button: public hosts only, the connection pinned to
    the checked address (Host and SNI kept), no redirects. A hook URL that fails the check is skipped."""

    def __init__(self, store: Store, post=None, resolve=socket.getaddrinfo):
        self._store = store
        self._post = post if post is not None else _client_post
        self._resolve = resolve

    def __call__(self, task) -> None:
        ws = getattr(task, "workspace", None) or getattr(task, "ws", None)
        try:
            cols = "id, url, secret, events" if migrate.has_column(self._store, "webhooks", "events") else "id, url, secret"
            hooks = self._store.query(f"SELECT {cols} FROM webhooks WHERE workspace=?", (ws,))
        except Exception:
            return
        name = _EVENT_OF.get(getattr(task, "status", None), getattr(task, "status", None))
        body = json.dumps({"task": task.public()}, sort_keys=True).encode()
        for h in hooks:
            subs = {e.removeprefix("run.") for e in _events(h.get("events"))}
            if subs and name not in subs:  # a selection limits delivery; none (NULL or []) means every event
                continue
            status = None
            try:
                ip = _public_url(h["url"], self._resolve)
                url, host_hdr, ext = _pinned(h["url"], ip)
                r = self._post(
                    url,
                    content=body,
                    headers={
                        "Content-Type": "application/json",
                        **host_hdr,
                        "X-Slcloud-Signature": sign(h["secret"] or "", body),
                    },
                    timeout=10,
                    follow_redirects=False,
                    extensions=ext,
                )
                status = getattr(r, "status_code", None)
            except Exception:
                pass
            _record(self._store, h["id"], status)


def _record(store: Store, hook_id: str, status) -> None:
    """Keep the last delivery result: the HTTP status, or NULL when no response came back."""
    try:
        if migrate.has_column(store, "webhooks", "last_status"):
            store.exec("UPDATE webhooks SET last_status=?, last_at=? WHERE id=?",
                       (int(status) if isinstance(status, int) else None,
                        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), hook_id))
    except Exception:
        pass


def _client_post(url: str, **kw):
    """httpx.post, but through a Client so `extensions` (the SNI name) can be passed."""
    with httpx.Client() as c:
        return c.post(url, **kw)


def _pinned(url: str, ip: str) -> tuple[str, dict, dict]:
    """The URL with its host swapped for the checked `ip`, plus the Host header and TLS name to keep."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    host_hdr = f"[{host}]" if ":" in host else host
    if parts.port:
        host_hdr += f":{parts.port}"
    netloc = f"[{ip}]" if ":" in ip else ip
    if parts.port:
        netloc += f":{parts.port}"
    userinfo, at, _ = parts.netloc.rpartition("@")
    if at:
        netloc = f"{userinfo}@{netloc}"
    ext = {"sni_hostname": host} if parts.scheme == "https" else {}
    return parts._replace(netloc=netloc).geturl(), {"Host": host_hdr}, ext


def _public_url(url: str, resolve=socket.getaddrinfo) -> str:
    """Refuse non-http(s) URLs and hosts that are, or resolve to, non-public addresses.

    Returns one checked address; the caller connects to that address, so a second lookup cannot differ."""
    parts = urlsplit(url or "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Rejected("url must be http(s)")
    try:
        infos = resolve(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80),
                        proto=socket.IPPROTO_TCP)
        addrs = {i[4][0].split("%")[0] for i in infos}
    except OSError:
        raise Rejected("host does not resolve") from None
    for a in addrs:
        ip = ipaddress.ip_address(a)
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_global:
            raise Rejected("url points at a private address")
    return sorted(addrs)[0]


def _events(raw) -> list[str]:
    try:
        v = json.loads(raw) if raw else []
    except ValueError:
        return []
    return [e for e in v if isinstance(e, str)] if isinstance(v, list) else []


def list_hooks(store: Store, workspace: str) -> list[dict]:
    """The workspace's hooks; the signing secret is never returned."""
    extra = "".join(f", {c}" for c in ("events", "last_status", "last_at") if migrate.has_column(store, "webhooks", c))
    rows = store.query(f"SELECT id, url{extra} FROM webhooks WHERE workspace=? ORDER BY rowid", (workspace,))
    return [{"id": r["id"], "url": r["url"], "events": _events(r.get("events")), "created": None,
             "last_status": r.get("last_status"), "last_at": r.get("last_at")} for r in rows]


def remove_hook(store: Store, workspace: str, hook_id: str, by: str) -> None:
    if store.exec("DELETE FROM webhooks WHERE id=? AND workspace=?", (hook_id, workspace)) < 1:
        raise NotFound("no such webhook")
    store.exec("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
               (datetime.now(timezone.utc).isoformat(), by, workspace, "webhook.remove", hook_id, ""))


def test_hook(store: Store, workspace: str, hook_id: str, *, post=_client_post, resolve=socket.getaddrinfo) -> dict:
    """Send a signed ping to one hook of this workspace (5 s timeout, no redirects, public hosts only)."""
    rows = store.query("SELECT url, secret FROM webhooks WHERE id=? AND workspace=?", (hook_id, workspace))
    if not rows:
        raise NotFound("no such webhook")
    ip = _public_url(rows[0]["url"], resolve)
    url, host_hdr, ext = _pinned(rows[0]["url"], ip)  # connect to the checked address, keep Host and SNI
    body = json.dumps({"event": "ping"}, sort_keys=True).encode()
    try:
        r = post(url, content=body, timeout=5, follow_redirects=False, extensions=ext,
                 headers={"Content-Type": "application/json", **host_hdr,
                          "X-Slcloud-Signature": sign(rows[0]["secret"] or "", body)})
    except Exception:
        _record(store, hook_id, None)
        return {"ok": False, "status": 0}
    _record(store, hook_id, r.status_code)
    return {"ok": 200 <= r.status_code < 300, "status": r.status_code}
