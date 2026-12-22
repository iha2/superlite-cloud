"""Deploy files: compose.yaml, Caddyfile and Dockerfile.worker.

These tests read the files as text or YAML. They never run docker or compose.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _compose() -> dict:
    return yaml.safe_load((ROOT / "compose.yaml").read_text())


def _worker_lines() -> list[str]:
    return (ROOT / "Dockerfile.worker").read_text().splitlines()


def test_port_local():
    server = _compose()["services"]["server"]
    assert server["ports"] == ["127.0.0.1:${SLCLOUD_PORT:-8787}:8787"]


def test_caddy_profile():
    caddy = _compose()["services"]["caddy"]
    assert caddy["profiles"] == ["https"]
    assert "SLCLOUD_DOMAIN" in caddy["environment"]


def test_caddy_reverse_proxy():
    text = (ROOT / "Caddyfile").read_text()
    assert "{$SLCLOUD_DOMAIN}" in text
    assert "reverse_proxy server:8787" in text


def test_cursor_pin():
    lines = _worker_lines()
    assert "ARG CURSOR_VERSION=2026.11.13-eacade1" in lines
    text = "\n".join(lines)
    assert "cursor.com/install" not in text


def test_superlite_pinned_to_release_tag():
    # The worker image and the Python dependency name the same superlite tag.
    lines = _worker_lines()
    assert "ARG SUPERLITE_VERSION=v4.5.0" in lines
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert "superlite @ git+https://github.com/iha2/superlite@v4.5.0" in pyproject


@pytest.mark.slow
@pytest.mark.skipif(shutil.which("caddy") is None, reason="caddy is not installed")
def test_caddy_validate():
    env = dict(os.environ, SLCLOUD_DOMAIN="pat.example.com")
    result = subprocess.run(
        ["caddy", "validate", "--config", str(ROOT / "Caddyfile"), "--adapter", "caddyfile"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


def _podman() -> dict:
    return yaml.safe_load((ROOT / "compose.podman.yaml").read_text())


def test_podman_override_disables_labels_on_bind_mounting_services():
    services = _podman()["services"]
    for name in ("server", "web", "worker"):
        assert services[name]["security_opt"] == ["label=disable"], name


def test_podman_override_keeps_docker_cli_in_worker():
    # The worker image ships only the Docker CLI; it talks to the Podman API socket.
    assert _podman()["services"]["worker"]["environment"]["SLCLOUD_DOCKER_BIN"] == "docker"
    assert "SLCLOUD_DOCKER_BIN=podman" not in (ROOT / "compose.podman.yaml").read_text()


def test_default_network_declared():
    # podman-compose refuses a service that lists `default` unless the file declares it.
    assert "default" in _compose()["networks"]


def test_podman_override_does_not_repeat_the_sandbox_subnet():
    # podman-compose appends merged ipam lists, so a repeated subnet makes the network twice
    # and the server fails to start ("File exists").
    assert "networks" not in _podman()


def test_env_example_leaves_compose_vars_commented():
    lines = (ROOT / ".env.example").read_text().splitlines()
    for var in ("SLCLOUD_PORT", "SLCLOUD_DOCKER_SOCK"):
        assert not any(l.startswith(f"{var}=") for l in lines), var
        assert any(l.startswith(f"# {var}=") for l in lines), var
