import pytest

from slcloud import capacity
from slcloud.config import load_settings

BASE = {"SLCLOUD_MASTER_KEY": "k"}


def test_explicit_value_wins():
    assert capacity.limit(2, (4, 4100000000)) == (2, "SLCLOUD_MAX_RUNS")


def test_floor():
    assert capacity.limit(None, (4, 4100000000)) == (10, "automatic, 4 CPUs and 4.1 GB")


def test_unknown_machine():
    assert capacity.limit(None, None) == (10, "automatic, machine size unknown")


def test_big_machine():
    assert capacity.limit(None, (64, 256000000000))[0] == 32


def test_memory_bound():
    assert capacity.limit(None, (64, 60000000000))[0] == 15


def test_limit_ignores_environment(monkeypatch):
    monkeypatch.setenv("SLCLOUD_MAX_RUNS", "3")
    assert capacity.limit(None, None)[0] == 10


@pytest.mark.parametrize("raw, want", [(None, None), ("", None), ("  ", None), ("7", 7), (" 12 ", 12)])
def test_setting(raw, want):
    env = BASE if raw is None else {**BASE, "SLCLOUD_MAX_RUNS": raw}
    assert load_settings(env).max_runs == want


@pytest.mark.parametrize("value", ["0", "abc", "-1", "2.5"])
def test_bad_setting(value):
    with pytest.raises(ValueError) as err:
        load_settings({**BASE, "SLCLOUD_MAX_RUNS": value})
    assert str(err.value) == "SLCLOUD_MAX_RUNS must be a whole number >= 1"
