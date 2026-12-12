"""Run credit in git, key precedence and run metrics, on the worker's real fake-agent setup."""
import os
import subprocess
import sys
import types

import pytest
from test_worker import branches, env, submit  # noqa: F401 - the worker test setup (fixture `env`)

from slcloud import gitops, worker
from slcloud.errors import Rejected


@pytest.fixture
def keys_fake(monkeypatch):
    """keys.resolve_key as T12 produces it; the real module when SUPERLITE_REAL=1."""
    if os.environ.get("SUPERLITE_REAL"):
        return None
    calls = []
    mod = types.ModuleType("slcloud.keys")
    mod.resolve_key = lambda store, vault, ws, provider: (calls.append((ws, provider)) or
                                                          {"anthropic": "sk-ant-test-a1B2"}.get(provider))
    monkeypatch.setitem(sys.modules, "slcloud.keys", mod)
    monkeypatch.setattr("slcloud.keys", mod, raising=False)
    mod.calls = calls
    return mod


@pytest.fixture
def recorded(monkeypatch):
    rows = []
    from slcloud import metrics
    monkeypatch.setattr(metrics, "record_run", lambda store, tid, usage, *more: rows.append((tid, usage)) or {})
    return rows


def log(origin, branch):
    return subprocess.run(["git", "-C", origin, "log", "-1", "--format=%an|%ae|%cn|%ce|%B", branch],
                          capture_output=True, text=True, check=True).stdout


def test_author_is_starter(env, keys_fake):
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "done", r.error
    out = log(env.origin, r.result["branch"])
    assert out.startswith("chris|chris@example.com|superlite|superlite@localhost|")
    assert out.strip().endswith("Started-by: chris chris@example.com")


def test_no_email_refused(env, keys_fake, recorded, monkeypatch):
    env.store.exec("UPDATE members SET email=NULL WHERE id=?", (env.chris,))
    cloned = []
    monkeypatch.setattr(worker.repocache, "cache_for", lambda *a: cloned.append(a) or pytest.fail("cloned"))
    t = submit(env, "Fix the login redirect")
    r = worker.run_task(t, env.deps)
    assert r.status == "failed" and "email" in r.error and not cloned
    assert "superlite@localhost" not in r.error
    assert len(recorded) == 1


def test_key_precedence(env, keys_fake):
    if keys_fake is None:
        pytest.skip("real keys")
    t = submit(env, "Fix the login redirect")
    assert worker.run_task(t, env.deps).status == "done"
    assert keys_fake.calls == [("w1", "anthropic")]
    keys_fake.resolve_key = lambda *a: None
    t2 = submit(env, "Dark mode for settings page")
    r = worker.run_task(t2, env.deps)
    assert r.status == "failed" and r.error == "no key for anthropic"


def test_metrics_on_every_end(env, keys_fake, recorded):
    done = worker.run_task(submit(env, "Fix the login redirect"), env.deps)
    assert done.status == "done" and [r[0] for r in recorded] == [done.id]
    t = submit(env, "plan the thing")
    assert worker.run_task(t, env.deps).status == "waiting"
    assert len(recorded) == 1  # waiting is not an end
    c = submit(env, "Dark mode for settings page")
    env.eng.cancel("w1", c.id)
    assert worker.run_task(c, env.deps).status == "cancelled"
    assert [r[0] for r in recorded].count(c.id) == 1
    bad = submit(env, "x")
    env.store.exec("UPDATE members SET email=NULL WHERE id=?", (env.chris,))
    assert worker.run_task(bad, env.deps).status == "failed"
    assert [r[0] for r in recorded].count(bad.id) == 1


@pytest.mark.parametrize("name,email", [("a\nb", "x@y.z"), ("ok", "x@y.z\nGIT_X"),
                                        ("a\rb", "x@y.z"), ("ok", "x@y.z\rGIT_X"),
                                        ("ok", ""), ("a\x00", "x@y.z"), ("ok", "x@y.z\x00")])
def test_env_injection(name, email):
    with pytest.raises(Rejected):
        gitops.author_env(name, email)
    assert gitops.author_env("chris", "chris@example.com") == {
        "GIT_AUTHOR_NAME": "chris", "GIT_AUTHOR_EMAIL": "chris@example.com"}


@pytest.mark.parametrize("name,email", [("a=b", "x@y.z"), ("ok", "x=1@y.z")])
def test_env_values_allow_equals(name, email):
    assert gitops.author_env(name, email) == {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email}
