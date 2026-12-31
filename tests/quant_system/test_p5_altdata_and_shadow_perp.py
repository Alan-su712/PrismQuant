"""Phase V Lane 1 离线回归测试：跨所 OI 历史补齐、FRED/SEC PIT 零前视、美股 7x24 影子永续 L2 探针与另类因子只读融合。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.altdata.pit_non_kline_sync import (
    DEFAULT_TRADFI_SHADOW_PERPS,
    capture_tradfi_shadow_perp_l2_snapshot,
    classify_us_equity_session_phase,
    sync_fred_macro_pit_to_warehouse,
    sync_sec_edgar_pit_to_warehouse,
)
from quant_system.research_os.data_warehouse import (
    _enrich_crypto_derivatives_fields,
    get_altdata_warehouse_summary,
    query_macro_pit_series,
    query_sec_pit_filings,
    query_tradfi_shadow_perp_snapshots,
    upsert_macro_pit_series,
    upsert_options_surface_snapshot,
    upsert_rich_bars,
    upsert_sec_pit_filings,
    upsert_tradfi_shadow_perp_snapshots,
)
from quant_system.research_os.tradfi_alt_factors import compute_tradfi_alt_overlay
from quant_system.venues.perps.base import OrderBookImbalance


# ---------------------------------------------------------------------------
# 1. 加密跨所多年 OI 历史补齐 + 重叠期主所优先 + 零未来函数
# ---------------------------------------------------------------------------
def test_crypto_oi_cross_exchange_backfill_and_zero_lookahead() -> None:
    """Binance openInterestHist 仅返近 30 天时，自动向 Bybit V5 补齐更早历史 OI，重叠期保留主所值且严格 oi_ts <= t。"""
    t0 = 1_700_000_000
    step = 4 * 3600  # 4h
    n_bars = 120
    bars = [
        {"t": t0 + i * step, "o": 100.0, "h": 102.0, "l": 98.0, "c": 100.0 + i * 0.5, "v": 1000.0}
        for i in range(n_bars)
    ]

    # 主源 Binance 仅覆盖最后 12 根 [108..119]（10% < 45%，最早时间远晚于 start + 0.35*span）
    binance_start_idx = 108

    def _make_fake_http(*, mutate_future_oi: bool = False) -> Any:
        def _fake(url: str, _timeout: float) -> Any:
            if "fapi.binance.com/fapi/v1/fundingRate" in url:
                return [
                    {"fundingTime": (t0 + i * step) * 1000, "fundingRate": "0.0001"}
                    for i in range(1, n_bars, 2)
                ]
            if "fapi.binance.com/futures/data/openInterestHist" in url:
                rows = []
                for i in range(binance_start_idx, n_bars):
                    oi_v = 9000.0 + i
                    if mutate_future_oi and i >= 115:
                        oi_v = 999_999.0
                    rows.append(
                        {
                            "timestamp": (t0 + i * step) * 1000,
                            "sumOpenInterest": str(oi_v),
                            "sumOpenInterestValue": str(oi_v * (100.0 + i * 0.5)),
                        }
                    )
                return rows
            if "fapi.binance.com/futures/data/takerlongshortRatio" in url:
                return []
            if "api.bybit.com/v5/market/open-interest" in url:
                # Bybit 提供从 idx=2 到 idx=119 的完整历史（故意在重叠期给 5000.0 检验主所优先；idx=0,1 无 OI 检验零前视）
                rows = []
                for i in range(n_bars - 1, 1, -1):
                    oi_v = 5000.0 + i
                    if mutate_future_oi and i >= 115:
                        oi_v = 888_888.0
                    rows.append(
                        {
                            "timestamp": str((t0 + i * step) * 1000),
                            "openInterest": str(oi_v),
                        }
                    )
                return {"retCode": 0, "result": {"list": rows, "nextPageCursor": ""}}
            raise AssertionError(f"unexpected url: {url}")

        return _fake

    enriched_a = _enrich_crypto_derivatives_fields(
        "BTCUSDT",
        "4h",
        [dict(b) for b in bars],
        preferred_venue="binance",
        http_get_json=_make_fake_http(mutate_future_oi=False),
    )
    enriched_b = _enrich_crypto_derivatives_fields(
        "BTCUSDT",
        "4h",
        [dict(b) for b in bars],
        preferred_venue="binance",
        http_get_json=_make_fake_http(mutate_future_oi=True),
    )

    # 严格零前视：idx 0, 1 早于首条 OI (idx=2)，必须为 0.0
    assert enriched_a[0]["oi"] == 0.0
    assert enriched_a[0]["oi_usd"] == 0.0
    assert enriched_a[1]["oi"] == 0.0

    # Bybit V5 已覆盖全段 [2..119] 且触达最新窗口：必须整段采用单所同口径连续序列，
    # 严禁在 idx=107->108 接缝处用 Binance 9108.0 硬接 Bybit 5107.0 制造虚假跨所量纲台阶！
    assert enriched_a[2]["oi"] == pytest.approx(5002.0)
    assert enriched_a[2]["oi_usd"] == pytest.approx(5002.0 * bars[2]["c"])
    assert enriched_a[107]["oi"] == pytest.approx(5107.0)
    assert enriched_a[108]["oi"] == pytest.approx(5108.0)
    assert enriched_a[114]["oi"] == pytest.approx(5114.0)
    assert abs(enriched_a[108]["oi"] / enriched_a[107]["oi"] - 1.0) < 0.01

    # 篡改未来 OI（idx >= 115）对历史所有 bar（idx < 115）绝对零影响
    for i in range(115):
        assert enriched_a[i]["oi"] == enriched_b[i]["oi"]
        assert enriched_a[i]["oi_usd"] == enriched_b[i]["oi_usd"]

    # 覆盖率大幅跃升且溯源标签保留跨所组合
    covered = sum(1 for b in enriched_a if b["oi_usd"] > 0.0)
    assert covered == n_bars - 2
    assert enriched_a[-1]["derivs_source"] == "binance_fapi+bybit_v5"


def test_crypto_oi_backfill_falls_back_to_okx_when_bybit_fails() -> None:
    """Bybit OI 拉取失败时，次选 OKX 补齐更早历史并打标 binance_fapi+okx_v5。"""
    t0 = 1_700_000_000
    step = 3600
    bars = [{"t": t0 + i * step, "o": 50.0, "h": 51.0, "l": 49.0, "c": 50.0, "v": 100.0} for i in range(40)]

    def _fake(url: str, _timeout: float) -> Any:
        if "fapi.binance.com/fapi/v1/fundingRate" in url:
            return [{"fundingTime": (t0 + step) * 1000, "fundingRate": "0.0001"}]
        if "fapi.binance.com/futures/data/openInterestHist" in url:
            return [
                {"timestamp": (t0 + i * step) * 1000, "sumOpenInterest": "800.0", "sumOpenInterestValue": "40000.0"}
                for i in range(35, 40)
            ]
        if "fapi.binance.com/futures/data/takerlongshortRatio" in url:
            return []
        if "api.bybit.com/v5/market/open-interest" in url:
            raise RuntimeError("bybit timeout")
        if "okx.com/api/v5/rubik/stat/contracts/open-interest-history" in url:
            return {
                "code": "0",
                "data": [
                    [str((t0 + i * step) * 1000), "10", "300.0", "15000.0"]
                    for i in range(5, 40)
                ],
            }
        raise AssertionError(f"unexpected url: {url}")

    out = _enrich_crypto_derivatives_fields(
        "ETHUSDT", "1h", [dict(b) for b in bars], preferred_venue="binance", http_get_json=_fake
    )
    assert out[4]["oi"] == 0.0
    assert out[5]["oi"] == pytest.approx(300.0)
    # OKX 已覆盖全段 [5..39] 并触达最新窗口：保持单一交易所同口径连续序列，严禁在 idx=35 制造 2.67x 跨所假跳变台阶
    assert out[35]["oi"] == pytest.approx(300.0)
    assert out[-1]["derivs_source"] == "binance_fapi+okx_v5"


# ---------------------------------------------------------------------------
# 2. FRED T+1 PIT 宏观序列零前视
# ---------------------------------------------------------------------------
def test_fred_macro_pit_sync_t_plus_1_and_zero_lookahead(tmp_path: Path) -> None:
    db = tmp_path / "warehouse.duckdb"

    csv_payloads = {
        "DGS2": "observation_date,DGS2\n2026-03-09,4.60\n2026-03-10,.\n2026-03-11,4.80\n",
        "DGS10": "DATE,DGS10\n2026-03-09,4.20\n2026-03-11,4.35\n",
        "BAMLH0A0HYM2": "observation_date,BAMLH0A0HYM2\n2026-03-09,5.10\n2026-03-11,5.40\n",
        "VIXCLS": "observation_date,VIXCLS\n2026-03-09,24.5\n2026-03-11,32.0\n",
    }

    def _fake_get_text(url: str, _timeout: float) -> str:
        for sid, body in csv_payloads.items():
            if f"id={sid}" in url:
                return body
        raise RuntimeError(f"unknown fred url: {url}")

    res = sync_fred_macro_pit_to_warehouse(db_path=db, http_get_text=_fake_get_text)
    assert res["ok"] is True
    assert res["series_counts"]["DGS2"] == 2  # '.' 缺失值被跳过
    assert res["upserted"] == 8

    # 2026-03-09 当日不可见 2026-03-09 的观测值（其 available_date 为 2026-03-10，防美东盘中前视）
    q_same_day = query_macro_pit_series(["DGS2", "DGS10"], as_of_date="2026-03-09", db_path=db)
    assert q_same_day == {}

    # 2026-03-10 仅可见 2026-03-09 的观测值，不可见 2026-03-11
    q_t1 = query_macro_pit_series(["DGS2", "DGS10"], as_of_date="2026-03-10", db_path=db)
    assert len(q_t1["DGS2"]) == 1
    assert q_t1["DGS2"][0]["obs_date"] == "2026-03-09"
    assert q_t1["DGS2"][0]["available_date"] == "2026-03-10"
    assert q_t1["DGS2"][0]["available_ts"] == int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp())
    assert q_t1["DGS2"][0]["value"] == pytest.approx(4.60)
    assert q_t1["DGS2"][0]["source"] == "fred_csv"

    # 直接调用 upsert_macro_pit_series 缺 available_date 时同样强制默认 obs_date + 1
    up = upsert_macro_pit_series(
        [{"series_id": "DGS2", "obs_date": "2026-03-12", "value": 4.90}],
        db_path=db,
    )
    assert up["ok"] is True
    assert up["upserted"] == 1
    q_check = query_macro_pit_series("DGS2", as_of_date="2026-03-12", db_path=db)
    assert all(r["obs_date"] != "2026-03-12" for r in q_check["DGS2"])
    q_check_next = query_macro_pit_series("DGS2", as_of_date="2026-03-13", db_path=db)
    assert q_check_next["DGS2"][-1]["obs_date"] == "2026-03-12"
    assert q_check_next["DGS2"][-1]["available_date"] == "2026-03-13"


# ---------------------------------------------------------------------------
# 3. SEC EDGAR PIT 公告零前视
# ---------------------------------------------------------------------------
def test_sec_edgar_pit_sync_and_filed_date_filter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "warehouse.duckdb"
    from quant_system.altdata import sec_8k_reader

    monkeypatch.setattr(sec_8k_reader, "throttle_sec_request", lambda: None)

    def _fake_get_json(url: str, _timeout: float) -> Any:
        if "company_tickers.json" in url:
            return {
                "0": {"ticker": "NVDA", "cik_str": 1045810},
                "1": {"ticker": "AAPL", "cik_str": 320193},
            }
        if "CIK0001045810.json" in url:
            return {
                "filings": {
                    "recent": {
                        "form": ["8-K", "8-K", "4", "10-Q"],
                        "filingDate": ["2026-03-20", "2026-03-15", "2026-03-12", "2026-03-01"],
                        "accessionNumber": [
                            "0001045810-26-000010",
                            "0001045810-26-000008",
                            "0001045810-26-000005",
                            "0001045810-26-000001",
                        ],
                        "items": [["2.02", "9.01"], ["9.01"], [], []],
                        "primaryDocDescription": ["8-K", "8-K", "FORM 4", "10-Q"],
                    }
                }
            }
        if "CIK0000320193.json" in url:
            raise RuntimeError("simulated single-symbol SEC failure")
        raise AssertionError(f"unexpected url: {url}")

    res = sync_sec_edgar_pit_to_warehouse(
        ["NVDA", "AAPL"],
        db_path=db,
        http_get_json=_fake_get_json,
        max_per_symbol=8,
    )
    assert res["ok"] is True
    assert res["per_symbol_counts"]["NVDA"] == 2  # 过滤掉纯 9.01 8-K 与 10-Q，保留重大 2.02 8-K 与 Form 4
    assert "AAPL" in res["errors"]

    # 严格 PIT：as_of_date="2026-03-15" 绝不能看见 2026-03-20 的 8-K
    pit_rows = query_sec_pit_filings(["NVDA"], as_of_date="2026-03-15", db_path=db)
    assert len(pit_rows) == 1
    assert pit_rows[0]["form_type"] == "4"
    assert pit_rows[0]["filed_date"] == "2026-03-12"

    all_rows = query_sec_pit_filings(["NVDA"], as_of_date="2026-03-21", db_path=db)
    assert len(all_rows) == 2
    assert all_rows[0]["form_type"] == "8-K"
    assert all_rows[0]["filed_date"] == "2026-03-20"
    assert "2.02" in all_rows[0]["items"]


# ---------------------------------------------------------------------------
# 4. 美东夏令时/冬令时交易相位精确判定
# ---------------------------------------------------------------------------
def test_classify_us_equity_session_phase_dst_and_std() -> None:
    # 夏令时 EDT (UTC-4): 2026-07-15 周三
    assert classify_us_equity_session_phase(datetime(2026, 7, 15, 7, 59, tzinfo=timezone.utc)) == "AFTER_HOURS"  # 03:59 EDT
    assert classify_us_equity_session_phase(datetime(2026, 7, 15, 8, 0, tzinfo=timezone.utc)) == "PRE_MARKET"   # 04:00 EDT
    assert classify_us_equity_session_phase(datetime(2026, 7, 15, 13, 29, tzinfo=timezone.utc)) == "PRE_MARKET" # 09:29 EDT
    assert classify_us_equity_session_phase(datetime(2026, 7, 15, 13, 30, tzinfo=timezone.utc)) == "RTH"        # 09:30 EDT
    assert classify_us_equity_session_phase(datetime(2026, 7, 15, 19, 59, tzinfo=timezone.utc)) == "RTH"        # 15:59 EDT
    assert classify_us_equity_session_phase(datetime(2026, 7, 15, 20, 0, tzinfo=timezone.utc)) == "AFTER_HOURS" # 16:00 EDT

    # 冬令时 EST (UTC-5): 2026-01-14 周三
    assert classify_us_equity_session_phase(datetime(2026, 1, 14, 14, 29, tzinfo=timezone.utc)) == "PRE_MARKET" # 09:29 EST
    assert classify_us_equity_session_phase(datetime(2026, 1, 14, 14, 30, tzinfo=timezone.utc)) == "RTH"        # 09:30 EST
    assert classify_us_equity_session_phase(datetime(2026, 1, 14, 20, 59, tzinfo=timezone.utc)) == "RTH"        # 15:59 EST
    assert classify_us_equity_session_phase(datetime(2026, 1, 14, 21, 0, tzinfo=timezone.utc)) == "AFTER_HOURS" # 16:00 EST

    # 周末边界（美东时间）：周五 23:00 EDT = 周六 03:00 UTC 仍属周五盘后；周六 00:00 EDT = 周六 04:00 UTC 起为 WEEKEND
    assert classify_us_equity_session_phase(datetime(2026, 7, 18, 3, 0, tzinfo=timezone.utc)) == "AFTER_HOURS"
    assert classify_us_equity_session_phase(datetime(2026, 7, 18, 4, 0, tzinfo=timezone.utc)) == "WEEKEND"
    assert classify_us_equity_session_phase(datetime(2026, 7, 19, 18, 0, tzinfo=timezone.utc)) == "WEEKEND"


# ---------------------------------------------------------------------------
# 5. 币安美股影子永续 L2 快照抓取 + 单标的故障隔离 + RTH/隔夜相位隔离融合
# ---------------------------------------------------------------------------
class _FakeShadowPerpAdapter:
    def premium_index(self) -> dict[str, dict[str, Any]]:
        return {
            "SPYUSDT": {"mark_price": 590.5, "basis_bps": 6.5, "last_funding_pct": 0.01},
            "NVDAUSDT": {"mark_price": 135.2, "basis_bps": -38.0, "last_funding_pct": -0.025},
            "TSLAUSDT": {"mark_price": 250.0, "basis_bps": 12.0, "last_funding_pct": 0.015},
            "XAUUSDT": {"mark_price": 2950.0, "basis_bps": 4.0, "last_funding_pct": 0.008},
        }

    def ticker_24hr(self) -> dict[str, dict[str, Any]]:
        return {
            "SPYUSDT": {"last_price": 590.4},
            "NVDAUSDT": {"last_price": 135.1},
            "TSLAUSDT": {"last_price": 250.1},
            "XAUUSDT": {"last_price": 2949.5},
        }

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        assert depth == 20
        if symbol == "TSLAUSDT":
            raise RuntimeError("simulated single-symbol L2 failure")
        if symbol == "NVDAUSDT":
            return OrderBookImbalance(symbol, 135.15, 135.25, 7.4, 220_000.0, 680_000.0, -0.5111)
        if symbol == "SPYUSDT":
            return OrderBookImbalance(symbol, 590.40, 590.60, 3.39, 510_000.0, 490_000.0, 0.02)
        if symbol == "XAUUSDT":
            return OrderBookImbalance(symbol, 2949.5, 2950.5, 3.39, 400_000.0, 380_000.0, 0.0256)
        # 未上架合约返回空盘口，优雅跳过
        return OrderBookImbalance(symbol, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        del period, limit
        if symbol == "NVDAUSDT":
            return {"open_interest": 100_000.0, "open_interest_usd": 13_520_000.0}
        return {"open_interest": 10_000.0, "open_interest_usd": 5_900_000.0}


def test_shadow_perp_l2_capture_and_tradfi_alt_overlay_phase_isolation(tmp_path: Path) -> None:
    assert len(DEFAULT_TRADFI_SHADOW_PERPS) == 12
    db = tmp_path / "warehouse.duckdb"

    # 1) 盘后抓拍（2026-07-15 21:00 UTC = 17:00 EDT -> AFTER_HOURS）
    cap_res = capture_tradfi_shadow_perp_l2_snapshot(
        venue="binance",
        adapter=_FakeShadowPerpAdapter(),
        db_path=db,
        now_utc=datetime(2026, 7, 15, 21, 0, tzinfo=timezone.utc),
        depth=20,
    )
    assert cap_res["ok"] is True
    assert cap_res["session_phase"] == "AFTER_HOURS"
    assert cap_res["captured_count"] == 3  # SPY, NVDA, GLD 成功；TSLA 异常跳过；其余未上架跳过
    assert set(cap_res["symbols"]) == {"SPY", "NVDA", "GLD"}
    assert "TSLAUSDT" in cap_res["errors"]

    # 2) 再写入一条 RTH 盘中快照（AAPL，故意给极端 OFI=0.85 与 basis=65bps，验证 RTH 绝不触发干预）
    #    以及一条未来日期快照（2026-07-20，验证 as_of_date PIT 截断）
    upsert_tradfi_shadow_perp_snapshots(
        [
            {
                "captured_utc": "2026-07-15T15:00:00+00:00",
                "as_of_date": "2026-07-15",
                "us_symbol": "AAPL",
                "perp_symbol": "AAPLUSDT",
                "venue": "binance",
                "session_phase": "RTH",
                "mark_price": 230.0,
                "basis_bps": 65.0,
                "funding_rate_pct": 0.03,
                "oi_usd": 8_000_000.0,
                "l2_ofi_top20": 0.85,
                "bid_depth_usd": 900_000.0,
                "ask_depth_usd": 70_000.0,
                "spread_bps": 2.1,
            },
            {
                "captured_utc": "2026-07-20T21:00:00+00:00",
                "as_of_date": "2026-07-20",
                "us_symbol": "SPY",
                "perp_symbol": "SPYUSDT",
                "venue": "binance",
                "session_phase": "AFTER_HOURS",
                "mark_price": 605.0,
                "basis_bps": 55.0,
                "funding_rate_pct": 0.02,
                "oi_usd": 10_000_000.0,
                "l2_ofi_top20": 0.70,
                "bid_depth_usd": 700_000.0,
                "ask_depth_usd": 120_000.0,
                "spread_bps": 2.5,
            },
        ],
        db_path=db,
    )

    q_pit = query_tradfi_shadow_perp_snapshots(as_of_date="2026-07-15", db_path=db)
    assert q_pit["ok"] is True
    assert q_pit["distinct_dates"] == 1
    assert q_pit["non_rth_rows"] == 3  # 仅 SPY, NVDA, GLD 是 AFTER_HOURS；AAPL 是 RTH；07-20 被 PIT 过滤
    assert set(q_pit["symbols"]) == {"AAPL", "GLD", "NVDA", "SPY"}

    # 3) 写入宏观压力数据（含 07-14 obs -> 07-15 available，与 07-16 未来点）和 SEC 公告
    upsert_macro_pit_series(
        [
            {"series_id": "DGS2", "obs_date": "2026-07-14", "value": 4.90},
            {"series_id": "DGS10", "obs_date": "2026-07-14", "value": 4.40},  # 2s10s = -50 bps 深度倒挂
            {"series_id": "BAMLH0A0HYM2", "obs_date": "2026-07-14", "value": 5.20},  # HY OAS 高压力
            {"series_id": "VIXCLS", "obs_date": "2026-07-14", "value": 28.0},
            # 未来宏观数据（available_date=2026-07-17）绝不能泄露到 2026-07-15
            {"series_id": "DGS10", "obs_date": "2026-07-16", "value": 6.50},
            {"series_id": "BAMLH0A0HYM2", "obs_date": "2026-07-16", "value": 2.10},
        ],
        db_path=db,
    )
    upsert_sec_pit_filings(
        [
            {
                "symbol": "NVDA",
                "form_type": "8-K",
                "filed_date": "2026-07-14",
                "accession_no": "0001045810-26-000100",
                "items": "2.02,9.01",
                "sentiment_tag": "material_8k",
            },
            {
                "symbol": "AAPL",
                "form_type": "8-K",
                "filed_date": "2026-07-18",
                "accession_no": "0000320193-26-000200",
                "items": "4.02",
                "sentiment_tag": "material_8k_risk",
            },
        ],
        db_path=db,
    )

    overlay = compute_tradfi_alt_overlay(
        ["NVDA", "SPY", "AAPL"],
        options_snapshots_dir=tmp_path / "empty_opra",
        as_of_date="2026-07-15",
        db_path=db,
    )
    assert overlay["ok"] is True

    # 宏观只读融合验证（零未来函数）
    macro = overlay["macro_regime"]
    assert macro["available"] is True
    assert macro["read_only"] is True
    assert macro["yield_curve_2s10s_bps"] == pytest.approx(-50.0)
    assert macro["hy_oas_pct"] == pytest.approx(5.20)
    assert macro["macro_risk_scale"] < 0.70
    assert macro["regime"] == "STRESS_DEFENSIVE"

    # 影子永续 RTH vs 非 RTH 相位隔离验证
    sp = overlay["shadow_perp_overnight"]
    assert sp["available"] is True
    assert sp["read_only"] is True
    # AAPL 为 RTH，即使 OFI=0.85 & basis=65bps，也严格 SHADOW_RTH_FOLLOWER_INFO_ONLY 且不告警
    aapl_sp = sp["by_symbol"]["AAPL"]
    assert aapl_sp["session_phase"] == "RTH"
    assert aapl_sp["policy"] == "SHADOW_RTH_FOLLOWER_INFO_ONLY"
    assert aapl_sp["overnight_risk_alert"] is False
    # NVDA 为 AFTER_HOURS 且 OFI=-0.5111, basis=-38bps -> 只读隔夜风险提示
    nvda_sp = sp["by_symbol"]["NVDA"]
    assert nvda_sp["session_phase"] == "AFTER_HOURS"
    assert nvda_sp["policy"] == "OVERNIGHT_READONLY_RISK_ALERT"
    assert nvda_sp["overnight_risk_alert"] is True
    assert nvda_sp["direction"] == "BEARISH_SKEW"
    # SPY 为 AFTER_HOURS 且 OFI=0.02, basis=6.5bps -> 平稳不告警（07-20 未来快照未泄漏）
    spy_sp = sp["by_symbol"]["SPY"]
    assert spy_sp["overnight_risk_alert"] is False
    assert sp["alert_count"] == 1
    assert sp["alerts"][0]["us_symbol"] == "NVDA"

    # SEC PIT 优先查 DuckDB 且过滤未来公告
    sec_ev = overlay["sec_pit_events"]
    assert sec_ev["available"] is True
    assert sec_ev["source"] == "sec_pit_filings_duckdb"
    assert sec_ev["filings_count"] == 1
    assert sec_ev["material_8k_symbols"] == ["NVDA"]
    item_by_sym = {it["symbol"]: it for it in overlay["items"]}
    assert item_by_sym["NVDA"]["has_material_8k"] is True
    assert item_by_sym["AAPL"]["has_material_8k"] is False


# ---------------------------------------------------------------------------
# 6. get_altdata_warehouse_summary() 全底座聚合摘要
# ---------------------------------------------------------------------------
def test_get_altdata_warehouse_summary_aggregates_all_tables(tmp_path: Path) -> None:
    missing_db = tmp_path / "does_not_exist.duckdb"
    empty_sum = get_altdata_warehouse_summary(db_path=missing_db)
    assert empty_sum["ok"] is True
    assert empty_sum["db_exists"] is False
    assert empty_sum["opra_days"] == 0
    assert empty_sum["crypto_4h_oi_coverage_pct"] == 0.0
    assert not missing_db.exists()  # 只读摘要绝不凭空建库

    db = tmp_path / "full_warehouse.duckdb"
    upsert_options_surface_snapshot(
        [
            {"as_of_date": "2026-07-14", "symbol": "SPY", "spot": 590.0, "total_net_gex_m": 120.0},
            {"as_of_date": "2026-07-15", "symbol": "SPY", "spot": 592.0, "total_net_gex_m": 95.0},
            {"as_of_date": "2026-07-15", "symbol": "QQQ", "spot": 500.0, "total_net_gex_m": 40.0},
        ],
        db_path=db,
    )
    upsert_tradfi_shadow_perp_snapshots(
        [
            {
                "captured_utc": "2026-07-14T21:00:00+00:00",
                "as_of_date": "2026-07-14",
                "us_symbol": "NVDA",
                "perp_symbol": "NVDAUSDT",
                "venue": "binance",
                "session_phase": "AFTER_HOURS",
                "mark_price": 132.0,
                "basis_bps": 10.0,
                "l2_ofi_top20": 0.20,
            },
            {
                "captured_utc": "2026-07-15T21:00:00+00:00",
                "as_of_date": "2026-07-15",
                "us_symbol": "NVDA",
                "perp_symbol": "NVDAUSDT",
                "venue": "binance",
                "session_phase": "AFTER_HOURS",
                "mark_price": 135.0,
                "basis_bps": -30.0,
                "l2_ofi_top20": -0.45,
            },
        ],
        db_path=db,
    )
    upsert_macro_pit_series(
        [
            {"series_id": "DGS2", "obs_date": "2026-07-14", "value": 4.50},
            {"series_id": "DGS10", "obs_date": "2026-07-14", "value": 4.75},
            {"series_id": "BAMLH0A0HYM2", "obs_date": "2026-07-14", "value": 3.80},
        ],
        db_path=db,
    )
    upsert_sec_pit_filings(
        [
            {
                "symbol": "NVDA",
                "form_type": "8-K",
                "filed_date": "2026-07-15",
                "accession_no": "0001045810-26-000999",
                "items": "2.02",
            }
        ],
        db_path=db,
    )

    t0 = 1_750_000_000
    # 写入 4 根 4h bar：3 根有 OI (75%)，2 根有 funding_rate (50%)
    upsert_rich_bars(
        "crypto",
        "BTCUSDT",
        "4h",
        [
            {"t": t0 + i * 14400, "o": 100, "h": 101, "l": 99, "c": 100, "v": 10, "oi": 500 if i >= 1 else 0, "oi_usd": 50000 if i >= 1 else 0, "funding_rate": 0.0001 if i >= 2 else 0.0}
            for i in range(4)
        ],
        db_path=db,
    )
    # 写入 4 根 1h bar：2 根有 OI (50%)
    upsert_rich_bars(
        "crypto",
        "BTCUSDT",
        "1h",
        [
            {"t": t0 + i * 3600, "o": 100, "h": 101, "l": 99, "c": 100, "v": 10, "oi": 400 if i >= 2 else 0, "oi_usd": 40000 if i >= 2 else 0}
            for i in range(4)
        ],
        db_path=db,
    )

    summary = get_altdata_warehouse_summary(db_path=db)
    assert summary["ok"] is True
    assert summary["db_exists"] is True
    assert summary["opra_stored_days"] == 2
    assert summary["opra_rows"] == 3
    assert summary["opra_stored_latest_date"] == "2026-07-15"
    assert summary["opra_days"] == 0
    assert summary["opra_latest_date"] is None
    assert summary["shadow_perp_days"] == 2
    assert summary["shadow_perp_rows"] == 2
    assert summary["shadow_perp_latest_utc"] == "2026-07-15T21:00:00+00:00"
    assert summary["shadow_perp_latest_by_symbol"]["NVDA"]["mark_price"] == pytest.approx(135.0)
    assert summary["shadow_perp_latest_by_symbol"]["NVDA"]["l2_ofi_top20"] == pytest.approx(-0.45)
    assert summary["macro_series_counts"] == {"BAMLH0A0HYM2": 1, "DGS10": 1, "DGS2": 1}
    assert summary["macro_latest"]["DGS10"]["value"] == pytest.approx(4.75)
    assert summary["yield_curve_2s10s_bps"] == pytest.approx(25.0)
    assert summary["hy_oas_pct"] == pytest.approx(3.80)
    assert summary["sec_filings_count"] == 1
    assert summary["sec_latest_filed_date"] == "2026-07-15"
    assert summary["crypto_4h_oi_coverage_pct"] == pytest.approx(75.0)
    assert summary["crypto_4h_fr_coverage_pct"] == pytest.approx(50.0)
    assert summary["crypto_1h_oi_coverage_pct"] == pytest.approx(50.0)
