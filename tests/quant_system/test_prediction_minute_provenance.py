"""合成行情回放，不连接市场、不写正式报告。"""

import json
from datetime import datetime, timedelta, timezone

import pytest

from quant_system.prediction import calibration_engine as engine
from quant_system.prediction import crypto_short_pricer as price
from quant_system.prism_core.realtime import ws_stream


START = datetime(2024, 1, 1, tzinfo=timezone.utc)
END = START + timedelta(minutes=240)


def _bars(size=240, *, receipts=True):
    start = int(START.timestamp()) * 1000
    rows = []
    for i in range(size):
        stamp = start + i * 60_000
        row = dict(symbol="BTCUSDT", price_source="BINANCE_SPOT", open_ms=stamp, close_ms=stamp + 59_999,
                   open=100, high=101, low=99, close=100.1 if i % 2 else 99.9)
        if receipts:
            row["received_ms"] = stamp + 60_000
        rows.append(row)
    return rows


def _run(rows):
    return engine.run_crypto_5m_walkforward_backtest(klines=rows, windows=60, now=END, save_path=None)


@pytest.mark.parametrize("receipts", [True, False])
def test_receipts_never_turn_a_price_proxy_into_a_real_book(receipts):
    report = _run(_bars(receipts=receipts))
    assert report["ok"] and report["windows_evaluated"] == 40
    assert report["minute_receipts_present"] is receipts
    assert report["minute_price_source"] == "BINANCE_SPOT"
    assert report["research_only"] and not report["has_real_orderbook"]
    assert not report["eligible_for_live_trading"] and not report["live_execution_enabled"]


@pytest.mark.parametrize("change", [
    {"symbol": "ETHUSDT"}, {"price_source": "BYBIT_SPOT"}, {"price_source": "BINANCE_PERP"},
    {"price_source": None}, {"received_ms": None}, {"received_ms": True},
    {"received_ms": float("nan")}, {"received_ms": float("inf")}, {"received_ms": 1},
])
def test_bad_or_mixed_minute_evidence_is_not_usable(change):
    bars = _bars()
    bars[68].update(change)
    assert not _run(bars)["ok"]


@pytest.mark.parametrize("key", ["received_ms", "price_source"])
def test_missing_evidence_must_not_downgrade_all_other_rows(key):
    bars = _bars()
    bars[68].pop(key)
    assert not _run(bars)["ok"]


def test_only_the_first_observed_version_can_enter_a_replay():
    bars = _bars()
    original = _run(bars)
    revised = dict(bars[97], close=99, received_ms=bars[120]["received_ms"])
    after = dict(bars[98], close=101, received_ms=bars[-1]["received_ms"] + 0.5)
    assert _run([revised, *bars, after]) == original
    assert _run([after, *bars[::-1], revised]) == original
    assert not _run([*bars, dict(bars[97], close=99)])["ok"]


def test_later_revisions_cannot_change_the_first_version_by_reordering():
    bars = _bars()
    late = dict(bars[40], received_ms=bars[50]["received_ms"], close=99)
    other = dict(late, close=101)
    assert _run([late, other, *bars]) == _run([*bars, late, other]) == _run(bars)


def test_future_history_bound_is_rejected_before_fetch(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("未来时间不应发起行情请求")

    monkeypatch.setattr(engine, "fetch_binance_1m_klines", fail)
    with pytest.raises(ValueError):
        engine.fetch_binance_1m_history_extended("BTCUSDT", end_ms=4_102_444_800_000)


@pytest.mark.parametrize("minute", [41, 42, 43, 44])
def test_late_observations_at_decision_and_settlement_are_not_assumed_known(minute):
    bars = _bars()
    bars[minute]["received_ms"] += 0.5
    result = _run(bars)
    assert result["ok"] and result["windows_evaluated"] == 39
    assert result["oos_splits"]["train_50"]["events"] == 19
    assert result["oos_splits"]["test_25"]["events"] == 10
    assert result["threshold_grid_windows"] == 29


def test_no_repartitioning_when_a_blind_minute_disappears():
    bars = _bars()
    clean = _run(bars)
    del bars[228]
    gap = _run(bars)
    assert gap["ok"] and gap["oos_splits"]["test_25"]["events"] < 10
    assert gap["threshold_grid_windows"] == clean["threshold_grid_windows"]
    for key in ("train_50", "val_25"):
        assert gap["oos_splits"][key] == clean["oos_splits"][key]
    assert gap["threshold_grid"] == clean["threshold_grid"]


@pytest.mark.parametrize("case", ["same", "switch", "overlap", "wrong_symbol", "missing_source"])
def test_history_pages_must_belong_to_the_same_series(monkeypatch, case):
    bars = _bars(1200, receipts=False)
    tail, head = bars[200:], bars[:200]
    if case == "switch":
        for bar in head:
            bar["price_source"] = "BYBIT_SPOT"
    elif case == "overlap":
        head[-1] = dict(tail[0], close=99)
    elif case == "wrong_symbol":
        head[-1]["symbol"] = "ETHUSDT"
    elif case == "missing_source":
        for bar in bars:
            bar.pop("price_source")
    pages = iter((tail, head))
    def fetch(symbol, *, end_ms, **kwargs):
        page = next(pages)
        assert symbol == "BTCUSDT"
        assert end_ms == (bars[-1]["close_ms"] if page is tail else tail[0]["open_ms"] - 1)
        return page
    monkeypatch.setattr(engine, "fetch_binance_1m_klines", fetch)
    def collect():
        return engine.fetch_binance_1m_history_extended("BTCUSDT", total_bars=1200, end_ms=bars[-1]["close_ms"])
    if case == "same":
        assert collect() == bars
    else:
        with pytest.raises(ValueError):
            collect()


@pytest.mark.parametrize("case", [
    "ok", "not_closed", "fractional_open", "shifted", "invalid_close", "wrong_symbol",
    "late_receipt", "other_category", "bybit_failed", "okx_failed", "okx_incomplete",
])
def test_minute_must_be_visible_to_both_spot_price_and_breadth(monkeypatch, case):
    # 在生产取时分支替换时钟和传输层。末根的价格跳到 120，便于发现误用。
    now = END - timedelta(microseconds=500) if case == "not_closed" else END

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(price, "datetime", Clock)
    monkeypatch.setattr(ws_stream, "_FEEDS", {})
    bars = _bars()[-15:]
    bars[-1].update(close=120, high=121)
    rows = [[b["open_ms"], b["open"], b["high"], b["low"], b["close"], 1, b["close_ms"]] for b in bars]
    if case in {"fractional_open", "shifted"}:
        delta = 0.5 if case == "fractional_open" else -1
        rows[-1][0] += delta
        rows[-1][6] += delta
    elif case == "invalid_close":
        rows[-1][6] = "invalid"

    def receive(method, url, *_):
        assert method == "GET"
        if case in {"other_category", "bybit_failed"}:
            if url.startswith(price.DEFAULT_BYBIT_SPOT_KLINES):
                return json.dumps({"retCode": 1 if case == "bybit_failed" else 0,
                                   "result": {"category": "linear" if case == "other_category" else "spot",
                                              "symbol": "BTCUSDT", "list": rows}})
            return "[]"
        if case in {"okx_failed", "okx_incomplete"}:
            if url.startswith(price.DEFAULT_OKX_SPOT_KLINES):
                return json.dumps({"code": "1" if case == "okx_failed" else "0",
                                   "data": [[*r, 0, int(case != "okx_incomplete")] for r in rows]})
            return "[]"
        return json.dumps(rows) if url.startswith(price.DEFAULT_BINANCE_SPOT_KLINES) else "[]"

    monkeypatch.setattr(price, "make_json_transport", lambda **kw: receive)
    ctx = price.fetch_crypto_short_context_batch(["BTCUSDT"])
    if case == "wrong_symbol":
        ctx["BTCUSDT"]["klines"][-1]["symbol"] = "ETHUSDT"
    elif case == "late_receipt":
        ctx["BTCUSDT"]["klines"][-1]["received_ms"] = int(END.timestamp()) * 1000 + 0.5
    market = {"underlying_symbol": "BTCUSDT", "event_start_utc": (END - timedelta(minutes=1)).isoformat(),
              "end_date": (END + timedelta(minutes=4)).isoformat()}
    quote = price.price_crypto_short_market(market, context_map=ctx, now=now)
    votes = price.compute_cross_asset_breadth(ctx, now=now)
    if case == "ok":
        assert quote["spot_price"] == 120 and quote["price_verified"]
        assert votes["symbols_count"] == 1
    else:
        assert quote is None and votes["symbols_count"] == 0
