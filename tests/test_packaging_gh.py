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


def test_bkt_pinned_arg():
    assert "ARG BKT_VERSION=0.43.1" in DOCKERFILE.read_text().splitlines()


def test_bkt_sha256_checked():
    text = DOCKERFILE.read_text()
    assert "sha256sum -c -" in text
    assert "555dad2d3062a46e85b58b1a6bfc7842f8eda3ec2f3032faf59e4986db78d741" in text
    assert "adc9abe21975cf0b01dde35b4211dfb220bf45ed3b1fcf0c93dabff4118503d5" in text
    assert "dpkg --print-architecture" in text
    assert text.index("sha256sum -c -") < text.index("apt-get install -y /tmp/bkt.deb")


def test_bkt_version_check():
    lines = DOCKERFILE.read_text().splitlines()
    assert "RUN bkt --version" in lines
    assert lines.index("RUN bkt --version") > lines.index("RUN gh --version")


def test_bkt_curl_retry():
    lines = [l for l in DOCKERFILE.read_text().splitlines() if "bitbucket-cli/releases" in l]
    assert lines and all("--retry 3" in l and "--connect-timeout 20" in l for l in lines)
    assert "BKT_HOST" in DOCKERFILE.read_text()
