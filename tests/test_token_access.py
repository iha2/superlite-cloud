"""Saving a git token checks push access against the workspace's repos on that host."""
import importlib
import os
import sys
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import accounts, auth, githost_routes, members, repos, webapi
from slcloud.config import Settings
from slcloud.errors import Rejected
from slcloud.githosts import GitCreds, repo_access
from slcloud.store import Store
from slcloud.vault import Vault

ORIGIN = {"Origin": "http://testserver"}
PW = "correct horse battery"
TOK = "ghp_secret1234"


def _fake_token_access(store, ws, cred, http):
    names = [r["url"].split("github.com/")[1].removesuffix(".git") for r in repos.list_repos(store, ws)]
    if not names:
        return True, "not checked yet"
    bad = [n for n in names
           if http("GET", f"https://github.com/{n}.git/info/refs?service=git-receive-pack", {}, None)[0] != 200]
    if len(bad) == len(names):
        return False, f"This token can read {', '.join(bad)} but not push"
    return True, f"read-only on {', '.join(bad)}" if bad else ""


@pytest.fixture(autouse=True)
def baseline(monkeypatch):
    if os.environ.get("SUPERLITE_REAL") != "1":
        fake = types.ModuleType("slcloud.baseline")
        fake.token_access = _fake_token_access
        monkeypatch.setitem(sys.modules, "slcloud.baseline", fake)
    return importlib.import_module("slcloud.baseline")


class Http:
    def __init__(self):
        self.readonly: set[str] = set()

    def __call__(self, method, url, headers, body):
        return (403 if any(f"/{n}.git/" in url for n in self.readonly) else 200), {}


@pytest.fixture
def env(tmp_path):
    store = Store(str(tmp_path / "s.db"))
    ws = auth.create_workspace(store, "acme")
    ada = members.create_member(store, ws, "ada", "ada@example.com", "admin")
    store.exec("UPDATE members SET password=? WHERE id=?", (accounts.hash_password(PW), ada))
    http = Http()
    vault = Vault(store, "k")

    def validate(host, token, email):
        return types.SimpleNamespace(login="octo", name="Octo", expires_at=None)

    creds = GitCreds(store, vault, validate, access=repo_access(store, http))
    return types.SimpleNamespace(store=store, ws=ws, ada=ada, http=http, vault=vault, creds=creds, tmp=tmp_path)


def _add(env, *names):
    for n in names:
        repos.add_repo(env.store, env.ws, f"https://github.com/{n}.git", env.ada)


def test_read_only_everywhere_refused_and_not_stored(env):
    _add(env, "acme/web", "acme/api")
    env.http.readonly = {"acme/web", "acme/api"}
    with pytest.raises(Rejected, match="acme/web") as e:
        env.creds.save(env.ada, "github", TOK)
    assert TOK not in str(e.value)
    assert env.creds.list(env.ada) == []


def test_read_only_on_some_saved_and_named(env):
    _add(env, "acme/web", "acme/api")
    env.http.readonly = {"acme/api"}
    r = env.creds.save(env.ada, "github", TOK)
    assert "acme/api" in r["note"] and "acme/web" not in r["note"]
    assert env.creds.for_run(env.ada, "github").token == TOK


def test_no_repos_says_not_checked(env):
    assert "not checked yet" in env.creds.save(env.ada, "github", TOK)["note"]
    assert len(env.creds.list(env.ada)) == 1


def test_old_token_kept_when_new_one_is_refused(env):
    _add(env, "acme/web")
    env.creds.save(env.ada, "github", "ghp_old_0001")
    env.http.readonly = {"acme/web"}
    with pytest.raises(Rejected):
        env.creds.save(env.ada, "github", TOK)
    assert env.creds.for_run(env.ada, "github").token == "ghp_old_0001"


def test_access_gets_the_members_credential(env):
    seen = []
    creds = GitCreds(env.store, env.vault, env.creds._validate,
                     access=lambda m, c: (seen.append((m, c.host, c.token, c.login, c.username)), (True, ""))[1])
    assert "note" in creds.save(env.ada, "github", TOK)
    assert seen == [(env.ada, "github", TOK, "octo", "x-access-token")]


def test_bearer_route_appends_note_and_refuses(env):
    _add(env, "acme/web", "acme/api")
    app = FastAPI()
    app.include_router(githost_routes.make_router(env.creds, lambda: {"member": env.ada, "email": "a@example.com"}))
    c = TestClient(app)
    env.http.readonly = {"acme/api"}
    body = c.put("/api/git-hosts/github", json={"token": TOK}).json()
    assert body["works"] and body["message"].startswith("connected as octo. ") and "acme/api" in body["message"]
    env.http.readonly = {"acme/web", "acme/api"}
    body = c.put("/api/git-hosts/github", json={"token": TOK}).json()
    assert body["works"] is False and "not push" in body["message"] and TOK not in body["message"]


class FakeOauth(types.ModuleType):
    def sign_state(self, secret, sid, host, now):
        return f"S.{sid}"

    def check_state(self, secret, state, sid, host, now):
        pass

    def authorize_url(self, client_id, public_url, state, challenge):
        return f"https://github.com/login/oauth/authorize?state={state}"

    def exchange(self, code, verifier, client_id, client_secret, public_url, http):
        return "gho_oauthtoken9999"


@pytest.fixture
def web(env, monkeypatch):
    monkeypatch.setitem(sys.modules, "slcloud.oauth", FakeOauth("slcloud.oauth"))
    s = Settings(data_dir=str(env.tmp), db_path=str(env.tmp / "s.db"), work_dir=str(env.tmp / "w"),
                 master_key="k", sandbox="process", public_url="http://testserver")
    object.__setattr__(s, "github_client_id", "cid")
    object.__setattr__(s, "github_client_secret", "csec")

    def http(method, url, headers, body):
        if url == "https://api.github.com/user":
            return 200, {"login": "octo"}
        return env.http(method, url, headers, body)

    app = FastAPI()
    app.include_router(webapi.make_router({"store": env.store, "settings": s, "vault": env.vault, "http": http}))
    with TestClient(app, base_url="http://testserver", follow_redirects=False) as c:
        assert c.post("/web/api/signin", json={"handle": "ada", "password": PW}, headers=ORIGIN).status_code == 200
        yield c


def test_web_put_appends_note(env, web):
    r = web.put("/web/api/git-hosts/github", json={"token": TOK}, headers=ORIGIN).json()
    assert r["works"] and r["message"].startswith("connected as octo. ") and "not checked yet" in r["message"]


def test_oauth_connect_checks_too(env, web):
    _add(env, "acme/web")
    env.http.readonly = {"acme/web"}
    loc = web.get("/web/api/git-hosts/github/connect").headers["location"]
    r = web.get("/web/api/git-hosts/github/callback",
                params={"finish": "1", "code": "abc", "state": loc.split("state=")[1]})
    assert r.headers["location"] == "/settings?tab=git-hosts&error=rejected"
    assert env.creds.list(env.ada) == []
