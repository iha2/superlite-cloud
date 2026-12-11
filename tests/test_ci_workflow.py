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
    assert "Dockerfile.web" in job["strategy"]["matrix"]["dockerfile"]
    assert any("docker build --file ${{ matrix.dockerfile }}" in run for run in _runs(job))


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
