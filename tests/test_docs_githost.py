from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs-site/src/content/docs"

BITBUCKET_SCOPES = (
    "read:user:bitbucket",
    "read:repository:bitbucket",
    "write:repository:bitbucket",
    "read:pullrequest:bitbucket",
    "write:pullrequest:bitbucket",
)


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


def test_docs_bitbucket_scopes():
    sandbox = _read("run/sandbox-and-keys.mdx")
    assert "Create API token with scopes" in sandbox
    for scope in BITBUCKET_SCOPES:
        assert scope in sandbox


def test_docs_bitbucket_email_flag():
    assert "git-token set bitbucket --email" in _read("reference/cli.md")


def test_docs_bkt_env():
    sandbox = _read("run/sandbox-and-keys.mdx")
    for var in ("BKT_HOST", "BKT_TOKEN", "BKT_USERNAME"):
        assert var in sandbox


def test_docs_no_bitbucket_oauth():
    rest = _read("reference/rest.md")
    connect = [line for line in rest.splitlines() if "git-hosts/bitbucket/connect" in line]
    assert connect and "404" in connect[0]
    assert "Bitbucket has no OAuth" in _read("server/configuration.mdx")


def test_docs_list_fields():
    line = next(l for l in _read("reference/rest.md").splitlines() if l.startswith("| `GET /api/git-hosts`"))
    for field in ("host", "last4", "login", "source", "expires_at", "set_at"):
        assert field in line


def test_docs_redaction_prefixes():
    line = next(l for l in _read("run/sandbox-and-keys.mdx").splitlines() if "Masked everywhere" in l)
    for prefix in ("ATATT", "github_pat_", "gho_", "ghu_", "ghs_", "ghr_"):
        assert f"`{prefix}" in line
    assert "`ghp_` keys become `[redacted]`" in line


def test_docs_repo_env_and_push():
    sandbox = _read("run/sandbox-and-keys.mdx")
    for var in ("GH_REPO", "BKT_WORKSPACE", "BKT_REPO"):
        assert var in sandbox
    assert "push` from the sandbox goes to the hosted repo" in sandbox
