from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[1] / "Dockerfile.worker"


def test_gh_installed_and_checked():
    text = DOCKERFILE.read_text()
    assert "cli.github.com/packages" in text
    assert "RUN gh --version" in text.splitlines()
    assert text.index("RUN gh --version") > text.index("cli.github.com/packages")


def test_curl_lines_retry():
    lines = [l for l in DOCKERFILE.read_text().splitlines() if "curl -" in l and not l.lstrip().startswith("#")]
    assert lines
    for line in lines:
        assert "--retry 3" in line and "--connect-timeout 20" in line, line
