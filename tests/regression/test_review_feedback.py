"""Regressions for analytics exports, operator run counts, and resumed Codex usage."""
import asyncio
import csv
import io
from datetime import datetime, timedelta, timezone

from slcloud import analytics, auth, migrate
from slcloud.auth import Principal
from slcloud.drivers.base import usage_of
from slcloud.drivers.codex import CodexDriver
from slcloud.store import Store
from slcloud.webapi import operator_routes


def test_raw_analytics_csv_default_is_unlimited_and_explicit_limit_is_honored(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "analytics.db"))
    migrate.apply(store, str(tmp_path), "test")
    store.exec("INSERT INTO members(id,workspace,handle,email,role) VALUES('m1','w1','one','one@example.com','admin')")
    for i in range(4):
        store.exec(
            "INSERT INTO run_metrics(task,workspace,started_by,outcome,created,ended) VALUES(?, 'w1','m1','done',?,?)",
            (f"t{i}", f"2026-12-0{i + 1}", f"2026-12-0{i + 1}"))
    who = Principal("w1", "admin", "m1", "one")
    monkeypatch.setattr(analytics, "MAX_LIMIT", 2)

    csv_result = analytics.query(store, who, None, None, None, fmt="csv")
    rows = list(csv.DictReader(io.StringIO(csv_result)))
    assert [row["run_id"] for row in rows] == ["t0", "t1", "t2", "t3"]
    limited = analytics.query(store, who, None, None, None, fmt="csv", limit=1)
    assert [row["run_id"] for row in csv.DictReader(io.StringIO(limited))] == ["t0"]
    limited = analytics.query(store, who, None, None, None, fmt="csv", limit=3)
    assert [row["run_id"] for row in csv.DictReader(io.StringIO(limited))] == ["t0", "t1", "t2"]
    assert len(analytics.query(store, who, None, None, None, limit=1)["rows"]) == 1


def test_operator_workspace_runs_30d_uses_created_window(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "operator.db"))
    migrate.apply(store, str(tmp_path), "test")
    workspace = auth.create_workspace(store, "recent")
    now = datetime.now(timezone.utc)
    rows = (
        ("recent", (now - timedelta(days=29)).isoformat()),
        ("old", (now - timedelta(days=31)).isoformat()),
        ("future", (now + timedelta(days=1)).isoformat()),
    )
    for task, created in rows:
        store.exec("INSERT INTO tasks(id,workspace,status,created,owner,name) VALUES(?,?,'done',?,'m1',?)",
                   (task, workspace, created, task))
    monkeypatch.setattr(operator_routes, "need_operator", lambda request: None)
    monkeypatch.setattr(operator_routes, "deps_of", lambda request: {"store": store})

    result = asyncio.run(operator_routes.workspaces(object()))
    assert result[0]["runs_30d"] == 1


def _codex_breakdown(total_input, total_output):
    return {"totalTokens": total_input + total_output, "inputTokens": total_input, "cachedInputTokens": 0,
            "cacheWriteInputTokens": 0, "outputTokens": total_output, "reasoningOutputTokens": 0}


def _codex_turn_started(turn_id):
    return {"method": "turn/started", "params": {"threadId": "thread-1", "turn": {
        "id": turn_id, "status": "inProgress", "items": [], "error": None}}}


def _codex_usage(turn_id, total_input, total_output, last_input, last_output):
    return {"method": "thread/tokenUsage/updated", "params": {
        "threadId": "thread-1", "turnId": turn_id, "tokenUsage": {
            "total": _codex_breakdown(total_input, total_output),
            "last": _codex_breakdown(last_input, last_output), "modelContextWindow": None}}}


def test_codex_resume_usage_uses_last_per_active_turn_and_deduplicates_updates():
    driver = CodexDriver(None, session="thread-1")
    driver._note_usage(_codex_usage("old-turn", 1_000, 100, 800, 80))
    driver._note_usage(_codex_turn_started("turn-2"))
    driver._note_usage(_codex_usage("turn-2", 1_250, 140, 250, 40))
    driver._note_usage(_codex_usage("turn-2", 1_300, 160, 50, 20))
    driver._note_usage(_codex_usage("turn-2", 1_250, 140, 250, 40))
    driver._note_usage(_codex_usage("old-turn", 1_000, 100, 800, 80))
    driver._note_usage(_codex_turn_started("turn-3"))
    driver._note_usage(_codex_usage("turn-3", 1_400, 180, 100, 20))

    assert usage_of(driver) == {
        "model": None, "input_tokens": 400, "output_tokens": 80, "cost_usd": None}


def test_codex_resume_ignores_prior_cumulative_total_without_replay():
    driver = CodexDriver(None, session="thread-1")
    driver._note_usage(_codex_turn_started("current"))
    driver._note_usage(_codex_usage("current", 1_250, 140, 250, 40))

    assert usage_of(driver) == {
        "model": None, "input_tokens": 250, "output_tokens": 40, "cost_usd": None}
