"""Screens: the nine PNGs each have a source, every image resolves, none is too big."""
import importlib.util
import re
import shutil
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parent.parent
P = SITE / "scripts/screens.py"
spec = importlib.util.spec_from_file_location("screens", P)
screens = importlib.util.module_from_spec(spec)
spec.loader.exec_module(screens)

DOCS = SITE / "src" / "content" / "docs"
SOURCES = SITE / "screens"
ASSETS = SITE / "src" / "assets" / "screens"
MAX_BYTES = 250_000
IMAGE = re.compile(r"!\[[^\]]*\]\(([^)\s]+\.(?:png|jpg|jpeg|gif|webp|svg))\)")
EXPECTED = {
    "slcloud-init", "cloud-login", "submit-task", "runs-list", "watch-pane",
    "attach-nudge", "give-run", "run-branch", "signin-page",
}
# the sources and PNGs arrive in T11; until then those checks skip
built = pytest.mark.skipif(not (SOURCES.is_dir() and any(ASSETS.glob("*.png"))), reason="screens not built yet (T11)")


def _pages():
    return sorted(list(DOCS.rglob("*.md")) + list(DOCS.rglob("*.mdx")))


def test_parse_header():
    s = screens.parse("title: T\nins: 1\nmark: 2-3\nwords: a|b\n---\nx\ny\nz")
    assert s["title"] == "T" and s["ins"] == {1} and s["mark"] == {2, 3}
    assert s["words"] == ["a", "b"] and s["lines"] == ["x", "y", "z"]


def test_parse_graph_relative_to_base():
    s = screens.parse("graph: g.svg\n---\nx", Path("/a"))
    assert s["graph"] == Path("/a/g.svg")


def test_chrome_env(monkeypatch):
    monkeypatch.setenv("CHROME", "/x/chrome")
    assert screens.chrome_path() == "/x/chrome"


def test_wsl_default(monkeypatch):
    monkeypatch.delenv("CHROME", raising=False)
    monkeypatch.setattr(screens, "_is_wsl", lambda: True)
    assert screens.chrome_path().endswith("Chrome/Application/chrome.exe")


def test_win_paths(monkeypatch):
    monkeypatch.setattr(screens, "_is_wsl", lambda: True)
    monkeypatch.setattr(screens, "_wslpath", lambda p: "C:\\t\\" + Path(p).name)
    assert screens.arg_path("/tmp/a.html", exe="chrome.exe") == "C:\\t\\a.html"
    assert screens.arg_path("/tmp/a.html", exe="/usr/bin/chromium") == "/tmp/a.html"


def test_terminal_html_is_utf8_and_sized():
    doc, w, h = screens.terminal_html(screens.parse("title: é\n---\n❯ slcloud init\nok"))
    assert "charset=utf-8" in doc and "❯" in doc and w >= 720 and h > 0


def test_render_one_screen_when_chrome_and_pillow_exist(tmp_path):
    pytest.importorskip("PIL")
    exe = screens.chrome_path()
    if not (Path(exe).exists() or shutil.which(exe)):
        pytest.skip("Chrome not installed")
    # a Windows Chrome reads only /mnt/c, so keep output under the site folder
    out_dir = SITE / "_test_out" if exe.lower().endswith(".exe") else tmp_path
    try:
        doc, w, h = screens.terminal_html(screens.parse("title: t\n---\n❯ slcloud init"))
        out = out_dir / "t.png"
        screens.shoot(doc, w, h, out)
        assert out.stat().st_size > 1000
    finally:
        shutil.rmtree(SITE / "_test_out", ignore_errors=True)


@built
def test_exactly_the_eight_sources_exist():
    assert {p.stem for p in SOURCES.glob("*.txt")} == EXPECTED - {"signin-page"}
    assert not [p for p in SOURCES.rglob("*") if p.is_dir()], "sources are flat"


@built
def test_every_source_has_its_png():
    missing = [p.name for p in SOURCES.glob("*.txt") if not (ASSETS / f"{p.stem}.png").exists()]
    assert missing == []
    assert {p.stem for p in ASSETS.rglob("*.png")} == EXPECTED


@built
def test_every_image_in_the_docs_exists():
    seen = 0
    for page in _pages():
        for target in IMAGE.findall(page.read_text(encoding="utf-8")):
            seen += 1
            assert (page.parent / target).resolve().exists(), (page.name, target)
    assert seen > 0


@built
def test_every_screen_png_is_at_most_250_kb():
    big = [(p.name, p.stat().st_size) for p in ASSETS.rglob("*.png") if p.stat().st_size > MAX_BYTES]
    assert big == []


def test_exe_path_unchanged_off_wsl(monkeypatch):
    monkeypatch.setattr(screens, "_is_wsl", lambda: False)

    def boom(p):
        raise AssertionError("wslpath called")

    monkeypatch.setattr(screens, "_wslpath", boom)
    assert screens.arg_path("C:/x/a.html", "chrome.exe") == "C:/x/a.html"
