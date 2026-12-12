"""F-R8-1: removing a member frees their address, but their queued/waiting runs keep crediting them."""
from types import SimpleNamespace

import pytest

from slcloud import auth, members, migrate, worker
from slcloud.errors import Rejected
from slcloud.store import Store


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    ws = auth.create_workspace(store, "acme")
    ada = members.create_member(store, ws, "ada", "ada@example.com", "admin")
    bob = members.create_member(store, ws, "bob", "bob@example.com", "member")
    deps = SimpleNamespace(engine=SimpleNamespace(store=store))
    return SimpleNamespace(store=store, ws=ws, ada=ada, bob=bob, deps=deps)


def _run(env, tid, starter, status="waiting"):
    env.store.exec("INSERT INTO tasks(id,workspace,status,owner,started_by,name) VALUES(?,?,?,?,?,?)",
                   (tid, env.ws, status, starter, starter, tid))
    return SimpleNamespace(id=tid)


def test_removed_starter_keeps_credit_and_address_is_reusable(env):
    waiting, queued = _run(env, "t_w", env.bob), _run(env, "t_q", env.bob, "queued")
    members.remove(env.store, env.bob, env.ada)
    row = env.store.query("SELECT owner, started_by FROM tasks WHERE id='t_w'")[0]
    assert (row["owner"], row["started_by"]) == (env.ada, env.bob)
    for t in (waiting, queued):
        e = worker.starter_env(env.deps, t)
        assert e["GIT_AUTHOR_NAME"] == "bob" and e["GIT_AUTHOR_EMAIL"] == "bob@example.com", e
        assert e["SL_STARTER"] == "bob bob@example.com"
    # the address is free for a new member, and that does not change the old run's credit
    new = members.create_member(env.store, env.ws, "bob2", "bob@example.com", "member")
    assert members.member_by_email(env.store, "bob@example.com")["id"] == new
    assert worker.starter_env(env.deps, waiting)["GIT_AUTHOR_NAME"] == "bob"


def test_starter_who_never_had_email_still_fails(env):
    carl = members.create_member(env.store, env.ws, "carl", None, "member")
    t = _run(env, "t_c", carl)
    with pytest.raises(Rejected, match="has no email"):
        worker.starter_env(env.deps, t)
    members.remove(env.store, carl, env.ada)
    with pytest.raises(Rejected, match="has no email"):
        worker.starter_env(env.deps, t)


def test_migration_adds_removed_email(tmp_path):
    st = Store(str(tmp_path / "s.db"), migrate=False)
    assert "members.removed_email" in migrate.apply(st, str(tmp_path), "0.2.0")
    assert migrate.has_column(st, "members", "removed_email")
    assert migrate.apply(st, str(tmp_path), "0.2.0") == []
