from pathlib import Path
SITE = Path(__file__).resolve().parents[1]
NAMES = ["slcloud-init", "cloud-login", "submit-task", "runs-list", "watch-pane", "attach-nudge", "give-run", "run-branch", "signin-page"]
def test_screens_present():
    for n in NAMES:
        png = SITE / "src/assets/screens" / f"{n}.png"
        assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n", n
        if n != "signin-page":
            assert "---" in (SITE / "screens" / f"{n}.txt").read_text()
