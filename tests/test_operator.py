import pytest

from slcloud import auth, errors, members, operator
from slcloud.errors import Forbidden, NotFound
from slcloud.store import Store


def _enrolled(st, mid):
    """A member who finished sign-up (has a password): only they can be granted operator."""
    st.exec("UPDATE members SET password='scrypt$x' WHERE id=?", (mid,))
    return mid


@pytest.fixture
def env(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    ws = auth.create_workspace(st, "demo")
    op = members.create_member(st, ws, "boss", "b@x.io", "admin")
    m2 = _enrolled(st, members.create_member(st, ws, "pat", "p@x.io", "member"))
    operator.bootstrap(st, op)
    return st, ws, op, m2


def test_bootstrap(env):
    st, ws, op, m2 = env
    assert operator.is_operator(st, op) and not operator.is_operator(st, m2)
    assert operator.bootstrap(st, m2) is False  # only the first


def test_bootstrap_by_init_workspace(tmp_path):
    from slcloud import app
    from slcloud.config import Settings
    s = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"), master_key="k" * 44)
    app.init_workspace(s, "demo")
    st = Store(s.db_path)
    mid = st.query("SELECT id FROM members")[0]["id"]
    assert operator.is_operator(st, mid)


def test_grant_revoke(env):
    st, ws, op, m2 = env
    with pytest.raises(Forbidden):
        operator.grant(st, m2, m2)
    operator.grant(st, m2, op)
    assert operator.is_operator(st, m2)
    operator.revoke(st, op, m2)
    assert not operator.is_operator(st, op)
    with pytest.raises(errors.Conflict):  # the last one
        operator.revoke(st, m2, m2)
    with pytest.raises(Forbidden):
        operator.revoke(st, m2, op)
    actions = [r["action"] for r in st.query("SELECT action FROM audit ORDER BY id")]
    assert "operator.grant" in actions and "operator.revoke" in actions


def _second_operator(st, by):
    """An operator in another workspace: the one who may delete `demo` (nobody deletes their own)."""
    other = auth.create_workspace(st, "spare")
    sam = _enrolled(st, members.create_member(st, other, "sam", "s@x.io", "admin"))
    operator.grant(st, sam, by)
    return sam


def test_delete_own_workspace_409(env):
    st, ws, op, m2 = env
    with pytest.raises(errors.Conflict, match="You can't delete your own workspace"):
        operator.delete_workspace(st, ws, op)
    sam = _second_operator(st, op)
    with pytest.raises(errors.Conflict, match="You can't delete your own workspace"):
        operator.delete_workspace(st, ws, op)  # still refused with another operator around
    assert st.query("SELECT deleted_at FROM workspaces WHERE name='demo'")[0]["deleted_at"] is None
    operator.delete_workspace(st, ws, sam)


def test_delete_undo_purge_state(env):
    st, ws, op, m2 = env
    with pytest.raises(Forbidden):
        operator.delete_workspace(st, ws, m2)
    with pytest.raises(NotFound):
        operator.delete_workspace(st, "w_nope", op)
    sam = _second_operator(st, op)
    out = operator.delete_workspace(st, ws, sam)
    assert out["name"] == "demo" and out["purge_at"] > out["deleted_at"]
    with pytest.raises(errors.Conflict):
        operator.delete_workspace(st, ws, sam)
    assert [w for w in operator.list_workspaces(st) if w["name"] == "demo"][0]["deleted_at"] == out["deleted_at"]
    assert operator.undo_delete(st, ws, op)["deleted_at"] is None
    assert [w for w in operator.list_workspaces(st) if w["name"] == "demo"] == [
        {"id": ws, "name": "demo", "members": 2, "runs": 0, "deleted_at": None, "purge_at": None}]
    with pytest.raises(errors.Conflict):
        operator.undo_delete(st, ws, op)
    operator.delete_workspace(st, ws, sam)
    st.exec("UPDATE workspaces SET purge_at='2020-01-01T00:00:00Z'")
    with pytest.raises(errors.Conflict):
        operator.undo_delete(st, ws, op)


def test_purge_keeps_metrics(env):
    st, ws, op, m2 = env
    other = auth.create_workspace(st, "keep")
    st.exec("INSERT INTO tasks(id,workspace,status,owner,name) VALUES('t1',?,'done',?,'x')", (ws, m2))
    st.exec("INSERT INTO events(task,kind,data) VALUES('t1','status','{}')")
    st.exec("INSERT INTO run_metrics(task,workspace,started_by,owner,repo,cost_usd) VALUES('t1',?,?,?,'https://x.io/a',1.5)",
            (ws, m2, m2))
    st.exec("INSERT INTO tasks(id,workspace,status,owner,name) VALUES('t2',?,'done','mx','y')", (other,))
    assert operator.purge_due(st, "9999-01-01T00:00:00Z") == []  # not deleted
    sam = _enrolled(st, members.create_member(st, other, "sam", "s@x.io", "admin"))
    operator.grant(st, sam, op)
    d = operator.delete_workspace(st, ws, sam)
    assert operator.purge_due(st, "2000-01-01T00:00:00Z") == []
    assert operator.purge_due(st, d["purge_at"]) == ["demo"]
    assert st.query("SELECT * FROM tasks WHERE workspace=?", (ws,)) == []
    assert st.query("SELECT * FROM members WHERE workspace=?", (ws,)) == []
    assert st.query("SELECT * FROM events") == []
    assert st.query("SELECT * FROM workspaces WHERE name='demo'") == []
    assert len(st.query("SELECT * FROM tasks")) == 1  # the other workspace is untouched
    (m,) = st.query("SELECT * FROM run_metrics")
    assert m["cost_usd"] == 1.5 and m["owner"] is None and m["started_by"] is None and m["workspace"] != ws
    assert st.query("SELECT 1 FROM audit WHERE action='workspace.purge'")


def test_purge_deletes_git_credentials(env):
    st, ws, op, m2 = env
    other = auth.create_workspace(st, "keep")
    sam = _enrolled(st, members.create_member(st, other, "sam", "s@x.io", "admin"))
    for mid in (op, m2, sam):
        st.exec("INSERT INTO git_credentials(member,host,ciphertext,last4,email,source,set_at) "
                "VALUES(?,'bitbucket','sealed','1234','a@x.io','pat','2020-01-01')", (mid,))
    operator.grant(st, sam, op)
    d = operator.delete_workspace(st, ws, sam)
    assert operator.purge_due(st, d["purge_at"]) == ["demo"]
    assert [r["member"] for r in st.query("SELECT member FROM git_credentials")] == [sam]


def test_deleted_ws_locked(env):
    st, ws, op, m2 = env
    tok = auth.create_token(st, ws, "admin", op, "t")
    assert auth.check_token(st, tok) is not None
    operator.delete_workspace(st, ws, _second_operator(st, op))
    assert auth.check_token(st, tok) is None
