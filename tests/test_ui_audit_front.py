"""G36: a browser at an unknown address gets the web app's not-found page; API paths never do."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from slcloud import app as slapp
from slcloud.config import Settings

HTML = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


def _settings(tmp_path):
    return Settings(data_dir=str(tmp_path / "d"), db_path=str(tmp_path / "d" / "x.db"),
                    work_dir=str(tmp_path / "w"), master_key="k", sandbox="process", web_url="http://127.0.0.1:9")


@pytest.fixture
def front(tmp_path):
    return slapp.build(_settings(tmp_path), runner=object())


class _Stub:
    def __init__(self, name, hits):
        self.name, self.hits = name, hits

    async def __call__(self, scope, receive, send):
        self.hits.append(self.name)


def _route(front, path, method="GET", headers=(("accept", HTML),), proxy=True):
    """Which app answers: the real front's routing table with its three apps swapped for stubs."""
    hits = []
    f = slapp._Front(front.api, front.web, _Stub("proxy", hits) if proxy else None)
    f.api, f.web = _Stub("api", hits), _Stub("web", hits)
    scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(),
             "headers": [(k.encode(), v.encode()) for k, v in headers]}
    asyncio.run(f(scope, None, None))
    return hits[0]


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("path", ["/nope", "/nope/deeper", "/tokensX", "/apiX"])
def test_unknown_page_goes_to_web(front, path, method):
    assert _route(front, path, method) == "proxy"


@pytest.mark.parametrize("path", [
    "/api", "/api/nope", "/api/tasks", "/mcp", "/mcp/", "/docs", "/docs/oauth2-redirect", "/redoc",
    "/openapi.json", "/web", "/web/apiX", "/internal/x", "/API/tasks",
    "//api/tasks", "/x/../api/tasks", "/x/./y", "/x\\..\\api"])
def test_api_never_goes_to_web(front, path):
    assert _route(front, path) == "api"


def test_web_api_stays_on_the_cookie_app(front):
    assert _route(front, "/web/api/nope") == "web"
    assert _route(front, "/internal/preview-ask") == "web"


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_other_methods_keep_todays_answer(front, method):
    assert _route(front, "/nope", method) == "api"


@pytest.mark.parametrize("headers", [
    (), (("accept", "*/*"),), (("accept", "application/json"),),
    (("accept", HTML), ("authorization", "Bearer slc_x")), (("accept", HTML), ("authorization", ""))])
def test_non_browser_requests_keep_todays_answer(front, headers):
    assert _route(front, "/nope", headers=headers) == "api"


def test_no_proxy_unchanged(front):
    assert _route(front, "/nope", proxy=False) == "api"


def test_unknown_page_end_to_end(front):
    with TestClient(front) as c:
        r = c.get("/nope", headers={"Accept": HTML})
        assert r.status_code == 502 and r.text == "web app unavailable"  # proxied, upstream is down
        for path in ("/api", "/api/nope", "/openapi.json", "/internal/x"):
            r = c.get(path, headers={"Accept": HTML})
            assert r.status_code == 401 and r.json() == {"error": "unauthorized"}, path


@pytest.mark.parametrize("path", ["*", ""])
def test_path_without_slash_gets_the_api_answer(front, path):
    hits = []
    front.proxy = _Stub("proxy", hits)

    def call(app):
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
                 "scheme": "http", "path": path, "raw_path": path.encode(), "root_path": "",
                 "query_string": b"", "headers": [(b"host", b"testserver"), (b"accept", HTML.encode())],
                 "client": ("127.0.0.1", 1), "server": ("testserver", 80)}
        asyncio.run(app(scope, receive, send))
        return sent[0]["status"], b"".join(m.get("body", b"") for m in sent[1:])

    assert call(front) == call(front.api)
    assert hits == []
