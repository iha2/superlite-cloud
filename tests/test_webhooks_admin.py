"""Webhook admin: list hides secrets, remove is scoped and audited, test_hook refuses private hosts."""
import socket

import pytest

from slcloud import migrate, webhooks
from slcloud.errors import NotFound, Rejected
from slcloud.store import Store


@pytest.fixture
def st(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    migrate.apply(s, str(tmp_path), "0.0.0")
    s.exec("INSERT INTO webhooks(id,workspace,url,secret) VALUES('h1','demo','https://hooks.example.com/x','SIGNSECRET')")
    return s


def fake_resolver(ip):
    return lambda host, port, proto=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]


class Resp:
    status_code = 200


def test_secret_hidden(st):
    out = webhooks.list_hooks(st, "demo")
    assert [h["id"] for h in out] == ["h1"] and out[0]["url"] == "https://hooks.example.com/x"
    assert "SIGNSECRET" not in repr(out) and "secret" not in out[0]
    assert webhooks.list_hooks(st, "other") == []


def test_test_ssrf(st):
    calls = []
    post = lambda *a, **k: calls.append((a, k)) or Resp()
    for ip in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "192.168.1.1", "::1", "::ffff:127.0.0.1"):
        with pytest.raises(Rejected):
            webhooks.test_hook(st, "demo", "h1", post=post, resolve=fake_resolver(ip))
    st.exec("UPDATE webhooks SET url='ftp://example.com/x'")
    with pytest.raises(Rejected):
        webhooks.test_hook(st, "demo", "h1", post=post, resolve=fake_resolver("93.184.216.34"))
    assert calls == []
    st.exec("UPDATE webhooks SET url='https://hooks.example.com/x'")
    assert webhooks.test_hook(st, "demo", "h1", post=post, resolve=fake_resolver("93.184.216.34")) == {"ok": True, "status": 200}
    (a, k), = calls
    assert k["timeout"] == 5 and k["follow_redirects"] is False
    assert k["headers"]["X-Slcloud-Signature"].startswith("sha256=")
    with pytest.raises(NotFound):
        webhooks.test_hook(st, "other", "h1", post=post, resolve=fake_resolver("93.184.216.34"))


def test_remove_scoped_and_audited(st):
    with pytest.raises(NotFound):
        webhooks.remove_hook(st, "demo", "nope", "m1")
    with pytest.raises(NotFound):
        webhooks.remove_hook(st, "other", "h1", "m1")
    webhooks.remove_hook(st, "demo", "h1", "m1")
    assert webhooks.list_hooks(st, "demo") == []
    rows = st.query("SELECT actor, workspace, action, target, detail FROM audit")
    assert rows == [{"actor": "m1", "workspace": "demo", "action": "webhook.remove", "target": "h1", "detail": ""}]


V4, V6 = "93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"


def _two_family_resolver(host, port, proto=0):
    """getaddrinfo order: IPv4 first, then IPv6 (a string sort would put the IPv6 address first)."""
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (V4, port)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (V6, port, 0, 0))]


def test_public_url_keeps_resolver_order():
    assert V6 < V4  # the old sorted(addrs)[0] picked this one
    assert webhooks._public_url("https://hooks.example.com/x", _two_family_resolver) == V4
    assert webhooks._public_addrs("https://hooks.example.com/x", _two_family_resolver) == [V4, V6]


def test_hook_tries_next_address_when_first_unreachable(st):
    tried = []

    def post(url, **kw):
        tried.append(url)
        if V4 in url:
            raise OSError("no route")
        return Resp()

    assert webhooks.test_hook(st, "demo", "h1", post=post, resolve=_two_family_resolver) == {"ok": True, "status": 200}
    assert tried == [f"https://{V4}/x", f"https://[{V6}]/x"]


def test_notifier_delivers_to_first_address_and_falls_back(st):
    from types import SimpleNamespace
    task = SimpleNamespace(workspace="demo", status="done", public=lambda: {"id": "t"})
    tried = []
    webhooks.Notifier(st, post=lambda url, **kw: tried.append(url) or Resp(), resolve=_two_family_resolver)(task)
    assert tried == [f"https://{V4}/x"]  # delivered on the first address; the second is not tried
    tried.clear()

    def post(url, **kw):
        tried.append(url)
        if len(tried) == 1:
            raise OSError("no route")
        return Resp()

    webhooks.Notifier(st, post=post, resolve=_two_family_resolver)(task)
    assert tried == [f"https://{V4}/x", f"https://[{V6}]/x"]
    assert st.query("SELECT last_status FROM webhooks")[0]["last_status"] == 200


def test_private_address_still_blocks_when_mixed(st):
    mixed = lambda host, port, proto=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (V4, port)),
                                         (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]
    with pytest.raises(Rejected):
        webhooks.test_hook(st, "demo", "h1", post=lambda *a, **k: Resp(), resolve=mixed)
