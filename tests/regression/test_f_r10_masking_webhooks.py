import socket
from types import SimpleNamespace

import pytest

from slcloud import members, migrate, repos, runviews, webhooks
from slcloud.auth import Principal
from slcloud.engine import Engine
from slcloud.store import Store

WS = "w_ab12"
CRED = "https://TOKEN123@github.com/acme/app"
MASKED = "https://***@github.com/acme/app"
SSH = "git@github.com:acme/app"


@pytest.fixture
def env(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    migrate.apply(st, str(tmp_path), "t")
    st.exec("INSERT INTO workspaces(id,name,created) VALUES(?,?,?)", (WS, "test", "now"))
    ids = {h: members.create_member(st, WS, h, f"{h}@example.com", "member") for h in ("chris", "pat")}
    return st, Engine(st), ids, {h: Principal(WS, "member", ids[h], h) for h in ids}


def _task(st, eng, owner, repo, name):
    t = eng.submit(WS, "https://github.com/acme/app", "p", "claude", "main", owner=owner, name=name)
    st.exec("UPDATE tasks SET repo=? WHERE id=?", (repo, t.id))  # raw stored value, as the migration leaves it
    return t


def test_display_url():
    assert repos.display_url(CRED) == MASKED
    assert repos.display_url("https://user:tok@host.io/a/b") == "https://***@host.io/a/b"
    assert repos.display_url("http://tok@host.io/a") == "http://***@host.io/a"
    assert repos.display_url(SSH) == SSH
    assert repos.display_url("ssh://git@host.io/a") == "ssh://git@host.io/a"
    assert repos.display_url("https://github.com/a/b") == "https://github.com/a/b"


def test_masked_in_team_list_view_run_and_list_repos(env):
    st, eng, ids, who = env
    t = _task(st, eng, ids["chris"], CRED, "r1")
    _task(st, eng, ids["chris"], SSH, "r2")
    team = runviews.team_runs(st, who["pat"], "team")
    assert {r["repo"] for r in team} == {MASKED, SSH}
    assert "TOKEN123" not in str(team)
    assert runviews.view_run(st, who["pat"], "chris/r1")["repo"] == MASKED  # access none
    assert runviews.view_run(st, who["chris"], "chris/r1")["repo"] == MASKED
    from slcloud.engine import Task
    assert Task.from_row(st.query("SELECT * FROM tasks WHERE id=?", (t.id,))[0]).public()["repo"] == MASKED
    urls = {r["url"] for r in repos.list_repos(st, WS)}
    assert {MASKED, SSH} <= urls and not any("TOKEN123" in u for u in urls)
    assert st.query("SELECT repo FROM tasks WHERE id=?", (t.id,))[0]["repo"] == CRED  # stored value unchanged


def test_webhook_delivery_total_time_capped(env, monkeypatch):
    st, _, _, _ = env
    st.exec("INSERT INTO webhooks(id,workspace,url,secret) VALUES(?,?,?,?)", ("h1", WS, "https://hooks.example.com/x", "s"))
    clock = {"t": 1000.0}
    monkeypatch.setattr(webhooks.time, "monotonic", lambda: clock["t"])
    seen = []

    def post(url, **kw):
        seen.append(kw["timeout"])
        clock["t"] += kw["timeout"]  # a dead host: every attempt uses its whole timeout
        raise OSError("timed out")

    def resolve(host, port, proto=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (f"93.184.216.{i}", port)) for i in range(1, 5)]

    task = SimpleNamespace(workspace=WS, status="done", public=lambda: {"id": "t"})
    webhooks.Notifier(st, post=post, resolve=resolve)(task)
    assert len(seen) == 1 and seen[0] <= 10  # first attempt spends the whole budget; no more attempts
    assert clock["t"] - 1000.0 <= 10
    assert st.query("SELECT last_status FROM webhooks")[0]["last_status"] is None
