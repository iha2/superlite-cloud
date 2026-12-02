from pathlib import Path
import sys; sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_pages as cp
SITE = Path(__file__).resolve().parents[1]
GROUP, PAGES = "server", ["commands", "configuration", "podman", "backup", "https", "security"]
def test_pages_clean():
    docs = SITE / "src/content/docs"
    for p in PAGES:
        assert list((docs / GROUP).glob(p + ".md*")), p
    assert [x for x in cp.check(docs, SITE.parent) if f"/{GROUP}/" in x or x.startswith(GROUP)] == []
