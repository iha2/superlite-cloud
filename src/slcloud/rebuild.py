"""Where a reopened run's rebuilt workspace starts. Callers hold `cache.lock()`."""
import re

from slcloud import files, filestore

_BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._/-]*\Z")


def _safe_branch(name) -> bool:
    return (isinstance(name, str) and len(name) <= 200 and bool(_BRANCH.match(name))
            and ".." not in name and not name.endswith((".lock", "/", ".")) and "//" not in name)


def start_point(cache, task) -> tuple[str, str]:
    """(sha, "final") from refs/final/<id>, else (sha, "branch") from the pushed branch, else ("", "base")."""
    ref = files.final_ref(task.id)
    if files._has(cache, ref):
        return files._git(cache, ["rev-parse", ref + "^{commit}"]).stdout.strip(), "final"
    res = task.result if isinstance(task.result, dict) else {}
    branch = res.get("branch")
    if res.get("pushed") and _safe_branch(branch):
        p = files._git(cache, ["fetch", "-q", "--no-tags", "origin", f"refs/heads/{branch}"], check=False)
        if p.returncode == 0:
            q = files._git(cache, ["rev-parse", "--verify", "-q", "FETCH_HEAD^{commit}"], check=False)
            if q.returncode == 0 and q.stdout.strip():
                return q.stdout.strip(), "branch"
    return "", "base"


def was_pushed(store, task) -> bool:
    if isinstance(task.result, dict) and task.result.get("pushed"):
        return True
    row = filestore.get(store, task.id)
    return bool(row and row["pushed"])
