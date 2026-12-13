"""美股研究台「券商官方优先（Broker-First）」数据源架构离线单元测试。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import pytest

from quant_system.broker.base import BrokerError
from quant_system.broker.schwab_client import SchwabClient
from quant_system.research_os import data_warehouse as dw


@dataclass
class _FakeBar:
    symbol: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


def _make_fake_bars(sym: str, *, count: int, step_minutes: int, base_px: float = 500.0) -> list[_FakeBar]:
    t0 = datetime(2026, 11, 1, 14, 30, tzinfo=timezone.utc)
    out: list[_FakeBar] = []
    for i in range(count):
        px = base_px + i * 0.15
        out.append(
            _FakeBar(
                symbol=sym,
                timestamp=t0 + timedelta(minutes=step_minutes * i),
                open=px,
                high=px + 0.5,
                low=px - 0.3,
                close=px + 0.1,
                volume=10_000.0 + i * 20.0,
            )
        )
    return out


class _MockSchwabClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int]] = []

    def minute_bars(self, symbol: str, start: datetime, end: datetime, **_kw: Any) -> list[_FakeBar]:
        self.calls.append(("1m", symbol, 1))
        return _make_fake_bars(symbol, count=90, step_minutes=1, base_px=505.0)

    def intraday_bars(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        *,
        frequency_minutes: int = 5,
        **_kw: Any,
    ) -> list[_FakeBar]:
        self.calls.append((f"{frequency_minutes}m", symbol, int(frequency_minutes)))
        base = 18.5 if symbol == "$VIX" else (4.25 if symbol == "$TNX" else 500.0)
        return _make_fake_bars(symbol, count=120, step_minutes=int(frequency_minutes), base_px=base)

    def daily_bars(self, symbol: str, start: datetime, end: datetime, **_kw: Any) -> list[_FakeBar]:
        self.calls.append(("1d", symbol, 1440))
        base = 18.5 if symbol == "$VIX" else (4.25 if symbol == "$TNX" else 500.0)
        return _make_fake_bars(symbol, count=80, step_minutes=1440, base_px=base)


def test_schwab_1m_parses_bar_timestamp_without_silent_empty() -> None:
    mock_sc = _MockSchwabClient()
    bars = dw._try_fetch_schwab_1m_bars("SPY", days=5, schwab_client=mock_sc)
    assert len(bars) == 90
    assert bars[0]["t"] < bars[-1]["t"]
    assert bars[0]["c"] > 0


def test_schwab_client_intraday_bars_routes_all_supported_frequencies() -> None:
    sc = object.__new__(SchwabClient)
    recorded: list[str] = []

    def _fake_call(_desc: str, method: str, _sym: str, **_kw: Any) -> dict[str, Any]:
        recorded.append(method)
        return {
            "candles": [
                {"datetime": 1730471400000, "open": 100.0, "high": 101.0, "low": 99.5, "close": 100.5, "volume": 1200},
            ]
        }

    sc._call_client = _fake_call  # type: ignore[method-assign]
    sc._json = lambda resp, _desc: resp  # type: ignore[method-assign]

    now = datetime.now(timezone.utc)
    for freq, expected in [
        (1, "get_price_history_every_minute"),
        (5, "get_price_history_every_five_minutes"),
        (15, "get_price_history_every_fifteen_minutes"),
        (30, "get_price_history_every_thirty_minutes"),
    ]:
        out = sc.intraday_bars("SPY", now - timedelta(days=2), now, frequency_minutes=freq)
        assert len(out) == 1 and out[0].timestamp.tzinfo is not None
        assert recorded[-1] == expected

    with pytest.raises(BrokerError):
        sc.intraday_bars("SPY", now - timedelta(days=2), now, frequency_minutes=7)


def test_tradfi_deep_bars_prefers_schwab_with_zero_yahoo_calls() -> None:
    mock_sc = _MockSchwabClient()
    yahoo_called: list[str] = []

    def _forbid_yahoo(url: str, _timeout: float) -> Any:
        yahoo_called.append(url)
        raise AssertionError(f"Should not call Yahoo when Schwab succeeds: {url}")

    bars_15m, src_15m = dw._fetch_tradfi_deep_bars(
        "SPY",
        interval="15m",
        target_bars=500,
        http_get_json=_forbid_yahoo,
        schwab_client=mock_sc,
    )
    assert src_15m == "schwab_1m_5m_bvc"
    assert len(bars_15m) >= 30
    assert all(b["source"] in {"schwab_1m_bvc", "schwab_5m_bvc", "schwab_1m_5m_bvc"} for b in bars_15m)
    assert any(float(b.get("oi") or 0.0) > 0 for b in bars_15m)  # $VIX 宏观对齐
    assert any(float(b.get("funding_rate") or 0.0) > 0 for b in bars_15m)  # $TNX 宏观对齐

    bars_1h, src_1h = dw._fetch_tradfi_deep_bars(
        "SPY",
        interval="1h",
        target_bars=500,
        http_get_json=_forbid_yahoo,
        schwab_client=mock_sc,
    )
    assert src_1h == "schwab_15m_30m_bvc"
    assert len(bars_1h) >= 20

    bars_1d, src_1d = dw._fetch_tradfi_deep_bars(
        "SPY",
        interval="1d",
        target_bars=500,
        http_get_json=_forbid_yahoo,
        schwab_client=mock_sc,
    )
    assert src_1d == "schwab_1d_bvc"
    assert len(bars_1d) == 80
    assert not yahoo_called


def test_sync_rich_warehouse_purges_stale_yahoo_rows_when_schwab_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "wh.duckdb"
    # 先写入旧的 yahoo_5m_bvc 脏行
    old_bars = [
        {"t": 1700000000 + i * 900, "o": 450.0, "h": 451.0, "l": 449.0, "c": 450.5, "v": 5000.0, "source": "yahoo_5m_bvc"}
        for i in range(10)
    ]
    dw.upsert_rich_bars("tradfi", "SPY", "15m", old_bars, db_path=db_path, source="yahoo_5m_bvc")

    mock_sc = _MockSchwabClient()
    monkeypatch.setattr(dw, "_get_cached_schwab_client", lambda: mock_sc)

    res = dw.sync_rich_universe_to_warehouse(
        market="tradfi",
        symbols=["SPY"],
        interval="15m",
        target_bars=500,
        db_path=db_path,
        include_derivatives=True,
    )
    assert res["ok"] is True
    assert res["results"][0]["source"] == "schwab_1m_5m_bvc"

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        sources = {
            row[0]
            for row in con.execute(
                "SELECT DISTINCT source FROM rich_bars WHERE market='tradfi' AND symbol='SPY' AND interval='15m'"
            ).fetchall()
        }
    finally:
        con.close()
    assert sources
    assert sources.issubset({"schwab_1m_bvc", "schwab_5m_bvc", "schwab_1m_5m_bvc"})
    assert not any(str(s).startswith("yahoo_") for s in sources)


def test_ibkr_alpaca_tradier_intraday_bars_route_all_intervals() -> None:
    from quant_system.venues.alpaca_client import AlpacaClient
    from quant_system.venues.ibkr_client import IBKRClient
    from quant_system.venues.tradier_client import TradierClient

    now = datetime(2026, 12, 1, 16, 0, tzinfo=timezone.utc)

    # 1) IBKR
    ib = object.__new__(IBKRClient)
    ib._clock = lambda: now  # type: ignore[assignment]
    ib_calls: list[tuple[str, str, bool]] = []

    def _ib_hist(sym: str, *, period: str, bar: str, start: Any, end: Any, outside_rth: bool = False) -> list[_FakeBar]:
        ib_calls.append((period, bar, outside_rth))
        return _make_fake_bars(sym, count=2, step_minutes=5)

    ib._history_bars = _ib_hist  # type: ignore[method-assign]
    assert len(ib.intraday_bars("NVDA", now - timedelta(days=90), now, frequency_minutes=5)) == 2
    assert ib_calls[-1] == ("4m", "5min", False)
    assert len(ib.intraday_bars("NVDA", now - timedelta(days=200), now, frequency_minutes=30, need_extended_hours=True)) == 2
    assert ib_calls[-1] == ("1y", "30min", True)
    ib.daily_bars("NVDA", days=3650)
    assert ib_calls[-1][0] == "10y" and ib_calls[-1][1] == "1d"
    with pytest.raises(BrokerError):
        ib.intraday_bars("NVDA", frequency_minutes=7)

    # 2) Alpaca
    ap = object.__new__(AlpacaClient)
    ap_calls: list[str] = []

    def _ap_fetch(sym: str, timeframe: str, start: Any, end: Any, *, limit: int = 1000, max_pages: int = 4) -> list[_FakeBar]:
        ap_calls.append(timeframe)
        return _make_fake_bars(sym, count=2, step_minutes=15)

    ap._fetch_bars = _ap_fetch  # type: ignore[method-assign]
    assert len(ap.intraday_bars("AAPL", now - timedelta(days=60), now, frequency_minutes=15)) == 2
    assert ap_calls[-1] == "15Min"
    assert len(ap.intraday_bars("AAPL", now - timedelta(days=200), now, frequency_minutes=60)) == 2
    assert ap_calls[-1] == "1Hour"
    with pytest.raises(BrokerError):
        ap.intraday_bars("AAPL", frequency_minutes=12)

    # 3) Tradier
    tr = object.__new__(TradierClient)
    tr_params: list[dict[str, Any]] = []

    def _tr_req(_method: str, _path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        tr_params.append(dict(params or {}))
        return {
            "series": {
                "data": [
                    {"timestamp": "2026-12-01T15:00:00Z", "open": 100.0, "high": 101.0, "low": 99.5, "close": 100.5, "volume": 500}
                ]
            }
        }

    tr._request = _tr_req  # type: ignore[method-assign]
    out_tr = tr.intraday_bars("SPY", now - timedelta(days=10), now, frequency_minutes=15, need_extended_hours=False)
    assert len(out_tr) == 1
    assert tr_params[-1]["interval"] == "15min"
    assert tr_params[-1]["session_filter"] == "open"
    with pytest.raises(BrokerError):
        tr.intraday_bars("SPY", frequency_minutes=7)


def test_tradfi_active_ibkr_preferred_over_schwab_and_yahoo() -> None:
    mock_ibkr = _MockSchwabClient()
    forbid_calls: list[str] = []

    def _forbid_http(url: str, _timeout: float) -> Any:
        forbid_calls.append(url)
        raise AssertionError(f"Unexpected Yahoo fallback when IBKR active: {url}")

    vix_pts = [(1762000000, 18.0)]
    tnx_pts = [(1762000000, 4.2)]
    bars_15m, src_15m = dw._fetch_tradfi_deep_bars(
        "NVDA",
        interval="15m",
        target_bars=300,
        vix_pts=vix_pts,
        tnx_pts=tnx_pts,
        preferred_venue="ibkr",
        broker_client=mock_ibkr,
        http_get_json=_forbid_http,
    )
    assert src_15m == "ibkr_1m_5m_bvc"
    assert len(bars_15m) >= 30

    bars_1h, src_1h = dw._fetch_tradfi_deep_bars(
        "NVDA",
        interval="1h",
        target_bars=300,
        vix_pts=vix_pts,
        tnx_pts=tnx_pts,
        preferred_venue="ibkr",
        broker_client=mock_ibkr,
        http_get_json=_forbid_http,
    )
    assert src_1h == "ibkr_15m_30m_bvc"
    assert len(bars_1h) >= 20

    bars_1d, src_1d = dw._fetch_tradfi_deep_bars(
        "NVDA",
        interval="1d",
        target_bars=300,
        vix_pts=vix_pts,
        tnx_pts=tnx_pts,
        preferred_venue="ibkr",
        broker_client=mock_ibkr,
        http_get_json=_forbid_http,
    )
    assert src_1d == "ibkr_1d_bvc"
    assert len(bars_1d) == 80
    assert not forbid_calls


def test_crypto_platform_first_routes_bybit_okx_binance_and_derivatives(tmp_path: Path) -> None:
    base_ms = 1762000000 * 1000
    requested_urls: list[str] = []

    def _mock_crypto_http(url: str, _timeout: float) -> Any:
        requested_urls.append(url)
        if "api.bybit.com/v5/market/kline" in url:
            rows = [
                [str(base_ms + i * 900_000), "60000", "60200", "59900", str(60050 + i), "120", "7200000"]
                for i in range(60)
            ]
            return {"retCode": 0, "result": {"list": rows}}
        if "api.bybit.com/v5/market/funding/history" in url:
            return {"retCode": 0, "result": {"list": [{"fundingRateTimestamp": str(base_ms), "fundingRate": "0.0001"}]}}
        if "api.bybit.com/v5/market/open-interest" in url:
            return {"retCode": 0, "result": {"list": [{"timestamp": str(base_ms), "openInterest": "85000"}]}}
        if "www.okx.com/api/v5/market/candles" in url or "www.okx.com/api/v5/market/history-candles" in url:
            rows = [
                [str(base_ms + i * 900_000), "60000", "60200", "59900", str(60050 + i), "12", "120", "7200000", "1"]
                for i in range(60)
            ]
            return {"code": "0", "data": rows}
        if "www.okx.com/api/v5/public/funding-rate-history" in url:
            return {"code": "0", "data": [{"fundingTime": str(base_ms), "fundingRate": "0.00015"}]}
        if "www.okx.com/api/v5/rubik/stat/contracts/open-interest-history" in url:
            return {"code": "0", "data": [[str(base_ms), "92000", "92000", "5500000000"]]}
        if "fapi.binance.com/fapi/v1/klines" in url:
            return [
                [base_ms + i * 900_000, "60000", "60200", "59900", str(60050 + i), "120", base_ms + (i + 1) * 900_000, "7200000", 800, "65", "3900000", "0"]
                for i in range(60)
            ]
        if "fapi.binance.com/fapi/v1/fundingRate" in url:
            return [{"fundingTime": base_ms, "fundingRate": "0.0001"}]
        if "fapi.binance.com/futures/data/openInterestHist" in url:
            return [{"timestamp": base_ms, "sumOpenInterest": "95000", "sumOpenInterestValue": "5700000000"}]
        if "fapi.binance.com/futures/data/takerlongshortRatio" in url:
            return [{"timestamp": base_ms, "buySellRatio": "1.12"}]
        raise RuntimeError(f"Unmocked URL: {url}")

    # 1) 活跃平台为 Bybit：直接命中 Bybit V5 永续 K 线 + 费率 + OI，不打 Binance / OKX
    requested_urls.clear()
    db_bybit = tmp_path / "bybit.duckdb"
    # 预先写入旧的 binance_vision_rich 行以校验自动清理
    dw.upsert_rich_bars(
        "crypto",
        "BTCUSDT",
        "15m",
        [{"t": 1700000000, "o": 50000.0, "h": 50100.0, "l": 49900.0, "c": 50050.0, "v": 10.0, "source": "binance_vision_rich"}],
        db_path=db_bybit,
        source="binance_vision_rich",
    )
    res_bybit = dw.sync_rich_universe_to_warehouse(
        market="crypto",
        symbols=["BTCUSDT"],
        interval="15m",
        target_bars=500,
        preferred_venue="bybit",
        db_path=db_bybit,
        http_get_json=_mock_crypto_http,
    )
    assert res_bybit["ok"] is True
    assert res_bybit["results"][0]["source"] == "bybit_v5_rich"
    assert all("api.bybit.com" in u for u in requested_urls)
    con = duckdb.connect(str(db_bybit), read_only=True)
    try:
        srcs = con.execute("SELECT DISTINCT source FROM rich_bars WHERE symbol='BTCUSDT'").fetchall()
    finally:
        con.close()
    assert srcs == [("bybit_v5_rich",)]

    # 2) 活跃平台为 OKX：直接命中 OKX V5 永续 K 线 + 费率 + OI，不打 Binance / Bybit
    requested_urls.clear()
    db_okx = tmp_path / "okx.duckdb"
    res_okx = dw.sync_rich_universe_to_warehouse(
        market="crypto",
        symbols=["BTCUSDT"],
        interval="15m",
        target_bars=500,
        preferred_venue="okx",
        db_path=db_okx,
        http_get_json=_mock_crypto_http,
    )
    assert res_okx["ok"] is True
    assert res_okx["results"][0]["source"] == "okx_v5_rich"
    assert all("www.okx.com" in u for u in requested_urls)

    # 3) 活跃平台为 Binance：优先命中 fapi.binance.com 永续 12 字段，不走 vision 免费镜像也不打 Bybit/OKX
    requested_urls.clear()
    db_bin = tmp_path / "binance.duckdb"
    res_bin = dw.sync_rich_universe_to_warehouse(
        market="crypto",
        symbols=["BTCUSDT"],
        interval="15m",
        target_bars=500,
        preferred_venue="binance",
        db_path=db_bin,
        http_get_json=_mock_crypto_http,
    )
    assert res_bin["ok"] is True
    assert res_bin["results"][0]["source"] == "binance_fapi_rich"
    assert all("fapi.binance.com" in u for u in requested_urls)


def test_footprint_trades_prefer_active_platform() -> None:
    from quant_system.research_os import footprint_engine as fe

    base_ms = 1762000000 * 1000

    def _mock_trades(url: str, _timeout: float) -> Any:
        if "api.bybit.com/v5/market/recent-trade" in url:
            return {
                "retCode": 0,
                "result": {
                    "list": [
                        {"execId": "101", "price": "60100.5", "size": "0.5", "side": "Buy", "time": str(base_ms)},
                        {"execId": "102", "price": "60099.0", "size": "0.3", "side": "Sell", "time": str(base_ms + 500)},
                    ]
                },
            }
        if "www.okx.com/api/v5/market/trades" in url:
            return {
                "code": "0",
                "data": [
                    {"tradeId": "201", "px": "60110.0", "sz": "1.2", "side": "buy", "ts": str(base_ms)},
                ],
            }
        raise AssertionError(f"Unexpected fallback URL: {url}")

    t_bybit, s_bybit = fe.fetch_real_agg_trades("BTCUSDT", limit=500, preferred_venue="bybit", http_get_json=_mock_trades)
    assert s_bybit == "bybit_v5_trades"
    assert len(t_bybit) == 2

    t_okx, s_okx = fe.fetch_real_agg_trades("BTCUSDT", limit=500, preferred_venue="okx", http_get_json=_mock_trades)
    assert s_okx == "okx_v5_trades"
    assert len(t_okx) == 1

    # 美股活跃券商 IBKR Footprint 1m BVC
    mock_ibkr = _MockSchwabClient()
    t_ibkr, s_ibkr = fe.fetch_real_agg_trades("NVDA", limit=500, preferred_venue="ibkr", broker_client=mock_ibkr, http_get_json=_mock_trades)
    assert s_ibkr == "ibkr_1m_bvc"
    assert len(t_ibkr) >= 80
