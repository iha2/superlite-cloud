from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    return yaml.safe_load((ROOT / name).read_text())


def test_networks_defined_in_both_files():
    for f in ("compose.yaml", "compose.podman.yaml"):
        net = _load(f)["networks"]["slcloud-sandbox"]
        assert net["name"] == "slcloud-sandbox"
        assert net["ipam"]["config"][0]["subnet"] == "10.89.42.0/24"


def test_server_on_both_networks_worker_not_required():
    svc = _load("compose.yaml")["services"]
    assert set(svc["server"]["networks"]) == {"default", "slcloud-sandbox"}
    assert "networks" not in svc["worker"]


def test_env_passed_to_server_and_worker():
    svc = _load("compose.yaml")["services"]
    for name in ("server", "worker"):
        env = svc[name]["environment"]
        assert env["SLCLOUD_SANDBOX_NETWORK"] == "slcloud-sandbox"
        assert env["SLCLOUD_SANDBOX_SUBNET"] == "10.89.42.0/24"
        assert "SLCLOUD_PREVIEW_DOMAIN" in env


def test_caddyfile_preview_site_and_ask():
    text = (ROOT / "Caddyfile").read_text()
    assert "on_demand_tls" in text
    assert "ask http://server:8787/internal/preview-ask" in text
    assert "*.{$SLCLOUD_PREVIEW_DOMAIN} {" in text
    assert "on_demand" in text.split("*.{$SLCLOUD_PREVIEW_DOMAIN}")[1]
    env = _load("compose.yaml")["services"]["caddy"]["environment"]
    assert "SLCLOUD_PREVIEW_DOMAIN" in env
    assert text.count("reverse_proxy server:8787") == 2
