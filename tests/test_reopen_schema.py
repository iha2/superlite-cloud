import pytest

from slcloud import migrate
from slcloud.config import load_settings
from slcloud.store import Store


def test_retain_default_12():
    assert load_settings({"SLCLOUD_MASTER_KEY": "k"}).retain_hours == 12


def test_retain_zero():
    assert load_settings({"SLCLOUD_MASTER_KEY": "k", "SLCLOUD_RETAIN_HOURS": "0"}).retain_hours == 0


@pytest.mark.parametrize("v", ["x", "-1", "1.5"])
def test_bad_retain_hours(v):
    with pytest.raises(ValueError, match="SLCLOUD_RETAIN_HOURS must be a whole number >= 0"):
        load_settings({"SLCLOUD_MASTER_KEY": "k", "SLCLOUD_RETAIN_HOURS": v})


def _check(st):
    assert migrate.has_column(st, "tasks", "retain_until") and migrate.has_column(st, "tasks", "reopens")
    st.exec("INSERT INTO tasks(id,workspace,status,owner,name) VALUES('t_n','w','done','m','x')")
    row = st.query("SELECT retain_until, reopens FROM tasks WHERE id='t_n'")[0]
    assert row["retain_until"] is None and row["reopens"] == 0


def test_migrate_adds_reopen_columns(tmp_path):
    fresh = Store(str(tmp_path / "a.db"), migrate=False)
    migrate.apply(fresh, str(tmp_path), "0.2.0")
    _check(fresh)
    old = Store(str(tmp_path / "b.db"), migrate=False)
    assert not migrate.has_column(old, "tasks", "reopens")
    migrate.apply(old, str(tmp_path), "0.2.0")
    _check(old)
    assert migrate.apply(old, str(tmp_path), "0.2.0") == []
