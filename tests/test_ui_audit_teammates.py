"""GET /web/api/teammates: the handles a run can be shared with or given to."""
from slcloud import auth, members

from test_webapi_account import as_user, env  # noqa: F401


def test_teammates(env):  # noqa: F811
    c, store, ws, admin, bob = env
    members.create_member(store, ws, "chris", "chris@example.com", "member")
    locked = members.create_member(store, ws, "lou", "lou@example.com", "member")
    gone = members.create_member(store, ws, "gus", "gus@example.com", "member")
    members.lock(store, locked)
    members.remove(store, gone, admin)
    other = auth.create_workspace(store, "other")
    members.create_member(store, other, "eve", "eve@example.com", "member")

    r = c.get("/web/api/teammates")
    assert r.status_code == 401

    as_user(env, "bob")  # any member, not only an admin
    r = c.get("/web/api/teammates")
    assert r.status_code == 200
    assert r.json() == ["ada", "bob", "chris"]  # handles only: no emails, no ids
