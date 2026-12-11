"""Workspace repo list: validated, de-duplicated URLs, plus repos seen only in run history."""

from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime, timezone

from . import gitops
from .errors import NotFound, Rejected

CHECK_TIMEOUT = 20  # seconds for one `git ls-remote`

_HTTPS = re.compile(r"^https://[A-Za-z0-9.-]+(:\d+)?/[^\s\x00-\x1f]+$")
_SCP = re.compile(r"^git@[A-Za-z0-9.-]+:[^\s\x00-\x1f:][^\s\x00-\x1f]*$")


def canonical(url: str) -> str:
    """The stored form: trimmed, no trailing slashes, no .git suffix. Raises Rejected (400) if not allowed."""
    if not isinstance(url, str):
        raise Rejected("repo url required")
    u = url.strip()
    if not u or u.startswith("-") or not (_HTTPS.match(u) or _SCP.match(u)):
        raise Rejected("repo url must be https://... or git@host:path")
    u = u.rstrip("/")
    if u.endswith(".git"):
        u = u[:-4].rstrip("/")
    if u.endswith(":") or u.endswith("//") or "/../" in u or u.endswith("/.."):
        raise Rejected("repo url must be https://... or git@host:path")
    return u


def _key(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if u.endswith(".git"):
        u = u[:-4].rstrip("/")
    return u.lower()


def _handle(store, member: str | None) -> str | None:
    if not member:
        return None
    rows = store.query("SELECT handle FROM members WHERE id=?", (member,))
    return rows[0]["handle"] if rows else member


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
    for r in store.query("SELECT url, added_by, default_branch, read_ok, push_ok, error FROM repos "
                         "WHERE workspace=? ORDER BY url", (workspace,)):
        k = _key(r["url"])
        seen.add(k)
        s = stats.get(k, {})
        out.append({"url": r["url"], "added_by": _handle(store, r["added_by"]), "runs": s.get("runs", 0),
                    "last_run": s.get("last"), "source": "added", "default_branch": r["default_branch"],
                    "read_ok": r["read_ok"], "push_ok": r["push_ok"], "error": r["error"],
                    "live_runs": live.get(k, 0)})
    for k, s in sorted(stats.items()):
        if k not in seen:
            out.append({"url": s["url"], "added_by": None, "runs": s["runs"], "last_run": s["last"],
                        "source": "history", "live_runs": live.get(k, 0)})
    return out


def add_repo(store, workspace: str, url: str, by: str) -> dict:
    u = canonical(url)
    with store._lock:
        if not any(_key(r["url"]) == _key(u) for r in store.query("SELECT url FROM repos WHERE workspace=?", (workspace,))):
            name = u.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
            store.exec("INSERT INTO repos(workspace,url,name,added_by,checked_at) VALUES(?,?,?,?,?)",
                       (workspace, u, name, by, datetime.now(timezone.utc).isoformat()))
    return next(r for r in list_repos(store, workspace) if _key(r["url"]) == _key(u) and r["source"] == "added")


def remove_repo(store, workspace: str, url: str) -> None:
    k = _key(url) if isinstance(url, str) else ""
    with store._lock:
        for r in store.query("SELECT url FROM repos WHERE workspace=?", (workspace,)):
            if _key(r["url"]) == k:
                store.exec("DELETE FROM repos WHERE workspace=? AND url=?", (workspace, r["url"]))
                return
    raise NotFound("repo not found")


def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": gitops._ENV["GIT_ALLOW_PROTOCOL"],
           "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=10"}
    return subprocess.run(["git", *args], env=env, capture_output=True, text=True, timeout=timeout)


def check(url: str) -> dict:
    """Can the server read this repo? `git ls-remote --symref -- <url> HEAD`, with a timeout.

    Returns {read, push, default_branch, error}. push is always None: pushing is not tested here.
    Raises Rejected (400) for a URL the repo list would not accept."""
    u = canonical(url)
    out = {"read": False, "push": None, "default_branch": None, "error": None}
    try:
        r = _run(["ls-remote", "--symref", "--", u, "HEAD"], CHECK_TIMEOUT)
    except subprocess.TimeoutExpired:
        out["error"] = "timed out reading the repository"
        return out
    except OSError:
        out["error"] = "git is not available"
        return out
    if r.returncode != 0:
        out["error"] = "cannot read the repository"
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
