import json
import os
import time

import pytest

from slcloud import proof

SINCE = 1000.0
NOW = time.time()


def put(root, rel, text="x", at=None):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    if at is not None:
        os.utime(p, (at, at))
    return p


def rec(root, at=NOW, rel=".superlite/tests/summary.json", **over):
    data = {"passed": 3, "failed": 0, "skipped": 0, "mode": "affected", "failures": [], **over}
    return put(root, rel, json.dumps(data), at)


def review(root, t=NOW, last="Verdict: APPROVED", kind="superlite:final-reviewer",
           rel=".superlite/metrics.jsonl"):
    line = json.dumps({"ev": "stop", "t": int(t * 1000), "type": kind, "last": last})
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as f:
        f.write(line + "\n")


def gaps(root, names=("a.py",), **kw):
    return proof.missing(str(root), list(names), SINCE, **kw)


def code(root, at=NOW - 100):
    put(root, "a.py", at=at)


def test_green_and_reviewed(tmp_path):
    code(tmp_path)
    rec(tmp_path)
    review(tmp_path)
    assert gaps(tmp_path) == []


def test_nothing_recorded(tmp_path):
    code(tmp_path)
    assert gaps(tmp_path) == ["no test run is recorded", "no final review is recorded"]


def test_red_suite(tmp_path):
    code(tmp_path)
    rec(tmp_path, failed=2, failures=["t.py::test_a: boom"])
    review(tmp_path)
    assert gaps(tmp_path) == ["the last test run has 2 failing: t.py::test_a: boom"]


def test_fast_run_does_not_count(tmp_path):
    code(tmp_path)
    rec(tmp_path, mode="fast")
    assert gaps(tmp_path, reviews=False) == ["no test run is recorded"]


def test_empty_affected_with_no_changes_does_not_count(tmp_path):
    code(tmp_path)
    rec(tmp_path, passed=0, selected=[], reason="", changed_count=0)
    assert gaps(tmp_path, reviews=False) == ["the last test run ran no tests"]
    rec(tmp_path, passed=0, selected=[], reason="", changed_count=1)
    assert gaps(tmp_path, reviews=False) == []


def test_code_changed_after_tests(tmp_path):
    code(tmp_path, at=NOW + 50)
    rec(tmp_path)
    review(tmp_path)
    assert gaps(tmp_path) == ["code changed after the last test run"]


def test_deleted_file_counts_through_its_folder(tmp_path):
    (tmp_path / "d").mkdir()
    os.utime(tmp_path / "d", (NOW + 50, NOW + 50))
    rec(tmp_path)
    assert gaps(tmp_path, ["d/gone.py"], reviews=False) == ["code changed after the last test run"]


def test_paths_out_of_run_dir_not_followed(tmp_path):
    root = tmp_path / "r"
    root.mkdir()
    out = put(tmp_path, "out/a.py", at=NOW + 500)
    os.symlink(out.parent, root / "link")
    os.utime(root / "link", (NOW - 100, NOW - 100), follow_symlinks=False)
    os.utime(root, (NOW - 100, NOW - 100))
    rec(root)
    os.utime(root, (NOW - 100, NOW - 100))
    assert proof.missing(str(root), ["link/a.py", "../out/a.py", str(out)], SINCE, reviews=False) == []


def test_docs_only_exempt(tmp_path):
    assert gaps(tmp_path, ["README.md", "docs/x.RST", ".superlite/plan.json"]) == []


@pytest.mark.parametrize("name", ["requirements.txt", "requirements-dev.txt", "constraints.txt", "CMakeLists.txt",
                                  "docs/requirements.txt", "docs/CMakeLists.txt", "data/words.txt", "notes.txt",
                                  "docs.txt"])
def test_these_txt_files_are_code(tmp_path, name):
    assert gaps(tmp_path, [name], reviews=False) == ["no test run is recorded"]


def test_these_txt_files_are_documentation(tmp_path):
    assert gaps(tmp_path, ["docs/guide.txt", "a/doc/x/y.TXT", "README.txt", "LICENSE.txt", "NOTICE.txt",
                           "pkg/CHANGELOG.txt", "AUTHORS.txt"]) == []


def test_no_test_command_needs_review_only(tmp_path):
    code(tmp_path)
    rec(tmp_path, passed=0, failed=1, mode="full", failures=["no test command found: add x"])
    assert gaps(tmp_path) == ["no final review is recorded"]
    review(tmp_path)
    assert gaps(tmp_path) == []


def test_code_changed_after_no_test_command_was_recorded(tmp_path):
    code(tmp_path)
    rec(tmp_path, at=NOW - 200, passed=0, failed=1, mode="full", failures=["no test command found: add x"])
    assert gaps(tmp_path, reviews=False) == ["code changed after the last test run"]


def test_a_failing_test_beside_a_missing_command_is_a_gap(tmp_path):
    code(tmp_path)
    rec(tmp_path, passed=0, failed=2, mode="full", failures=["no test command found: add x", "t.py::test_a: boom"])
    assert gaps(tmp_path, reviews=False)[0].startswith("the last test run has 2 failing")


def test_review_before_since_does_not_count(tmp_path):
    code(tmp_path)
    rec(tmp_path)
    review(tmp_path, t=SINCE - 120)
    review(tmp_path, kind="general-purpose")
    assert gaps(tmp_path) == ["no final review is recorded"]
    assert gaps(tmp_path, reviews=False) == []


def test_changes_requested_needs_later_tests(tmp_path):
    code(tmp_path)
    rec(tmp_path, at=NOW - 20)
    review(tmp_path, t=NOW - 10, last="Verdict: CHANGES_REQUESTED a.py:1 - x", kind="package-reviewer")
    assert gaps(tmp_path) == ["the reviewer asked for changes and no green test run came after it"]
    rec(tmp_path, at=NOW)
    assert gaps(tmp_path) == []


def test_symlink_fifo_and_huge_files_ignored(tmp_path):
    code(tmp_path)
    good = rec(tmp_path, rel="elsewhere/summary.json")
    d = tmp_path / ".superlite" / "tests" / "runs"
    d.mkdir(parents=True)
    os.symlink(good, d / "link.json")
    os.mkfifo(d / "fifo.json")
    put(tmp_path, ".superlite/tests/summary.json", good.read_text() + " " * (2 * 1024 * 1024), NOW)
    os.mkfifo(tmp_path / ".superlite" / "metrics.jsonl")
    assert gaps(tmp_path) == ["no test run is recorded", "no final review is recorded"]


def test_symlinked_folder_under_superlite_ignored(tmp_path):
    code(tmp_path)
    rec(tmp_path, rel="other/tests/summary.json")
    os.symlink(tmp_path / "other", tmp_path / ".superlite")
    assert gaps(tmp_path, reviews=False) == ["no test run is recorded"]


def test_read_record(tmp_path):
    put(tmp_path, "d/f", "hi")
    assert proof.read_record(str(tmp_path), "d/f", 10) == "hi"
    assert proof.read_record(str(tmp_path), "d/f", 1) is None
    assert proof.read_record(str(tmp_path), "../d/f", 10) is None
    assert proof.read_record(str(tmp_path), "d", 10) is None


def test_archived_run_folder(tmp_path):
    code(tmp_path)
    rec(tmp_path, rel=".superlite/runs/20260101-x/tests/summary.json")
    review(tmp_path, rel=".superlite/runs/20260101-x/metrics.jsonl")
    assert gaps(tmp_path) == []


def test_bad_json(tmp_path):
    code(tmp_path)
    put(tmp_path, ".superlite/tests/summary.json", "{nope")
    put(tmp_path, ".superlite/tests/runs/a.json", "[" * 100000)
    put(tmp_path, ".superlite/tests/runs/b.json", json.dumps({"failed": "x", "mode": "full"}))
    put(tmp_path, ".superlite/metrics.jsonl",
        "nope\n[1]\n" + json.dumps({"ev": "stop", "type": "final-reviewer", "t": "x"}) + "\n")
    assert gaps(tmp_path) == ["no test run is recorded", "no final review is recorded"]


def test_reminder_and_reopen_text():
    g = ["no test run is recorded", "no final review is recorded"]
    text = proof.reminder(g)
    for part in (*g, "run_tests --affected --base <base>", "superlite:final-reviewer", "orchestrator set ai",
                 ".superlite/orchestrator.json"):
        assert part in text
    again = proof.reopen_text(g)
    assert "draft pull request" in again and all(x in again for x in g)


def test_container_clock_a_little_behind_still_counts(tmp_path):
    code(tmp_path, at=SINCE - 100)
    rec(tmp_path)
    review(tmp_path, t=SINCE - 20)
    assert gaps(tmp_path) == []


def test_failure_that_mentions_no_test_command_is_still_red(tmp_path):
    code(tmp_path)
    rec(tmp_path, failed=1, failures=["t.py::test_a: no test command in output"])
    review(tmp_path)
    assert gaps(tmp_path)[0].startswith("the last test run has 1 failing")


def test_absurd_stop_time_and_folder_records_do_not_break_or_leak(tmp_path):
    code(tmp_path)
    (tmp_path / ".superlite" / "tests" / "summary.json").mkdir(parents=True)
    put(tmp_path, ".superlite/metrics.jsonl",
        '{"ev": "stop", "type": "final-reviewer", "t": %s}\n' % ("9" * 400))
    before = os.dup(0)
    os.close(before)
    assert gaps(tmp_path) == ["no test run is recorded", "no final review is recorded"]
    after = os.dup(0)
    os.close(after)
    assert before == after


def test_code_changed_after_the_approving_review(tmp_path):
    code(tmp_path)
    rec(tmp_path)
    review(tmp_path, t=NOW - 200)
    assert gaps(tmp_path) == ["the code changed after the final review"]
    assert "superlite:final-reviewer" in proof.reopen_text(gaps(tmp_path))
    review(tmp_path, t=NOW - 190, last="looks fine")  # no verdict recorded
    assert gaps(tmp_path) == []
    review(tmp_path, t=NOW - 180, last="Verdict: CHANGES_REQUESTED, not APPROVED")  # fixed, then tested
    assert gaps(tmp_path) == []


def run_id(at, pid=1):
    return f"{time.strftime('%Y%m%dT%H%M%S', time.gmtime(at))}-{pid}-0a1b2c"


def recorded(root, started, at, failed=0, published=False):
    ident = run_id(started)
    rel = ".superlite/tests/summary.json" if published else f".superlite/tests/runs/{ident}.json"
    rec(root, at, rel, run_id=ident, failed=failed, failures=["t.py::test_a: boom"] * failed)


def newest(root):
    at, s = proof.newest_tests(str(root))
    return round(at - NOW), s["failed"]


def test_the_run_that_started_last_decides(tmp_path):
    recorded(tmp_path, NOW - 100, NOW - 20, failed=1)  # started last, finished first
    recorded(tmp_path, NOW - 200, NOW - 10)
    recorded(tmp_path, NOW - 200, NOW - 9, published=True)  # its published copy is the same run
    assert newest(tmp_path) == (-20, 1)  # with the finish time, not the start
    assert proof.red_since(str(tmp_path), None, NOW - 50)


def test_runs_started_in_the_same_second_go_by_their_finish(tmp_path):
    rec(tmp_path, NOW - 5, f".superlite/tests/runs/{run_id(NOW - 100, 9)}.json", run_id=run_id(NOW - 100, 9))
    rec(tmp_path, NOW - 8, f".superlite/tests/runs/{run_id(NOW - 100)}.json", run_id=run_id(NOW - 100), failed=1)
    assert newest(tmp_path) == (-5, 0)


@pytest.mark.parametrize("ident", [None, "nonsense", "99999999T999999-1-0a1b2c", "00000101T000000-1-0a1b2c", 7])
def test_a_record_without_a_start_time_is_placed_by_its_mtime(tmp_path, ident):
    recorded(tmp_path, NOW - 100, NOW - 90)
    rec(tmp_path, NOW - 50, failed=1, run_id=ident)
    assert newest(tmp_path) == (-50, 1)
    rec(tmp_path, NOW - 150, failed=1, run_id=ident)
    assert newest(tmp_path) == (-90, 0)


def test_the_summaries_bound_keeps_the_newest_started(tmp_path, monkeypatch):
    monkeypatch.setattr(proof, "_SUMMARIES", 1)
    recorded(tmp_path, NOW - 100, NOW - 90, failed=1)
    recorded(tmp_path, NOW - 200, NOW - 10)
    rec(tmp_path, NOW - 300, ".superlite/tests/runs/zzz.json")
    assert newest(tmp_path) == (-90, 1)


def latest(root, started, folder=".superlite", text=None):
    """The pointer `run_tests --background` leaves before its run has a summary."""
    ident = run_id(started)
    put(root, f"{folder}/tests/latest", text or json.dumps({"id": ident, "summary": "/x.json", "started": started}))
    return ident


@pytest.mark.parametrize("folder", [".superlite", ".superlite/runs/20260101T000000"])
def test_a_newer_background_run_without_a_summary_is_not_proof(tmp_path, folder):
    unfinished = "the last test run has not finished"
    code(tmp_path, at=NOW - 500)
    recorded(tmp_path, NOW - 300, NOW - 250)
    review(tmp_path)
    ident = latest(tmp_path, NOW - 100, folder)
    assert gaps(tmp_path) == [unfinished]
    assert proof.red_since(str(tmp_path), None, NOW - 200) == unfinished
    assert not proof.red_since(str(tmp_path), None, NOW)  # a run from before what was accepted
    rec(tmp_path, NOW - 60, f".superlite/tests/runs/{ident}.json", mode="fast", run_id=ident)  # it was a --fast one
    assert gaps(tmp_path) == []


def test_a_killed_background_run_is_cleared_by_a_later_one_and_a_damaged_pointer_is_none(tmp_path):
    code(tmp_path, at=NOW - 500)
    review(tmp_path)
    latest(tmp_path, NOW - 100)
    assert gaps(tmp_path) == ["the last test run has not finished"]
    recorded(tmp_path, NOW - 50, NOW - 40)  # in the foreground: the pointer still names the killed one
    assert gaps(tmp_path) == []
    for text in ("{", "[]", '{"id": "../../x", "started": 1}', '{"id": 7}', "[" * 100_000):
        latest(tmp_path, NOW - 10, text=text)
        assert gaps(tmp_path) == []


@pytest.mark.parametrize("red_end, hidden", [(-10, True), (-50, True), (-150, False)])
def test_a_red_full_run_that_ended_after_the_newest_started_is_a_gap(tmp_path, red_end, hidden):
    code(tmp_path, at=NOW - 500)
    review(tmp_path)
    ident = run_id(NOW - 200)
    rec(tmp_path, NOW + red_end, f".superlite/tests/runs/{ident}.json", mode="full", run_id=ident, failed=1,
        failures=["t.py::test_a: boom"])
    green = run_id(NOW - 100)  # ran from NOW - 80 to NOW - 20
    rec(tmp_path, NOW - 20, f".superlite/tests/runs/{green}.json", run_id=green, seconds=60)
    assert bool(gaps(tmp_path)) is hidden
    assert bool(proof.red_since(str(tmp_path), None, NOW - 300)) is hidden
