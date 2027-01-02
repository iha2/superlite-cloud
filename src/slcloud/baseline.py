"""Baseline check: every reason a run could not be pushed, found before the agent starts."""
from __future__ import annotations

import base64
import time
from concurrent.futures import ThreadPoolExecutor, wait
from http import client as http_client
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable
from urllib.parse import quote, urljoin, urlsplit

from . import hostapi, keys, repos
from .adapters import get_adapter
from .errors import Rejected
from .githosts import USERNAMES, GitCreds

if TYPE_CHECKING:
    from .engine import Task
    from .githost_types import RunCred
    from .store import Store
    from .vault import Vault

NAMES = {"github": "GitHub", "bitbucket": "Bitbucket"}
API = {"github": "https://api.github.com/repos/", "bitbucket": "https://api.bitbucket.org/2.0/repositories/"}
WRITE = {"github": "Contents: write", "bitbucket": "write:repository:bitbucket"}
PR_WRITE = {"github": "Pull requests: write", "bitbucket": "write:pullrequest:bitbucket"}
PROVIDER_NAMES = {"anthropic": "Anthropic", "openai": "OpenAI", "gemini": "Gemini", "cursor": "Cursor"}
TOKEN_SETTINGS = "Settings, Git hosts"
CHECK_AT_ONCE = 5  # repos asked at a time when a token is saved
CHECK_SECONDS = 20  # and for how long, all of them together
MOVED = (301, 302, 307, 308)  # the repo (or branch) was renamed or transferred


@dataclass(frozen=True)
class Problem:
    code: str
    what: str
    fix: str
    blocks: bool = True


def _basic(user: str, token: str) -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()}


def _path(push_url: str) -> str:
    """owner/name of a hostapi.push_url."""
    return push_url.split("/", 3)[3][:-len(".git")]


def _rate_limited(status: int, data) -> bool:
    return status == 429 or (status == 403 and isinstance(data, dict)
                             and "rate limit" in str(data.get("message", "")).lower())


def _ask(http: Callable, url: str, headers: dict) -> tuple[int, dict]:
    """GET; raises Rejected when the host did not give a usable answer."""
    try:
        status, data = http("GET", url, headers, None)
    except http_client.HTTPException:  # a cut or garbled answer
        raise Rejected("the git host did not answer") from None
    if status not in (200, 401, 403, 404, *MOVED) or _rate_limited(status, data):
        raise Rejected("the git host did not answer")
    return status, data if isinstance(data, dict) else {}


def _push_ask(cred: RunCred, url: str, http: Callable) -> tuple[int, dict]:
    """git's own question, which writes nothing: 200 may push, 401 bad token, 403/404 may not."""
    return _ask(http, url + "/info/refs?service=git-receive-pack",
                hostapi.Direct(_basic(cred.username, cred.token)))


def _push_status(cred: RunCred, url: str, http: Callable) -> int:
    return _push_ask(cred, url, http)[0]


def may_push(store: Store, vault: Vault, member: str, repo: str, require_pr: bool, http: Callable) -> bool | None:
    """Would this member's runs be able to push to the repo? None when it cannot be told: another host or no
    answer. Without `require_pr` a run whose member may not push is pushed with the worker's own login, which is
    not asked here, so a refusal is None too. Writes nothing."""
    no = False if require_pr else None
    try:
        url = repos.canonical(repos.expand_shorthand(repo))
    except Rejected:
        return None
    host, to = hostapi.host_for_repo(url), hostapi.push_url(url)
    if to is None:
        return None
    try:
        cred = GitCreds(store, vault, None).for_run(member, host)
    except Rejected:  # the saved token cannot be read
        return no
    if cred is None:
        return no
    try:
        status = _push_status(cred, to, http)
    except Rejected:
        return None
    return True if status == 200 else None if status in MOVED else no


def _new_address(url: str, location) -> str | None:
    """The repo address a redirect of the push question points at, only when it is on the same host."""
    if not isinstance(location, str):
        return None
    try:
        to = urlsplit(urljoin(url + "/info/refs", location))
    except ValueError:
        return None
    if to.scheme != "https" or to.netloc.lower() != urlsplit(url).netloc or not to.path.endswith("/info/refs"):
        return None
    new = hostapi.push_url(f"https://{to.netloc}{to.path[:-len('/info/refs')]}")
    return new[:-len(".git")] if new and new != url else None


def _rejected_token(name: str) -> Problem:
    return Problem("token_rejected", f"{name} rejected your token: it is wrong, expired or revoked",
                   f"Add a new one in {TOKEN_SETTINGS}")


def _git_access(cred: RunCred, url: str, branch: str, fallback: bool, existing: bool,
                http: Callable) -> tuple[str, list[Problem]]:
    """(the branch to use, problems) for this credential on this repo. `fallback`: no branch is named, so
    `branch` is "HEAD" and the host's default is used. `existing`: a run's repo, which cannot be changed."""
    host, path = cred.host, _path(url)
    name = NAMES[host]
    no_access = Problem("no_access", f"Your {name} token may not use {path} (HTTP 403)",
                        "Authorize it for the organisation (SSO), or give a fine-grained token access to this repo")
    auth = hostapi.Direct(_basic(cred.email or "", cred.token) if host == "bitbucket"
                          else {"Authorization": f"Bearer {cred.token}", "Accept": "application/vnd.github+json"})
    out: list[Problem] = []
    try:
        push, pushed = _push_ask(cred, url, http)
        status, repo = _ask(http, API[host] + path, auth)
        if push in MOVED or status in MOVED:
            fix = f"Use its new address, as {name} shows it now"
            if existing:
                new = _new_address(url, pushed.get("location")) if push in MOVED else None
                fix = ("A run's repo cannot be changed: start a new run on "
                       + (new or f"its new address, as {name} shows it now"))
            return branch, [Problem("repo_moved", f"This repo has moved: {path} was renamed or transferred on {name}",
                                    fix)]
        if 401 in (push, status):
            return branch, [_rejected_token(name)]
        if status == 403:
            return branch, [no_access]
        if status == 404:
            return branch, [Problem("repo_missing", f"{path} does not exist on {name}, or your token cannot see it",
                                    "Check the name, or give the token access to this repo")]
        if repo.get("archived"):
            out.append(Problem("archived", f"{path} is archived, so nothing can be pushed", "Unarchive it"))
        elif push != 200:
            out.append(Problem("read_only", f"Your {name} token can read {path} but not push",
                               f"Give it {WRITE[host]}, then save it again in {TOKEN_SETTINGS}"))
        elif host == "bitbucket" or cred.token.startswith("github_pat_"):
            out.append(Problem("pr_unconfirmed", "Whether your token can open a PR cannot be checked without writing",
                               f"Make sure it has {PR_WRITE[host]}", False))
        if fallback:
            main = repo.get("mainbranch") if host == "bitbucket" else None
            default = main.get("name") if isinstance(main, dict) else repo.get("default_branch")
            if not default:
                return branch, [*out, Problem("base_missing", f"{path} has no default branch",
                                              "Push a first commit, or name a starting branch")]
            branch = default
        ref = "/branches/" if host == "github" else "/refs/branches/"
        found, got = _ask(http, API[host] + path + ref + quote(branch, safe=""), auth)
        if found == 200 and got.get("name", branch) != branch:
            found = 404  # a renamed branch: GitHub redirects to the new one
        if found in MOVED:
            found = 404
        if found == 401:
            out = [_rejected_token(name)]
        elif found == 403:
            out.append(no_access)
        elif found == 404:
            out.append(Problem("base_missing", f"Branch {branch} does not exist in {path}",
                               "Pick another starting branch, or push this one first"))
        return branch, out
    except Rejected:
        return branch, [*out, Problem("unreachable", f"{name} could not be reached, so push access is not confirmed",
                                "Try again in a few minutes")]


def _has_key(store: Store, vault: Vault, ws: str, provider: str) -> bool:
    try:
        return bool(keys.resolve_key(store, vault, ws, provider))
    except Rejected:  # undecryptable
        return False


def _check(store: Store, vault: Vault, ws: str, member: str, repo: str, agent: str, base: str, setting: bool,
           adversary: bool, http: Callable) -> tuple[str, list[Problem]]:
    url = repos.canonical(repos.expand_shorthand(repo))
    rows = store.query("SELECT handle, COALESCE(email, CASE WHEN removed=1 THEN removed_email END) AS email "
                       "FROM members WHERE id=?", (member,))
    handle, email = (rows[0]["handle"], (rows[0]["email"] or "").strip()) if rows else (member, "")
    named = base not in ("", "HEAD")
    if not named and setting:
        start = repos.start_branch(store, ws, url)
        base, named = (start, True) if start else (base, False)
    base = base if named else "HEAD"
    out: list[Problem] = []
    if named and not repos.valid_branch(base):
        out.append(Problem("bad_branch", "The starting branch is not a valid branch name",
                           "Use a name without a leading '-', spaces or control characters"))
    host, push_url = hostapi.host_for_repo(url), hostapi.push_url(url)
    if push_url is None:
        parsed = repos._parse(url)
        what = (f"{parsed[1]} is not supported: no PR can be opened there" if host is None
                else f"This is not a repo address on {NAMES[host]}")
        out.append(Problem("host", what, "Use a GitHub or Bitbucket Cloud repo"))
    else:
        cred = None
        try:
            cred = GitCreds(store, vault, None).for_run(member, host)
            if cred is None:
                out.append(Problem("no_token", f"No {NAMES[host]} token for {handle}", f"Add one in {TOKEN_SETTINGS}"))
        except Rejected:
            out.append(Problem("token_rejected", f"Your saved {NAMES[host]} token cannot be read",
                               f"Save it again in {TOKEN_SETTINGS}"))
        if cred is not None and not any(p.code == "bad_branch" for p in out):
            base, found = _git_access(cred, push_url, base, not named, not setting, http)
            out += found
    if not email:
        out.append(Problem("no_email", "You have no email, and commits need one", "Add it in Settings"))
    provider = get_adapter(agent).provider
    if not _has_key(store, vault, ws, provider):
        out.append(Problem("no_key", f"This workspace has no {PROVIDER_NAMES[provider]} key", "Add it in Settings, Keys"))
    if adversary and provider != "anthropic" and not _has_key(store, vault, ws, "anthropic"):
        out.append(Problem("no_adversary_key", "This workspace has no Anthropic key: adversary needs one",
                           "Add it in Settings, Keys"))
    return base, out


def for_submit(store: Store, vault: Vault, ws: str, member: str, repo: str, agent: str, base: str, *,
               adversary: bool, http: Callable) -> tuple[str, list[Problem]]:
    """(the real starting branch, every problem). A named branch wins, then the repo's, then the host's."""
    return _check(store, vault, ws, member, repo, agent, base, True, adversary, http)


def for_run(store: Store, vault: Vault, task: Task, *, adversary: bool, http: Callable) -> list[Problem]:
    """The same check right before a start, for the branch stored on the run."""
    return _check(store, vault, task.ws, task.started_by or task.owner, task.repo, task.agent, task.base, False,
                  adversary, http)[1]


def token_access(store: Store, ws: str, cred: RunCred, http: Callable) -> tuple[bool, str]:
    """(may be saved, note) for a new token against the workspace's repos on its host; writes nothing."""
    if cred.host not in USERNAMES:
        return True, "not checked yet"
    urls = [u for u in (hostapi.push_url(r["url"]) for r in store.query(
        "SELECT url FROM repos WHERE workspace=? ORDER BY url", (ws,))
        if hostapi.host_for_repo(r["url"]) == cred.host) if u]
    if not urls:
        return True, "not checked yet"
    name, denied, moved, unsure = NAMES[cred.host], [], [], []
    accepted = unreachable = False
    unchecked = 0
    end = time.monotonic() + CHECK_SECONDS
    pool = ThreadPoolExecutor(CHECK_AT_ONCE)
    try:  # every repo, so each read-only one is named, until the time is up
        for i in range(0, len(urls), CHECK_AT_ONCE):
            batch = urls[i:i + CHECK_AT_ONCE]
            asked = [pool.submit(_push_status, cred, url, http) for url in batch]
            done = wait(asked, timeout=max(0, end - time.monotonic()))[0]
            lost = 0
            for url, answer in zip(batch, asked):
                if answer not in done:
                    unchecked += 1
                    continue
                try:
                    status = answer.result()
                except Rejected:
                    lost += 1
                    continue
                if status == 200:
                    accepted = True
                elif status in MOVED:
                    moved.append(_path(url))
                elif status == 401:  # the host accepted the token itself: this says nothing about the others
                    unsure.append(_path(url))
                else:
                    denied.append(_path(url))
            unreachable = unreachable or lost > 0
            left = len(urls) - i - len(batch)
            if time.monotonic() >= end and left > 0:
                unchecked += left
                break
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    notes = []
    if denied:
        notes.append(f"This token can read {', '.join(denied)} but not push")
    if moved:
        notes.append(f"{', '.join(moved)} has moved: use its new address")
    if unsure:
        notes.append(f"Push access to {', '.join(unsure)} could not be confirmed")
    if unchecked:
        count = f"{unchecked} of {len(urls)} repos were not checked in time"
        notes.append(count if accepted else f"Push access could not be confirmed in time: {count}")
    note = ". ".join(notes)
    if accepted:
        return True, note
    if denied:
        return False, note
    if unchecked:
        return True, note
    if unreachable:
        return False, f"{name} could not be reached, try again in a few minutes"
    return True, note


def text(problems: list[Problem]) -> str:
    blocking = [p for p in problems if p.blocks]
    head = ("This run cannot start:" if len(blocking) == 1
            else f"This run cannot start, {len(blocking)} problems:" if blocking else "Warning:")
    return "\n".join([head, *(f"- {p.what}. {p.fix}." for p in blocking),
                      *(f"- {'Warning: ' if blocking else ''}{p.what}. {p.fix}." for p in problems if not p.blocks)])
