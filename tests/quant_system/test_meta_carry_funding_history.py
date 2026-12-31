"""只使用虚构的公开行情和临时账本。"""
from datetime import datetime, timezone

import pytest

from quant_system.venues.perps.binance_perp import BinanceOmniAdapter
from tests.quant_system.test_meta_carry_paper_orders import SYM
from tests.quant_system import test_meta_carry_paper_orders as orders

market = orders.market
from tests.quant_system.test_p5_crypto_meta_carry_and_drift import _FakeMetaCarry4hAdapter

HOUR = 3_600_000
END = 1704067200000


def load(rate_rows, now=END + 500, interval=28_800, calls=None):
    venue = BinanceOmniAdapter(clock=lambda: datetime.fromtimestamp(now / 1000, timezone.utc))
    def history(path, query):
        assert path == "/fapi/v1/fundingRate" and query["symbol"] == SYM
        assert query["endTime"] <= now
        if calls is not None:
            calls.append(dict(query))
        return rate_rows[:query["limit"]]
    venue.futures._public_request = history
    closes = [END - 4*HOUR*i for i in range(359, -1, -1)]
    return venue.settled_funding_4h(SYM, closes, now, interval)


def rows():
    return [dict(symbol=SYM, fundingTime=END-i*8*HOUR+30, fundingRate=str(.0001*(i%3)))
            for i in range(180, -1, -1)]


def test_reported_zero_is_data_and_fractional_seconds_are_respected():
    rates = load(rows())
    assert len(rates) == 360
    # 倒数第三根收盘以后 30 毫秒公布的费率只能从下一根起使用。
    assert rates[-3:] == [.0002, .0001, 0.]


@pytest.mark.parametrize("field,value", [
    ("symbol", "OTHER"), ("fundingRate", None), ("fundingRate", True),
    ("fundingRate", "nan"), ("fundingRate", "Infinity"), ("fundingTime", END+501),
    ("fundingTime", float(END)), ("fundingTime", END-8*HOUR+30), ("rateType","Special"),
])
def test_invalid_record_blocks_the_whole_target(field, value):
    raw = rows()
    raw[-1][field] = value
    assert load(raw) is None


@pytest.mark.parametrize("drop", [0, 90, -1])
def test_missing_source_is_never_filled_with_zero(drop):
    raw = rows()
    del raw[drop]
    assert load(raw) is None


def test_input_cannot_change_before_its_release():
    raw = rows()
    assert load(raw, END + 29) is None
    assert load(raw[:-1], END + 29) is None
    assert load(raw, END + 30)[-1] == 0.


def test_unavailable_rate_does_not_cancel_a_protective_stop(market, monkeypatch):
    market.maker = False
    assert market.run(0)["opened"]
    monkeypatch.setattr(_FakeMetaCarry4hAdapter, "settled_funding_4h", lambda *a: None, raising=False)
    market.mark = market.price = 90
    res = market.run(5)
    assert res["state"]["closed_trades"] and not res["opened"]
    assert res["meta_carry_summary"]["error"] == "funding_history_unavailable"


def test_missing_archive_does_not_turn_a_held_position_into_an_exit(market, monkeypatch):
    market.maker = False
    assert market.run(0)["opened"]
    monkeypatch.setattr(_FakeMetaCarry4hAdapter, "settled_funding_4h", lambda *a: None, raising=False)
    market.target = 0.
    row = market.run(14401)
    assert not row["meta_carry_summary"]["ok"]
    assert row["state"]["positions"] and not row["state"]["closed_trades"]
    assert not row["opened"]


@pytest.mark.parametrize("period", [1, 2, 4, 8])
def test_a_missing_payment_is_not_a_change_of_interval(period):
    raw = [dict(symbol=SYM, fundingTime=END-i*HOUR, fundingRate="0")
           for i in reversed(range(0, 1445, period))]
    closes = [END - 4*HOUR*i for i in range(359, -1, -1)]
    venue = BinanceOmniAdapter(clock=lambda: datetime.fromtimestamp(END/1000, timezone.utc))

    def published(path, query):
        return [r for r in raw if query["startTime"] <= r["fundingTime"] <= query["endTime"]][:query["limit"]]

    venue.futures._public_request = published
    assert venue.settled_funding_4h(SYM, closes, END+1, period*3600) == [0.] * 360
    raw.pop(-1 - (4 // period if period < 8 else 1))
    assert venue.settled_funding_4h(SYM, closes, END+1, period*3600) is None


def test_wrong_container_is_not_a_sequence_of_rates(market, monkeypatch):
    monkeypatch.setattr(_FakeMetaCarry4hAdapter, "settled_funding_4h", lambda *a: {0: .0001}, raising=False)
    assert market.run(0)["meta_carry_summary"]["error"] == "funding_history_unavailable"


def test_a_slow_query_cannot_consume_the_four_hour_opportunity(market, monkeypatch):
    from datetime import timedelta
    from quant_system.prism_core.alpha_x import crypto_runner
    from tests.quant_system.test_meta_carry_paper_orders import T

    class Slow(datetime):
        elapsed = 0

        @classmethod
        def now(cls, tz=None):
            return T + timedelta(seconds=cls.elapsed)

    def rates(*args):
        Slow.elapsed = 61
        return [0.]

    with monkeypatch.context() as ctx:
        ctx.setattr(crypto_runner, "datetime", Slow)
        ctx.setattr(_FakeMetaCarry4hAdapter, "settled_funding_4h", rates, raising=False)
        first = market.run(0, realtime=True)
    assert not first["meta_carry_summary"]["rebalanced"]
    assert first["meta_carry_summary"]["error"] == "signal_quote_expired"
    assert not first["state"]["meta_carry_pending"]
    assert market.run(65)["state"]["meta_carry_pending"]


def test_slow_history_cannot_overwrite_a_concurrent_stop(market, monkeypatch):
    import json
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from tests.quant_system.test_meta_carry_data_clock import _fast

    reading, release = Event(), Event()
    market.maker = False
    assert market.run(0)["opened"]

    def archive(*args):
        reading.set()
        assert release.wait(5)
        return [0.]

    monkeypatch.setattr(_FakeMetaCarry4hAdapter, "settled_funding_4h", archive, raising=False)
    with ThreadPoolExecutor(max_workers=2) as workers:
        previous = workers.submit(market.run, 5)
        try:
            assert reading.wait(3)
            after = workers.submit(_fast, market, 10, 10).result(3)
            assert after["closed_trades"] and not after["positions"]
        finally:
            release.set()
        assert previous.result(3)["error"] == "PAPER_STATE_CHANGED"
    assert json.loads(market.state.read_bytes()) == after


@pytest.mark.parametrize("overlap", [False, "history", "bars"])
def test_a_later_rebound_cannot_erase_a_stop(market, monkeypatch, overlap):
    import json
    from concurrent.futures import ThreadPoolExecutor
    from tests.quant_system.test_meta_carry_data_clock import _fast

    market.maker = False
    assert market.run(0)["opened"]
    market.price = market.mark = 90.

    def recovery():
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(_fast, market, 10, 10, 100.).result(3)

    def load_history(*args):
        if overlap=="history":
            recovery()
        return [0.]

    monkeypatch.setattr(_FakeMetaCarry4hAdapter, "settled_funding_4h", load_history, raising=False)
    from quant_system.prism_core.alpha_x import crypto_runner
    read_bars = crypto_runner._collect_meta_carry_4h_panel

    def delayed_bars(*args, **kwargs):
        if overlap == "bars" and kwargs.get("symbols"):
            recovery()
        return read_bars(*args, **kwargs)

    monkeypatch.setattr(crypto_runner, "_collect_meta_carry_4h_panel", delayed_bars)
    answer = market.run(5)
    if not overlap:
        recovery()
    if not answer["ok"]:
        assert answer["error"] == "PAPER_STATE_CHANGED"
    state = json.loads(market.state.read_bytes())
    assert len(state["closed_trades"]) == 1 and not state["positions"]
    assert state["closed_trades"][0]["reason"] == "SERVER_STOP_MARKET"
