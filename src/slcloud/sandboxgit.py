"""Per-run git environment: identity, a host-scoped credential helper and CLI token vars."""
from __future__ import annotations

import os
import shlex
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .githost_types import RunCred

_HOSTNAMES = {"github": "github.com", "bitbucket": "bitbucket.org"}
_CLI_VARS = {"github": "GH_TOKEN"}
_BKT_HOST = "https://bitbucket.org"


def write_token_file(dir: str, token: str) -> str:
    """Write the token to <dir>/git-token (mode 0400), replacing any earlier file."""
    path = os.path.join(dir, "git-token")
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    with os.fdopen(fd, "w") as f:
        f.write(token)
    return path


def _repo_vars(cred: RunCred | None, push_url: str) -> dict[str, str]:
    """The hosted repo for gh (GH_REPO) and bkt (BKT_WORKSPACE, BKT_REPO): the sandbox checkout's
    origin is the local repo cache, so neither CLI can infer it."""
    if cred is None or cred.host not in _HOSTNAMES:
        return {}
    prefix = f"https://{_HOSTNAMES[cred.host]}/"
    if not push_url.startswith(prefix):
        return {}
    path = push_url[len(prefix):].removesuffix(".git").strip("/")
    owner, _, name = path.partition("/")
    if not owner or not name or "/" in name:
        return {}
    if cred.host == "github":
        return {"GH_REPO": f"{owner}/{name}"}
    return {"BKT_WORKSPACE": owner, "BKT_REPO": name}


def git_env(cred: RunCred | None, name: str, email: str, token_path: str | None,
            push_url: str | None = None) -> dict[str, str]:
    pairs = [("user.name", name)]
    env: dict[str, str] = {}
    if cred is not None and token_path and cred.host in _HOSTNAMES:
        host = _HOSTNAMES[cred.host]
        helper = (
            '!f() { test "$1" = get || exit 0; '
            f"echo username={shlex.quote(cred.username)}; "
            f"printf 'password=%s\\n' \"$(cat {shlex.quote(token_path)})\"; }}; f"
        )
        # An empty credential.helper resets the helper list, so helpers from global/system config
        # (e.g. the worker's own login) cannot answer before the member's. Order: user.name,
        # reset, host helper, user.email (callers read the helper at index 2).
        pairs.append(("credential.helper", ""))
        pairs.append((f"credential.https://{host}.helper", helper))
        if cred.host in _CLI_VARS:
            env[_CLI_VARS[cred.host]] = cred.token
        if cred.host == "bitbucket":
            env["BKT_HOST"] = _BKT_HOST
            env["BKT_TOKEN"] = cred.token
            env["BITBUCKET_TOKEN"] = cred.token  # what superlite's adversary reads
            if cred.email:
                env["BKT_USERNAME"] = env["BITBUCKET_EMAIL"] = cred.email
    pairs.append(("user.email", email))
    if push_url:
        pairs.append(("remote.origin.pushurl", push_url))
        env.update(_repo_vars(cred, push_url))
    out = {"GIT_CONFIG_COUNT": str(len(pairs))}
    for i, (k, v) in enumerate(pairs):
        out[f"GIT_CONFIG_KEY_{i}"] = k
        out[f"GIT_CONFIG_VALUE_{i}"] = v
    out.update(env)
    return out
