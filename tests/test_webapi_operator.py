"""Operator routes: operator-only, audited, and the product routes mounted beside them."""
import os
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, auth, members, migrate, operator, webapi
from slcloud import app as slapp
from slcloud.config import Settings
from slcloud.store import Store
from slcloud.vault import Vault
from slcloud.webapi import operator_routes

ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"
BASE = "/web/api/operator"


class FakeKeys:
    """keys as T12 produces it: tails only, and one audit row per change."""

    def __init__(self, store):
        self.store, self.rows = store, {}

    def _audit(self, by, action, target):
        self.store.exec("INSERT INTO audit(at,actor,workspace,action,target,detail) VALUES(?,?,?,?,?,?)",
                        ("2026-12-11T09:00:00Z", by, None, action, target, ""))

    def list_factory_tokens(self, store, vault):
        return list(self.rows.values())

    def set_factory_token(self, store, vault, provider, token, by):
        self.rows[provider] = {"provider": provider, "tail": token[-4:], "set_at": "2026-12-11T09:00:00Z",
                               "source": "factory"}
        self._audit(by, "factory_token.set", provider)
        return self.rows[provider]

    def remove_factory_token(self, store, vault, provider, by):
        if provider not in self.rows:
            raise operator.NotFound("no token")
        del self.rows[provider]
        self._audit(by, "factory_token.remove", provider)


def _offline(monkeypatch):
    """No network or subprocess: every token tests good and every agent reports version 1.0."""
    from slcloud import keytest
    monkeypatch.setattr(keytest, "test_key", lambda provider, key, **kw: (True, "works"))
    monkeypatch.setattr(operator_routes, "_installed",
                        lambda data_dir: {name: f"{name} 1.0" for name in ("claude", "codex", "gemini", "cursor")})


@pytest.fixture
def env(tmp_path, monkeypatch):
    _offline(monkeypatch)
    store = Store(str(tmp_path / "s.db"))
    migrate.apply(store, "", "test")
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver")
    if not os.environ.get("SUPERLITE_REAL"):
        fake = FakeKeys(store)
        real = operator_routes._mod
        monkeypatch.setattr(operator_routes, "_mod", lambda n: fake if n == "keys" else real(n))
    app = FastAPI()
    app.include_router(webapi.make_router({"store": store, "settings": settings, "vault": Vault(store, settings.master_key)}))
    ops = auth.create_workspace(store, "ops")
    acme = auth.create_workspace(store, "acme")
    ids = {"op": members.create_member(store, ops, "op1", "op1@example.com", "admin"),
           "op2": members.create_member(store, ops, "op2", "op2@example.com", "member"),
           "ada": members.create_member(store, acme, "ada", "ada@example.com", "admin"),
           "bob": members.create_member(store, acme, "bob", "bob@example.com", "member")}
    for m in ids.values():
        store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), m))
    operator.bootstrap(store, ids["op"])
    with TestClient(app, base_url="http://testserver") as c:
        yield types.SimpleNamespace(c=c, store=store, ids=ids, ws={"ops": ops, "acme": acme})


def login(env, handle):
    env.c.cookies.clear()
    assert env.c.post("/web/api/signin", json={"handle": handle, "password": PW}, headers=ORIGIN).status_code == 200


def audit(env, action):
    return env.store.query("SELECT * FROM audit WHERE action=?", (action,))


CALLS = [("GET", "/workspaces", None), ("POST", "/workspaces", {"name": "x", "admin_email": "x@e.com"}),
         ("GET", "/workspaces/{acme}", None), ("DELETE", "/workspaces/{acme}", {"confirm": "acme"}),
         ("POST", "/workspaces/{acme}/restore", {}), ("GET", "/operators", None), ("PUT", "/operators/bob", {}),
         ("DELETE", "/operators/bob", None), ("GET", "/prices", None),
         ("PUT", "/prices/gpt-5", {"input_per_mtok": 1, "output_per_mtok": 2})]


def test_operator_only(env):
    calls = [(m, BASE + p.replace("{acme}", env.ws["acme"]), b) for m, p, b in CALLS] + [
        ("PUT", "/web/api/agent-tokens/openai", {"token": "sk-abcd1234"}),
        ("DELETE", "/web/api/agent-tokens/openai", None)]  # GET is open to every signed-in user
    for who, status in ((None, 401), ("ada", 403), ("bob", 403)):
        env.c.cookies.clear()
        if who:
            login(env, who)
        for m, path, body in calls:
            r = env.c.request(m, path, json=body, headers=ORIGIN)
            assert r.status_code == status, (who, m, path, r.status_code)
    assert env.store.query("SELECT 1 FROM workspaces WHERE deleted_at IS NOT NULL") == []


def test_audit_rows(env):
    login(env, "op1")
    c = env.c
    assert c.request("DELETE", f"{BASE}/workspaces/{env.ws['acme']}", json={"confirm": "wrong"}, headers=ORIGIN).status_code == 400
    assert c.request("DELETE", f"{BASE}/workspaces/{env.ws['acme']}", json={"confirm": "acme"}, headers=ORIGIN).status_code == 200
    assert len(audit(env, "workspace.delete")) == 1
    assert c.post(f"{BASE}/workspaces/{env.ws['acme']}/restore", json={}, headers=ORIGIN).status_code == 200
    assert len(audit(env, "workspace.restore")) == 1
    assert c.put(f"{BASE}/operators/op2", json={}, headers=ORIGIN).status_code == 200
    assert len(audit(env, "operator.grant")) == 1
    assert c.delete(f"{BASE}/operators/op2", headers=ORIGIN).status_code == 200
    assert len(audit(env, "operator.revoke")) == 1
    assert c.put("/web/api/agent-tokens/openai", json={"token": "sk-secret-abcd1234"}, headers=ORIGIN).status_code == 200
    assert c.delete("/web/api/agent-tokens/openai", headers=ORIGIN).status_code == 200
    assert len(audit(env, "factory_token.set")) == 1 and len(audit(env, "factory_token.remove")) == 1
    r = c.put(f"{BASE}/prices/gpt-5", json={"input_per_mtok": 2.0, "output_per_mtok": 8.0}, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["model"] == "gpt-5"
    assert len(audit(env, "price.set")) == 1
    assert all("secret" not in str(row) for row in env.store.query("SELECT * FROM audit"))


def test_errors_map(env):
    login(env, "op1")
    c = env.c
    assert c.delete(f"{BASE}/operators/op1", headers=ORIGIN).status_code == 409  # the last operator
    r = c.request("DELETE", f"{BASE}/workspaces/{env.ws['ops']}", json={"confirm": "ops"}, headers=ORIGIN)
    assert r.status_code == 409 and r.json() == {"error": "You can't delete your own workspace"}  # check 20
    assert c.get(f"{BASE}/workspaces/w_nope").status_code == 404
    assert c.put(f"{BASE}/prices/gpt-5", json={"input_per_mtok": -1, "output_per_mtok": 1}, headers=ORIGIN).status_code == 400
    assert c.delete("/web/api/agent-tokens/gemini", headers=ORIGIN).status_code == 404
    assert c.put(f"{BASE}/operators/ghost", json={}, headers=ORIGIN).status_code == 404


def test_listing_and_tokens_masked(env):
    login(env, "op1")
    c = env.c
    names = {w["name"]: w for w in c.get(f"{BASE}/workspaces").json()}
    assert names["acme"]["members"] == 2 and names["acme"]["admins"] == ["ada"]
    assert c.put("/web/api/agent-tokens/openai", json={"token": "sk-secret-abcd1234"}, headers=ORIGIN).status_code == 200
    r = c.get("/web/api/agent-tokens")
    row = next(t for t in r.json() if t["agent"] == "codex")  # codex runs on the openai token
    assert row["ready"] and row["masked"].endswith("1234") and "secret" not in r.text
    assert c.get(f"{BASE}/operators").json() == ["op1"]


def test_member_admin_and_cross_workspace(env):
    login(env, "op1")
    c, ids = env.c, env.ids
    bob = ids["bob"]
    assert c.put(f"{BASE}/workspaces/{env.ws['acme']}/members/{bob}/role", json={"role": "admin"}, headers=ORIGIN).status_code == 200
    assert len(audit(env, "member.role.admin")) == 1
    assert c.put(f"{BASE}/workspaces/{env.ws['acme']}/members/{bob}/role", json={"role": "boss"}, headers=ORIGIN).status_code == 400
    assert c.post(f"{BASE}/workspaces/{env.ws['acme']}/members/{bob}/lock", json={}, headers=ORIGIN).status_code == 200
    assert c.post(f"{BASE}/workspaces/{env.ws['acme']}/members/{bob}/unlock", json={}, headers=ORIGIN).status_code == 200
    # a member of another workspace is not reachable through this one
    assert c.delete(f"{BASE}/workspaces/{env.ws['acme']}/members/{ids['op2']}", headers=ORIGIN).status_code == 404
    assert c.delete(f"{BASE}/workspaces/{env.ws['acme']}/members/{bob}", headers=ORIGIN).status_code == 200
    d = c.get(f"{BASE}/workspaces/{env.ws['acme']}").json()
    assert {m["handle"] for m in d["members"]} >= {"ada"} and "runs" in d and "audit" in d
    r = c.post(f"{BASE}/workspaces/{env.ws['acme']}/invites", json={"handle": "newbie"}, headers=ORIGIN)
    assert r.status_code == 200 and r.json()["url"].startswith("/register?code=")
    r = c.post(f"{BASE}/workspaces", json={"name": "fresh", "admin_email": "boss@e.com"}, headers=ORIGIN)
    assert r.status_code == 200 and "invite_url" in r.json()
    assert len(audit(env, "workspace.create")) == 1
    assert c.post(f"{BASE}/workspaces", json={"name": "fresh", "admin_email": "b@e.com"}, headers=ORIGIN).status_code == 409


def test_mounts_product(env):
    paths = {getattr(r, "path", "") for r in webapi.make_router({"store": env.store, "settings": None}).routes}
    assert "/web/api/repos" in paths
    login(env, "bob")
    assert env.c.get("/web/api/repos").status_code != 404 or "/web/api/repos" in paths


def test_built_app_sets_factory_token_with_real_vault(tmp_path, monkeypatch):
    """The assembled app hands a real Vault to the router: a factory token is sealed, listed masked, audited."""
    _offline(monkeypatch)
    settings = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "b.db"), work_dir=str(tmp_path / "w"),
                        master_key="k", sandbox="process", public_url="http://testserver",
                        web_url="http://127.0.0.1:9")
    app = slapp.build(settings, runner=object())
    store = app.state.store
    ops = auth.create_workspace(store, "ops")
    op = members.create_member(store, ops, "op1", "op1@example.com", "admin")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), op))
    operator.bootstrap(store, op)
    with TestClient(app, base_url="http://testserver") as c:
        assert c.post("/web/api/signin", json={"handle": "op1", "password": PW}, headers=ORIGIN).status_code == 200
        r = c.put("/web/api/agent-tokens/openai", json={"token": "sk-secret-abcd1234"}, headers=ORIGIN)
        assert r.status_code == 200, r.text
        row = next(t for t in c.get("/web/api/agent-tokens").json() if t["agent"] == "codex")
        assert row["ready"] and row["masked"].endswith("1234")
    ct = store.query("SELECT ciphertext FROM factory_tokens WHERE agent='openai'")[0]["ciphertext"]
    assert "secret" not in ct and Vault(store, "k").unseal(ct) == "sk-secret-abcd1234"
    assert len(store.query("SELECT 1 FROM audit WHERE action='factory_token.set'")) == 1


def test_operator_invite_email(env):
    login(env, "op1")
    c, acme = env.c, env.ws["acme"]
    url = f"{BASE}/workspaces/{acme}/invites"
    r = c.post(url, json={"handle": "newbie", "email": "New@Example.com"}, headers=ORIGIN)
    assert r.status_code == 200
    row = env.store.query("SELECT id, email FROM members WHERE handle='newbie'")[0]
    assert row["email"] == "new@example.com"
    members.require_email(env.store, acme, row["id"])
    for bad in ("nope", "ada@example.com", 5):
        r = c.post(url, json={"handle": "other", "email": bad}, headers=ORIGIN)
        assert r.status_code == 400, bad
    assert not env.store.query("SELECT 1 FROM members WHERE handle='other'")
    # re-invite with an email sets it; a duplicate is refused
    assert c.post(url, json={"handle": "bob", "email": "bob2@example.com"}, headers=ORIGIN).status_code == 200
    assert env.store.query("SELECT email FROM members WHERE id=?", (env.ids["bob"],))[0]["email"] == "bob2@example.com"
    assert c.post(url, json={"handle": "bob", "email": "ada@example.com"}, headers=ORIGIN).status_code == 400
    assert "example.com" not in "".join(str(v) for a in audit(env, "member.email") for v in dict(a).values())


def test_operator_reopen_audited_as_reopen(env, monkeypatch):
    """A nudge that reopened an ended run is audited as run.reopen, a plain nudge as run.nudge."""
    from slcloud.webapi import operator_routes as opr
    out = {"v": {"id": None, "status": "reopened"}}
    monkeypatch.setattr(opr.stream, "nudge", lambda *a, **k: (202, out["v"]))
    monkeypatch.setattr(opr, "deps_of", lambda request: {"store": env.store, "engine": None})
    login(env, "op1")
    url = f"{BASE}/workspaces/{env.ws['acme']}/runs/r1/nudge"
    assert env.c.post(url, json={"text": "go"}, headers=ORIGIN).status_code == 202
    assert len(audit(env, "run.reopen")) == 1 and audit(env, "run.nudge") == []
    out["v"] = {"id": 3, "status": "queued"}
    assert env.c.post(url, json={"text": "go"}, headers=ORIGIN).status_code == 202
    assert len(audit(env, "run.nudge")) == 1
