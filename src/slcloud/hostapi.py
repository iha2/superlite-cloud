"""Host recognition and token validation. One of three modules that import urllib."""
from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import TYPE_CHECKING

from . import repos
from .errors import Rejected
from .vault import mask

if TYPE_CHECKING:
    from .githost_types import Account

HOST_NAMES = {"github.com": "github", "bitbucket.org": "bitbucket"}


def host_for_repo(url: str) -> str | None:
    if not isinstance(url, str):
        return None
    parsed = repos._parse(repos.expand_shorthand(url).strip())
    return HOST_NAMES.get(parsed[1].lower()) if parsed else None


class Direct(dict):
    """Headers of a question about a credential: a redirect is the answer and is not followed.
    Its data is then {"location": where it pointed}."""


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def urllib_http(method: str, url: str, headers: dict, body: dict | None) -> tuple[int, dict | list]:
    data = json.dumps(body).encode() if body is not None else None
    hdrs = dict(headers)
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    auth = {k: v for k, v in hdrs.items() if k.lower() == "authorization"}
    req = urllib.request.Request(url, data=data, headers={k: v for k, v in hdrs.items() if k not in auth},
                                 method=method)
    for k, v in auth.items():  # unredirected: a redirect never carries the credential to another host
        req.add_unredirected_header(k, v)
    host = urllib.parse.urlparse(url).hostname
    send = urllib.request.build_opener(_Stay).open if isinstance(headers, Direct) else urllib.request.urlopen
    try:
        with send(req, timeout=15) as r:
            code, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read()
        if isinstance(headers, Direct) and 300 <= code < 400 and e.headers.get("Location"):
            return code, {"location": e.headers["Location"]}
    except (urllib.error.URLError, OSError, ValueError):
        raise Rejected(f"cannot reach {host}") from None
    try:
        return code, json.loads(raw or b"{}")
    except ValueError:
        return code, {}


BB_SCOPES = ("read:user:bitbucket, read:repository:bitbucket, write:repository:bitbucket, "
             "read:pullrequest:bitbucket, write:pullrequest:bitbucket")


def _bitbucket(token: str, email: str | None, http) -> Account:
    from .githost_types import Account

    if not email:
        raise Rejected("Bitbucket needs your Atlassian account email")
    basic = base64.b64encode(f"{email}:{token}".encode()).decode()
    code, data = http("GET", "https://api.bitbucket.org/2.0/user", {"Authorization": f"Basic {basic}"}, None)
    d = data if isinstance(data, dict) else {}
    if code == 403 and "scope" in json.dumps(d).lower():
        raise Rejected(f"bitbucket: token lacks a required scope ({BB_SCOPES})")
    if code != 200:
        raise Rejected(mask(f"bitbucket rejected the token (HTTP {code})", [token]))
    login = d.get("username") or d.get("nickname") or ""
    return Account(login, d.get("display_name") or login, [], None)


def validate(host: str, token: str, email: str | None, http) -> Account:
    from .githost_types import Account

    if host == "bitbucket":
        return _bitbucket(token, email, http)
    if host != "github":
        raise Rejected(f"unsupported host: {host}")
    code, data = http("GET", "https://api.github.com/user",
                      {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}, None)
    if code != 200:
        raise Rejected(mask(f"github rejected the token (HTTP {code})", [token]))
    d = data if isinstance(data, dict) else {}
    return Account(d.get("login", ""), d.get("name") or d.get("login", ""), [], None)


_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")  # leading dots/hyphens ok (acme/.github); "." and ".." are not


def push_url(url: str) -> str | None:
    """https://<host>/<owner>/<name>.git for a github.com or bitbucket.org repo in any accepted form
    (https, ssh://, user@host:path, owner/name), else None. The member's HTTPS helper answers it."""
    if not isinstance(url, str):
        return None
    u = repos.expand_shorthand(url).strip()
    parsed = repos._parse(u)
    if not parsed or parsed[1].lower() not in HOST_NAMES:
        return None
    path = u.split(":", 1)[1] if parsed[0] == "scp" else u.split("://", 1)[1].split("/", 1)[1]
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    parts = path.split("/")
    if len(parts) != 2 or not all(_SEGMENT.match(p) and p not in (".", "..") for p in parts):
        return None
    return f"https://{parsed[1].lower()}/{parts[0]}/{parts[1]}.git"
