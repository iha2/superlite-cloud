"""Shared fixture helpers for tests that submit runs.

`Engine.submit` takes any valid repo URL and lists it on first use; a fixture still registers its repo
through the real `repos.add_repo` (valid canonical URL) so the list starts as production would. A worker test that needs a local bare repo as the
remote lists a normal https URL and has git rewrite that URL to the bare repo; nothing about
`repos.canonical` or the submit check is bypassed.
"""

import os

from slcloud import repocache, repos

REPO = "https://github.com/acme/web"


def register_repo(store, ws, member, url=REPO):
    """List `url` in workspace `ws` the way production does and return its stored form."""
    return repos.add_repo(store, ws, url, member)["url"]


def serve_remote(monkeypatch, bare, url=REPO):
    """Make git fetch and push the listed `url` against the local bare repo `bare`.

    Production restricts the repo cache to https and ssh, and a test cannot reach a real host, so this
    rewrites `url` to `bare` with git's url.<base>.insteadOf and lifts only that transport restriction in
    the cache's git wrapper. The restriction itself is covered in test_submission_repo_allowlist.py.
    """
    n = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
    for i, (key, value) in enumerate([(f"url.{bare}.insteadOf", url), ("safe.bareRepository", "all")], start=n):
        monkeypatch.setenv(f"GIT_CONFIG_KEY_{i}", key)
        monkeypatch.setenv(f"GIT_CONFIG_VALUE_{i}", value)
    monkeypatch.setenv("GIT_CONFIG_COUNT", str(n + 2))
    real = repocache._git

    def local_git(args, cwd=None, check=True, *, protocols=None, extra_env=None):
        return real(args, cwd, check, protocols=None, extra_env=extra_env)

    monkeypatch.setattr(repocache, "_git", local_git)
    return url
