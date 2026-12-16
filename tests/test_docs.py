from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_readme_commands():
    text = (ROOT / "README.md").read_text()
    for command in [
        "docker compose up",
        "slcloud init",
        "slcloud key set",
        "slcloud connect",
        "slcloud sync",
    ]:
        assert command in text, command


def test_readme_token_create_before_connect():
    text = (ROOT / "README.md").read_text()
    assert "slcloud token create <workspace> <role>" in text
    assert text.index("slcloud token create") < text.index("slcloud connect")


def test_master_key_generation_documented():
    assert "openssl rand -hex 32" in (ROOT / "SECURITY.md").read_text()
    assert "openssl rand -hex 32" in (ROOT / ".env.example").read_text()


def test_license_mit():
    text = (ROOT / "LICENSE").read_text()
    assert "MIT License" in text
    assert "Permission is hereby granted, free of charge" in text


def test_security_mentions():
    text = (ROOT / "SECURITY.md").read_text()
    assert "--bare" in text
    assert "docker.sock" in text
    assert "API key" in text


def test_podman_chcon_uses_env_and_compose_defaults():
    # .env is read by compose, not the shell: load it, then fall back to compose's defaults.
    text = (ROOT / "README.md").read_text()
    assert "set -a; . ./.env; set +a" in text
    assert 'chcon -R -t container_file_t "${SLCLOUD_DATA:-/srv/slcloud/data}" "${SLCLOUD_WORK:-/srv/slcloud/work}"' in text
    assert 'container_file_t "$SLCLOUD_DATA"' not in text


def test_port_change_tells_users_to_match_slcloud_url():
    # Browser writes are origin-checked against SLCLOUD_URL, so it must follow SLCLOUD_PORT.
    hint = "SLCLOUD_URL=http://localhost:<SLCLOUD_PORT>"
    assert hint in (ROOT / "README.md").read_text()
    assert hint in (ROOT / ".env.example").read_text()


def test_rootless_podman_dirs_owned_by_user():
    text = (ROOT / "README.md").read_text()
    assert 'sudo chown -R "$USER": "${SLCLOUD_DATA:-/srv/slcloud/data}" "${SLCLOUD_WORK:-/srv/slcloud/work}"' in text
