from pathlib import Path
SITE = Path(__file__).resolve().parent.parent
def test_config_base():
    t = (SITE / "astro.config.mjs").read_text()
    assert 'base: "/superlite-cloud"' in t and 'title: "superlite cloud"' in t
    for g in ('"start"', '"use"', '"run"', '"server"', '"reference"'):
        assert g in t
def test_workflow_branch():
    t = (SITE / ".github/workflows/deploy.yml").read_text()
    assert "branches: [site]" in t and "path: _main" in t
def test_css_and_logo():
    assert "--sl-color-accent: #6366f1" in (SITE / "src/styles/custom.css").read_text()
    assert (SITE / "src/assets/logo.svg").read_text().lstrip().startswith("<svg")
