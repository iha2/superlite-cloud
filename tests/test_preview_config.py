import sqlite3

from slcloud import migrate
from slcloud.config import load_settings
from slcloud.store import Store


def test_preview_domain_defaults():
    assert load_settings({"SLCLOUD_MASTER_KEY": "k", "SLCLOUD_URL": "https://cloud.example.com"}).preview_domain == "preview.cloud.example.com"
    s = load_settings({"SLCLOUD_MASTER_KEY": "k"})
    assert s.preview_domain == "preview.localhost" and s.sandbox_network == "" and s.sandbox_subnet == ""
    assert load_settings({"SLCLOUD_MASTER_KEY": "k", "SLCLOUD_URL": "http://localhost:8787"}).preview_domain == "preview.localhost"


def test_preview_env():
    s = load_settings({"SLCLOUD_MASTER_KEY": "k", "SLCLOUD_PREVIEW_DOMAIN": "p.x.io",
                       "SLCLOUD_SANDBOX_NETWORK": "slcloud-sandbox", "SLCLOUD_SANDBOX_SUBNET": "10.89.42.0/24"})
    assert (s.preview_domain, s.sandbox_network, s.sandbox_subnet) == ("p.x.io", "slcloud-sandbox", "10.89.42.0/24")


def _has(st):
    return any(r["name"] == "sandboxes" for r in st.query("SELECT name FROM sqlite_master WHERE type='table'"))


def test_sandboxes_table(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    assert _has(st)
    st.exec("DROP TABLE sandboxes")
    assert not _has(st)
    migrate.apply(st, str(tmp_path), "9.9.9")
    assert _has(st)
