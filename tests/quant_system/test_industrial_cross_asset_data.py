"""L2 数据基石测试：零密钥跨大类资产真实日线解析、复权、零前视过滤与严格日期交集对齐。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from quant_system.industrial.cross_asset_data import (
    align_series_by_date,
    load_cached_daily_bars,
    parse_binance_daily_klines,
    parse_yahoo_chart_payload,
    save_daily_bars_csv,
    sync_cross_asset_daily_history,
)


def test_parse_yahoo_applies_adjclose_ratio_and_drops_today_unclosed() -> None:
    """Yahoo 解析必须按 adjclose/close 复权调整 OHLC，并严格过滤 >= today_utc 的未收盘日线。"""
    t1 = int(datetime(2026, 11, 29, 14, 30, tzinfo=timezone.utc).timestamp())
    t2 = int(datetime(2026, 11, 30, 14, 30, tzinfo=timezone.utc).timestamp())
    t3 = int(datetime(2026, 12, 2, 14, 30, tzinfo=timezone.utc).timestamp())  # today -> must drop
    payload = {
        "chart": {
            "result": [
                {
                    "timestamp": [t1, t2, t3],
                    "indicators": {
                        "quote": [
                            {
                                "open": [200.0, 100.0, 102.0],
                                "high": [204.0, 102.0, 105.0],
                                "low": [198.0, 99.0, 101.0],
                                "close": [200.0, 100.0, 104.0],
                                "volume": [1000, 2000, 3000],
                            }
                        ],
                        # 第 1 天有 2:1 拆股复权（adjclose=100 vs close=200），OHLC 应统一折半
                        "adjclose": [{"adjclose": [100.0, 100.0, 104.0]}],
                    },
                }
            ]
        }
    }
    bars = parse_yahoo_chart_payload(payload, today_utc="2026-12-02")
    assert len(bars) == 2
    assert bars[0]["date"] == "2026-11-29"
    assert bars[0]["open"] == 100.0
    assert bars[0]["high"] == 102.0
    assert bars[0]["low"] == 99.0
    assert bars[0]["close"] == 100.0
    assert bars[1]["date"] == "2026-11-30"


def test_parse_binance_drops_unclosed_kline_and_aligns_by_date_intersection() -> None:
    """Binance 解析必须丢弃 close_time >= now_ms 的未收盘柱；多品种对齐必须严格取真实交易日交集。"""
    day1_open = int(datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    day1_close = int(datetime(2026, 11, 28, 23, 59, 59, tzinfo=timezone.utc).timestamp() * 1000)
    day2_open = int(datetime(2026, 11, 29, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    day2_close = int(datetime(2026, 11, 29, 23, 59, 59, tzinfo=timezone.utc).timestamp() * 1000)
    day3_open = int(datetime(2026, 11, 30, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
    day3_close = int(datetime(2026, 11, 30, 23, 59, 59, tzinfo=timezone.utc).timestamp() * 1000)
    # 模拟当前时间在 2026-11-30 12:00 UTC，因此 day3 未收盘
    now_ms = int(datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)

    raw = [
        [day1_open, "90000", "91000", "89000", "90500", "100", day1_close],
        [day2_open, "90500", "92000", "90000", "91500", "120", day2_close],
        [day3_open, "91500", "93000", "91000", "92500", "50", day3_close],
    ]
    btc = parse_binance_daily_klines(raw, now_ms=now_ms, today_utc="2026-11-30")
    assert [b["date"] for b in btc] == ["2026-11-28", "2026-11-29"]

    # 美股只在 2026-11-28 有交易，交集对齐后必须只剩 2026-11-28
    spy = [{"date": "2026-11-27", "close": 500.0}, {"date": "2026-11-28", "close": 502.0}]
    dates, aligned = align_series_by_date({"BTCUSDT": btc, "SPY": spy})
    assert dates == ["2026-11-28"]
    assert len(aligned["BTCUSDT"]) == 1
    assert len(aligned["SPY"]) == 1


def test_sync_cross_asset_isolates_single_symbol_error_and_persists_csv(tmp_path: Path) -> None:
    """单只标的拉取失败不得拖垮其余标的，成功标的必须原子落盘且可只读回载。"""
    base_ts = int(datetime(2025, 1, 2, 14, 30, tzinfo=timezone.utc).timestamp())
    yahoo_ok = {
        "chart": {
            "result": [
                {
                    "timestamp": [base_ts + i * 86400 for i in range(90)],
                    "indicators": {
                        "quote": [
                            {
                                "open": [100.0 + i * 0.2 for i in range(90)],
                                "high": [101.0 + i * 0.2 for i in range(90)],
                                "low": [99.0 + i * 0.2 for i in range(90)],
                                "close": [100.5 + i * 0.2 for i in range(90)],
                                "volume": [10000] * 90,
                            }
                        ],
                        "adjclose": [{"adjclose": [100.5 + i * 0.2 for i in range(90)]}],
                    },
                }
            ]
        }
    }
    binance_ok = [
        [
            (base_ts + i * 86400) * 1000,
            str(50000 + i * 50),
            str(50500 + i * 50),
            str(49500 + i * 50),
            str(50200 + i * 50),
            "500",
            (base_ts + i * 86400 + 86000) * 1000,
        ]
        for i in range(90)
    ]

    def fake_fetch(url: str, timeout: float):
        if "/BADSYM?" in url:
            raise RuntimeError("simulated network timeout")
        if "yahoo.com" in url:
            return yahoo_ok
        return binance_ok

    res = sync_cross_asset_daily_history(
        tradfi_symbols=("GLD", "BADSYM"),
        crypto_symbols=("BTCUSDT",),
        cache_dir=tmp_path,
        fetch_json=fake_fetch,
    )
    assert res["ok"] is True
    assert res["synced_count"] == 2
    assert res["error_count"] == 1
    assert "GLD" in res["synced"]
    assert "BTCUSDT" in res["synced"]
    assert "BADSYM" in res["errors"]

    reloaded = load_cached_daily_bars("GLD", cache_dir=tmp_path)
    assert len(reloaded) == 90
    assert reloaded[0]["close"] > 0.0


def test_build_industrial_overview_runs_multi_asset_cta_and_4_pairs(tmp_path: Path) -> None:
    """当跨资产缓存齐全时，overview 应自动按日期交集跑齐跨大类海龟 CTA 与 4 组配对排名。"""
    import math
    from datetime import timedelta

    from quant_system.industrial.industrial_service import build_industrial_overview

    cache_dir = tmp_path / "cross_asset"
    start = datetime(2025, 1, 2, tzinfo=timezone.utc)
    dates = [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(180)]

    def make_series(base: float, drift: float, phase: float, amp: float = 0.02):
        px = base
        rows = []
        for idx, d in enumerate(dates):
            px *= 1.0 + drift + amp * math.sin(idx * 0.25 + phase)
            rows.append({"date": d, "open": px, "high": px * 1.01, "low": px * 0.99, "close": px, "volume": 1000.0})
        return rows

    for sym, cfg in {
        "SPY": (500.0, 0.001, 0.0),
        "QQQ": (420.0, 0.0012, 0.3),
        "GLD": (220.0, 0.0015, 1.1),
        "TLT": (92.0, -0.0003, 2.2),
        "IWM": (200.0, 0.0008, 0.8),
        "DBC": (23.0, 0.0005, 1.8),
        "BTCUSDT": (65000.0, 0.002, 2.5),
        "ETHUSDT": (3200.0, 0.0018, 2.55),
        "KO": (62.0, 0.0004, 0.4),
        "PEP": (170.0, 0.0004, 0.45),
        "XOM": (115.0, 0.0006, 1.4),
        "CVX": (155.0, 0.0006, 1.45),
    }.items():
        save_daily_bars_csv(sym, make_series(*cfg), cache_dir=cache_dir)

    ov = build_industrial_overview(
        vault_dir=tmp_path / "vault",
        audit_log_path=tmp_path / "regime.jsonl",
        cross_asset_cache_dir=cache_dir,
    )
    assert ov["ok"] is True
    assert ov["cross_asset_cache"]["cached_symbol_count"] == 12
    assert len(ov["cross_asset_cache"]["cta_aligned_symbols"]) == 7
    assert ov["cross_asset_cache"]["cta_aligned_bars"] == 180
    cands = ov["l2_pairs_stat_arb"]["candidates"]
    assert len(cands) == 4
    assert {c["pair"] for c in cands} == {"KO/PEP", "XOM/CVX", "BTCUSDT/ETHUSDT", "SPY/QQQ"}


def test_sync_data_route_requires_csrf(tmp_path: Path) -> None:
    """POST /api/industrial/sync-data 缺少 CSRF 必须被 403 拦截。"""
    import json
    import threading
    import urllib.error
    import urllib.request

    from quant_system.dashboard.server import create_server

    srv = create_server(host="127.0.0.1", port=0, runtime_config_path=tmp_path / "rt.json", enable_background_feeds=False)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/industrial/sync-data",
            data=json.dumps({"force": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            opener.open(req, timeout=10)
            raise AssertionError("expected 403 without CSRF")
        except urllib.error.HTTPError as err:
            assert err.code == 403
    finally:
        srv.shutdown()
        srv.server_close()
