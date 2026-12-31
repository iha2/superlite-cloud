"""Workspace repo list: validated, de-duplicated URLs, plus repos seen only in run history."""

from __future__ import annotations

import base64
import os
import re
import select
import socket
import socketserver
import ssl
import subprocess
import threading
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit

from .errors import NotFound, Rejected

CHECK_TIMEOUT = 20  # seconds for one `git ls-remote`

_PATH = r"[^\s\x00-\x1f]"
_USER = r"[A-Za-z0-9_][A-Za-z0-9._-]*"
_SSH_HOST = r"[A-Za-z0-9][A-Za-z0-9.-]*"  # never starts with "-": ssh would read it as an option
# https://host[:port]/path (a user or token in the URL is refused, never stored or stripped),
# ssh://[user@]host[:port]/path, and the scp form user@host:path.
_HTTPS = re.compile(rf"^https://(?P<userinfo>[A-Za-z0-9._~%+-]+@)?(?P<host>[A-Za-z0-9.-]+)(?::(?P<port>\d+))?/{_PATH}+$")
_SSH = re.compile(rf"^ssh://(?:(?P<user>{_USER})@)?(?P<host>{_SSH_HOST})(?::(?P<port>\d+))?/{_PATH}+$")
_SCP = re.compile(rf"^(?P<user>{_USER})@(?P<host>{_SSH_HOST}):[^\s\x00-\x1f:]{_PATH}*$")
_FORMS = "https://..., ssh://host/path or user@host:path"
CREDENTIALS_MSG = ("credentials in repo URLs are not supported; configure the worker's git credentials")


class _InvalidProxyConfiguration(Exception):
    pass


def _parse(u: str):
    """(kind, host, port or None) for an allowed URL form, else None; kind is https, ssh or scp."""
    for kind, rx in (("https", _HTTPS), ("ssh", _SSH), ("scp", _SCP)):
        m = rx.match(u)
        if m:
            g = m.groupdict()
            return kind, g["host"], int(g["port"]) if g.get("port") else None
    return None


def has_https_userinfo(url) -> bool:
    """True for an https URL that carries a user or token before the host."""
    m = _HTTPS.match(url.strip()) if isinstance(url, str) else None
    return bool(m and m.group("userinfo"))


def canonical(url: str) -> str:
    """The stored form: trimmed, no trailing slashes, no .git suffix. Raises Rejected (400) if not
    allowed, including an https URL with credentials (never stripped: that would swap the repo's
    auth without telling anyone)."""
    if not isinstance(url, str):
        raise Rejected("repo url required")
    u = url.strip()
    if not u or u.startswith("-") or _parse(u) is None:
        raise Rejected(f"repo url must be {_FORMS}")
    if has_https_userinfo(u):
        raise Rejected(CREDENTIALS_MSG)
    u = u.rstrip("/")
    if u.endswith(".git"):
        u = u[:-4].rstrip("/")
    if (u.endswith(":") or u.endswith("//") or "/../" in u or u.endswith("/..") or _parse(u) is None):
        raise Rejected(f"repo url must be {_FORMS}")
    return u


_SHORTHAND = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*$")


def expand_shorthand(url):
    """GitHub "owner/name" (what superlite plugins up to 4.5 send) becomes https://github.com/owner/name;
    anything else, including a ".." segment, comes back unchanged for canonical() to judge."""
    if not isinstance(url, str):
        return url
    u = url.strip()
    if _SHORTHAND.match(u) and ".." not in u.split("/"):
        return f"https://github.com/{u}"
    return url


_KEY_URL = re.compile(r"^(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://(?P<auth>[^/]*)(?P<path>.*)$", re.S)
_KEY_SCP = re.compile(r"^(?P<user>[^@:/\s]+@)(?P<host>[^:/\s]+):(?P<path>.*)$", re.S)


def _key(url: str) -> str:
    """Identity of a repo URL: scheme and host are case-insensitive, the path and user are not
    (Team/App and team/app are two repos on a case-sensitive server). A .git suffix and trailing
    slashes do not count."""
    u = (url or "").strip().rstrip("/")
    if u.endswith(".git"):
        u = u[:-4].rstrip("/")
    m = _KEY_URL.match(u)
    if m:
        user, at, host = m.group("auth").rpartition("@")
        return f"{m.group('scheme').lower()}://{user}{at}{host.lower()}{m.group('path')}"
    m = _KEY_SCP.match(u)
    if m:
        return f"{m.group('user')}{m.group('host').lower()}:{m.group('path')}"
    return u


def repo_id(url: str) -> str:
    """Which repo a URL names: every form of a GitHub or Bitbucket address is one repo, in any letter
    case; other hosts keep _key."""
    from . import hostapi  # late: hostapi imports this module
    pushed = hostapi.push_url(url)
    return pushed.lower() if pushed else _key(expand_shorthand(url))


def start_branch(store, workspace: str, url: str) -> str | None:
    """The repo's starting branch, from whichever of its rows has one (the row in this form first)."""
    want, exact = repo_id(url), _key(expand_shorthand(url))
    found = [r for r in store.query("SELECT * FROM repos WHERE workspace=? ORDER BY url", (workspace,))
             if dict(r).get("start_branch") and repo_id(r["url"]) == want]
    return next((r for r in found if _key(r["url"]) == exact), found[0])["start_branch"] if found else None


_USERINFO = re.compile(r"^(?P<scheme>https?://)[^/@]*@", re.I)


def display_url(url):
    """The URL as shown to clients: userinfo of an http(s) URL becomes ***@ (ssh user@host is kept).
    Display only: stored values and what the worker clones with are unchanged."""
    if not isinstance(url, str):
        return url
    return _USERINFO.sub(lambda m: m.group("scheme") + "***@", url)


def _handle(store, member: str | None) -> str | None:
    if not member:
        return None
    rows = store.query("SELECT handle FROM members WHERE id=?", (member,))
    return rows[0]["handle"] if rows else member


_BAD_BRANCH = re.compile(r"^-|[\x00-\x20\x7f]|\.\.")


def valid_branch(name) -> bool:
    """A name safe to put in a git command or a host URL ("HEAD" is not a branch)."""
    return isinstance(name, str) and bool(name) and name != "HEAD" and not _BAD_BRANCH.search(name)


def set_start_branch(store, workspace: str, url: str, branch: str | None) -> None:
    """The branch runs on this repo start from when none is named; None or "" clears it."""
    if branch and not valid_branch(branch):
        raise Rejected("that is not a valid branch name: no leading '-', spaces or control characters")
    k = repo_id(url) if isinstance(url, str) else ""
    with store._lock:
        same = [r["url"] for r in store.query("SELECT url FROM repos WHERE workspace=?", (workspace,))
                if repo_id(r["url"]) == k]
        for u in same:  # an old second row for the repo must not keep the old branch
            store.exec("UPDATE repos SET start_branch=? WHERE workspace=? AND url=?", (branch or None, workspace, u))
    if not same:
        raise NotFound("repo not found")


def list_repos(store, workspace: str) -> list[dict]:
    stats: dict[str, dict] = {}
    for r in store.query("SELECT repo, COUNT(*) n, MAX(created) last FROM tasks "
                         "WHERE workspace=? AND repo IS NOT NULL AND repo!='' GROUP BY repo", (workspace,)):
        s = stats.setdefault(_key(r["repo"]), {"url": r["repo"].strip().rstrip("/"), "runs": 0, "last": None})
        s["runs"] += r["n"]
        s["last"] = max(filter(None, (s["last"], r["last"])), default=None)
    live: dict[str, int] = {}
    for r in store.query("SELECT repo, COUNT(*) n FROM tasks WHERE workspace=? AND repo IS NOT NULL AND repo!='' "
                         "AND status NOT IN ('done','failed','cancelled') GROUP BY repo", (workspace,)):
        live[_key(r["repo"])] = live.get(_key(r["repo"]), 0) + r["n"]
    out, seen = [], set()
    rows = store.query("SELECT * FROM repos WHERE workspace=? ORDER BY url", (workspace,))
    starts: dict[str, str] = {}
    for r in rows:
        if dict(r).get("start_branch"):
            starts.setdefault(repo_id(r["url"]), r["start_branch"])
    for r in rows:
        k = _key(r["url"])
        start = dict(r).get("start_branch") or starts.get(repo_id(r["url"]))
        seen.add(k)
        s = stats.get(k, {})
        out.append({"url": display_url(r["url"]), "added_by": _handle(store, r["added_by"]), "runs": s.get("runs", 0),
                    "last_run": s.get("last"), "source": "added", "default_branch": r["default_branch"],
                    "read_ok": r["read_ok"], "push_ok": r["push_ok"], "error": r["error"],
                    "live_runs": live.get(k, 0),
                    **({"start_branch": start} if start else {})})
    for k, s in sorted(stats.items()):
        if k not in seen:
            out.append({"url": display_url(s["url"]), "added_by": None, "runs": s["runs"], "last_run": s["last"],
                        "source": "history", "live_runs": live.get(k, 0)})
    return out


def add_repo(store, workspace: str, url: str, by: str, *, verify: bool = False) -> dict:
    u = canonical(url)
    result = check(u) if verify else None
    if result is not None and not result["read"]:
        raise Rejected(result["error"] or "cannot read the repository")  # an unreachable URL is refused
    with store._lock:
        existing = next((r["url"] for r in store.query("SELECT url FROM repos WHERE workspace=?", (workspace,))
                         if _key(r["url"]) == _key(u)), None)
        if existing is None:
            name = u.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
            store.exec("INSERT INTO repos(workspace,url,name,added_by,checked_at,default_branch,read_ok,push_ok,error) "
                       "VALUES(?,?,?,?,?,?,?,?,?)",
                       (workspace, u, name, by, datetime.now(timezone.utc).isoformat(),
                        result["default_branch"] if result else None, int(result["read"]) if result else None,
                        None, result["error"] if result else None))
        elif result is not None:
            store.exec("UPDATE repos SET default_branch=?,read_ok=?,push_ok=NULL,error=?,checked_at=? "
                       "WHERE workspace=? AND url=?",
                       (result["default_branch"], int(result["read"]), result["error"],
                        datetime.now(timezone.utc).isoformat(), workspace, existing))
    return next(r for r in list_repos(store, workspace) if _key(r["url"]) == _key(u) and r["source"] == "added")


def list_repo(store, workspace: str, url: str, by: str | None, *, db=None) -> None:
    """Put a canonical URL on the workspace list, unchecked, unless it is there already. `db`: the
    caller's open write transaction, which the row then joins."""
    with store._lock:
        if any(_key(r["url"]) == _key(url) for r in store.query("SELECT url FROM repos WHERE workspace=?",
                                                                  (workspace,))):
            return
        name = url.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        write = db.execute if db is not None else store.exec
        write("INSERT INTO repos(workspace,url,name,added_by,checked_at,default_branch,read_ok,push_ok,error) "
              "VALUES(?,?,?,?,NULL,NULL,NULL,NULL,NULL)", (workspace, url, name, by))


def remove_repo(store, workspace: str, url: str) -> None:
    k = _key(url) if isinstance(url, str) else ""
    with store._lock:
        for r in store.query("SELECT url FROM repos WHERE workspace=?", (workspace,)):
            if _key(r["url"]) == k:
                store.exec("DELETE FROM repos WHERE workspace=? AND url=?", (workspace, r["url"]))
                return
    raise NotFound("repo not found")


def _destination(url: str) -> tuple[str, int, list[tuple[int, tuple]]]:
    parsed = _parse(url)
    if parsed is None:
        raise Rejected("invalid repository host or port")
    kind, host, port = parsed
    if port is None:
        port = 443 if kind == "https" else 22
    if not host or not 1 <= port <= 65535:
        raise Rejected("invalid repository host or port")
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not addresses:
        raise socket.gaierror("cannot resolve repository host")
    # Private Git hosts are allowed (only webhooks block private addresses); the resolved
    # addresses are still pinned so git connects to the host that was resolved here.
    return host, port, [(family, address) for family, _, _, _, address in addresses]


def _configured_https_proxy(host: str, port: int = 443) -> tuple[str, str, int, str | None] | None:
    """Return the configured HTTPS proxy unless NO_PROXY explicitly bypasses it."""
    if urllib.request.proxy_bypass(f"{host}:{port}"):
        return None
    proxies = urllib.request.getproxies()
    value = proxies.get("https") or proxies.get("all")
    if not value:
        return None
    try:
        parsed = urlsplit(value if "://" in value else f"http://{value}")
        proxy_port = parsed.port
        proxy_host = parsed.hostname
    except ValueError:
        raise _InvalidProxyConfiguration from None
    if proxy_port is None:
        proxy_port = 443 if parsed.scheme.lower() == "https" else 80
    if (any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
            or parsed.scheme.lower() not in ("http", "https") or not proxy_host or not 1 <= proxy_port <= 65535
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise _InvalidProxyConfiguration
    auth = None
    if parsed.username is not None:
        credentials = f"{unquote(parsed.username)}:{unquote(parsed.password or '')}".encode()
        auth = "Basic " + base64.b64encode(credentials).decode("ascii")
    return parsed.scheme.lower(), proxy_host, proxy_port, auth


@contextmanager
def _https_proxy(host: str, port: int, addresses: list[tuple[int, tuple]],
                 upstream_proxy: tuple[str, str, int, str | None] | None = None):
    """Tunnel to the validated IP, optionally through configured egress, retaining TLS hostname."""
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(10)
            data = b""
            upstream = None
            try:
                while b"\r\n\r\n" not in data and len(data) < 16384:
                    chunk = self.request.recv(4096)
                    if not chunk:
                        return
                    data += chunk
                if b"\r\n\r\n" not in data or data.index(b"\r\n\r\n") + 4 > 16384:
                    return
                header, remainder = data.split(b"\r\n\r\n", 1)
                target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
                request_line = header.split(b"\r\n", 1)[0]
                if request_line.lower() not in (f"connect {target} http/1.0".lower().encode(),
                                                  f"connect {target} http/1.1".lower().encode()):
                    return
                if upstream_proxy:
                    scheme, proxy_host, proxy_port, auth = upstream_proxy
                    for _, address in addresses:
                        try:
                            upstream = socket.create_connection((proxy_host, proxy_port), timeout=10)
                            if scheme == "https":
                                context = ssl.create_default_context()
                                context.minimum_version = ssl.TLSVersion.TLSv1_2
                                upstream = context.wrap_socket(upstream, server_hostname=proxy_host)
                            ip = address[0]
                            connect_target = f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"
                            lines = [f"CONNECT {connect_target} HTTP/1.1", f"Host: {connect_target}"]
                            if auth:
                                lines.append(f"Proxy-Authorization: {auth}")
                            upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
                            response = b""
                            while b"\r\n\r\n" not in response and len(response) < 16384:
                                chunk = upstream.recv(4096)
                                if not chunk:
                                    break
                                response += chunk
                            if b"\r\n\r\n" in response and response.index(b"\r\n\r\n") + 4 <= 16384:
                                response_header, proxy_remainder = response.split(b"\r\n\r\n", 1)
                                if re.fullmatch(rb"HTTP/1\.[01] 200(?: [^\r\n]*)?",
                                                response_header.split(b"\r\n", 1)[0]):
                                    upstream_remainder = proxy_remainder
                                    break
                        except (OSError, ValueError):
                            pass
                        if upstream is not None:
                            upstream.close()
                            upstream = None
                else:
                    upstream_remainder = b""
                    for family, address in addresses:
                        candidate = socket.socket(family, socket.SOCK_STREAM)
                        candidate.settimeout(10)
                        try:
                            candidate.connect(address)
                        except OSError:
                            candidate.close()
                            continue
                        upstream = candidate
                        break
                if upstream is None:
                    return
                with upstream:
                    self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    if upstream_remainder:
                        self.request.sendall(upstream_remainder)
                    if remainder:
                        upstream.sendall(remainder)
                    while True:
                        ready, _, _ = select.select([self.request, upstream], [], [], 30)
                        if not ready:
                            return
                        for source in ready:
                            chunk = source.recv(65536)
                            if not chunk:
                                return
                            (upstream if source is self.request else self.request).sendall(chunk)
            except (OSError, ValueError):
                return
            finally:
                if upstream is not None:
                    upstream.close()

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

    with Server(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()
            thread.join()


def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    url = args[-2]
    host, port, addresses = _destination(url)
    configured_proxy = _configured_https_proxy(host, port) if url.startswith("https://") else None
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_CONFIG_") and k not in
           {"GIT_DIR", "GIT_WORK_TREE", "GIT_SSH", "GIT_SSH_COMMAND", "GIT_PROXY_COMMAND",
            "GIT_SSL_NO_VERIFY",
            "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy",
            "NO_PROXY", "no_proxy"}}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https:ssh",
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_DIR": os.devnull,
                "NO_PROXY": "", "no_proxy": ""})
    if url.startswith("https://"):
        with _https_proxy(host, port, addresses, configured_proxy) as proxy_port:
            return subprocess.run(["git", "-c", f"http.proxy=http://127.0.0.1:{proxy_port}",
                                   "-c", "http.followRedirects=false", *args],
                                  env=env, capture_output=True, text=True, timeout=timeout)
    env["GIT_SSH_COMMAND"] = (f"ssh -F /dev/null -o BatchMode=yes -o ConnectTimeout=10 "
                              f"-o HostName={addresses[0][1][0]} -o HostKeyAlias={host}")
    return subprocess.run(["git", *args], env=env, capture_output=True, text=True, timeout=timeout)


def check(url: str) -> dict:
    """Can the server read this repo? `git ls-remote --symref -- <url> HEAD`, with a timeout.

    Returns {read, push, default_branch, error}. push is always None: pushing is not tested here.
    Raises Rejected (400) only for a URL the repo list would not accept. A failed read carries
    git's first error line. Private hosts are allowed."""
    u = canonical(url)
    out = {"read": False, "push": None, "default_branch": None, "error": None}
    try:
        r = _run(["ls-remote", "--symref", "--", u, "HEAD"], CHECK_TIMEOUT)
    except Rejected as e:
        out["error"] = str(e)
        return out
    except subprocess.TimeoutExpired:
        out["error"] = "timed out reading the repository"
        return out
    except socket.gaierror:
        out["error"] = "cannot resolve repository host"
        return out
    except _InvalidProxyConfiguration:
        out["error"] = "invalid HTTPS proxy configuration"
        return out
    except OSError:
        out["error"] = "git is not available"
        return out
    if r.returncode != 0:
        detail = next((ln.strip() for ln in (r.stderr or "").splitlines() if ln.strip()), "")
        out["error"] = "cannot read the repository" + (f": {detail[:300]}" if detail else "")
        return out
    out["read"] = True
    m = re.search(r"^ref: refs/heads/(\S+)\s+HEAD$", r.stdout or "", re.M)
    out["default_branch"] = m.group(1) if m else None
    return out


def recheck(store, workspace: str, url: str) -> dict:
    """Check a listed repo again and keep the answer on its row. NotFound when it is not in the list."""
    with store._lock:
        row = next((r for r in store.query("SELECT url FROM repos WHERE workspace=?", (workspace,))
                    if _key(r["url"]) == _key(url)), None)
    if row is None:
        raise NotFound("repo not found")
    res = check(row["url"])
    store.exec("UPDATE repos SET default_branch=?, read_ok=?, push_ok=NULL, error=?, checked_at=? "
               "WHERE workspace=? AND url=?",
               (res["default_branch"], int(res["read"]), res["error"],
                datetime.now(timezone.utc).isoformat(), workspace, row["url"]))
    return res
