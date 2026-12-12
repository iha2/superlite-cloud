"""PR #10 round 4 (F-R4S-1): source leftovers after commit 3685173."""
import json
import os
import re
import subprocess

import pytest

from test_worker import env, git, submit  # noqa: F401
from test_worker_files import cache_of, gated, penv  # noqa: F401

from slcloud import filestore, metrics, migrate, names, repocache, repos, worker
from slcloud.drivers.base import usage_of
from slcloud.drivers.claude import ClaudeDriver
from slcloud.store import Store

SRC = os.path.join(os.path.dirname(__file__), "..", "..", "src", "slcloud")


def _feed(d, msgs):
    for m in msgs:
        d.observe(json.dumps(m))
    return usage_of(d)


def _result(cost, inp, out):
    return {"type": "result", "result": "ok", "total_cost_usd": cost,
            "usage": {"input_tokens": inp, "output_tokens": out}}


# Item 2: Claude's total_cost_usd is the process's running total; usage tokens are per turn.

def test_claude_cost_is_latest_total_tokens_are_summed():
    u = _feed(ClaudeDriver(None), [{"type": "system", "subtype": "init", "model": "m"},
                                   _result(0.04, 1500, 300), _result(0.06, 500, 150)])
    assert u == {"model": "m", "input_tokens": 2000, "output_tokens": 450, "cost_usd": 0.06}


def test_claude_resume_does_not_count_restored_cost():
    d = ClaudeDriver(None, session="s_abc")
    d.resume_cost = 0.06  # the earlier attempt's process ended at this running total
    u = _feed(d, [_result(0.08, 100, 10), _result(0.11, 100, 10)])
    assert u["cost_usd"] == pytest.approx(0.05) and u["input_tokens"] == 200
    assert d.process_cost == 0.11


def test_claude_resume_that_restored_nothing_keeps_its_cost():
    d = ClaudeDriver(None, session="s_abc")
    d.resume_cost = 0.06
    assert _feed(d, [_result(0.02, 100, 10)])["cost_usd"] == 0.02


def test_fresh_claude_process_ignores_resume_cost():
    d = ClaudeDriver(None)
    d.resume_cost = 0.06
    assert _feed(d, [{"type": "assistant", "session_id": "s1", "message": {"content": []}},
                     _result(0.07, 1, 1)])["cost_usd"] == 0.07


def test_worker_carries_process_cost_to_the_resumed_attempt(env):
    task = submit(env, "anything")
    d = ClaudeDriver(None)
    _feed(d, [_result(0.06, 10, 1)])
    worker._record_metrics(task, env.deps, "waiting", {"driver": d})
    assert worker._resume_cost(env.deps, task) == 0.06
    assert metrics._prior_usage(env.store, task.id)[-1]["cost_usd"] == 0.06


# Item 3: every {ref:path}/<suffix> route word is a reserved run name.

def _suffixes():
    out = set()
    for root, _, fnames in os.walk(SRC):
        for f in fnames:
            if f.endswith(".py"):
                with open(os.path.join(root, f)) as fh:
                    out |= set(re.findall(r'\{ref:path\}/([a-z_]+)', fh.read()))
    return out


def test_route_suffixes_are_reserved():
    found = _suffixes()
    assert {"events", "attach"} <= found
    assert found <= names.RESERVED
    for word in found:
        with pytest.raises(ValueError, match="reserved"):
            names.check_name(word)


# Item 4: push restricted to https/ssh; the repo is re-checked on every attempt.

def test_push_restricts_protocols(tmp_path, monkeypatch):
    seen = []

    def fake(args, cwd=None, check=True, *, protocols=None):
        seen.append((args, protocols))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(repocache, "_git", fake)
    assert repocache.RepoCache(str(tmp_path / "c.git"), "https://h/x").push("refs/x", "b")
    assert [p for a, p in seen if "push" in a] == ["https:ssh"]


def _unlist(env):
    repos.remove_repo(env.store, "w1", env.remote)


def _break(env, task):
    env.store.exec("UPDATE tasks SET repo=? WHERE id=?", ("/not/a/url", task.id))


def test_unlisted_repo_still_runs(env):
    """The repo list is not an allow-list: a run on a repo removed from it carries on."""
    task = submit(env, "anything")
    _unlist(env)
    r = worker.run_task(task, env.deps)
    assert r.status == "done", r.error


def test_invalid_repo_fails(env):
    task = submit(env, "anything")
    env.store.exec("UPDATE tasks SET repo=? WHERE id=?", (env.origin, task.id))
    r = worker.run_task(env.eng._load(task.id), env.deps)
    assert r.status == "failed" and "not valid" in r.error
    assert not os.path.isdir(cache_of(env, env.eng._load(task.id)).path)


def test_resume_rechecks_repo(penv):
    task = gated(penv)
    _break(penv, task)
    penv.eng.respond("w1", task.id, "approve")
    r = worker.run_task(penv.eng.claim(), penv.deps)
    assert r.status == "failed" and "not valid" in r.error


def test_publish_rechecks_repo(penv):
    task = gated(penv)
    _unlist(penv)  # off the list is fine: it still publishes
    _break(penv, task)
    filestore.request_publish(penv.store, task.id)
    worker.publish_pending(penv.deps)
    assert filestore.get(penv.store, task.id)["state"] == "gated"
    assert any(e["kind"] == "notice" and "not valid" in e["data"]["text"]
               for e in penv.eng.events(task.id))
    out = subprocess.run(["git", "-C", penv.origin, "for-each-ref", "refs/heads/superlite"],
                         capture_output=True, text=True).stdout
    assert out == ""


# Item 5: one repo, one canonical form: live names, cache and stored rows.

def test_live_names_compare_canonical_forms(env):
    env.store.exec("INSERT INTO tasks(id,workspace,repo,prompt,agent,base,status,created,updated,owner,name)"
                   " VALUES('t_old','w1',?,'p','claude','main','running','x','x',?,'login_fix')",
                   (env.remote + ".git", env.chris))
    t = env.eng.submit("w1", env.remote, "fix login", "claude", "main", owner=env.chris, name="login_fix")
    assert t.name != "login_fix"
    assert "login_fix" in env.eng.live_names(t.id)
    assert t.name in env.eng.live_names("t_old")


def test_cache_for_keys_canonical_form(tmp_path):
    a = repocache.cache_for(str(tmp_path), "w1", "https://github.com/acme/web.git")
    b = repocache.cache_for(str(tmp_path), "w1", "https://github.com/acme/web/")
    c = repocache.cache_for(str(tmp_path), "w1", "https://github.com/acme/web")
    assert a.path == b.path == c.path and a.repo == "https://github.com/acme/web"
    assert repocache.cache_for(str(tmp_path), "w1", "/local/x").repo == "/local/x"


def test_migration_canonicalises_task_repos_and_moves_cache(tmp_path):
    path = tmp_path / "slcloud.db"
    st = Store(str(path))
    raw, bad = "https://github.com/acme/web.git", "/not/a/url"
    for tid, repo in (("t1", raw), ("t2", bad), ("t3", "https://github.com/acme/web")):
        st.exec("INSERT INTO tasks(id,workspace,repo,status,owner,name) VALUES(?,?,?,'done','m','n')",
                (tid, "w1", repo))
    old = repocache.cache_path(str(tmp_path), "w1", raw)
    os.makedirs(os.path.dirname(old))
    git("init", "-q", "--bare", old)
    st.exec("DELETE FROM meta WHERE k='backfill.repo_canonical'")
    version = st.query("SELECT v FROM meta WHERE k='version'")[0]["v"]
    assert "backfill.repo_canonical" in migrate.apply(st, str(tmp_path), version)
    rows = {r["id"]: r["repo"] for r in st.query("SELECT id, repo FROM tasks")}
    assert rows == {"t1": "https://github.com/acme/web", "t2": bad, "t3": "https://github.com/acme/web"}
    new = repocache.cache_for(str(tmp_path), "w1", rows["t1"]).path
    assert os.path.isdir(os.path.join(new, "objects")) and not os.path.exists(old)
    assert migrate.apply(st, str(tmp_path), version) == []
