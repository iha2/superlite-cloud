"""Host recognition and token validation. One of three modules that import urllib."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import TYPE_CHECKING

from . import repos
from .errors import Rejected
from .vault import mask

if TYPE_CHECKING:
    from .githost_types import Account

HOST_NAMES = {"github.com": "github"}


def host_for_repo(url: str) -> str | None:
    if not isinstance(url, str):
        return None
    parsed = repos._parse(repos.expand_shorthand(url).strip())
    return HOST_NAMES.get(parsed[1].lower()) if parsed else None


def urllib_http(method: str, url: str, headers: dict, body: dict | None) -> tuple[int, dict | list]:
    data = json.dumps(body).encode() if body is not None else None
    hdrs = dict(headers)
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    host = urllib.parse.urlparse(url).hostname
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            code, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read()
    except (urllib.error.URLError, OSError, ValueError):
        raise Rejected(f"cannot reach {host}") from None
    try:
        return code, json.loads(raw or b"{}")
    except ValueError:
        return code, {}


def validate(host: str, token: str, email: str | None, http) -> Account:
    from .githost_types import Account

    if host != "github":
        raise Rejected(f"unsupported host: {host}")
    code, data = http("GET", "https://api.github.com/user",
                      {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}, None)
    if code != 200:
        raise Rejected(mask(f"github rejected the token (HTTP {code})", [token]))
    d = data if isinstance(data, dict) else {}
    return Account(d.get("login", ""), d.get("name") or d.get("login", ""), [], None)
