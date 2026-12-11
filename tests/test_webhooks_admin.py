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
