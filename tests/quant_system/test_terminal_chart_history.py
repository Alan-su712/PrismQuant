from datetime import datetime, timedelta, timezone
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from quant_system.trading_terminal import chart_history as history
from quant_system.trading_terminal.chart_history import chart_supplement


def test_verified_extended_history_is_display_only(tmp_path):
    start = int(datetime(2026, 12, 28, 1, tzinfo=timezone.utc).timestamp())
    def row(minute, session="overnight"):
        return dict(begins_at=datetime.fromtimestamp(start + minute * 60, timezone.utc).isoformat(),
                    open_price="100", high_price="102", low_price="99", close_price="101",
                    volume=3, interpolated=False, session=session)

    path = tmp_path / "QQQ.json"
    raw = dict(symbol="QQQ", bounds="24_5", interval="minute", span="day",
               historicals=[row(-840, "pre"), row(0), row(1), dict(row(2), interpolated=True), dict(row(3), volume=0),
                            row(15), row(480, "pre"), row(660, "pre")])
    path.write_text(json.dumps(raw))
    primary = [{"t": start-86400}, {"t": start+900}, {"t": start+39600}]
    def read(mode="23h", interval="1m"):
        return chart_supplement(tmp_path, "QQQ", interval, mode, primary)

    assert [r["t"] for r in read()] == [start, start+60, start+28800]
    assert len(read("extended")) == 1
    assert not read("regular")
    assert not read(interval="1d")
    assert [r["v"] for r in read(interval="15m")] == [6, 3]
    assert len(primary) == 3
    path.write_text(json.dumps(dict(raw, symbol="SPY")))
    assert not read()
    path.write_text("{")
    assert not read()


def test_scheduled_recovery_keeps_verified_days_separate(tmp_path, monkeypatch):
    first = datetime(2026, 12, 28, 1, tzinfo=timezone.utc)
    primary = [{"t": first.timestamp()-60}, {"t": first.timestamp()+2*86400}]
    assert not chart_supplement(tmp_path, "QQQ", "1m", "23h", primary)
    calls = []

    def fetch(*args):
        calls.append(args[0])
        row = dict(begins_at=current.isoformat(), open_price="100", high_price="102", low_price="99",
                   close_price="101", volume=3, interpolated=False, session="overnight")
        rows = [row, dict(row, interpolated=True, begins_at=(current + timedelta(minutes=1)).isoformat())]
        return json.dumps(dict(symbol="QQQ", bounds="24_5", interval="minute", span="day", historicals=rows)).encode()

    monkeypatch.setattr(history, "public_bytes", fetch)
    monkeypatch.setattr(history, "market_proxy", lambda: "http://127.0.0.1:7890")
    monkeypatch.setattr(history, "read_pin", lambda: "http://127.0.0.1:7890")
    current = first
    def run():
        return history.refresh_history(tmp_path, lambda: None, current + timedelta(hours=14))

    assert not run()["ok"] and not calls
    monkeypatch.setattr(history, "read_pin", lambda: "tun://Meta:7890")
    assert run()["ok"] and run()["ok"] and len(calls) == 1
    current += timedelta(days=1)
    assert run()["ok"] and len(calls) == 2
    assert [r["t"] for r in chart_supplement(tmp_path, "QQQ", "1m", "23h", primary)] == [
        first.timestamp(), current.timestamp()]
    assert len(primary) == 2
    assert not chart_supplement(tmp_path, "QQQ", "1m", "regular", primary)


@pytest.mark.parametrize("venue,key", [("binance", "endTime"), ("bybit", "end"), ("okx", "after"), ("bitget", "endTime")])
def test_daily_older_page_and_cached_tail_are_same_product(tmp_path, venue, key):
    from quant_system.trading_terminal.service import TradingTerminalService

    start = int(datetime(2022, 1, 1, tzinfo=timezone.utc).timestamp())
    calls = []
    def get(url, timeout):
        params = parse_qs(urlsplit(url).query)
        calls.append(params)
        if key in params:
            assert int(params[key][0]) // 1000 in (start+86400-1, start+86400)
            days = [-1, 0]
        else:
            days = [1, 2, 3, 4]
        rows = [[(start + i*86400)*1000, 100, 102, 98, 101, 1] for i in days]
        if venue == "bybit":
            rows = {"retCode": 0, "result": {"list": rows}}
        elif venue in {"okx", "bitget"}:
            rows = {"code": "0" if venue == "okx" else "00000", "data": rows}
        return json.dumps(rows).encode()

    svc = TradingTerminalService(runtime_dir=tmp_path, http_get=get)
    args = dict(venue=venue, product_type="perpetual", interval="1d", limit=4096)
    result = svc.get_klines(**args)
    assert [b["t"] for b in result["candles"]] == [start+i*86400 for i in range(5)]
    assert result["last_price"] == 101
    key_cache = next(iter(svc._kline_cache))
    cached, data = svc._kline_cache[key_cache]
    svc._kline_cache[key_cache] = (cached-9, data)
    assert svc.get_klines(**args)["candles"] == result["candles"]
    assert len(calls) == 3 and calls[-1]["limit"] == ["4"]
    calls.clear()
    def missing_history(url, timeout):
        if key in parse_qs(urlsplit(url).query):
            raise TimeoutError()
        return get(url, timeout)

    svc._http_get = missing_history
    assert svc.get_klines(**args, force=True)["candles"] == result["candles"]
    assert svc.get_klines(**{**args, "limit": 4})["count"] == 4
    assert svc.get_klines(**args)["count"] == 5


def test_daily_equity_uses_broker_series_past_thousand(tmp_path):
    from quant_system.dashboard.kline_service import fetch_market_klines
    from quant_system.data.bars import Bar

    start = datetime(2022, 1, 3, tzinfo=timezone.utc)
    class Client:
        def daily_bars(self, symbol, days):
            assert days >= (datetime.now(timezone.utc) - start).days
            return [Bar(symbol, start + timedelta(days=i), 1, 2, 1, 2, 10) for i in range(1200)]

    frame = fetch_market_klines(market="tradfi", symbol="QQQ", venue="schwab", interval="1d", limit=4096,
                                equity_client_override=Client(), source_override="schwab", api_key_override="",
                                runtime_config_path=tmp_path / "settings.json", include_overlays=False, fallback_override=False)
    assert len(frame["candles"]) == 1200 and frame["candles"][0]["t"] == start.timestamp()


def test_recent_listing_rechecks_only_tail_until_history_retry(tmp_path):
    from quant_system.trading_terminal.service import TradingTerminalService

    calls = []
    def get(url, timeout):
        params = parse_qs(urlsplit(url).query)
        calls.append(params)
        rows = [] if "endTime" in params else [
            [(1704067200 + i * 86400) * 1000, 100, 102, 98, 101, 1] for i in range(4)]
        return json.dumps(rows).encode()

    svc = TradingTerminalService(runtime_dir=tmp_path, http_get=get)
    args = dict(venue="binance", product_type="spot", interval="1d", limit=4096)
    result = svc.get_klines(**args)
    assert result["count"] == 4
    key = next(iter(svc._kline_cache))
    for expired in (False, True):
        cached, data = svc._kline_cache[key]
        if expired:
            data["history_retry_at"] = 0
        svc._kline_cache[key] = (cached - 10, data)
        assert svc.get_klines(**args)["candles"] == result["candles"]
    assert [p["limit"][0] for p in calls] == ["1000", "1000", "4", "1000", "1000"]


def test_equity_pages_respect_cutoff_sessions_and_gaps():
    start = datetime(2026, 12, 28, 14, 30, tzinfo=timezone.utc)
    def row(delta):
        return history.Bar("SPY", start + timedelta(minutes=delta), 1, 3, 1, 2, 9)

    class Demo:
        def intraday_bars(self, symbol, begin, end, **options):
            assert options["frequency_minutes"] == 1
            return [row(2), row(0), row(-2), row(3)]

    def page(mode):
        return history.equity_page(Demo(), "SPY", "1m", int(start.timestamp()) + 180, mode)

    assert [b["t"] - start.timestamp() for b in page("regular")] == [0, 120]
    assert [b["t"] - start.timestamp() for b in page("extended")] == [-120, 0, 120]
    with pytest.raises(ValueError):
        history.equity_page(Demo(), "QQQ", "1m", int(start.timestamp()) + 180, "regular")
