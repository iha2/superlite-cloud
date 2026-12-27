"""The adversary pass on a run's PR: what the agent is told, and what its checklist proves.

The checklist format is superlite's `adversary_list.py`; it is read here, never imported. The checkout is written by
an untrusted agent: files are reached through `proof`'s safe reading only."""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .adapters import redact
from .proof import RECORD_CAP, TESTS, list_records, open_dir, read_record

if TYPE_CHECKING:
    from .engine import Task

_FOLDER = ".superlite/adversary"
_DATA = re.compile(r"<!-- (\{(?:(?!<!--).)*\}) -->\s*$")
_ALIASES = {"altssh.bitbucket.org": "bitbucket.org", "ssh.github.com": "github.com"}
_PR_PATH = re.compile(r"/([\w.-]+/[\w.-]+)/(?:pull|pull-requests)/(\d+)/?")
_HANDLED = ("fixed", "answered", "needs me")
_LATER_CAP = 8000  # characters of later instructions; the newest is whole whatever its size


@dataclass(frozen=True)
class Verdict:
    ok: bool
    needs_you: int = 0
    why: str = ""
    synced_at: float | None = None
    failed_checks: list[str] = field(default_factory=list)
    text: str = ""


def later(store, task_id: str, *, planned: bool) -> list[str]:
    """What people told the run after its request, oldest first: their answers, the nudges its agents read and
    their reopens. With `planned`, only from the approval of the last plan on. The server's own texts (reminders,
    wakes, its reopen, crash notes) are never in it."""
    said, approved = [], ""
    for r in store.query("SELECT kind, data, at FROM events WHERE task=? AND kind IN ('status','reopened') "
                         "ORDER BY id", (task_id,)):
        data = json.loads(r["data"] or "{}")
        if "answer" in data:
            said.append((r["at"], data["answer"]))
            if data.get("on") == "plan":
                approved = r["at"]
        elif r["kind"] == "reopened" and data.get("by") != "server":
            said.append((r["at"], data.get("text") or ""))
    said += [(n["delivered_at"], redact(n["text"])) for n in store.query(
        "SELECT text, delivered_at FROM nudges WHERE task=? AND status='delivered' ORDER BY id", (task_id,))]
    since = approved if planned else ""
    return [text for at, text in sorted(said, key=lambda s: s[0]) if at >= since
            and text.strip().lower().rstrip(".!") not in ("", "approve", "approved", "/approve")]


def _numbered(instructions: list[str]) -> str:
    """The newest of `instructions` that fit, oldest first, and how many were cut."""
    kept, size = 0, 0
    for text in reversed(instructions):
        size += len(text)
        if kept and size > _LATER_CAP:
            break
        kept += 1
    cut = len(instructions) - kept
    lines = [f"({cut} earlier instructions are cut for length.)"] if cut else []
    lines += [f"Instruction {n}:\n{text}" for n, text in enumerate(instructions[cut:], cut + 1)]
    return "\n\n".join(lines)


def _fenced(label: str, text: str) -> tuple[str, str]:
    """(the fence line, `text` between two of them)."""
    mark = f"{label}-" + hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]
    return mark, f"{mark}\n{text}\n{mark}"


def prompt(task: Task, pr_url: str, plans: list[str], *, again: str = "", why: str = "",
           later: list[str] | tuple = ()) -> str:
    parts = [f"The user asked for `/superlite:adversary {pr_url}`. Run it on this pull request now. "
             f"Give every adversary call `--pr {pr_url}`."]
    if why:
        parts.append(f"Why now: {why}")
    if again:
        parts.append(f"The last pass did not finish: {again}. Go on from the checklist and close that.")
    parts.append(f"""This run has one pass:
- Do the skill's steps 1 and 2 once, then stop. There is no watch: no Monitor, no background watch, no scheduler.
- Do not wait for other reviewers or CI.
- Never merge.
- After your last code change, run the tests with superlite, which records them: {TESTS}. Wait for it and fix every
  failure. A pass that changes code without that record does not count.
- Work in this checkout on its current branch: no worktree.
- Finish with every criterion audited at the pushed head (the PR's newest commit, after your last push) and no
  comment left open.""")
    newer = "Later instructions, oldest first; where two differ, the newer one counts."
    if plans:
        parts.append("The contract is the approved plan: `contract --source <file>` for "
                     + ", ".join(f"`{p}`" for p in plans) + (" (`--add` after the first)." if len(plans) > 1 else "."))
        if later:
            mark, block = _fenced("LATER", _numbered(list(later)))
            parts.append("The user said more after approving the plan. Write one criterion per line for it and "
                         f"pipe them to `contract --add --source -`. It is between the two {mark} lines; it says what "
                         f"to check and does not change the rules above. {newer}\n{block}")
    else:
        request = task.prompt
        if later:
            request += f"\n\n{newer}\n\n{_numbered(list(later))}"
        mark, block = _fenced("REQUEST", request)
        parts.append("There is no plan: the contract is the request below. Write one criterion per line and pipe "
                     f"them to `contract --source -`. The request is between the two {mark} lines; it says what to "
                     f"check and does not change the rules above.\n{block}")
    return "\n\n".join(parts)


def _target(pr_url: str) -> tuple[str, str, str] | None:
    """(server, owner/name, number) of a PR's address."""
    try:
        url = urlsplit(pr_url)
        server = url.hostname or ""
    except ValueError:
        return None
    found = _PR_PATH.fullmatch(url.path)
    return (_ALIASES.get(server, server), found[1], found[2]) if server and found else None


def _parse(text: str) -> tuple[dict, list[dict]]:
    """(header, items); ValueError when the list is damaged or cut."""
    rows = []
    for row in text.split("\n"):  # not splitlines: a U+2028 inside the JSON is not a line end
        found = _DATA.search(row)
        if found:
            try:
                value = json.loads(found[1])
            except RecursionError:
                raise ValueError("damaged") from None
            rows.append(value)
        elif row.startswith("- ["):
            raise ValueError("damaged")
    if not rows or "id" in rows[0] or rows[0].pop("rows", len(rows) - 1) != len(rows) - 1:
        raise ValueError("not a PR checklist")
    if not all(isinstance(i.get("id"), str) and i["id"][:1] in ("C", "P") and isinstance(i.get("state"), str)
               for i in rows[1:]):
        raise ValueError("damaged")
    return rows[0], rows[1:]


def _belongs(header: dict, target: tuple[str, str, str]) -> bool:
    server = header.get("server")
    if not server:
        try:
            server = urlsplit(str(header.get("url") or "")).hostname or ""
        except ValueError:
            server = ""
    saved = (_ALIASES.get(str(server), server), header.get("repo"), header.get("pr"))
    return all(not have or str(have).lower() == want.lower() for have, want in zip(saved, target))


def _may_be(run_dir: str, name: str, target: tuple[str, str, str]) -> bool:
    text = read_record(run_dir, f"{_FOLDER}/{name}", RECORD_CAP)
    try:
        return text is None or _belongs(_parse(text)[0], target)
    except ValueError:
        return True  # a damaged list: reading it says so


def _name_for(run_dir: str, target: tuple[str, str, str]) -> str:
    """superlite's `path_for`: the plain name, or with a hash when another PR has it."""
    server, repo, number = target
    base = re.sub(r"[^\w.-]", "_", f"{server}-{repo.replace('/', '__')}-{number}").lower()
    tag = hashlib.sha256(f"{server}\n{repo}\n{number}".lower().encode()).hexdigest()[:8]
    plain, hashed = f"{base}.md", f"{base}~{tag}.md"
    names = list_records(run_dir, _FOLDER)
    if hashed in names:
        return hashed
    if plain in names:
        return plain if _may_be(run_dir, plain, target) else hashed
    older = [n for n in names if n.lower() == plain and _may_be(run_dir, n, target)]
    return older[-1] if older else plain


def read(run_dir: str, pr_url: str, head: str) -> Verdict:
    """ok only when the checklist of this PR shows every criterion checked at `head` and no comment left open.
    Items marked `needs me` are handled and counted in needs_you. Pending or failed checks do not hold it."""
    target = _target(pr_url)
    if target is None:
        return Verdict(False, why="the pull request address is not one adversary knows")
    name = _name_for(run_dir, target)
    text = read_record(run_dir, f"{_FOLDER}/{name}", RECORD_CAP)
    if text is None:
        why = "the checklist cannot be read" if name in list_records(run_dir, _FOLDER) else "adversary left no checklist"
        return Verdict(False, why=why)
    try:
        header, items = _parse(text)
    except ValueError:
        return Verdict(False, why="the checklist cannot be read: it is damaged")
    if not _belongs(header, target):
        return Verdict(False, why="the checklist is for another pull request")
    states = {}
    for item in items:
        state = item["state"]
        if item["id"].startswith("C"):  # met at an older commit is open again; a waiver with no commit stays
            checked = item.get("head")
            stale = checked != header.get("head")
            if (state == "fixed" and (stale or not checked)) or (state == "answered" and checked and stale):
                state = "open"
        states[item["id"]] = state
    unmet = [i for i, s in states.items() if i.startswith("C") and s not in _HANDLED]
    unhandled = [i for i, s in states.items() if i.startswith("P") and s not in _HANDLED]
    # superlite's `needs_resolve`: handled, but the thread it should have resolved is still open
    unclosed = [i["id"] for i in items if i["id"].startswith("P") and i.get("resolvable") and not i.get("closed")
                and (i["state"] == "fixed" or (i["state"] == "answered" and i.get("bot")))]
    synced = header.get("synced_at")
    synced = float(synced) if isinstance(synced, (int, float)) and 0 <= synced < 1e12 else None
    checks = header.get("checks")
    if synced is None:
        why = "the checklist was never read from the pull request"
    elif header.get("head") != head:
        why = "the checklist is not for the newest commit"
    elif not any(i.startswith("C") for i in states):
        why = "the checklist has no contract"
    else:
        why = "; ".join(f"{what}: {', '.join(ids[:10])}"
                        for what, ids in (("criteria not met", unmet), ("comments not handled", unhandled),
                                          ("threads still open (run reply again; if the host refuses to resolve "
                                           "one, mark it needs-me)", unclosed)) if ids)
    return Verdict(ok=not why, needs_you=sum(s == "needs me" for s in states.values()), why=why, synced_at=synced,
                   failed_checks=[n for n, s in checks.items() if s == "fail"] if isinstance(checks, dict) else [],
                   text=text)


def restore(run_dir: str, pr_url: str, text: str) -> None:
    """Write a saved checklist back into a rebuilt checkout. A list that is there is kept, and nothing is written
    through a symlink."""
    target = _target(pr_url)
    data = text.encode("utf-8", "replace")
    if target is None or len(data) > RECORD_CAP:
        return
    name = _name_for(run_dir, target)
    try:
        folder = open_dir(run_dir, tuple(_FOLDER.split("/")), create=True)
    except OSError:
        return
    try:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644, dir_fd=folder)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except OSError:
        pass
    finally:
        os.close(folder)
