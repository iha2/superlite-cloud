"""Open a GitHub or Bitbucket PR on the member's behalf after a run pushed a branch."""
from __future__ import annotations

import base64
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote

from .errors import Rejected
from .hostapi import push_url
from .githost_types import PR, RunCred
from .vault import mask


class PRError(Rejected):
    def __init__(self, status: int, detail: str = ""):
        super().__init__(f"HTTP {status}")
        self.status = status
        self.detail = detail  # the host's own words, masked and capped


@dataclass(eq=False)
class HandOff:
    """The outcome of a hand-off. Iterates, indexes and compares as its `events` list."""
    events: list[tuple[str, dict]]
    failed: str | None = None  # why no PR is open, and what to do next
    pr: PR | None = None
    draft: bool = False

    def __iter__(self):
        return iter(self.events)

    def __len__(self) -> int:
        return len(self.events)

    def __getitem__(self, i):
        return self.events[i]

    def __eq__(self, other) -> bool:
        if isinstance(other, HandOff):
            return (self.events, self.failed, self.pr, self.draft) == (other.events, other.failed, other.pr, other.draft)
        return self.events == other


_HOSTS = {"github.com": "github", "bitbucket.org": "bitbucket"}
_NAMES = {"github": "GitHub", "bitbucket": "Bitbucket"}
_NOT_FINISHED = "Not finished: "
_MISSING = "\n\nNot finished. Missing:\n"
_SETTINGS = "Fix the token in Settings \u2192 Git hosts, then nudge this run."
_READY = ("mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) "
          "{ pullRequest { isDraft } } }")
_UNREADY = ("mutation($id: ID!) { convertPullRequestToDraft(input: {pullRequestId: $id}) "
            "{ pullRequest { isDraft } } }")


def _split(repo_url: str) -> tuple[str, str, str]:
    """(host, owner, owner/name) from any accepted repo URL form, normalized by push_url so an
    ssh:// URL with a port (ssh://git@github.com:22/acme/web) parses the same as https."""
    url = push_url(repo_url)
    if not url:
        raise Rejected("unsupported repo url")
    rest = url[len("https://"):-len(".git")]
    domain, path = rest.split("/", 1)
    host = _HOSTS.get(domain)
    if not host:
        raise Rejected("unsupported repo url")
    return host, path.split("/", 1)[0], path


def _detail(data, token: str) -> str:
    """GitHub's `message` and `errors[].message` (Bitbucket's `error.message`), masked and capped."""
    if not isinstance(data, dict):
        return ""
    parts = [data.get("message")]
    error, errors = data.get("error"), data.get("errors")
    if isinstance(error, dict):
        parts.append(error.get("message"))
    if isinstance(errors, list):
        parts += [e.get("message") for e in errors if isinstance(e, dict)]
    return mask("; ".join(p for p in parts if isinstance(p, str) and p), [token])[:200]


def _call(http, method: str, url: str, cred: RunCred, body: dict | None = None):
    if cred.host == "bitbucket":
        basic = base64.b64encode(f"{cred.email or ''}:{cred.token}".encode()).decode()
        headers = {"Authorization": f"Basic {basic}", "Accept": "application/json"}
    else:
        headers = {"Authorization": f"Bearer {cred.token}", "Accept": "application/vnd.github+json"}
    status, data = http(method, url, headers, body)
    if status >= 400:
        raise PRError(status, _detail(data, cred.token))
    return data


def _create(http, url: str, cred: RunCred, payload: dict, draft: bool) -> tuple[dict, bool]:
    """(PR data, is a draft). Where drafts are not available, a normal PR titled "Not finished:" opens."""
    if not draft:
        return _call(http, "POST", url, cred, payload), False
    try:
        return _call(http, "POST", url, cred, {**payload, "draft": True}), True
    except PRError as e:
        if e.status not in (400, 422) or "draft" not in e.detail.lower():
            raise
    return _call(http, "POST", url, cred, {**payload, "title": _NOT_FINISHED + payload["title"]}), False


_ANOTHERS = "the open pull request of this branch belongs to another run"


def _open_bitbucket(cred: RunCred, path: str, branch: str, base: str, title: str, body: str, http,
                    draft: bool, others: Collection[str]) -> tuple[PR, dict]:
    api = f"https://api.bitbucket.org/2.0/repositories/{path}"
    esc = branch.replace("\\", "\\\\").replace('"', '\\"')
    repo = path.replace("\\", "\\\\").replace('"', '\\"')
    q = quote(f'source.branch.name="{esc}" AND state="OPEN" AND source.repository.full_name="{repo}"', safe="")
    values = _call(http, "GET", f"{api}/pullrequests?q={q}", cred).get("values") or []
    # client-side too: a fork PR from a same-named branch must never be reused
    found = [v for v in values
             if (((v.get("source") or {}).get("repository") or {}).get("full_name") or "").lower() == path.lower()]
    if found:
        url = found[0]["links"]["html"]["href"]
        if url in others:
            raise Rejected(_ANOTHERS)
        return PR("bitbucket", url, int(found[0]["id"]), True), found[0]
    if base == "HEAD":
        base = _call(http, "GET", api, cred)["mainbranch"]["name"]
    d, is_draft = _create(http, f"{api}/pullrequests", cred, {
        "title": title, "description": body,
        "source": {"branch": {"name": branch}}, "destination": {"branch": {"name": base}},
    }, draft)
    return PR("bitbucket", d["links"]["html"]["href"], int(d["id"]), False), {**d, "draft": is_draft}


def _open(cred: RunCred, repo_url: str, branch: str, base: str, title: str, body: str, http,
          draft: bool, others: Collection[str] = ()) -> tuple[PR, dict]:
    """The open PR for `branch` (reused, whatever its base) or a new one, with the host's data for it.
    `others`: the URLs of other runs' PRs, never reused."""
    host, owner, path = _split(repo_url)
    if cred.host != host:
        raise Rejected("credential host does not match repo host")
    if host == "bitbucket":
        return _open_bitbucket(cred, path, branch, base, title, body, http, draft, others)
    api = f"https://api.github.com/repos/{path}"
    head = f"{quote(owner, safe='')}:{quote(branch, safe='')}"
    found = _call(http, "GET", f"{api}/pulls?state=open&head={head}", cred)
    if found:
        if found[0]["html_url"] in others:
            raise Rejected(_ANOTHERS)
        return PR("github", found[0]["html_url"], int(found[0]["number"]), True), found[0]
    if base == "HEAD":
        base = _call(http, "GET", api, cred)["default_branch"]
    d, is_draft = _create(http, f"{api}/pulls", cred, {"title": title, "body": body, "head": branch, "base": base},
                          draft)
    return PR("github", d["html_url"], int(d["number"]), False), {**d, "draft": is_draft}


def open_pr(cred: RunCred, repo_url: str, branch: str, base: str, title: str, body: str, http,
            draft: bool = False) -> PR:
    return _open(cred, repo_url, branch, base, title, body, http, draft)[0]


def _without_gaps(body: str) -> str:
    """The body without the list of what was missing; whatever else was written there stays."""
    text = body.replace("\r\n", "\n")
    while _MISSING in text:
        head, _, rest = text.partition(_MISSING)
        lines = rest.split("\n")
        while lines and lines[0].startswith("- "):
            del lines[0]
        text = "\n".join([head, *lines]).rstrip()
    return body if text == body.replace("\r\n", "\n") else text


def _graphql(http, cred: RunCred, query: str, data: dict) -> None:
    out = _call(http, "POST", "https://api.github.com/graphql", cred,
                {"query": query, "variables": {"id": data.get("node_id")}})
    if out.get("errors"):
        raise PRError(200, _detail(out, cred.token))


def _why(e: Exception) -> str:
    return (e.detail or str(e)) if isinstance(e, PRError) else type(e).__name__


def _mark_unfinished(cred: RunCred, repo_url: str, pr: PR, data: dict, missing: str, http) -> str:
    """A reused PR that is not proven: a draft again, or titled "Not finished:" where the host will not, with
    the new list of what is missing. `data["draft"]` follows the host; returns why it is not a draft."""
    path = _split(repo_url)[2]
    title = data.get("title") or ""
    marked = _NOT_FINISHED + title.removeprefix(_NOT_FINISHED)
    key = "description" if pr.host == "bitbucket" else "body"
    old = (data.get(key) or "").replace("\r\n", "\n")
    body = _without_gaps(old) + missing
    why = ""
    if pr.host == "bitbucket":
        url = f"https://api.bitbucket.org/2.0/repositories/{path}/pullrequests/{pr.number}"
        try:
            out = _call(http, "PUT", url, cred, {"title": title, key: body, "draft": True})
            data["draft"] = bool(out.get("draft"))
        except PRError as e:
            if e.status not in (400, 422):
                raise
            why = _why(e)
        if not data.get("draft"):
            _call(http, "PUT", url, cred, {"title": marked, key: body})
            return why or "drafts are not available"
        return ""
    changes = {key: body} if body != old else {}
    if not data.get("draft"):
        try:
            _graphql(http, cred, _UNREADY, data)
            data["draft"] = True
        except PRError as e:
            why = _why(e)
            if marked != title:
                changes["title"] = marked
    if changes:
        _call(http, "PATCH", f"https://api.github.com/repos/{path}/pulls/{pr.number}", cred, changes)
    return why


def _mark_ready(cred: RunCred, repo_url: str, pr: PR, data: dict, http) -> None:
    """A reused PR that is now proven: take it out of draft and drop what says it is not finished."""
    path = _split(repo_url)[2]
    title = data.get("title") or ""
    clean = title.removeprefix(_NOT_FINISHED)
    key = "description" if pr.host == "bitbucket" else "body"
    body = data.get(key) or ""
    changes = {key: _without_gaps(body)} if _MISSING in body.replace("\r\n", "\n") else {}
    if pr.host == "bitbucket":
        if data.get("draft") or clean != title or changes:
            url = f"https://api.bitbucket.org/2.0/repositories/{path}/pullrequests/{pr.number}"
            _call(http, "PUT", url, cred, {"title": clean, "draft": False, **changes})
            data["draft"] = False
        return
    if data.get("draft"):  # REST cannot undraft a pull request
        _graphql(http, cred, _READY, data)
        data["draft"] = False
    if clean != title:
        changes["title"] = clean
    if changes:
        _call(http, "PATCH", f"https://api.github.com/repos/{path}/pulls/{pr.number}", cred, changes)


def _notice(text: str) -> list[tuple[str, dict]]:
    return [("notice", {"text": text})]


def _no_pr(text: str, next_step: str) -> HandOff:
    return HandOff(_notice(text), f"{text} {next_step}".strip())


def hand_off(cred: RunCred | None, host: str | None, handle: str, repo_url: str, branch: str, base: str,
             pushed: bool, push_msg: str, http: Callable, worker_pushed: bool = True, *,
             gaps: list[str] = (), others: Collection[str] = ()) -> HandOff:
    """`pushed`: the branch reached origin (with the member's credential when `cred` is given).
    `worker_pushed`: after a failed member push, whether the worker-credential retry landed.
    `gaps`: what is not proven finished; a new PR is then a draft that names them."""
    def tail(landed: bool) -> str:
        return ("pushed with worker credentials, no PR opened." if landed
                else "not pushed (handed back as a bundle), no PR opened.")

    if host not in _NAMES:
        return _no_pr(f"Repo host not supported for PRs yet: {tail(pushed)}",
                      "Use a GitHub or Bitbucket Cloud repo.")
    name = _NAMES[host]
    if cred is None:
        return _no_pr(f"No {name} credential for {handle}: {tail(pushed)} "
                      "Connect it in Settings \u2192 Git hosts.", "Then nudge this run.")
    if not pushed:
        detail = mask(push_msg, [cred.token]).strip()
        return _no_pr(f"Push with {handle}'s {name} credential failed ({detail}): {tail(worker_pushed)}", _SETTINGS)
    body, missing = f"Opened by superlite-cloud for {handle}.", ""
    if gaps:
        missing = _MISSING + "\n".join(f"- {' '.join(mask(g, [cred.token]).split())}" for g in gaps)
        body += missing
    try:
        pr, data = _open(cred, repo_url, branch, base, f"superlite: {branch}", body, http, bool(gaps), others)
    except PRError as e:
        if e.status == 401:
            return _no_pr(f"{name} rejected {handle}'s token: no PR opened. "
                          "Reconnect it in Settings \u2192 Git hosts.", "Then nudge this run.")
        text = f"Pushed as {handle}, but opening the PR failed (HTTP {e.status})."
        next_step = _SETTINGS if e.status in (403, 404) else "Fix that, then nudge this run."
        return HandOff(_notice(text), f"{text} {name} said: {e.detail}. {next_step}" if e.detail
                       else f"{text} {next_step}")
    except Exception as e:  # noqa: BLE001 - reported as a failed hand-off, never raised
        text = f"Pushed as {handle}, but opening the PR failed."
        why = f" {mask(str(e), [cred.token])[:200]}." if isinstance(e, Rejected) else ""
        return HandOff(_notice(text), f"{text}{why} Nudge this run to try again.")
    events = [("pr", {"host": pr.host, "url": pr.url, "number": pr.number})]
    if pr.reused:
        into = ((data.get("base") or (data.get("destination") or {}).get("branch")) or {})
        into = into.get("ref") or into.get("name")
        if into and base != "HEAD" and into != base:
            events += _notice(f"The open pull request goes into {into}, not {base}. It is kept as it is.")
        if not gaps:
            try:
                _mark_ready(cred, repo_url, pr, data, http)
            except Exception as e:  # noqa: BLE001 - the PR is open; only its marks are left
                left = "Mark it ready" if data.get("draft") else "Update its title and description"
                events += _notice(f"Could not mark the pull request ready ({_why(e)}). {left} on {name}.")
        else:
            try:
                why = _mark_unfinished(cred, repo_url, pr, data, missing, http)
                if why:
                    events += _notice(f"The pull request is not a draft ({why}); its title says Not finished.")
            except Exception as e:  # noqa: BLE001 - the PR is open and the run says what is missing
                events += _notice(f"Could not mark the pull request as not finished ({_why(e)}). "
                                  f"Do it on {name}.")
    return HandOff(events, pr=pr, draft=bool(data.get("draft")))


# --- reading an open PR ---

_PAGES = 50  # a runaway guard: 5000 items
_WRITERS = {"admin", "maintain", "write"}
_BAD_CHECKS = {"failure", "timed_out", "startup_failure"}


def _epoch(text: str | None) -> float:
    if not text:
        return 0.0
    when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()


def _pages(http, cred: RunCred, url: str, key: str = ""):
    """Every item of a GitHub list; `key` names the list when the answer is an object."""
    sep = "&" if "?" in url else "?"
    for page in range(1, _PAGES + 1):
        data = _call(http, "GET", f"{url}{sep}per_page=100&page={page}", cred)
        items = (data.get(key) if key else data) or []
        yield from items
        if len(items) < 100:
            return


def _values(http, cred: RunCred, url: str):
    """Every item of a Bitbucket list, following `next` on the API host only."""
    for _ in range(_PAGES):
        data = _call(http, "GET", url, cred)
        yield from data.get("values") or []
        url = data.get("next") or ""
        if not url.startswith("https://api.bitbucket.org/"):
            return


def _checks(items) -> list[str]:
    """The names in `items`; empty when the token may not read them, so comments are still seen."""
    try:
        return list(items)
    except PRError as e:
        if e.status in (403, 404):
            return []
        raise


def _comment(ident: str, url: str, author: str, bot: bool, may_wake: bool, body: str, at: float) -> dict:
    return {"id": ident, "url": url, "author": author, "bot": bot, "may_wake": may_wake and not bot,
            "body": body, "at": at}


def _read_github(cred: RunCred, path: str, number: int, since: float, http) -> dict:
    api = f"https://api.github.com/repos/{path}"
    pr = _call(http, "GET", f"{api}/pulls/{number}", cred)
    head = pr["head"]["sha"]
    allowed: dict[str, bool] = {}

    def may_wake(login: str, association: str) -> bool:
        if association == "OWNER":
            return True
        # CONTRIBUTOR: what a member whose membership is private can show as; the permission decides
        if association not in ("MEMBER", "COLLABORATOR", "CONTRIBUTOR") or not login:
            return False
        if login not in allowed:
            try:
                got = _call(http, "GET", f"{api}/collaborators/{quote(login, safe='')}/permission", cred)
                allowed[login] = bool(_WRITERS & {got.get("permission"), got.get("role_name")})
            except PRError:
                allowed[login] = False
        return allowed[login]

    query = "?since=" + datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    comments = []
    for kind, url, stamp in (("comment", f"{api}/issues/{number}/comments{query}", "created_at"),
                             ("line", f"{api}/pulls/{number}/comments{query}", "created_at"),
                             ("review", f"{api}/pulls/{number}/reviews", "submitted_at")):
        for c in _pages(http, cred, url):
            at, body = _epoch(c.get(stamp)), c.get("body") or ""
            if at < since or (kind == "review" and not body and c.get("state") != "CHANGES_REQUESTED"):
                continue
            user = c.get("user") or {}
            login, bot = user.get("login") or "", user.get("type") == "Bot"
            wake = not bot and may_wake(login, c.get("author_association") or "")
            comments.append(_comment(f"{kind}:{c['id']}", c.get("html_url") or "", login, bot, wake, body, at))
    runs = _checks(c["name"] for c in _pages(http, cred, f"{api}/commits/{head}/check-runs", "check_runs")
                   if c.get("conclusion") in _BAD_CHECKS)
    statuses = _checks(s["context"] for s in _pages(http, cred, f"{api}/commits/{head}/status", "statuses")
                       if s.get("state") in ("failure", "error"))
    state = "merged" if pr.get("merged") else "open" if pr.get("state") == "open" else "closed"
    return {"state": state, "head": head, "comments": comments, "failed_checks": runs + statuses}


def _read_bitbucket(cred: RunCred, path: str, number: int, since: float, http) -> dict:
    api = f"https://api.bitbucket.org/2.0/repositories/{path}"
    pr = _call(http, "GET", f"{api}/pullrequests/{number}", cred)
    head = pr["source"]["commit"]["hash"]
    try:  # the PR carries a short hash
        head = _call(http, "GET", f"{api}/commit/{head}", cred).get("hash") or head
    except PRError:
        pass
    private = _call(http, "GET", api, cred).get("is_private") is True
    own = None
    if not private:
        try:
            own = _call(http, "GET", "https://api.bitbucket.org/2.0/user", cred).get("uuid")
        except PRError as e:  # a token without account access: nobody's comment wakes, the rest is still read
            if e.status not in (401, 403):
                raise

    def entry(ident: str, url: str, user: dict, body: str, at: float) -> dict:
        may = private or bool(own) and user.get("uuid") == own
        return _comment(ident, url, user.get("nickname") or user.get("display_name") or "",
                        user.get("type") == "app_user", may, body, at)

    comments = []
    for c in _values(http, cred, f"{api}/pullrequests/{number}/comments?pagelen=100"):
        at = _epoch(c.get("created_on"))
        if at >= since and not c.get("deleted"):
            comments.append(entry(f"comment:{c['id']}", ((c.get("links") or {}).get("html") or {}).get("href") or "",
                                  c.get("user") or {}, (c.get("content") or {}).get("raw") or "", at))
    for p in pr.get("participants") or []:  # "request changes" has no comment of its own
        at = _epoch(p.get("participated_on"))
        if p.get("state") == "changes_requested" and at >= since:
            user = p.get("user") or {}
            url = ((pr.get("links") or {}).get("html") or {}).get("href") or ""
            comments.append(entry(f"review:{user.get('uuid')}:{at}", url, user, "", at))
    failed = _checks(s.get("name") or s.get("key") or ""
                     for s in _values(http, cred, f"{api}/pullrequests/{number}/statuses?pagelen=100")
                     if s.get("state") == "FAILED")
    state = {"OPEN": "open", "MERGED": "merged"}.get(pr.get("state"), "closed")
    return {"state": state, "head": head, "comments": comments, "failed_checks": failed}


def read_pr(cred: RunCred, repo_url: str, number: int, since: float, http: Callable) -> dict:
    """{"state", "head", "comments", "failed_checks"} of a PR; comments and reviews made since `since`
    (epoch seconds). `may_wake` is never set for a bot: the caller decides about bots."""
    host, _, path = _split(repo_url)
    if cred.host != host:
        raise Rejected("credential host does not match repo host")
    read = _read_bitbucket if host == "bitbucket" else _read_github
    return read(cred, path, number, since, http)
