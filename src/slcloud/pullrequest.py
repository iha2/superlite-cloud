"""Open a GitHub PR on the member's behalf after a run pushed a branch."""
from __future__ import annotations

import re
from urllib.parse import quote

from .errors import Rejected
from .githost_types import PR, RunCred
from .vault import mask

_URL = re.compile(r"^(?:https?://(?:[^@/]+@)?|ssh://(?:[^@/]+@)?|[^@/]+@)([^/:]+)[/:](.+?)(?:\.git)?/?$")


class PRError(Rejected):
    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


def _split(repo_url: str) -> tuple[str, str]:
    m = _URL.match(repo_url.strip())
    if not m or m.group(1).lower() != "github.com":
        raise Rejected("unsupported repo url")
    path = m.group(2).strip("/")
    if path.count("/") != 1:
        raise Rejected("unsupported repo url")
    return path.split("/", 1)[0], path


def _call(http, method: str, url: str, cred: RunCred, body: dict | None = None):
    headers = {"Authorization": f"Bearer {cred.token}", "Accept": "application/vnd.github+json"}
    status, data = http(method, url, headers, body)
    if status >= 400:
        raise PRError(status)
    return data


def open_pr(cred: RunCred, repo_url: str, branch: str, base: str, title: str, body: str, http) -> PR:
    owner, path = _split(repo_url)
    if cred.host != "github":
        raise Rejected("credential host does not match repo host")
    api = f"https://api.github.com/repos/{path}"
    head = f"{quote(owner, safe='')}:{quote(branch, safe='')}"
    found = _call(http, "GET", f"{api}/pulls?state=open&head={head}", cred)
    if found:
        return PR("github", found[0]["html_url"], int(found[0]["number"]), True)
    if base == "HEAD":
        base = _call(http, "GET", api, cred)["default_branch"]
    d = _call(http, "POST", f"{api}/pulls", cred, {"title": title, "body": body, "head": branch, "base": base})
    return PR("github", d["html_url"], int(d["number"]), False)


def _notice(text: str) -> list[tuple[str, dict]]:
    return [("notice", {"text": text})]


def hand_off(cred: RunCred | None, host: str | None, handle: str, repo_url: str, branch: str, base: str,
             pushed: bool, push_msg: str, http) -> list[tuple[str, dict]]:
    if host != "github":
        return _notice("Repo host not supported for PRs yet: pushed with worker credentials, no PR opened.")
    if cred is None:
        return _notice(
            f"No GitHub credential for {handle}: pushed with worker credentials, no PR opened. "
            "Connect it in Settings \u2192 Git hosts."
        )
    if not pushed:
        detail = mask(push_msg, [cred.token]).strip()
        return _notice(
            f"Push with {handle}'s GitHub credential failed ({detail}): "
            "pushed with worker credentials, no PR opened."
        )
    try:
        pr = open_pr(cred, repo_url, branch, base, f"superlite: {branch}",
                     f"Opened by superlite-cloud for {handle}.", http)
    except PRError as e:
        if e.status == 401:
            return _notice(f"GitHub rejected {handle}'s token: no PR opened. "
                           "Reconnect it in Settings \u2192 Git hosts.")
        return _notice(f"Pushed as {handle}, but opening the PR failed (HTTP {e.status}).")
    except Exception:
        return _notice(f"Pushed as {handle}, but opening the PR failed.")
    return [("pr", {"host": pr.host, "url": pr.url, "number": pr.number})]
