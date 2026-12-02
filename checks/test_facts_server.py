from pathlib import Path
F = Path(__file__).resolve().parents[1] / "research/facts-server-reference.md"
def test_facts_server():
    t = F.read_text()
    for h in ("## Install", "## Podman", "## slcloud commands", "## Settings", "## Backup", "## HTTPS", "## Security", "## MCP tools", "## REST routes"):
        assert h in t
    for n in ("submit_task", "give_run", "/api/tasks", "SLCLOUD_DOCKER_BIN", "slcloud restore"):
        assert n in t
