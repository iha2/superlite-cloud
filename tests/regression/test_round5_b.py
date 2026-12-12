"""PR #10 round 5, group B: last-admin race, operator routes by workspace id, member unlock by an admin."""
import threading

import pytest

from slcloud import auth, members, operator
from slcloud.store import Store

from test_webapi_operator import BASE, ORIGIN, env, login  # noqa: F401


def _admins(store, ws):
    return store.query("SELECT id FROM members WHERE workspace=? AND role='admin' AND locked=0 AND removed=0", (ws,))


# 3. two admins demoting each other at once must leave one admin
def test_concurrent_demotions_keep_one_admin(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    ws = auth.create_workspace(st, "w")
    x = members.create_member(st, ws, "xx", "x@e.com", "admin")
    y = members.create_member(st, ws, "yy", "y@e.com", "admin")
    for _ in range(25):
        st.exec("UPDATE members SET role='admin' WHERE workspace=?", (ws,))
        barrier, results = threading.Barrier(2), []

        def demote(target):
            barrier.wait()
            try:
                members.set_role(st, target, "member", keep_admin=True)
                results.append("ok")
            except PermissionError:
                results.append("refused")

        threads = [threading.Thread(target=demote, args=(t,)) for t in (x, y)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert sorted(results) == ["ok", "refused"]
        assert len(_admins(st, ws)) == 1


def test_concurrent_lock_and_demote_keep_one_admin(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    ws = auth.create_workspace(st, "w")
    x = members.create_member(st, ws, "xx", "x@e.com", "admin")
    y = members.create_member(st, ws, "yy", "y@e.com", "admin")
    barrier, results = threading.Barrier(2), []

    def act(fn, target):
        barrier.wait()
        try:
            fn(st, target, **({"keep_admin": True} if fn is members.lock else {}))
            results.append("ok")
        except PermissionError:
            results.append("refused")

    ts = [threading.Thread(target=act, args=(members.lock, x)),
          threading.Thread(target=lambda: act(lambda s, t, **k: members.set_role(s, t, "member", keep_admin=True), y))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results) == ["ok", "refused"] and len(_admins(st, ws)) == 1


def test_account_routes_refuse_last_admin(env):
    login(env, "ada")
    ada, bob = env.ids["ada"], env.ids["bob"]
    assert env.c.put(f"/web/api/members/{ada}/role", json={"role": "member"}, headers=ORIGIN).status_code == 409
    # a locked second admin does not count: ada is still the last active one
    env.store.exec("UPDATE members SET role='admin', locked=1 WHERE id=?", (bob,))
    assert env.c.put(f"/web/api/members/{ada}/role", json={"role": "member"}, headers=ORIGIN).status_code == 409
    assert env.store.query("SELECT role FROM members WHERE id=?", (ada,))[0]["role"] == "admin"
    env.store.exec("UPDATE members SET locked=0 WHERE id=?", (bob,))
    assert env.c.post(f"/web/api/members/{bob}/lock", headers=ORIGIN).status_code == 200  # ada stays
    env.store.exec("UPDATE members SET locked=0 WHERE id=?", (bob,))
    assert env.c.put(f"/web/api/members/{ada}/role", json={"role": "member"}, headers=ORIGIN).status_code == 200


def test_member_lock_refuses_last_admin(env):
    # an admin locking the other admin when that leaves none is impossible through the route (self-lock is 409);
    # an operator locking the sole admin of a workspace is refused too
    login(env, "op1")
    r = env.c.post(f"{BASE}/workspaces/{env.ws['acme']}/members/{env.ids['ada']}/lock", json={}, headers=ORIGIN)
    assert r.status_code == 409 and "last admin" in r.text
    assert not env.store.query("SELECT locked FROM members WHERE id=?", (env.ids["ada"],))[0]["locked"]


def test_operator_role_route_refuses_last_admin(env):
    login(env, "op1")
    url = f"{BASE}/workspaces/{env.ws['acme']}/members/{env.ids['ada']}/role"
    assert env.c.put(url, json={"role": "member"}, headers=ORIGIN).status_code == 409
    assert env.store.query("SELECT role FROM members WHERE id=?", (env.ids["ada"],))[0]["role"] == "admin"


# 4. workspaces are addressed by id
def test_same_name_workspaces_delete_only_the_addressed_one(env):
    twin = auth.create_workspace(env.store, "acme")  # a second "acme", as older data may hold
    members.create_member(env.store, twin, "twin", "t@e.com", "admin")
    login(env, "op1")
    r = env.c.request("DELETE", f"{BASE}/workspaces/{twin}", json={"confirm": "acme"}, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["id"] == twin
    deleted = {w["id"]: w["deleted_at"] for w in env.store.query("SELECT id, deleted_at FROM workspaces")}
    assert deleted[twin] and deleted[env.ws["acme"]] is None
    listing = {w["id"]: w for w in env.c.get(f"{BASE}/workspaces").json()}
    assert listing[twin]["deleted_at"] and not listing[env.ws["acme"]]["deleted_at"]
    assert listing[twin]["admins"] == ["twin"] and listing[env.ws["acme"]]["admins"] == ["ada"]
    assert env.c.post(f"{BASE}/workspaces/{twin}/restore", json={}, headers=ORIGIN).status_code == 200
    d = env.c.get(f"{BASE}/workspaces/{env.ws['acme']}").json()
    assert d["id"] == env.ws["acme"] and d["name"] == "acme" and {m["handle"] for m in d["members"]} == {"ada", "bob"}


def test_a_name_is_not_an_address(env):
    login(env, "op1")
    assert env.c.get(f"{BASE}/workspaces/acme").status_code == 404
    assert env.c.request("DELETE", f"{BASE}/workspaces/acme", json={"confirm": "acme"},
                         headers=ORIGIN).status_code == 404


def test_slash_name_workspace_is_reachable_by_id_and_cannot_be_created(env):
    login(env, "op1")
    r = env.c.post(f"{BASE}/workspaces", json={"name": "a/b", "admin_email": "x@e.com"}, headers=ORIGIN)
    assert r.status_code == 400
    assert not env.store.query("SELECT 1 FROM workspaces WHERE name='a/b'")
    legacy = auth.create_workspace(env.store, "legacy/ws")
    assert env.c.get(f"{BASE}/workspaces/{legacy}").json()["name"] == "legacy/ws"
    assert operator.list_workspaces(env.store)[0]["id"]


def test_duplicate_name_is_refused_on_create(env):
    login(env, "op1")
    for name in ("acme", "ACME", "fresh"):
        r = env.c.post(f"{BASE}/workspaces", json={"name": name, "admin_email": f"{name}@e.com"}, headers=ORIGIN)
        assert r.status_code == (200 if name == "fresh" else 409), (name, r.text)
    assert env.c.post(f"{BASE}/workspaces", json={"name": "fresh", "admin_email": "o@e.com"},
                      headers=ORIGIN).status_code == 409
    assert len(env.store.query("SELECT 1 FROM workspaces WHERE lower(name)='fresh'")) == 1


# 5. a workspace admin can't unlock an operator
def test_workspace_admin_cannot_unlock_an_operator(env):
    st, bob = env.store, env.ids["bob"]
    operator.grant(st, bob, env.ids["op"])  # bob (acme) is now an operator
    members.lock(st, bob)
    login(env, "ada")
    r = env.c.post(f"/web/api/members/{bob}/unlock", headers=ORIGIN)
    assert r.status_code == 403
    assert st.query("SELECT locked FROM members WHERE id=?", (bob,))[0]["locked"]
    login(env, "op1")  # an operator may
    assert env.c.post(f"{BASE}/workspaces/{env.ws['acme']}/members/{bob}/unlock", json={},
                      headers=ORIGIN).status_code == 200
