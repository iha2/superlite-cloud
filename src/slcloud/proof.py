"""What superlite's own records prove about a build. The agent's words are not read.

The checkout is written by an untrusted agent: records are read through `read_record` only."""
from __future__ import annotations

import json
import os
import re
import stat
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

DOCS = (".md", ".mdx", ".rst")
# a .txt is documentation only under one of these folders or with one of these names
_DOC_FOLDERS = {"docs", "doc"}
_DOC_NAMES = {"readme", "license", "notice", "changelog", "authors"}
REVIEWERS = ("final-reviewer", "package-reviewer")
RECORD_CAP = 2 * 1024 * 1024
SKEW_S = 60  # a review is timed by the container's clock, `since` by the host's
REOPENED = "A draft pull request is open because the work is not proven finished."
_RUNS, _SUMMARIES = 50, 200
_STALE = "code changed after the last test run"
# run_tests': its start time first, by the container's local clock, so ids are ordered against each other only
_RUN_ID = re.compile(r"([0-9]{8}T[0-9]{6})-[0-9]+-[0-9a-f]+")
_UNFINISHED = "the last test run has not finished"
_CLI = "bash /opt/superlite/skills/swarm/scripts/superlite-cli"
# how an agent gets a test run recorded
TESTS = f"`{_CLI} run_tests --affected --base <base>`, where <base> is the commit this work started from"


def open_dir(root: str, parts: tuple[str, ...], create: bool = False) -> int:
    """A descriptor of root/parts, no part below root a symlink. Raises OSError; the caller closes it."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts:
            if part in ("", ".", "..") or "/" in part:
                raise OSError("unsafe path")
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, dir_fd=fd)
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
    except (OSError, ValueError) as e:
        os.close(fd)
        raise OSError("unsafe or missing folder") from e
    return fd


def list_records(root: str, rel: str) -> list[str]:
    """The names in root/rel, sorted; [] when it is missing or reached through a symlink."""
    try:
        fd = open_dir(root, tuple(rel.split("/")))
    except OSError:
        return []
    try:
        return sorted(os.listdir(fd))
    except OSError:
        return []
    finally:
        os.close(fd)


def _read(root: str, rel: str, cap: int) -> tuple[str, float] | None:
    *dirs, name = rel.split("/")
    try:
        parent = open_dir(root, tuple(dirs))
    except OSError:
        return None
    try:
        if name in ("", ".", ".."):
            return None
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        try:  # checked before fdopen, which leaves the descriptor open when it refuses a folder
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > cap:
                return None
            with os.fdopen(fd, "rb", closefd=False) as f:
                data = f.read(cap + 1)
        finally:
            os.close(fd)
        return (data.decode("utf-8", "replace"), st.st_mtime) if len(data) <= cap else None
    except (OSError, ValueError):
        return None
    finally:
        os.close(parent)


def read_record(root: str, rel: str, cap: int) -> str | None:
    """The text of the regular file root/rel; None when it is missing, over `cap` bytes, not a regular file, or
    any part of `rel` is a symlink. Never blocks."""
    got = _read(root, rel, cap)
    return None if got is None else got[0]


def _json(text: str) -> object:
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _folders(root: str) -> list[str]:
    return [".superlite", *(f".superlite/runs/{n}" for n in list_records(root, ".superlite/runs")[-_RUNS:])]


def _last_edit(root: str, names: list[str]) -> float:
    """When the code last changed. A deleted file counts through its folder; nothing outside root is looked at."""
    latest = 0.0
    for name in names:
        parts = Path(name).parts
        if not parts or os.path.isabs(name) or ".." in parts:
            continue
        path = Path(root)
        try:
            at = path.stat().st_mtime if len(parts) == 1 else 0.0
            for part in parts:
                st = os.lstat(path / part)
                path, at = path / part, st.st_mtime
                if not stat.S_ISDIR(st.st_mode):
                    break
        except (FileNotFoundError, NotADirectoryError):
            with suppress(OSError):
                at = os.lstat(path).st_mtime
        except (OSError, ValueError):
            continue
        latest = max(latest, at)
    return latest


def _started(run_id: object) -> float | None:
    """When the run of this id started; None when it is not such an id."""
    found = _RUN_ID.fullmatch(run_id) if isinstance(run_id, str) else None
    if not found:
        return None
    try:
        return datetime.strptime(found[1], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def newest_tests(root: str) -> tuple[float, dict] | None:
    """(mtime, summary) of the full or affected run that started last: a run that started earlier and
    finished later does not replace it. A record is ordered by (its start time, else its mtime; its mtime),
    one key for all, so records with and without a run id mix. A red full run that finished after the tests of a
    green one began is given instead: that one did not cover it."""
    best = red = None  # (key, mtime, summary); (mtime, summary) of the red full run that finished last
    for folder in _folders(root):
        runs = [n for n in list_records(root, f"{folder}/tests/runs") if n.endswith(".json")]
        # ids sort by their start, so the bound keeps the newest started; other names go first
        runs = sorted(runs, key=lambda n: (_started(n[:-5]) is not None, n))[-_SUMMARIES:]
        for name in ["summary.json", *(f"runs/{n}" for n in runs)]:
            got = _read(root, f"{folder}/tests/{name}", RECORD_CAP)
            s = got and _json(got[0])
            if not (isinstance(s, dict) and type(s.get("failed")) is int and s.get("mode") in ("full", "affected")):
                continue
            at = _started(s.get("run_id", name.removeprefix("runs/").removesuffix(".json")))
            key = (got[1] if at is None else at, got[1])
            if best is None or key >= best[0]:
                best = (key, got[1], s)
            if s["mode"] == "full" and s["failed"] and not _no_command(s) and (red is None or got[1] >= red[0]):
                red = (got[1], s)
    if best is None:
        return None
    _, at, s = best
    took = s.get("seconds")
    took = took if type(took) in (int, float) and 0 <= took < 1e9 else 0  # an int too big for a float raises
    return red if red and not s["failed"] and red[0] > at - took else (at, s)


def _unfinished(root: str, record: tuple[float, dict] | None) -> float | None:
    """When a `--background` run without a summary started, if that is after `record` (`newest_tests`') did;
    else None. A --fast one cannot be told apart until it has a summary; a killed one is cleared by a later run."""
    folders = _folders(root)
    for folder in (folders[0], folders[-1]):  # the live one and the newest archived
        pointer = _json(read_record(root, f"{folder}/tests/latest", RECORD_CAP) or "")
        if not isinstance(pointer, dict):
            continue
        ident, began = pointer.get("id"), pointer.get("started")
        at = _started(ident)
        if at is None or type(began) not in (int, float):
            continue
        if record is not None:
            last = _started(record[1].get("run_id"))
            if (began <= record[0]) if last is None else (at <= last):
                continue
        # an archived run that was still going writes its summary to the live folder
        if not any(isinstance(_json(read_record(root, f"{f}/tests/runs/{ident}.json", RECORD_CAP) or ""), dict)
                   for f in (folder, folders[0])):
            return began
    return None


def has_tests(run_dir: str) -> bool:
    """True when the checkout holds the record of a test run that counts."""
    return newest_tests(run_dir) is not None


def _no_command(s: dict) -> bool:
    """run_tests' own words for it; a failing test that only mentions them is not the same."""
    failures = s.get("failures")
    return (isinstance(failures, list) and bool(failures) and not s.get("passed")
            and all(str(f).startswith("no test command found") for f in failures))


def red_since(run_dir: str, before: tuple[float, dict] | None, started: float) -> str:
    """The gap when the newest test run is red and was recorded after `started`, when `before` was the newest,
    or a run started after it has not finished; else ""."""
    tests = newest_tests(run_dir)
    running = _unfinished(run_dir, tests)
    if running is not None and running >= started - SKEW_S:
        return _UNFINISHED
    if (tests is None or tests == before or tests[0] < started - SKEW_S or not tests[1]["failed"]
            or _no_command(tests[1])):
        return ""
    return _tests_gap(tests, 0.0)


def _last_review(root: str, since: float) -> tuple[float, str] | None:
    """(epoch seconds, last words) of the newest reviewer stop of this attempt."""
    best = None
    for folder in _folders(root):
        for line in (read_record(root, f"{folder}/metrics.jsonl", RECORD_CAP) or "").split("\n"):
            e = _json(line)
            if not isinstance(e, dict) or e.get("ev") != "stop" or not isinstance(e.get("t"), (int, float)) \
                    or not 0 <= e["t"] < 1e15:
                continue
            at = e["t"] / 1000
            if str(e.get("type", "")).rsplit(":", 1)[-1] in REVIEWERS and at >= since - SKEW_S:
                if best is None or at >= best[0]:
                    best = (at, str(e.get("last", "")))
    return best


def _tests_gap(tests: tuple[float, dict] | None, edited: float) -> str:
    if tests is None:
        return "no test run is recorded"
    at, s = tests
    failures = s.get("failures") if isinstance(s.get("failures"), list) else []
    if s["failed"]:
        return f"the last test run has {s['failed']} failing: {'; '.join(map(str, failures))[:200]}"
    if at < edited:
        return _STALE
    # nothing selected for real changes is green, as run_tests says
    empty = s.get("mode") == "affected" and s.get("selected") == [] and s.get("reason") == "" and s.get("changed_count")
    if not (s.get("passed") or s.get("skipped") or empty):
        return "the last test run ran no tests"
    return ""


def _documents(name: str) -> bool:
    path = PurePosixPath(name.lower())
    if path.suffix in DOCS:
        return True
    if path.suffix != ".txt" or path.name.startswith(("requirements", "constraints", "cmakelists")):
        return False
    return path.stem in _DOC_NAMES or not _DOC_FOLDERS.isdisjoint(path.parts[:-1])


def code(names: list[str]) -> list[str]:
    """The files of `names` whose change needs proof."""
    return [n for n in names if not _documents(n) and not n.startswith(".superlite/")]


def missing(run_dir: str, names: list[str], since: float, *, reviews: bool = True,
            current_review: bool = True) -> list[str]:
    """What is not proven, as sentences for the agent and the user; [] when the finish is honest.
    `current_review`: an approval must not be older than the last code change."""
    changed = code(names)
    if not changed:
        return []
    tests = newest_tests(run_dir)
    no_command = tests is not None and _no_command(tests[1])
    edited = _last_edit(run_dir, changed)
    if _unfinished(run_dir, tests) is not None:
        gap = _UNFINISHED
    elif no_command:  # nothing to be green, but the record must still follow the last change
        gap = _STALE if tests[0] < edited else ""
    else:
        gap = _tests_gap(tests, edited)
    out = [gap] if gap else []
    if reviews:
        review = _last_review(run_dir, since)
        if review is None:
            out.append("no final review is recorded")
        elif "CHANGES_REQUESTED" in review[1]:
            if not no_command and not gap and tests[0] < review[0]:
                out.append("the reviewer asked for changes and no green test run came after it")
        elif current_review and "APPROVED" in review[1] and review[0] < edited - SKEW_S:
            out.append("the code changed after the final review")
    return out


def reminder(gaps: list[str]) -> str:
    """Tells the agent what is not proven and how to close each gap."""
    lines = ["Not finished yet. superlite's own records do not show:", *(f"- {g}" for g in gaps), "",
             "Close each gap, in this order:"]
    if any("review" in g and "asked for changes" not in g for g in gaps):
        lines += [
            f"- Review: if .superlite/orchestrator.json does not exist, run `{_CLI} orchestrator set ai` first, "
            "or the review is not recorded (never change an existing one). Then run a `superlite:final-reviewer` "
            "subagent on your changes and fix what it finds."]
    if any("asked for changes" in g for g in gaps):
        lines.append("- Fix what the reviewer asked for.")
    lines += [
        f"- Tests, after your last code change: {TESTS}. Wait for it and fix every failure.", "",
        "Only these records count; saying it is done does not."]
    return "\n".join(lines)


def reopen_text(gaps: list[str]) -> str:
    """The instruction for the one automatic reopen, read by a fresh session."""
    return (f"{REOPENED} The changes are already in this "
            "checkout: finish them, do not start over.\n\n" + reminder(gaps))
