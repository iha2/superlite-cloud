from pathlib import Path
F = Path(__file__).resolve().parents[1] / "research/facts-use-run.md"
def test_facts_use_run():
    t = F.read_text()
    for h in ("## Login", "## Asking for a run", "## Commands", "## Ownership", "## Run lifecycle", "## Repo cache", "## Names", "## Sandbox and keys", "## Live events"):
        assert h in t
    assert t.count("src/slcloud/") >= 15
