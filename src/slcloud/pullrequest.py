"""Open a GitHub or Bitbucket PR on the member's behalf after a run pushed a branch."""
from __future__ import annotations

import base64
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


_HOSTS = {"github.com": "github", "bitbucket.org": "bitbucket"}
_NAMES = {"github": "GitHub", "bitbucket": "Bitbucket"}


def _split(repo_url: str) -> tuple[str, str, str]:
    m = _URL.match(repo_url.strip())
    host = _HOSTS.get(m.group(1).lower()) if m else None
    if not host:
        raise Rejected("unsupported repo url")
    path = m.group(2).strip("/")
    if path.count("/") != 1:
        raise Rejected("unsupported repo url")
    return host, path.split("/", 1)[0], path


def _call(http, method: str, url: str, cred: RunCred, body: dict | None = None):
    if cred.host == "bitbucket":
        basic = base64.b64encode(f"{cred.email or ''}:{cred.token}".encode()).decode()
        headers = {"Authorization": f"Basic {basic}", "Accept": "application/json"}
    else:
        headers = {"Authorization": f"Bearer {cred.token}", "Accept": "application/vnd.github+json"}
    status, data = http(method, url, headers, body)
    if status >= 400:
        raise PRError(status)
    return data


def _open_bitbucket(cred: RunCred, path: str, branch: str, base: str, title: str, body: str, http) -> PR:
    api = f"https://api.bitbucket.org/2.0/repositories/{path}"
    esc = branch.replace("\\", "\\\\").replace('"', '\\"')
    q = quote(f'source.branch.name="{esc}" AND state="OPEN"', safe="")
    found = _call(http, "GET", f"{api}/pullrequests?q={q}", cred).get("values") or []
    if found:
        return PR("bitbucket", found[0]["links"]["html"]["href"], int(found[0]["id"]), True)
    if base == "HEAD":
        base = _call(http, "GET", api, cred)["mainbranch"]["name"]
    d = _call(http, "POST", f"{api}/pullrequests", cred, {
        "title": title, "description": body,
        "source": {"branch": {"name": branch}}, "destination": {"branch": {"name": base}},
    })
    return PR("bitbucket", d["links"]["html"]["href"], int(d["id"]), False)


def open_pr(cred: RunCred, repo_url: str, branch: str, base: str, title: str, body: str, http) -> PR:
    host, owner, path = _split(repo_url)
    if cred.host != host:
        raise Rejected("credential host does not match repo host")
    if host == "bitbucket":
        return _open_bitbucket(cred, path, branch, base, title, body, http)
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
             pushed: bool, push_msg: str, http, worker_pushed: bool = True) -> list[tuple[str, dict]]:
    """`pushed`: the branch reached origin (with the member's credential when `cred` is given).
    `worker_pushed`: after a failed member push, whether the worker-credential retry landed."""
    def tail(landed: bool) -> str:
        return ("pushed with worker credentials, no PR opened." if landed
                else "not pushed (handed back as a bundle), no PR opened.")

    if host not in _NAMES:
        return _notice(f"Repo host not supported for PRs yet: {tail(pushed)}")
    name = _NAMES[host]
    if cred is None:
        return _notice(
            f"No {name} credential for {handle}: {tail(pushed)} "
            "Connect it in Settings \u2192 Git hosts."
        )
    if not pushed:
        detail = mask(push_msg, [cred.token]).strip()
        return _notice(f"Push with {handle}'s {name} credential failed ({detail}): {tail(worker_pushed)}")
    try:
        pr = open_pr(cred, repo_url, branch, base, f"superlite: {branch}",
                     f"Opened by superlite-cloud for {handle}.", http)
    except PRError as e:
        if e.status == 401:
            return _notice(f"{name} rejected {handle}'s token: no PR opened. "
                           "Reconnect it in Settings \u2192 Git hosts.")
        return _notice(f"Pushed as {handle}, but opening the PR failed (HTTP {e.status}).")
    except Exception:
        return _notice(f"Pushed as {handle}, but opening the PR failed.")
    return [("pr", {"host": pr.host, "url": pr.url, "number": pr.number})]
