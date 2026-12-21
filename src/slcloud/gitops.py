"""Git clone and hand-back helpers."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from typing import Callable

from slcloud.errors import Rejected

_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ALLOW_PROTOCOL": "file:git:http:https:ssh",
    "GIT_COMMITTER_NAME": "superlite",
    "GIT_COMMITTER_EMAIL": "superlite@localhost",
}
_SAFE = re.compile(r"^[A-Za-z0-9_./@^~+-]+$")


@dataclass
class HandBack:
    branch: str
    sha: str
    pushed: bool
    bundle: str | None
    fetch: str


def author_env(name: str, email: str) -> dict[str, str]:
    """GIT_AUTHOR_* for one person. Newlines and NULs are rejected."""
    for what, v in (("name", name), ("email", email)):
        if not isinstance(v, str) or not v.strip() or any(c in v for c in "\n\r\x00"):
            raise Rejected(f"invalid author {what}")
    return {"GIT_AUTHOR_NAME": name.strip(), "GIT_AUTHOR_EMAIL": email.strip()}


def _git(args: list[str], cwd: str | None = None, author: dict | None = None) -> subprocess.CompletedProcess:
    # Without an author (standalone hand-back) git falls back to the factory identity.
    env = {**os.environ, "GIT_AUTHOR_NAME": _ENV["GIT_COMMITTER_NAME"],
           "GIT_AUTHOR_EMAIL": _ENV["GIT_COMMITTER_EMAIL"], **_ENV, **(author or {})}
    return subprocess.run(["git", *args], cwd=cwd, env=env,
                          capture_output=True, text=True, timeout=600)


def _check_arg(value: str, what: str) -> None:
    if not value or value.startswith("-"):
        raise Rejected(f"invalid {what}")
    if what != "repo" and not _SAFE.match(value):
        raise Rejected(f"invalid {what}")
    if "\x00" in value or "\n" in value:
        raise Rejected(f"invalid {what}")


def clone_at(repo: str, base: str, dest: str) -> str:
    _check_arg(repo, "repo")
    _check_arg(base, "base")
    r = _git(["clone", "--quiet", "--no-checkout", "--", repo, dest])
    if r.returncode != 0:
        raise Rejected("clone failed")
    r = _git(["checkout", "--quiet", "--detach", f"{base}^{{commit}}", "--"], cwd=dest)
    if r.returncode != 0:
        raise Rejected(f"unknown base: {base}")
    return _git(["rev-parse", "HEAD"], cwd=dest).stdout.strip()


def hand_back(workdir: str, branch: str, out_dir: str, push: bool = True,
              author: dict | None = None) -> HandBack:
    _check_arg(branch, "branch")
    if _git(["check-ref-format", "--branch", branch]).returncode != 0:
        raise Rejected("invalid branch")
    if _git(["checkout", "--quiet", "-B", branch], cwd=workdir).returncode != 0:
        raise Rejected("cannot create branch")
    _git(["add", "-A", "--", ".", ":(exclude,glob)**/.env", ":(exclude,glob)**/.env.*"],
         cwd=workdir)
    if _git(["status", "--porcelain"], cwd=workdir).stdout.strip():
        r = _git(["commit", "--quiet", "-m", f"superlite: {branch}"], cwd=workdir, author=author)
        if r.returncode != 0:
            raise Rejected("commit failed")
    sha = _git(["rev-parse", "HEAD"], cwd=workdir).stdout.strip()
    if push:
        r = _git(["push", "--quiet", "origin", "--", f"refs/heads/{branch}:refs/heads/{branch}",
                  "refs/superlite/*:refs/superlite/*"], cwd=workdir)
        if r.returncode == 0:
            return HandBack(branch, sha, True, None,
                            f"git fetch origin {branch} 'refs/superlite/*:refs/superlite/*'")
    out_dir = os.path.abspath(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, branch.rsplit("/", 1)[-1] + ".bundle")
    refs = _git(["for-each-ref", "--format=%(refname)", "refs/superlite"], cwd=workdir).stdout.split()
    r = _git(["bundle", "create", path, f"refs/heads/{branch}", *refs], cwd=workdir)
    if r.returncode != 0:
        raise Rejected("bundle failed")
    return HandBack(branch, sha, False, path, f"git fetch <bundle-url> {branch}")


_PREFIX = "superlite/sessions/"


def _taken(cache) -> set[str]:
    return {b[len(_PREFIX):].replace("-", "_")
            for b in cache.fetch() if b.startswith(_PREFIX)}


def safe_hand_back(cache, run_dir: str, name: str, task_id: str, own: set[str],
                   rename: Callable[[str, str], str | None], commit: Callable[[], None],
                   log: Callable[[str], None], bundle_dir: str,
                   live: Callable[[], set[str]] | None = None,
                   git_env: dict | None = None,
                   member_push_failed: Callable[[str], None] | None = None) -> HandBack:
    """Hand a run back through the shared repo cache without clobbering others.

    `live` returns the names of the other live runs: a replacement name avoids those as well as
    origin's branches. `rename` may return the name it actually reserved; that name is used.
    An origin outage never skips recovery: the run is still committed, imported and bundled.
    With `git_env` (the member's credential) a refused push is retried once without it (the
    worker's own login, today's push) before the bundle; `member_push_failed(detail)` is then
    called so the caller can say the member push failed and open no PR.
    """
    from slcloud.names import free_name, slug

    ref = f"refs/runs/{task_id}"

    def clash(cur: str) -> str:
        taken = _taken(cache)
        if cur in taken and cur not in own:
            new = free_name(cur, taken | (live() if live else set()))
            new = rename(cur, new) or new
            log(f"renamed {cur} to {new}: branch taken on origin")
            return new
        return cur

    def clash_or_keep(cur: str) -> str:
        try:
            return clash(cur)
        except RuntimeError as exc:  # origin unreachable: keep the work, fall back to the bundle
            log(f"origin unreachable, keeping {cur} locally: {str(exc)[:200]}")
            return cur

    pk = {"env": git_env} if git_env else {}  # push only; never fetched with, never logged
    try:
        with cache.lock():
            name = clash_or_keep(name)
            commit()
            branch = _PREFIX + slug(name)
            sha = cache.fetch_from(run_dir, branch, into=ref)
            ok = cache.push(ref, branch, cache.tip(branch) if name in own else "", **pk)
            if not ok:
                new = clash_or_keep(name)
                if new != name:
                    name = new
                    branch = _PREFIX + slug(name)
                    sha = cache.fetch_from(run_dir, branch, into=ref)
                ok = cache.push(ref, branch, cache.tip(branch) if name in own else "", **pk)
            if not ok and pk:  # member credential refused (revoked/expired): the worker push
                if member_push_failed:
                    member_push_failed("refused by origin")
                ok = cache.push(ref, branch, cache.tip(branch) if name in own else "")
            if ok:
                return HandBack(branch, sha, True, None, f"git fetch origin {branch}")
            os.makedirs(bundle_dir, exist_ok=True)
            out = os.path.join(bundle_dir, f"{task_id}.bundle")
            path = cache.bundle(ref, out)
            return HandBack(branch, sha, False, path,
                            f"git fetch <bundle-url> {ref}:refs/heads/{branch}")
    finally:
        cache.drop_ref(ref)
