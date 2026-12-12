"""Run access levels and shares: the get_run gate, share/unshare, give and started_by."""
import threading

import pytest

from slcloud import members as real_members
from slcloud import repos, runs
from slcloud.auth import Principal
from slcloud.engine import Engine, PUBLIC
from slcloud.errors import NotFound
from slcloud.store import Store

REPO = "https://github.com/acme/app"


def _ensure_schema(st):
    """Until the T1 migration lands, create the new table and column here."""
    st._db.execute("CREATE TABLE IF NOT EXISTS run_shares(task TEXT NOT NULL, member TEXT NOT NULL, "
                   "level TEXT NOT NULL CHECK(level IN ('view','edit')), at TEXT, PRIMARY KEY(task, member))")
    try:
        st._db.execute("ALTER TABLE tasks ADD COLUMN started_by TEXT")
    except Exception:
        pass
    st._db.commit()


@pytest.fixture
def env(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    _ensure_schema(st)
    eng = Engine(st)
    ids = {h: real_members.create_member(st, "w_ab12", h, f"{h}@example.com", "admin" if h == "root" else "member")
           for h in ("chris", "pat", "root", "sam")}
    ids["other"] = real_members.create_member(st, "w_zz", "other", "other@example.com", "member")
    repos.add_repo(st, "w_ab12", REPO, ids["chris"])
    who = {h: Principal("w_ab12", "admin" if h == "root" else "member", ids[h], h)
           for h in ("chris", "pat", "root", "sam")}
    who["other"] = Principal("w_zz", "member", ids["other"], "other")
    who["otheradmin"] = Principal("w_zz", "admin", ids["other"], "other")
    run = eng.submit("w_ab12", REPO, "Fix the login redirect", "claude", "main", owner=ids["chris"])
    return st, eng, ids, who, run


def _ok(st, p, ref, need):
    try:
        runs.get_run(st, p, ref, need=need)
        return True
    except NotFound:
        return False


def test_levels_matrix(env):
    st, eng, ids, who, run = env
    ref = "chris/login_fix"
    runs.share(st, who["chris"], ref, "pat", "edit")
    runs.share(st, who["chris"], ref, "sam", "view")
    expect = {
        "chris": (True, True, True), "root": (True, True, True),
        "pat": (True, True, False), "sam": (True, False, False),
    }
    for h, row in expect.items():
        for need, want in zip(("view", "edit", "owner"), row):
            assert _ok(st, who[h], ref, need) is want, (h, need)
    assert runs.access(st, who["chris"], run) == "owner"
    assert runs.access(st, who["root"], run) == "owner"
    assert runs.access(st, who["pat"], run) == "edit"
    assert runs.access(st, who["sam"], run) == "view"
    for p in (who["other"], who["otheradmin"]):
        assert runs.access(st, p, run) == "none"
        for need in ("view", "edit", "owner"):
            assert not _ok(st, p, run.id, need)
    st.exec("DELETE FROM run_shares")
    for need in ("view", "edit", "owner"):
        assert not _ok(st, who["pat"], ref, need)
    assert runs.access(st, who["pat"], run) == "none"


def test_default_need_owner(env):
    st, eng, ids, who, run = env
    runs.share(st, who["chris"], "login_fix", "pat", "edit")
    assert runs.get_run(st, who["chris"], "login_fix").id == run.id
    assert runs.get_run(st, who["root"], run.id).id == run.id
    with pytest.raises(NotFound):
        runs.get_run(st, who["pat"], "chris/login_fix")
    with pytest.raises(NotFound):
        runs.get_run(st, who["pat"], run.id)


def test_share_owner_only(env):
    st, eng, ids, who, run = env
    runs.share(st, who["chris"], "login_fix", "pat", "edit")
    with pytest.raises(NotFound):
        runs.share(st, who["pat"], "chris/login_fix", "sam", "view")
    with pytest.raises(NotFound):
        runs.unshare(st, who["pat"], "chris/login_fix", "pat")
    assert runs.shares_of(st, run.id) == [{"handle": "pat", "level": "edit"}]
    assert runs.share(st, who["root"], run.id, "sam", "view") == {"handle": "sam", "level": "view"}


def test_share_other_workspace_404(env):
    st, eng, ids, who, run = env
    with pytest.raises(NotFound):
        runs.share(st, who["otheradmin"], run.id, "other", "view")
    with pytest.raises(NotFound):
        runs.share(st, who["otheradmin"], "chris/login_fix", "other", "view")
    # a member of another workspace cannot be a share target
    with pytest.raises(runs.NoSuchMember):
        runs.share(st, who["chris"], "login_fix", "other", "view")
    assert runs.shares_of(st, run.id) == []


def test_share_upsert_unshare_and_validation(env):
    st, eng, ids, who, run = env
    assert runs.share(st, who["chris"], "login_fix", "pat", "view") == {"handle": "pat", "level": "view"}
    assert runs.share(st, who["chris"], "login_fix", "pat", "edit") == {"handle": "pat", "level": "edit"}
    assert runs.shares_of(st, run.id) == [{"handle": "pat", "level": "edit"}]
    for bad in ("owner", "admin", "", None):
        with pytest.raises(ValueError):
            runs.share(st, who["chris"], "login_fix", "pat", bad)
    with pytest.raises(runs.NoSuchMember):
        runs.share(st, who["chris"], "login_fix", "ghost", "view")
    with pytest.raises(ValueError):
        runs.share(st, who["chris"], "login_fix", "chris", "view")
    with pytest.raises(ValueError):
        runs.get_run(st, who["chris"], "login_fix", need="bogus")
    runs.unshare(st, who["chris"], "login_fix", "pat")
    assert runs.shares_of(st, run.id) == []
    runs.unshare(st, who["chris"], "login_fix", "pat")  # idempotent


def test_give_clears_shares_keeps_starter(env):
    st, eng, ids, who, run = env
    runs.share(st, who["chris"], "login_fix", "pat", "edit")
    runs.share(st, who["chris"], "login_fix", "sam", "view")
    t = runs.give(st, eng, who["chris"], "login_fix", "sam@example.com")
    assert t.owner == ids["sam"]
    assert t.started_by == ids["chris"]
    assert runs.shares_of(st, run.id) == []
    assert runs.access(st, who["pat"], t) == "none"
    assert runs.access(st, who["chris"], t) == "none"


def test_share_authorization_is_atomic_with_give(env, monkeypatch):
    st, eng, ids, who, run = env
    authorized = threading.Event()
    resume = threading.Event()
    transfer_done = threading.Event()
    errors = []
    real_get_run = runs.get_run

    def pause_after_authorization(*args, **kwargs):
        task = real_get_run(*args, **kwargs)
        if threading.current_thread().name == "share-race":
            authorized.set()
            if not resume.wait(2):
                raise TimeoutError("share race was not released")
        return task

    monkeypatch.setattr(runs, "get_run", pause_after_authorization)

    def do_share():
        try:
            runs.share(st, who["chris"], run.id, "pat", "view")
        except Exception as exc:
            errors.append(exc)

    def do_give():
        try:
            runs.give(st, eng, who["chris"], run.id, "sam@example.com")
        except Exception as exc:
            errors.append(exc)
        finally:
            transfer_done.set()

    sharing = threading.Thread(target=do_share, name="share-race")
    sharing.start()
    assert authorized.wait(2)
    transfer = threading.Thread(target=do_give)
    transfer.start()
    blocked = not transfer_done.wait(0.1)
    resume.set()
    sharing.join(2)
    transfer.join(2)

    assert blocked
    assert not sharing.is_alive() and not transfer.is_alive()
    assert errors == []
    assert runs.shares_of(st, run.id) == []


def test_unshare_authorization_is_atomic_with_give(env, monkeypatch):
    st, eng, ids, who, run = env
    runs.share(st, who["chris"], run.id, "pat", "view")
    authorized = threading.Event()
    resume = threading.Event()
    transfer_done = threading.Event()
    errors = []
    real_get_run = runs.get_run

    def pause_after_authorization(*args, **kwargs):
        task = real_get_run(*args, **kwargs)
        if threading.current_thread().name == "unshare-race":
            authorized.set()
            if not resume.wait(2):
                raise TimeoutError("unshare race was not released")
        return task

    monkeypatch.setattr(runs, "get_run", pause_after_authorization)

    def do_unshare():
        try:
            runs.unshare(st, who["chris"], run.id, "pat")
        except Exception as exc:
            errors.append(exc)

    def do_give_and_reshare():
        try:
            runs.give(st, eng, who["chris"], run.id, "sam@example.com")
            runs.share(st, who["sam"], run.id, "pat", "view")
        except Exception as exc:
            errors.append(exc)
        finally:
            transfer_done.set()

    unsharing = threading.Thread(target=do_unshare, name="unshare-race")
    unsharing.start()
    assert authorized.wait(2)
    transfer = threading.Thread(target=do_give_and_reshare)
    transfer.start()
    blocked = not transfer_done.wait(0.1)
    resume.set()
    unsharing.join(2)
    transfer.join(2)

    assert blocked
    assert not unsharing.is_alive() and not transfer.is_alive()
    assert errors == []
    assert runs.shares_of(st, run.id) == [{"handle": "pat", "level": "view"}]


def test_submit_sets_started_by(env):
    st, eng, ids, who, run = env
    assert run.started_by == ids["chris"]
    t2 = eng.submit("w_ab12", REPO, "Another thing", "claude", "main", owner=ids["pat"])
    assert t2.started_by == ids["pat"]
    assert "started_by" not in PUBLIC and "started_by" not in t2.public()
