"""The front dispatcher: the cookie API, proxied pages and bearer routes never stand in for each other."""
import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from slcloud import accounts, auth, members
from slcloud import app as slapp
from slcloud.config import Settings

UNAUTH = {"error": "unauthorized"}
BEARER_ONLY = [
    ("GET", "/api/tasks"), ("GET", "/api/status"), ("POST", "/api/tasks"), ("GET", "/api/lessons"),
    ("POST", "/api/webhooks"), ("GET", "/api/tasks/t_1"), ("GET", "/api/runs/r_1/events"),
    ("POST", "/api/runs/r_1/nudge"), ("POST", "/mcp"), ("GET", "/mcp"), ("POST", "/mcp/"),
    ("GET", "/api/runs"), ("GET", "/api/events"), ("GET", "/api/runs/r_1/plan"),
]


@pytest.fixture
def env(tmp_path):
    s = Settings(data_dir=str(tmp_path / "d"), db_path=str(tmp_path / "d" / "x.db"),
                 work_dir=str(tmp_path / "w"), master_key="k", sandbox="process",
                 web_url="http://127.0.0.1:9")
    a = slapp.build(s, runner=object())
    store = a.state.store
    ws = auth.create_workspace(store, "acme")
    mid = members.create_member(store, ws, "chris", None, "admin")
    token = auth.create_token(store, ws, "admin", mid, "t")
    invite = accounts.create_invite(store, mid, time.time())
    accounts.redeem(store, invite, "correct horse battery", time.time())
    sid = accounts.sign_in(store, "chris", "correct horse battery", time.time())
    assert sid
    with TestClient(a, follow_redirects=False) as c:
        yield c, token, sid


@pytest.mark.parametrize("method,path", BEARER_ONLY)
def test_session_cookie_never_opens_bearer_routes(env, method, path):
    c, _, sid = env
    r = c.request(method, path, cookies={"sid": sid})
    assert r.status_code == 401 and r.json() == UNAUTH


COOKIE_API = [
    ("GET", "/web/api/me"), ("GET", "/web/api/tokens"), ("POST", "/web/api/tokens"),
    ("GET", "/web/api/members"), ("POST", "/web/api/invites"), ("POST", "/web/api/members/m_1/lock"),
    ("POST", "/web/api/tokens/k_1/revoke"), ("GET", "/web/api/runs"), ("GET", "/web/api/invites")]


@pytest.mark.parametrize("method,path", COOKIE_API)
def test_bearer_never_opens_cookie_api(env, method, path):
    c, token, _ = env
    r = c.request(method, path, headers={"Authorization": f"Bearer {token}", "Origin": "http://localhost:8787"})
    assert r.status_code in (401, 403, 404)
    assert "slc_" not in r.text
    if path in ("/web/api/me", "/web/api/tokens", "/web/api/members"):
        assert r.status_code == 401 and r.json() == UNAUTH


@pytest.mark.parametrize("path", ["/tokens", "/members", "/setup", "/signin", "/runs"])
def test_pages_are_never_served_by_python(env, path):
    c, token, sid = env
    for kw in ({"headers": {"Authorization": f"Bearer {token}"}}, {"cookies": {"sid": sid}}):
        r = c.get(path, **kw)
        assert r.status_code == 502 and r.text == "web app unavailable"  # proxied, upstream is down
        assert "slc_" not in r.text


def test_cookie_api_works_with_session(env):
    c, _, sid = env
    assert c.get("/web/api/tokens", cookies={"sid": sid}).status_code == 200
    assert c.get("/web/api/members", cookies={"sid": sid}).status_code == 200


class _Stub:
    def __init__(self, name, hits):
        self.name, self.hits = name, hits

    async def __call__(self, scope, receive, send):
        self.hits.append((self.name, scope["path"]))


def _route(path):
    hits = []
    front = slapp._Front(_Stub("api", hits), _Stub("web", hits), _Stub("proxy", hits))
    asyncio.run(front({"type": "http", "path": path}, None, None))
    return hits


@pytest.mark.parametrize("path", [
    "/tokensX", "/tokens-evil", "/membersX", "/setupX", "/setup-x", "/signinX", "/registerX", "/runsX",
    "/_nextX", "/web/apiX", "/web/api-evil", "/web", "/signout", "/invites", "/api/../tokens",
    "/api/tokens", "/x/../tokens", "//tokens", "/%2e%2e/tokens", "/mcp", "/api/runs", "/favicon.icoX"])
def test_prefix_match_is_exact(path):
    assert _route(path) == [("api", path)]


@pytest.mark.parametrize("path", ["/", "/favicon.ico", "/tokens", "/tokens/x", "/members/m_1", "/signin",
                                  "/register", "/setup", "/runs", "/runs/a/b", "/repos/x", "/insights",
                                  "/operator/x", "/settings", "/_next/static/a.js"])
def test_page_paths_reach_proxy(path):
    assert _route(path) == [("proxy", path)]


@pytest.mark.parametrize("path", ["/web/api", "/web/api/me", "/web/api/runs/x"])
def test_web_api_reaches_web(path):
    assert _route(path) == [("web", path)]


@pytest.mark.parametrize("path", ["/tokensX", "/members-evil", "/web/apiX", "/runsX"])
def test_lookalike_paths_get_bearer_guard(env, path):
    c, _, sid = env
    r = c.get(path, cookies={"sid": sid})
    assert r.status_code == 401 and r.json() == UNAUTH
