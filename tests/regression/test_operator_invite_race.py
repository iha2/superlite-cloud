import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from slcloud import accounts, auth, cli, members, operator
from slcloud.errors import Forbidden
from slcloud.store import Store


@pytest.mark.parametrize("promotion", ["bootstrap", "grant"])
def test_invite_cannot_race_operator_promotion(tmp_path, promotion):
    path = str(tmp_path / "db")
    promoting = Store(path)
    ws = auth.create_workspace(promoting, "workspace")
    target = members.create_member(promoting, ws, "target", "target@example.com", "admin")
    actor = members.create_member(promoting, ws, "actor", "actor@example.com", "admin")
    promoting.exec("UPDATE members SET password='enrolled' WHERE id=?", (target,))
    if promotion == "grant":
        granter = members.create_member(promoting, ws, "granter", "granter@example.com", "admin")
        operator.bootstrap(promoting, granter)
    inviting = Store(path)
    entered, release, attempted = threading.Event(), threading.Event(), threading.Event()

    def pause():
        entered.set()
        assert release.wait(5)
        return 0

    promoting._db.create_function("pause_promotion", 0, pause)
    promoting.exec("CREATE TRIGGER pause_operator AFTER INSERT ON operators BEGIN SELECT pause_promotion(); END")
    original_exec = inviting.exec

    def invite_exec(sql, params=()):
        attempted.set()
        return original_exec(sql, params)

    inviting.exec = invite_exec
    with ThreadPoolExecutor(max_workers=2) as pool:
        if promotion == "bootstrap":
            promoted = pool.submit(cli._operator_bootstrap, promoting, "target")
        else:
            promoted = pool.submit(operator.grant, promoting, target, granter)
        assert entered.wait(5)
        invite = pool.submit(accounts.create_invite, inviting, target, 0, actor=actor)
        try:
            assert attempted.wait(5)
        finally:
            release.set()
        promoted.result(timeout=5)
        with pytest.raises(Forbidden):
            invite.result(timeout=5)
    assert not inviting.query("SELECT 1 FROM invites WHERE member=?", (target,))


def test_promotion_revokes_invites_created_beforeward(tmp_path):
    store = Store(str(tmp_path / "db"))
    ws = auth.create_workspace(store, "workspace")
    target = members.create_member(store, ws, "target", "target@example.com", "admin")
    actor = members.create_member(store, ws, "actor", "actor@example.com", "admin")
    store.exec("UPDATE members SET password='enrolled' WHERE id=?", (target,))
    accounts.create_invite(store, target, 0, actor=actor)
    assert cli._operator_bootstrap(store, "target")
    assert not store.query("SELECT 1 FROM invites WHERE member=?", (target,))
