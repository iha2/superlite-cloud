"""The worker service gets time to stop its runs. Reads compose.yaml only; never runs compose."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_stop_grace_period():
    worker = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]["worker"]
    assert worker["stop_grace_period"] == "30s"
