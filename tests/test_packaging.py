import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
TEXT_FILES = ["Dockerfile", "Dockerfile.web", "Dockerfile.worker", "compose.yaml", ".dockerignore", ".env.example"]


def _compose() -> dict:
    return yaml.safe_load((ROOT / "compose.yaml").read_text())


def test_compose_services():
    services = _compose()["services"]
    assert "server" in services
    assert "worker" in services
    assert "127.0.0.1:${SLCLOUD_PORT:-8787}:8787" in services["server"]["ports"]
    binds = {n: [str(v) for v in services[n]["volumes"] if "SLCLOUD_DATA" in str(v)]
             for n in ("server", "worker")}
    for mounts in binds.values():  # host path == container path, so sandboxes can bind it
        (src, dst), = [m.rsplit(":${", 1) for m in mounts]
        assert src.startswith("${SLCLOUD_DATA") and "${" + dst == src
    assert "slcloud-data" not in _compose().get("volumes", {})
    assert " ".join(services["worker"]["command"]) == "slcloud worker"


def test_pinned():
    text = (ROOT / "Dockerfile.worker").read_text()
    for name in ["CLAUDE_VERSION", "CODEX_VERSION", "GEMINI_VERSION", "SUPERLITE_VERSION"]:
        match = re.search(rf"^ARG {name}=(\S+)$", text, re.MULTILINE)
        assert match is not None, name
        assert match.group(1), name
    for name in TEXT_FILES:
        assert "latest" not in (ROOT / name).read_text().lower(), name


def test_superlite_release_tree_only():
    """The image holds superlite's export tree: no .git, and none of its export-ignore paths (bench, tests...)."""
    text = (ROOT / "Dockerfile.worker").read_text()
    step, = [s for s in re.split(r"^(?=[A-Z]+ )", text, flags=re.MULTILINE) if "${SUPERLITE_REPO}" in s and "clone" in s]
    assert "git clone --depth 1 --branch ${SUPERLITE_VERSION} ${SUPERLITE_REPO} /tmp/superlite" in step
    assert "git -C /tmp/superlite archive" in step
    assert "-C /opt/superlite" in step
    assert "rm -rf /tmp/superlite " in step  # in the same layer, or the clone still takes space


def test_sandbox_image_no_sock():
    services = _compose()["services"]
    mounting = [
        name
        for name, svc in services.items()
        if any("/var/run/docker.sock" in str(v) for v in svc.get("volumes", []))
    ]
    assert mounting == ["worker"]
    assert "docker.sock" not in (ROOT / "Dockerfile.worker").read_text()


def test_web_service_shape():
    compose = _compose()
    web = compose["services"]["web"]
    assert web["build"]["dockerfile"].endswith("Dockerfile.web")
    for key in ("ports", "volumes", "env_file"):
        assert key not in web, key
    assert web["environment"]["SLCLOUD_INTERNAL_URL"] == "http://server:8787"
    assert compose["services"]["server"]["environment"]["SLCLOUD_WEB_URL"] == "http://web:3000"


def test_web_image_pinned_nonroot():
    text = (ROOT / "Dockerfile.web").read_text()
    match = re.search(r"^ARG NODE_VERSION=(\d+\.\d+\.\d+)$", text, re.MULTILINE)
    assert match is not None
    assert text.count("FROM ") >= 2
    copies = re.findall(r"^COPY --from=\S+ (?:--chown=\S+ )?(\S+)", text, re.MULTILINE)
    assert sorted(copies) == ["/app/.next/standalone", "/app/.next/static", "/app/public"]
    assert re.search(r"^USER node$", text, re.MULTILINE)
    assert text.index("USER node") > text.rindex("COPY --from")
    assert "apt-get" not in text and "docker.sock" not in text


def test_python_image_node_free_and_ignore():
    assert "node" not in (ROOT / "Dockerfile").read_text().lower()
    ignore = (ROOT / ".dockerignore").read_text().split()
    for name in ("web/node_modules", "web/.next", "docs-site"):
        assert name in ignore


def test_worker_curl_retries_and_timeouts():
    lines = [l for l in (ROOT / "Dockerfile.worker").read_text().splitlines() if "curl -" in l]
    assert lines
    for line in lines:
        assert "--retry 3" in line and "--connect-timeout 20" in line, line
    cursor = [l for l in lines if "downloads.cursor.com" in l]
    assert len(cursor) == 1
    assert "--retry-delay 5" in cursor[0] and "--max-time 900" in cursor[0]
