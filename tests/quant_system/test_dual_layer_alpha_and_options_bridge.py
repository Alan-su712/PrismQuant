"""双层解耦盈利架构离线回归测试：
1. 嘉信免费 OPRA 期权链 GEX / Zero-Gamma Flip / 25D Skew / 左尾概率 + summary.json 落盘 + tradfi_alt_factors 桥接 + LiveVolSignal 偏度缩放；
2. L3 快微结构（VPIN / OFI / Footprint VAL-VAH-POC / 扫止损）下沉至执行层（保护性止损永远零延迟直通 + Post-Only 红线）；
3. 横截面低换手慢变量正交因子（funding_carry_slow / oi_price_divergence_slow）严格因果不变性、角色分层与半衰期；
4. DuckDB options_surface_snapshots 幂等 PIT 读写 + Carry 机会扫描与健康报告。
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from quant_system.options.live_vol_signal import compute_vol_signal
from quant_system.options.schwab_chain import (
    collect_live_option_snapshots,
    compute_chain_gex_and_tail,
    parse_schwab_chain,
)
from quant_system.prism_core.alpha_x.carry_shadow_ledger import (
    build_carry_health_report,
    score_carry_opportunities,
    step_carry_shadow_ledger,
)
from quant_system.research_os.cross_sectional import (
    CS_FACTOR_SPECS,
    _align_universe_panel,
    compute_cs_momentum_factors,
    run_cross_sectional_momentum_analysis,
)
from quant_system.research_os.cta_execution import plan_cta_execution_slices
from quant_system.research_os.data_warehouse import (
    query_options_surface_history,
    upsert_options_surface_snapshot,
)
from quant_system.research_os.tradfi_alt_factors import compute_tradfi_alt_overlay


def _build_synthetic_schwab_chain_payload(
    *,
    symbol: str = "QQQ",
    spot: float = 500.0,
    iv30_atm: float = 22.0,
    iv90_atm: float = 20.0,
    skew_25d_pts: float = 8.0,
    call_oi_scale: float = 1.0,
    put_oi_scale: float = 1.0,
) -> dict:
    """构造 100% 离线、结构忠实于 Schwab get_option_chain API 的合成期权链 JSON。"""
    call_map_30: dict[str, list[dict]] = {}
    put_map_30: dict[str, list[dict]] = {}
    strikes = [460.0, 480.0, 495.0, 500.0, 505.0, 520.0, 540.0]
    deltas_call = [0.85, 0.72, 0.56, 0.50, 0.44, 0.25, 0.12]
    deltas_put = [-0.12, -0.25, -0.44, -0.50, -0.56, -0.72, -0.85]
    gammas = [0.004, 0.008, 0.014, 0.016, 0.014, 0.008, 0.004]

    for k, dc, dp, gm in zip(strikes, deltas_call, deltas_put, gammas):
        k_key = f"{k:.1f}"
        # 25D Put IV 比 25D Call IV 高 skew_25d_pts（百分点）
        c_iv = iv30_atm - (0.3 * skew_25d_pts if k > spot else 0.0)
        p_iv = iv30_atm + (0.7 * skew_25d_pts if k < spot else 0.0)
        c_oi = int((6000 if k >= spot else 1500) * call_oi_scale)
        p_oi = int((5500 if k <= spot else 1200) * put_oi_scale)
        call_map_30[k_key] = [
            {
                "symbol": f"{symbol}_30D_C_{int(k)}",
                "strikePrice": k,
                "daysToExpiration": 30,
                "bid": max(0.2, max(0.0, spot - k) + 2.5),
                "ask": max(0.3, max(0.0, spot - k) + 2.8),
                "mark": max(0.25, max(0.0, spot - k) + 2.65),
                "last": max(0.25, max(0.0, spot - k) + 2.65),
                "volatility": c_iv,
                "delta": dc,
                "gamma": gm,
                "theta": -0.12,
                "vega": 0.45,
                "totalVolume": int(c_oi * 0.25),
                "openInterest": c_oi,
                "inTheMoney": k < spot,
            }
        ]
        put_map_30[k_key] = [
            {
                "symbol": f"{symbol}_30D_P_{int(k)}",
                "strikePrice": k,
                "daysToExpiration": 30,
                "bid": max(0.2, max(0.0, k - spot) + 2.4),
                "ask": max(0.3, max(0.0, k - spot) + 2.7),
                "mark": max(0.25, max(0.0, k - spot) + 2.55),
                "last": max(0.25, max(0.0, k - spot) + 2.55),
                "volatility": p_iv,
                "delta": dp,
                "gamma": gm,
                "theta": -0.11,
                "vega": 0.45,
                "totalVolume": int(p_oi * 0.30),
                "openInterest": p_oi,
                "inTheMoney": k > spot,
            }
        ]

    call_map_90 = {
        f"{spot:.1f}": [
            {
                "symbol": f"{symbol}_90D_C_{int(spot)}",
                "strikePrice": spot,
                "daysToExpiration": 90,
                "bid": 15.0,
                "ask": 15.4,
                "mark": 15.2,
                "last": 15.2,
                "volatility": iv90_atm,
                "delta": 0.51,
                "gamma": 0.009,
                "theta": -0.07,
                "vega": 0.85,
                "totalVolume": 1200,
                "openInterest": 4000,
                "inTheMoney": False,
            }
        ]
    }
    put_map_90 = {
        f"{spot:.1f}": [
            {
                "symbol": f"{symbol}_90D_P_{int(spot)}",
                "strikePrice": spot,
                "daysToExpiration": 90,
                "bid": 14.5,
                "ask": 14.9,
                "mark": 14.7,
                "last": 14.7,
                "volatility": iv90_atm,
                "delta": -0.49,
                "gamma": 0.009,
                "theta": -0.07,
                "vega": 0.85,
                "totalVolume": 1100,
                "openInterest": 3800,
                "inTheMoney": False,
            }
        ]
    }
    return {
        "symbol": symbol,
        "underlyingPrice": spot,
        "callExpDateMap": {
            "2026-07-17:30": call_map_30,
            "2026-09-18:90": call_map_90,
        },
        "putExpDateMap": {
            "2026-07-17:30": put_map_30,
            "2026-09-18:90": put_map_90,
        },
    }


def test_schwab_chain_gex_tail_and_summary_json_bridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """嘉信免费 OPRA 期权链 -> GEX/Flip/左尾概率 -> summary.json + DuckDB -> tradfi_alt_factors 端到端打通。"""
    payload_calm = _build_synthetic_schwab_chain_payload(
        symbol="QQQ",
        spot=500.0,
        iv30_atm=18.0,
        iv90_atm=20.0,
        skew_25d_pts=3.0,
        call_oi_scale=1.6,
        put_oi_scale=0.8,
    )
    payload_stressed = _build_synthetic_schwab_chain_payload(
        symbol="SPY",
        spot=500.0,
        iv30_atm=28.0,
        iv90_atm=22.0,
        skew_25d_pts=10.0,
        call_oi_scale=0.6,
        put_oi_scale=1.9,
    )

    df_calm = parse_schwab_chain(payload_calm)
    df_stressed = parse_schwab_chain(payload_stressed)
    gex_calm = compute_chain_gex_and_tail(df_calm)
    gex_stressed = compute_chain_gex_and_tail(df_stressed)

    assert gex_calm["total_net_gex_m"] > 1.0
    assert gex_calm["gamma_regime"] == "POSITIVE_GAMMA"
    assert gex_stressed["total_net_gex_m"] < -1.0
    assert gex_stressed["gamma_regime"] == "NEGATIVE_GAMMA"
    assert gex_calm["zero_gamma_flip"] is not None
    assert 460.0 <= gex_calm["zero_gamma_flip"] <= 540.0
    assert 0.0 < gex_calm["rnd"]["left_tail_prob"] < gex_stressed["rnd"]["left_tail_prob"] < 1.0
    assert gex_calm["put_call_oi_ratio"] is not None and gex_stressed["put_call_oi_ratio"] is not None
    assert gex_stressed["put_call_oi_ratio"] > gex_calm["put_call_oi_ratio"]

    # 离线模拟 schwab_oauth.client()，验证 collect_live_option_snapshots 写出 summary.json 与 DuckDB
    class _FakeResp:
        def __init__(self, data: dict) -> None:
            self.status_code = 200
            self._data = data

        def json(self) -> dict:
            return self._data

    class _FakeClient:
        def get_option_chain(self, symbol: str, strike_count: int = 24) -> _FakeResp:
            return _FakeResp(payload_calm if symbol == "QQQ" else payload_stressed)

    from quant_system.broker import schwab_oauth

    monkeypatch.setattr(schwab_oauth, "client", lambda: _FakeClient())
    monkeypatch.setattr(schwab_oauth, "reset_client", lambda: None)

    snap_dir = tmp_path / "options_snapshots"
    db_path = tmp_path / "warehouse.duckdb"
    recs = collect_live_option_snapshots(
        symbols=("QQQ", "SPY"),
        snapshot_dir=snap_dir,
        persist_warehouse=True,
        warehouse_db_path=db_path,
    )
    assert len(recs) == 2

    day_dirs = [p for p in snap_dir.iterdir() if p.is_dir()]
    assert len(day_dirs) == 1
    summary_file = day_dirs[0] / "summary.json"
    assert summary_file.is_file()
    raw_summary = json.loads(summary_file.read_text(encoding="utf-8"))
    assert raw_summary["QQQ"]["data_source"] == "schwab_opra_live"
    assert raw_summary["SPY"]["gamma_regime"] == "NEGATIVE_GAMMA"

    # 验证 tradfi_alt_factors 不再读出 unavailable / 0.0，而是真实透出 GEX/Skew/Term/OI 比
    overlay = compute_tradfi_alt_overlay(["QQQ", "SPY"], options_snapshots_dir=snap_dir)
    assert overlay["ok"] is True
    assert overlay["real_opra_count"] == 2
    by_sym = {it["symbol"]: it for it in overlay["items"]}
    assert by_sym["QQQ"]["gex_source"] == "schwab_opra_live"
    assert by_sym["QQQ"]["gamma_regime"] == "POSITIVE_GAMMA"
    assert by_sym["SPY"]["gamma_regime"] == "NEGATIVE_GAMMA"
    assert by_sym["SPY"]["skew_25d"] is not None and by_sym["SPY"]["skew_25d"] > 0.06
    assert by_sym["SPY"]["term_ratio_30_90"] is not None and by_sym["SPY"]["term_ratio_30_90"] > 1.02
    assert by_sym["SPY"]["put_call_oi_ratio"] is not None
    assert by_sym["QQQ"]["alt_score"] > by_sym["SPY"]["alt_score"]

    # 入库可见时间向上取整到秒。固定读库时钟，同时验证边界两侧。
    from quant_system.research_os import data_warehouse

    available = raw_summary["SPY"]["available_ts"]
    assert available == math.ceil(datetime.fromisoformat(raw_summary["SPY"]["captured_utc"]).timestamp())
    when = datetime.fromtimestamp(available, timezone.utc) - timedelta(microseconds=1)

    class _ReadClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz)

    monkeypatch.setattr(data_warehouse, "datetime", _ReadClock)
    assert query_options_surface_history("SPY", db_path=db_path) == []
    when += timedelta(microseconds=1)
    hist = query_options_surface_history("SPY", db_path=db_path)
    assert len(hist) == 1
    assert hist[0]["gamma_regime"] == "NEGATIVE_GAMMA"
    assert hist[0]["data_source"] == "schwab_opra_live"


def test_tradfi_alt_overlay_parquet_fallback_without_summary_json(tmp_path: Path) -> None:
    """当日目录只有 .parquet 而缺 summary.json 时，tradfi_alt_factors 必须离线即时回算而非返回 unavailable。"""
    day_dir = tmp_path / "2026-06-15"
    day_dir.mkdir(parents=True, exist_ok=True)
    df = parse_schwab_chain(_build_synthetic_schwab_chain_payload(symbol="NVDA", spot=140.0, call_oi_scale=2.0, put_oi_scale=0.6))
    df.to_parquet(day_dir / "NVDA.parquet", index=False)

    overlay = compute_tradfi_alt_overlay(["NVDA"], options_snapshots_dir=tmp_path)
    assert overlay["ok"] is True
    assert overlay["real_opra_count"] == 1
    item = overlay["items"][0]
    assert item["gex_source"] == "schwab_opra_parquet"
    assert item["net_gex_m"] > 0.0
    assert item["skew_25d"] is not None


def test_live_vol_signal_skew_25d_integration_and_backward_compat() -> None:
    """验证 25D Skew 接入 LiveVolSignal 决策同时保持既有无偏度/低偏度路径 100% 兼容。"""
    # 兼容既有行为：无偏度 / 低偏度
    calm = compute_vol_signal(15.0, 17.5, 92.0)
    assert calm.panic_level == "CALM" and calm.size_multiplier == 1.0

    back_no_skew = compute_vol_signal(26.5, 24.5, 105.0)
    assert back_no_skew.panic_level == "BACKWARDATION" and back_no_skew.size_multiplier == 0.78

    back_mild_skew = compute_vol_signal(17.0, 18.5, 95.0, qqq_opt_term_ratio=1.08, qqq_skew_25d=0.05)
    assert back_mild_skew.panic_level == "BACKWARDATION" and back_mild_skew.size_multiplier == 0.78

    # 新增行为：高偏度单独触发 ELEVATED；倒挂 + 高偏度共振收敛至 0.68
    elev_by_skew = compute_vol_signal(15.0, 17.5, 92.0, qqq_skew_25d=0.09)
    assert elev_by_skew.panic_level == "ELEVATED" and elev_by_skew.size_multiplier == 1.0

    back_and_skew = compute_vol_signal(17.0, 18.5, 95.0, qqq_opt_term_ratio=1.08, qqq_skew_25d=0.095)
    assert back_and_skew.panic_level == "BACKWARDATION" and back_and_skew.size_multiplier == 0.68


def test_cta_execution_microstructure_protective_bypass_and_post_only_invariants() -> None:
    """验证 L3 快微结构下沉执行层：保护性止损永远零延迟直通，开仓毒流外扩 + Footprint 锚定严守 Post-Only。"""
    calm_ts = datetime(2026, 6, 15, 10, 30, tzinfo=timezone.utc)
    toxic_ctx = {
        "vpin_toxicity": 0.92,
        "ofi_z": -3.2,
        "sweep_detected": True,
        "footprint_val": 99.82,
        "footprint_vah": 100.18,
        "footprint_poc": 99.90,
    }

    # 1) 保护性止损：无论毒流多强，零延迟直通、价格与无微结构一致
    prot_base = plan_cta_execution_slices(
        symbol="BTCUSDT",
        side="SELL",
        order_notional_usd=5000.0,
        ref_price=100.0,
        bid=99.98,
        ask=100.02,
        is_protective_exit=True,
        ts=calm_ts,
    )
    prot_toxic = plan_cta_execution_slices(
        symbol="BTCUSDT",
        side="SELL",
        order_notional_usd=5000.0,
        ref_price=100.0,
        bid=99.98,
        ask=100.02,
        is_protective_exit=True,
        ts=calm_ts,
        microstructure_context=toxic_ctx,
    )
    assert prot_toxic["order_mode"] == "PROTECTIVE_LIMIT_IOC"
    assert prot_toxic["limit_price"] == prot_base["limit_price"]
    assert prot_toxic["slices"][0]["delay_sec"] == 0
    assert prot_toxic["microstructure_adjustment"]["bypassed_protective"] is True

    # 2) 普通开仓遇毒流：偏移放大（封顶 2.5x），挂单更保守且严格 Post-Only
    buy_base = plan_cta_execution_slices(
        symbol="BTCUSDT",
        side="BUY",
        order_notional_usd=1000.0,
        ref_price=100.0,
        bid=99.98,
        ask=100.02,
        ts=calm_ts,
    )
    buy_toxic = plan_cta_execution_slices(
        symbol="BTCUSDT",
        side="BUY",
        order_notional_usd=1000.0,
        ref_price=100.0,
        bid=99.98,
        ask=100.02,
        ts=calm_ts,
        microstructure_context={"vpin_toxicity": 0.90, "ofi_z": -3.0, "sweep_detected": True},
    )
    assert 1.0 < buy_toxic["microstructure_adjustment"]["micro_offset_mult"] <= 2.5
    assert buy_toxic["microstructure_adjustment"]["toxic_flow_detected"] is True
    assert buy_toxic["limit_price"] < buy_base["limit_price"]
    assert buy_toxic["limit_price"] <= 99.98  # 严守 BUY <= bid

    # 3) Footprint VAL 支撑锚定（<= 45 bps 内生效，> 45 bps 忽略）与 SELL VAH 阻力锚定
    buy_anchor = plan_cta_execution_slices(
        symbol="BTCUSDT",
        side="BUY",
        order_notional_usd=1000.0,
        ref_price=100.0,
        bid=99.98,
        ask=100.02,
        ts=calm_ts,
        microstructure_context={"footprint_val": 99.80, "footprint_poc": 99.88},
    )
    assert buy_anchor["microstructure_adjustment"]["micro_anchor_applied"] is True
    assert buy_anchor["limit_price"] == pytest.approx(99.88, abs=1e-5)
    assert buy_anchor["limit_price"] <= 99.98

    buy_far_anchor = plan_cta_execution_slices(
        symbol="BTCUSDT",
        side="BUY",
        order_notional_usd=1000.0,
        ref_price=100.0,
        bid=99.98,
        ask=100.02,
        ts=calm_ts,
        microstructure_context={"footprint_val": 98.50},  # 150 bps > 45 bps 上限
    )
    assert buy_far_anchor["microstructure_adjustment"]["micro_anchor_applied"] is False

    sell_anchor = plan_cta_execution_slices(
        symbol="BTCUSDT",
        side="SELL",
        order_notional_usd=1000.0,
        ref_price=100.0,
        bid=99.98,
        ask=100.02,
        ts=calm_ts,
        microstructure_context={"footprint_vah": 100.22, "ofi_z": 2.4},
    )
    assert sell_anchor["microstructure_adjustment"]["micro_anchor_applied"] is True
    assert sell_anchor["limit_price"] >= 100.02  # 严守 SELL >= ask


def _make_synthetic_panel(n_bars: int = 240, *, market: str = "crypto") -> dict[str, list[dict]]:
    rng = np.random.default_rng(20261216)
    syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "AVAXUSDT", "LINKUSDT"] if market == "crypto" else [
        "AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META"
    ]
    base_ts = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
    panel: dict[str, list[dict]] = {}
    for idx, sym in enumerate(syms):
        px = 100.0 * (1.0 + 0.15 * idx)
        oi = 1_000_000.0 * (1.0 + 0.2 * idx) if market == "crypto" else 0.0
        # 设计差异化资金费率与趋势，方便验证经济方向与半衰期
        base_fr = (-0.00015 + 0.00012 * idx) if market == "crypto" else 0.0
        drift = 0.0008 * (2 - idx)
        bars: list[dict] = []
        for t in range(n_bars):
            ret = drift + float(rng.normal(0.0, 0.008))
            o = px
            c = max(1.0, px * math.exp(ret))
            h = max(o, c) * (1.0 + abs(float(rng.normal(0.0, 0.003))))
            lo = min(o, c) * (1.0 - abs(float(rng.normal(0.0, 0.003))))
            vol = 1000.0 + abs(float(rng.normal(0.0, 200.0)))
            tbv = vol * (0.5 + float(np.clip(rng.normal(0.0, 0.12), -0.35, 0.35)))
            if market == "crypto":
                oi = max(100_000.0, oi * (1.0 + 0.004 * (idx - 2) + float(rng.normal(0.0, 0.01))))
            bars.append(
                {
                    "t": base_ts + t * 14400,
                    "o": o,
                    "h": h,
                    "l": lo,
                    "c": c,
                    "v": vol,
                    "qv": vol * c,
                    "trades": int(300 + rng.integers(0, 200)),
                    "tbv": tbv,
                    "tbqv": tbv * c,
                    "oi": oi,
                    "oi_usd": oi * c if market == "crypto" else 0.0,
                    "funding_rate": base_fr + float(rng.normal(0.0, 0.00002)) if market == "crypto" else 0.0,
                    "taker_ls_ratio": 1.0 + float(rng.normal(0.0, 0.1)),
                }
            )
            px = c
        panel[sym] = bars
    return panel


def test_cross_sectional_slow_factors_causal_invariance_and_tradfi_honesty() -> None:
    """验证新增慢周期正交因子的严格因果前缀不变性、经济方向、半衰期与美股诚实标注。"""
    spec_by_id = {s["id"]: s for s in CS_FACTOR_SPECS}
    assert "funding_carry_slow" in spec_by_id
    assert "oi_price_divergence_slow" in spec_by_id
    assert spec_by_id["funding_carry_slow"]["horizon_tier"] == "slow_structural"
    assert spec_by_id["funding_carry_slow"]["recommended_role"] == "alpha_core"
    assert spec_by_id["oi_price_divergence_slow"]["horizon_tier"] == "slow_structural"
    assert spec_by_id["orderflow_momentum"]["horizon_tier"] == "fast_microstructure"
    assert spec_by_id["orderflow_momentum"]["recommended_role"] == "execution_timing"

    panel_raw = _make_synthetic_panel(220, market="crypto")
    panel_perturbed = {sym: [dict(b) for b in bars] for sym, bars in panel_raw.items()}
    oos_split = 176
    # 极端扰动 OOS 区间（[oos_split:]）的价格、资金费率与 OI，验证 IS 前缀严格不变（零前视泄漏）
    for sym, bars in panel_perturbed.items():
        for t in range(oos_split, len(bars)):
            bars[t]["c"] *= 3.5
            bars[t]["h"] *= 3.5
            bars[t]["l"] *= 3.5
            bars[t]["funding_rate"] = 0.015
            bars[t]["oi"] *= 8.0

    aligned_a = _align_universe_panel(panel_raw)
    aligned_b = _align_universe_panel(panel_perturbed)
    fac_a = compute_cs_momentum_factors(aligned_a, oos_split=oos_split)
    fac_b = compute_cs_momentum_factors(aligned_b, oos_split=oos_split)

    for fid in ("funding_carry_slow", "oi_price_divergence_slow"):
        arr_a = fac_a[fid][:oos_split]
        arr_b = fac_b[fid][:oos_split]
        assert np.array_equal(np.isnan(arr_a), np.isnan(arr_b)), f"{fid} NaN mask drifted under OOS perturbation"
        fin = np.isfinite(arr_a)
        assert int(np.sum(fin)) > 0
        assert float(np.max(np.abs(arr_a[fin] - arr_b[fin]))) == 0.0

    # 经济方向：索引 0（负/低费率）在 funding_carry_slow 中平均得分显著高于索引 5（高正费率拥挤）
    fcs = fac_a["funding_carry_slow"][80:oos_split]
    assert float(np.nanmean(fcs[:, 0])) > float(np.nanmean(fcs[:, -1]))

    # 完整横截面分析（加密 vs 美股）
    res_crypto = run_cross_sectional_momentum_analysis(
        panel_raw, factor_id="funding_carry_slow", forward_horizon=8, interval="4h", market="crypto"
    )
    assert res_crypto["ok"] is True
    lb_crypto = {r["id"]: r for r in res_crypto["leaderboard"]}
    assert lb_crypto["funding_carry_slow"]["applicable"] is True
    assert lb_crypto["oi_price_divergence_slow"]["applicable"] is True
    assert lb_crypto["funding_carry_slow"]["signal_half_life_bars"] is not None
    assert lb_crypto["funding_carry_slow"]["signal_half_life_bars"] >= 2.0

    panel_tf = _make_synthetic_panel(220, market="tradfi")
    res_tf = run_cross_sectional_momentum_analysis(
        panel_tf, factor_id="csmom_vol_adj", forward_horizon=8, interval="4h", market="tradfi"
    )
    lb_tf = {r["id"]: r for r in res_tf["leaderboard"]}
    assert lb_tf["funding_carry_slow"]["applicable"] is False
    assert lb_tf["oi_price_divergence_slow"]["applicable"] is False
    assert lb_tf["oi_funding_momentum"]["applicable"] is False
    assert lb_tf["csmom_vol_adj"]["applicable"] is True


def test_duckdb_options_surface_snapshots_idempotent_pit_query(tmp_path: Path) -> None:
    """验证 DuckDB options_surface_snapshots 幂等覆盖写入与按日期 PIT 升序查询。"""
    db_path = tmp_path / "opts.duckdb"
    n1 = upsert_options_surface_snapshot(
        [
            {
                "symbol": "QQQ",
                "as_of_date": "2026-06-10",
                "captured_utc": "2026-06-10T15:00:00+00:00",
                "spot": 500.0,
                "iv_30d": 0.21,
                "iv_90d": 0.20,
                "term_ratio_30_90": 1.05,
                "skew_25d": 0.06,
                "put_call_oi_ratio": 1.15,
                "total_net_gex_m": 42.5,
                "zero_gamma_flip": 492.0,
                "gamma_regime": "POSITIVE_GAMMA",
                "rnd": {"left_tail_prob": 0.045},
                "n_contracts": 120,
            },
            {
                "symbol": "QQQ",
                "as_of_date": "2026-06-12",
                "captured_utc": "2026-06-12T15:00:00+00:00",
                "spot": 495.0,
                "iv_30d": 0.25,
                "iv_90d": 0.21,
                "term_ratio_30_90": 1.19,
                "skew_25d": 0.09,
                "put_call_oi_ratio": 1.45,
                "total_net_gex_m": -18.0,
                "zero_gamma_flip": 502.0,
                "gamma_regime": "NEGATIVE_GAMMA",
                "rnd": {"left_tail_prob": 0.11},
                "n_contracts": 125,
            },
        ],
        db_path=db_path,
    )
    assert n1 == 2

    # 幂等覆盖同日同标的
    upsert_options_surface_snapshot(
        {
            "symbol": "QQQ",
            "as_of_date": "2026-06-10",
            "captured_utc": "2026-06-10T19:00:00+00:00",
            "spot": 501.5,
            "total_net_gex_m": 55.0,
            "gamma_regime": "POSITIVE_GAMMA",
            "left_tail_prob": 0.04,
            "n_contracts": 122,
        },
        db_path=db_path,
    )
    rows = query_options_surface_history("QQQ", db_path=db_path)
    assert len(rows) == 2
    assert [r["as_of_date"] for r in rows] == ["2026-06-10", "2026-06-12"]
    assert rows[0]["total_net_gex_m"] == pytest.approx(55.0)
    assert rows[1]["gamma_regime"] == "NEGATIVE_GAMMA"

    # PIT 截止日筛选
    pit_rows = query_options_surface_history("QQQ", end_date="2026-06-10", db_path=db_path)
    assert len(pit_rows) == 1
    assert pit_rows[0]["as_of_date"] == "2026-06-10"


def test_carry_opportunity_scoring_and_health_report(tmp_path: Path) -> None:
    """验证 Carry 机会按净年化与回本天数排序，以及影子账本健康诊断报告。"""
    snaps = {
        "BTCUSDT": {"spot_price": 70000.0, "perp_price": 70035.0, "funding_rate": 0.00012, "funding_interval_sec": 28800},
        "SOLUSDT": {"spot_price": 150.0, "perp_price": 150.15, "funding_rate": 0.00045, "funding_interval_sec": 28800},
        "DOGEUSDT": {"spot_price": 0.15, "perp_price": 0.1498, "funding_rate": -0.00020, "funding_interval_sec": 28800},
    }
    ranked = score_carry_opportunities(snaps, holding_days=14.0)
    assert [r["symbol"] for r in ranked] == ["SOLUSDT", "BTCUSDT", "DOGEUSDT"]
    assert ranked[0]["eligible"] is True
    assert ranked[0]["net_apy_on_capital_pct"] > ranked[1]["net_apy_on_capital_pct"]
    assert ranked[0]["breakeven_days"] is not None and ranked[0]["breakeven_days"] < 3.0
    assert ranked[2]["eligible"] is False
    assert ranked[2]["breakeven_days"] is None

    # 推进影子账本两个 8h 周期并生成健康报告
    state_path = tmp_path / "carry_shadow.json"
    t0 = datetime(2026, 6, 15, 0, 10, tzinfo=timezone.utc)
    r1 = step_carry_shadow_ledger(snaps, state_path=state_path, initial_capital_usd=10_000.0, now=t0)
    assert r1["open_pairs_count"] >= 1
    r2 = step_carry_shadow_ledger(snaps, state_path=state_path, initial_capital_usd=10_000.0, now=t0 + timedelta(hours=8))
    report = build_carry_health_report(r2["state"])
    assert report["shadow_only"] is True
    assert report["open_pairs_count"] == r2["open_pairs_count"]
    assert report["funding_earned_usd"] > 0.0
    assert report["capital_utilization_pct"] > 0.0
    assert report["health_grade"] in {"HEALTHY", "DEGRADED"}
    assert len(report["active_positions_health"]) == r2["open_pairs_count"]
