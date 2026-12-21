from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs-site/src/content/docs"


def _read(name: str) -> str:
    return (DOCS / name).read_text()


def test_pages_mention():
    assert "git-token set github" in _read("reference/cli.md")
    assert "/api/git-hosts" in _read("reference/rest.md")
    sandbox = _read("run/sandbox-and-keys.mdx")
    assert "GH_TOKEN" in sandbox and "Pull requests" in sandbox
    config = _read("server/configuration.mdx")
    assert "SLCLOUD_GITHUB_CLIENT_ID" in config
    assert "/web/api/git-hosts/github/callback" in config
