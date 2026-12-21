import pytest

from slcloud import metrics, migrate, repos
from slcloud.engine import Engine
from slcloud.errors import NotFound
from slcloud.store import Store

WS = "w_1"


@pytest.fixture
def env(tmp_path):
    st = Store(str(tmp_path / "s.db"))
    migrate.apply(st, str(tmp_path), "t")
    repos.add_repo(st, WS, "https://github.com/a/b", "m_1")
    t = Engine(st).submit(WS, "https://github.com/a/b", "p", "claude", "main", owner="m_1", name="run1")
    st.exec("UPDATE tasks SET status='done', updated=? WHERE id=?", ("2099-01-01T00:00:00+00:00", t.id))
    st.exec("UPDATE tasks SET created='2099-01-01T00:00:00+00:00', updated='2099-01-01T00:03:00+00:00' WHERE id=?", (t.id,))
    return st, t.id


def row(st, tid):
    return st.query("SELECT * FROM run_metrics WHERE task=?", (tid,))


def test_cost_rounding(env):
    st, tid = env
    metrics.set_price(st, "gpt-5", 2.0, 8.0, "op")
    out = metrics.record_run(st, tid, {"model": "gpt-5", "input_tokens": 1000, "output_tokens": 200, "cost_usd": None})
    assert out == {"task": tid, "model": "gpt-5", "input_tokens": 1000, "output_tokens": 200,
                   "cost_usd": 0.0036, "cost_source": "price"}
    out = metrics.record_run(st, tid, {"model": "gpt-5", "input_tokens": 1, "output_tokens": 1})
    assert out["cost_usd"] == 0.00001
    out = metrics.record_run(st, tid, {"model": "gpt-5", "input_tokens": 1, "output_tokens": 0})
    assert out["cost_usd"] == 0.000002
    out = metrics.record_run(st, tid, {"model": "gpt-5", "input_tokens": -50, "output_tokens": -5, "cost_usd": -3})
    assert out["cost_usd"] == 0.0 and out["input_tokens"] == 0 and row(st, tid)[0]["cost_usd"] == 0.0
    out = metrics.record_run(st, tid, {"cost_usd": 0.05, "model": "x"})
    assert out["cost_source"] == "reported" and out["cost_usd"] == 0.05
    assert metrics.record_run(st, tid, {"cost_usd": 0.1234567})["cost_usd"] == 0.123457


def test_unknown_model(env):
    st, tid = env
    out = metrics.record_run(st, tid, {"model": "mystery", "input_tokens": 5, "output_tokens": 5})
    assert out["cost_usd"] is None and out["cost_source"] == "none"
    assert row(st, tid)[0]["cost_usd"] is None
    out = metrics.record_run(st, tid, None)
    assert out == {"task": tid, "model": None, "input_tokens": 0, "output_tokens": 0, "cost_usd": None,
                   "cost_source": "none"}
    metrics.record_run(st, tid, {"model": "nan", "cost_usd": float("nan")})
    assert row(st, tid)[0]["cost_usd"] is None


def test_idempotent_record(env):
    st, tid = env
    metrics.record_run(st, tid, {"model": "m", "input_tokens": 1})
    metrics.record_run(st, tid, {"model": "m", "input_tokens": 9})
    r = row(st, tid)
    assert len(r) == 1 and r[0]["tokens_in"] == 9
    assert (r[0]["workspace"], r[0]["started_by"], r[0]["outcome"], r[0]["total_min"]) == (WS, "m_1", "done", 3.0)
    with pytest.raises(NotFound):
        metrics.record_run(st, "t_nope", None)


def test_price_change_not_retroactive(env):
    st, tid = env
    metrics.set_price(st, "m", 1, 1, "op")
    metrics.record_run(st, tid, {"model": "m", "input_tokens": 1_000_000})
    metrics.set_price(st, "m", 100, 100, "op2")
    assert row(st, tid)[0]["cost_usd"] == 1.0
    assert metrics.list_prices(st) == [{"model": "m", "input_per_mtok": 100.0, "output_per_mtok": 100.0,
                                        "updated_by": "op2", "updated_at": metrics.list_prices(st)[0]["updated_at"]}]


@pytest.mark.parametrize("model,i,o", [("m", -1, 8), ("m", 1, -0.1), ("", 1, 1), ("m", float("nan"), 1),
                                       ("m", "2", 1), ("m", float("inf"), 1)])
def test_set_price_rejects(env, model, i, o):
    st, _ = env
    with pytest.raises(metrics.BadRequest):
        metrics.set_price(st, model, i, o, "op")
    assert metrics.list_prices(st) == []


@pytest.mark.parametrize("usage,source", [
    ({"model": "x", "input_tokens": 10, "output_tokens": 1, "cost_usd": 0.05}, "reported"),
    ({"model": "gpt-5", "input_tokens": 1000, "output_tokens": 200}, "price")])
def test_saved_last_attempt_keeps_its_cost_source(env, usage, source):
    """The worker saves the last attempt with the terminal transition and passes None: no empty
    stand-in attempt may turn the source into "mixed"."""
    st, tid = env
    metrics.set_price(st, "gpt-5", 2.0, 8.0, "op")
    metrics.save_usage(st, tid, usage)
    out = metrics.record_run(st, tid, None)
    assert out["cost_source"] == source and out["input_tokens"] == usage["input_tokens"]


def test_no_usage_at_all_is_none(env):
    st, tid = env
    assert metrics.record_run(st, tid, None)["cost_source"] == "none"
