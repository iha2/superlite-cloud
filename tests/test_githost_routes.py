import json
import os

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from slcloud import githost_routes
from slcloud.errors import Rejected

GOOD = "ghp_good1234"


class FakeCreds:
    def __init__(self):
        self.rows = {}

    def save(self, member, host, token, email=None, source="pat"):
        if token != GOOD:
            raise Rejected(f"github rejected the token (HTTP 401) for {token}")
        self.rows[(member, host)] = {"host": host, "login": "octo", "last4": token[-4:],
                                     "source": "pat", "expires_at": None, "email": email}
        return {"host": host, "login": "octo", "last4": token[-4:], "source": "pat", "expires_at": None}

    def list(self, member):
        return [{"host": h, "login": "octo", "last4": "1234", "source": "pat", "expires_at": None,
                 "set_at": "2026-12-21T02:40:00+00:00"} for (m, h) in self.rows if m == member]

    def delete(self, member, host):
        return self.rows.pop((member, host), None) is not None


def client(role="member"):
    creds = FakeCreds()
    who = lambda: {"member": "m1", "role": role, "email": "ada@x.io"}
    app = FastAPI()
    app.include_router(githost_routes.make_router(creds, who))
    return TestClient(app), creds


def test_put_ok_shape():
    c, creds = client()
    r = c.put("/api/git-hosts/github", json={"token": GOOD})
    assert r.status_code == 200
    assert r.json() == {"host": "github", "login": "octo", "last4": "1234", "works": True,
                        "message": "connected as octo"}
    assert creds.rows[("m1", "github")]["email"] == "ada@x.io"


def test_put_rejected_works_false():
    c, _ = client()
    r = c.put("/api/git-hosts/github", json={"token": "ghp_bad99999"})
    assert r.status_code == 200
    j = r.json()
    assert j["works"] is False and j["login"] is None and j["last4"] is None
    assert "ghp_bad99999" not in r.text and "401" in j["message"]


def test_unknown_host_404():
    c, _ = client()
    assert c.put("/api/git-hosts/gitlab", json={"token": GOOD}).status_code == 404
    assert c.delete("/api/git-hosts/bitbucket").status_code == 404


def test_missing_token_422():
    c, _ = client()
    assert c.put("/api/git-hosts/github", json={}).status_code == 422
    assert c.put("/api/git-hosts/github", json={"token": ""}).status_code == 422
    assert c.put("/api/git-hosts/github", json={"token": 5}).status_code == 422


def test_put_strips_token():
    c, creds = client()
    r = c.put("/api/git-hosts/github", json={"token": GOOD + "\n"})
    assert r.status_code == 200 and r.json()["works"] is True  # FakeCreds.save only accepts GOOD exactly
    assert creds.rows[("m1", "github")]["last4"] == GOOD[-4:]
    assert c.put("/api/git-hosts/github", json={"token": " \n\t"}).status_code == 422


def test_delete_absent_404():
    c, _ = client()
    assert c.delete("/api/git-hosts/github").status_code == 404


def test_delete_present():
    c, _ = client()
    c.put("/api/git-hosts/github", json={"token": GOOD})
    r = c.delete("/api/git-hosts/github")
    assert r.status_code == 200 and r.json() == {"host": "github", "deleted": True}


def test_response_never_contains_token():
    c, _ = client()
    r = c.put("/api/git-hosts/github", json={"token": GOOD})
    assert GOOD not in r.text
    assert GOOD not in c.get("/api/git-hosts").text


@pytest.mark.parametrize("role", ["member", "admin"])
def test_member_role_allowed(role):
    c, _ = client(role)
    assert c.put("/api/git-hosts/github", json={"token": GOOD}).status_code == 200


def test_list_bare_list():
    c, _ = client()
    assert c.get("/api/git-hosts").json() == []
    c.put("/api/git-hosts/github", json={"token": GOOD})
    j = c.get("/api/git-hosts").json()
    assert isinstance(j, list) and j[0]["host"] == "github" and j[0]["last4"] == "1234"


def test_email_must_be_text():
    c, creds = client()
    assert c.put("/api/git-hosts/github", json={"token": GOOD, "email": 5}).status_code == 422
    assert creds.rows == {}


def test_real_app_wiring_isolates_members(tmp_path, monkeypatch):
    from slcloud import app as slapp, auth, hostapi, members
    from slcloud.config import Settings
    from slcloud.githost_types import Account

    s = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                 master_key="k", sandbox="process")
    seen = []
    monkeypatch.setattr(hostapi, "validate", lambda h, t, e, http: seen.append(t) or Account("octo", "Octo", [], None))
    a = slapp.build(s, runner=object())
    ws = auth.create_workspace(a.state.store, "acme")
    ada = members.create_member(a.state.store, ws, "ada", "ada@x.io", "admin")
    bob = members.create_member(a.state.store, ws, "bob", "bob@x.io", "member")
    h = {m: {"Authorization": "Bearer " + auth.create_token(a.state.store, ws, r, m, m)}
         for m, r in ((ada, "admin"), (bob, "member"))}
    with TestClient(a) as c:
        r = c.put("/api/git-hosts/github", json={"token": GOOD}, headers=h[bob])
        assert r.status_code == 200 and r.json()["works"] is True and GOOD not in r.text
        assert c.get("/api/git-hosts", headers=h[ada]).json() == []
        assert c.delete("/api/git-hosts/github", headers=h[ada]).status_code == 404
        assert len(c.get("/api/git-hosts", headers=h[bob]).json()) == 1
        raw = a.state.store.query("SELECT ciphertext FROM git_credentials")[0]["ciphertext"]
        assert GOOD not in raw


def test_bearer_put_bitbucket_passes_email():
    c, creds = client()
    r = c.put("/api/git-hosts/bitbucket", json={"token": GOOD, "email": "atl@x.io"})
    assert r.status_code == 200 and r.json()["host"] == "bitbucket"
    assert creds.rows[("m1", "bitbucket")]["email"] == "atl@x.io"
    assert GOOD not in r.text


def test_bearer_delete_bitbucket():
    c, creds = client()
    c.put("/api/git-hosts/bitbucket", json={"token": GOOD, "email": "atl@x.io"})
    assert c.delete("/api/git-hosts/bitbucket").status_code == 200


def audited_client():
    creds, rows = FakeCreds(), []
    who = lambda: {"member": "m1", "role": "member", "email": "ada@x.io", "workspace": "w1"}
    app = FastAPI()
    app.include_router(githost_routes.make_router(
        creds, who, lambda member, ws, action, host: rows.append((member, ws, action, host))))
    return TestClient(app), creds, rows


@pytest.mark.parametrize("body", [{}, {"email": ""}, {"email": "   "}])
def test_bearer_put_bitbucket_without_email_rejected(body):
    c, creds = client()
    r = c.put("/api/git-hosts/bitbucket", json={"token": GOOD, **body})
    assert r.status_code == 200
    assert r.json() == {"host": "bitbucket", "login": None, "last4": None, "works": False,
                        "message": "Bitbucket needs your Atlassian account email"}
    assert creds.rows == {}


def test_bearer_put_bitbucket_email_not_text_422():
    c, creds = client()
    assert c.put("/api/git-hosts/bitbucket", json={"token": GOOD, "email": 5}).status_code == 422
    assert creds.rows == {}


def test_bearer_put_github_ignores_body_email():
    c, creds = client()
    r = c.put("/api/git-hosts/github", json={"token": GOOD, "email": "evil@x.io"})
    assert r.status_code == 200 and r.json()["works"] is True
    assert creds.rows[("m1", "github")]["email"] == "ada@x.io"


def test_bearer_set_and_delete_audit_host_only():
    c, _, rows = audited_client()
    c.put("/api/git-hosts/bitbucket", json={"token": GOOD, "email": "atl@x.io"})
    c.delete("/api/git-hosts/bitbucket")
    assert rows == [("m1", "w1", "git-host.set", "bitbucket"), ("m1", "w1", "git-host.delete", "bitbucket")]
    assert GOOD not in repr(rows) and "atl@x.io" not in repr(rows)


def test_bearer_rejected_or_absent_writes_no_audit():
    c, _, rows = audited_client()
    c.put("/api/git-hosts/github", json={"token": "ghp_bad99999"})
    c.put("/api/git-hosts/bitbucket", json={"token": GOOD})
    c.delete("/api/git-hosts/github")
    assert rows == []


def test_real_app_bearer_audits(tmp_path, monkeypatch):
    from slcloud import app as slapp, auth, hostapi, members
    from slcloud.config import Settings
    from slcloud.githost_types import Account

    s = Settings(data_dir=str(tmp_path), db_path=str(tmp_path / "s.db"), work_dir=str(tmp_path / "w"),
                 master_key="k", sandbox="process")
    monkeypatch.setattr(hostapi, "validate", lambda h, t, e, http: Account("octo", "Octo", [], None))
    a = slapp.build(s, runner=object())
    ws = auth.create_workspace(a.state.store, "acme")
    bob = members.create_member(a.state.store, ws, "bob", "bob@x.io", "member")
    h = {"Authorization": "Bearer " + auth.create_token(a.state.store, ws, "member", bob, bob)}
    with TestClient(a) as c:
        assert c.put("/api/git-hosts/github", json={"token": GOOD}, headers=h).json()["works"] is True
        assert c.delete("/api/git-hosts/github", headers=h).status_code == 200
    got = a.state.store.query("SELECT actor, workspace, action, target, detail FROM audit "
                              "WHERE action LIKE 'git-host.%' ORDER BY rowid")
    assert [(r["actor"], r["workspace"], r["action"], r["target"]) for r in got] == [
        (bob, ws, "git-host.set", "github"), (bob, ws, "git-host.delete", "github")]
    assert all(GOOD not in str(dict(r)) for r in got)


SECRET = "ghp_" + "S3cretTok3n9999"


@pytest.mark.parametrize("raw", [json.dumps(SECRET), json.dumps([SECRET]), json.dumps([{"token": SECRET}]),
                                 '{"token": "' + SECRET + '"', SECRET, json.dumps(5), "null"])
def test_put_non_object_body_never_echoes_token(raw):
    c, creds = client()
    r = c.put("/api/git-hosts/github", content=raw, headers={"content-type": "application/json"})
    assert r.status_code == 422
    assert SECRET not in r.text and "S3cret" not in r.text
    assert not creds.rows
