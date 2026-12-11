import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"
SHA_REF = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _runs(job: dict) -> list[str]:
    return [step["run"] for step in job["steps"] if "run" in step]


def test_web_job_steps():
    job = _workflow()["jobs"]["web"]
    assert job["defaults"]["run"]["working-directory"] == "web"
    setup = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/setup-node@")]
    assert len(setup) == 1
    assert str(setup[0]["with"]["node-version"]) == "22"
    assert _runs(job) == ["npm ci", "npx tsc --noEmit", "npx vitest run", "npx next build"]


def test_docker_builds_web():
    job = _workflow()["jobs"]["docker-build"]
    entries = {e["dockerfile"]: e["context"] for e in job["strategy"]["matrix"]["include"]}
    assert "Dockerfile.web" in entries
    assert any("docker build --file ${{ matrix.dockerfile }}" in run for run in _runs(job))


def test_docker_web_context_is_web_dir():
    """Dockerfile.web copies package.json from its context root, which only exists under web/ (as in compose)."""
    job = _workflow()["jobs"]["docker-build"]
    entries = {e["dockerfile"]: e["context"] for e in job["strategy"]["matrix"]["include"]}
    assert entries["Dockerfile.web"] == "web"
    assert entries["Dockerfile"] == entries["Dockerfile.worker"] == "."
    assert all(run.rstrip().endswith("${{ matrix.context }}") for run in _runs(job) if "docker build" in run)
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    assert compose["services"]["web"]["build"]["context"] == "./web"
    assert (ROOT / entries["Dockerfile.web"] / "package-lock.json").is_file()


def test_actions_pinned():
    uses = [
        step["uses"]
        for job in _workflow()["jobs"].values()
        for step in job["steps"]
        if "uses" in step
    ]
    assert uses
    for ref in uses:
        assert SHA_REF.fullmatch(ref), ref
