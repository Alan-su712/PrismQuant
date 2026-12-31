"""Lane 2 红队回归测试：零未来函数（PIT）与 Research OS 全链路因果与耦合修复。

100% 离线、确定性、覆盖全部 11 个 Research OS 核心模块修复：
1. orderflow_features: 逐 bar 严格因果 tbv/trades 判定（OOS 注入不改 IS）、平局中位秩与全零 Spearman=0.0；
2. asymmetric_scheduler: 多标的按锚定 IS 截止时间戳截断、聚合 direction 跟随中位数 ric 符号、全零 Spearman=0.0；
3. data_warehouse: 美股盘中 4h/15m 对齐日线 VIX/TNX 严格用前一日收盘值（不提前偷看当日收盘），日线 1d 保持同日对齐；
4. tradfi_alt_factors: SEC Form 4 兼容 dollar_value 列名 + as_of_date PIT 截断（Form 4 / 8-K / OPRA 快照目录）；
5. factor_lab: 分体制 HMM causal_only=True + 透传 market、多重试验 DSR 校正区分单次 t 显著性、save_factor_run 支持 tradfi_50->tradfi；
6. hmm_regime: train_end == len(candles) 且 causal_only=True 拒绝静默退化为非因果模式；
7. cross_sectional: IS/OOS purge 空白期前强制清仓归零权重防跨界继承、_sharpe ddof=1、曲线末点保真；
8. service: run_regime_analysis_service 的 buy_hold_breakdown 与 strategy_breakdown 统一使用因果 HMM；
9. shadow_paper_bridge: 兼容扁平/嵌套 recipe 与 crypto_broad、避免 Double Z-score、UNAUDITED 不标 parity_clean=True、factor_ast 按 last_ts PIT 截断；
10. cta_engine: 纯 OOS DSR + 独立折状态 Walk-Forward 门禁、真实 n_obs/skew/kurt DSR、ATR 止损按真实跳空计亏且同柱禁重开、过滤 _unlisted 占位行、实盘求解器对齐 fo_filter/vol_ratio/band、曲线末点保真；
11. ai_central_dispatcher: 80% IS 因果 HMM 防 OOS 反喂、树/去重/保存限 IS、b_formula 去重、current_prob 读取、负 OOS Sharpe 禁止登顶、tradfi_50 归属 schwab、扁平化透传 shadow_paper_bridge。
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.broker.base import Quote
from quant_system.research_os import (
    ai_central_dispatcher,
    asymmetric_scheduler,
    cross_sectional,
    cta_engine,
    data_warehouse,
    factor_lab,
    hmm_regime,
    orderflow_features,
    service,
    shadow_paper_bridge,
    tradfi_alt_factors,
)


def _make_bars(
    n: int,
    *,
    start_ts: int = 1_760_000_000,
    step_sec: int = 3600,
    seed: int = 42,
    drift: float = 0.0004,
    vol: float = 0.008,
    include_tbv: bool = True,
    include_trades: bool = True,
    base_price: float = 100.0,
) -> list[dict[str, Any]]:
    rng = np.random.default_rng(seed)
    px = float(base_price)
    bars: list[dict[str, Any]] = []
    for i in range(n):
        o = px
        ret = float(rng.normal(drift, vol))
        c = max(0.5, o * math.exp(ret))
        h = max(o, c) * (1.0 + abs(float(rng.normal(0.0, 0.003))))
        lo = min(o, c) * max(0.5, 1.0 - abs(float(rng.normal(0.0, 0.003))))
        v = float(rng.uniform(800.0, 2500.0))
        row: dict[str, Any] = {
            "t": start_ts + i * step_sec,
            "o": round(o, 6),
            "h": round(h, 6),
            "l": round(lo, 6),
            "c": round(c, 6),
            "v": round(v, 4),
            "qv": round(v * c, 4),
            "oi": 1_000_000.0 + i * 500.0,
            "funding_rate": 0.0001,
            "taker_ls_ratio": 1.02,
        }
        if include_tbv:
            row["tbv"] = round(v * (0.55 if c >= o else 0.45), 4)
        if include_trades:
            row["n"] = int(rng.integers(50, 220))
        bars.append(row)
        px = c
    return bars


def _make_panel(
    syms: list[str],
    n: int,
    *,
    start_ts: int = 1_760_000_000,
    step_sec: int = 3600,
    seed_base: int = 10,
) -> dict[str, list[dict[str, Any]]]:
    return {
        sym: _make_bars(
            n,
            start_ts=start_ts,
            step_sec=step_sec,
            seed=seed_base + i * 7,
            drift=0.0006 - i * 0.0001,
            base_price=80.0 + i * 25.0,
        )
        for i, sym in enumerate(syms)
    }


# ---------------------------------------------------------------------------
# 1. Orderflow & Asymmetric Scheduler: 全零 Spearman + 逐 bar 因果 tbv + 多标的 PIT/方向
# ---------------------------------------------------------------------------
def test_spearman_midrank_and_zero_guard_in_orderflow_and_scheduler() -> None:
    zeros = np.zeros(80, dtype=np.float64)
    const = np.full(80, 3.14, dtype=np.float64)
    trend = np.linspace(-2.0, 2.0, 80)

    assert orderflow_features._safe_spearman(zeros, zeros) == 0.0
    assert orderflow_features._safe_spearman(zeros, trend) == 0.0
    assert orderflow_features._safe_spearman(const, trend) == 0.0
    assert asymmetric_scheduler._safe_spearman(zeros, zeros) == 0.0
    assert asymmetric_scheduler._safe_spearman(zeros, trend) == 0.0
    assert asymmetric_scheduler._safe_spearman(const, trend) == 0.0

    ties = np.array([5.0, 10.0, 10.0, 20.0, 20.0, 20.0], dtype=np.float64)
    expected = np.array([1.0, 2.5, 2.5, 5.0, 5.0, 5.0], dtype=np.float64)
    assert np.allclose(orderflow_features._rankdata(ties), expected, atol=1e-12)


def test_orderflow_per_bar_causal_tbv_and_trades_prefix_invariance() -> None:
    """OOS 突然出现 tbv/trades 绝不能通过全局 any() 回溯改变 IS 前缀微结构特征。"""
    n = 160
    split = 128
    base_bars = _make_bars(n, seed=19, include_tbv=False, include_trades=False)
    oos_mixed = [dict(b) for b in base_bars]
    for i in range(split, n):
        oos_mixed[i]["tbv"] = oos_mixed[i]["v"] * 0.72
        oos_mixed[i]["trades"] = 350

    ex_base = orderflow_features.extract_microstructure_features(base_bars)
    ex_mixed = orderflow_features.extract_microstructure_features(oos_mixed)

    assert ex_base["orderflow_mode"] == "bvc_ohlcv"
    assert ex_mixed["orderflow_mode"] == "hybrid_taker_bvc"

    for key in (
        "buy_vol",
        "sell_vol",
        "buy_ratio",
        "orderflow_imbalance",
        "trade_count",
        "trade_count_z",
        "buy_notional_duration",
    ):
        assert np.allclose(
            ex_base["fields"][key][:split],
            ex_mixed["fields"][key][:split],
            atol=1e-12,
        ), f"OOS tbv/trades leaked into IS prefix for field={key}"


def test_asymmetric_scheduler_panel_pit_cutoff_and_median_direction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """多标的面板必须按锚定 IS 截止时间戳截断（非各自 80%），且聚合 direction 跟随中位数 ric。"""
    anchor = _make_bars(150, start_ts=1_760_000_000, step_sec=3600, seed=31)
    # 晚上市标的：从锚定第 40 根开始覆盖到第 149 根（其自身 80% 会越过锚定第 120 根的 IS 截止点！）
    late_base = _make_bars(110, start_ts=1_760_000_000 + 40 * 3600, step_sec=3600, seed=41)
    late_perturbed = [dict(b) for b in late_base]
    anchor_cutoff_ts = anchor[int(len(anchor) * 0.80) - 1]["t"]
    for b in late_perturbed:
        if b["t"] > anchor_cutoff_ts:
            b["c"] *= 4.5
            b["h"] = b["c"] * 1.2
            b["l"] = b["c"] * 0.8
            b["v"] *= 10.0

    sched1 = asymmetric_scheduler.AsymmetricFactorScheduler(ledger_path=tmp_path / "l1.json")
    sched2 = asymmetric_scheduler.AsymmetricFactorScheduler(ledger_path=tmp_path / "l2.json")
    r1 = sched1.run_asymmetric_cycle(
        anchor,
        panel={"BTCUSDT": anchor, "LATEUSDT": late_base},
        allow_incubation=False,
        interval="1h",
    )
    r2 = sched2.run_asymmetric_cycle(
        anchor,
        panel={"BTCUSDT": anchor, "LATEUSDT": late_perturbed},
        allow_incubation=False,
        interval="1h",
    )
    assert r1["ok"] is True and r2["ok"] is True
    f1 = {x["id"]: (x["is_rank_ic"], x["priority_score"], x["direction"]) for x in r1["factors"]}
    f2 = {x["id"]: (x["is_rank_ic"], x["priority_score"], x["direction"]) for x in r2["factors"]}
    assert f1 == f2

    # 验证聚合 direction 跟随中位数 ric 符号而非仅取锚定单标的
    panel_dir = {
        "BTCUSDT": anchor,
        "ETHUSDT": _make_bars(150, start_ts=1_760_000_000, step_sec=3600, seed=52),
        "SOLUSDT": _make_bars(150, start_ts=1_760_000_000, step_sec=3600, seed=53),
        "BNBUSDT": _make_bars(150, start_ts=1_760_000_000, step_sec=3600, seed=54),
    }

    def _fake_eval(bars_in: Any, formula: str, **kwargs: Any) -> dict[str, Any]:
        # 锚定标的返回弱正 +0.01，其余三只标的返回强负 -0.14，中位数必为负！
        is_anchor = bars_in[0]["c"] == anchor[0]["c"] and bars_in[-1]["c"] == anchor[-1]["c"]
        ric_v = 0.01 if is_anchor else -0.14
        return {
            "ok": True,
            "direction": "positive" if ric_v >= 0 else "negative",
            "metrics": {
                "rank_ic": ric_v,
                "rank_icir": 0.1 if is_anchor else -1.1,
                "neff_t_stat": 0.2 if is_anchor else -2.5,
                "top_bottom_spread_bps": 2.0 if is_anchor else -18.0,
            },
            "distribution_audit": {
                "psi": {"psi_median": 0.05},
                "persistence": {"half_life_bars": 4.0},
            },
        }

    monkeypatch.setattr(asymmetric_scheduler, "evaluate_factor_expression", _fake_eval)
    sched3 = asymmetric_scheduler.AsymmetricFactorScheduler(ledger_path=tmp_path / "l3.json")
    r3 = sched3.run_asymmetric_cycle(anchor, panel=panel_dir, allow_incubation=False, interval="1h")
    assert r3["ok"] is True
    assert all(item["is_rank_ic"] < 0 and item["direction"] == "negative" for item in r3["factors"])


# ---------------------------------------------------------------------------
# 2. Data Warehouse: 美股 4h/15m 不偷看当日收盘 VIX/TNX；1d 保持同日对齐
# ---------------------------------------------------------------------------
def test_tradfi_intraday_macro_uses_prior_day_close_no_same_day_lookahead() -> None:
    d1 = int(datetime(2026, 6, 1, 13, 30, tzinfo=timezone.utc).timestamp())
    d2 = int(datetime(2026, 6, 2, 13, 30, tzinfo=timezone.utc).timestamp())
    d3 = int(datetime(2026, 6, 3, 13, 30, tzinfo=timezone.utc).timestamp())

    # 日线 VIX/TNX（Yahoo/Schwab 日线时间戳在当天开盘 13:30 UTC，但收盘值是当天 20:00 UTC 产生！）
    vix_daily = [(d1, 15.0), (d2, 42.0), (d3, 21.0)]
    tnx_daily = [(d1, 40.0), (d2, 50.0), (d3, 44.0)]

    # 1) 4h 盘中 K 线：绝不能在 Day 2 盘中 13:30 / 17:30 看到 Day 2 收盘的 42.0！
    bars_4h = [
        {"t": d1, "qv": 1e6},
        {"t": d1 + 14400, "qv": 1e6},
        {"t": d2, "qv": 1e6},
        {"t": d2 + 14400, "qv": 1e6},
        {"t": d3, "qv": 1e6},
    ]
    data_warehouse._enrich_tradfi_macro_fields(bars_4h, vix_daily, tnx_daily, interval="4h")
    assert "oi" not in bars_4h[0] and "oi" not in bars_4h[1]
    assert bars_4h[2]["oi"] == pytest.approx(15.0)
    assert bars_4h[3]["oi"] == pytest.approx(15.0)
    assert bars_4h[2]["funding_rate"] == pytest.approx(0.040 / 252.0, abs=1e-6)
    assert bars_4h[4]["oi"] == pytest.approx(42.0)

    # 2) 未传 interval 但 bar 步长为 1h（盘中）同样自动识别并滞后前一日收盘
    bars_1h = [{"t": d2, "qv": 1e6}, {"t": d2 + 3600, "qv": 1e6}, {"t": d3, "qv": 1e6}]
    data_warehouse._enrich_tradfi_macro_fields(bars_1h, vix_daily, tnx_daily)
    assert bars_1h[0]["oi"] == pytest.approx(15.0)
    assert bars_1h[1]["oi"] == pytest.approx(15.0)
    assert bars_1h[2]["oi"] == pytest.approx(42.0)

    # 3) 日线 1d 保持同日收盘对齐不变
    bars_1d = [{"t": d1, "qv": 1e6}, {"t": d2, "qv": 1e6}, {"t": d3, "qv": 1e6}]
    data_warehouse._enrich_tradfi_macro_fields(bars_1d, vix_daily, tnx_daily, interval="1d")
    assert bars_1d[0]["oi"] == pytest.approx(15.0)
    assert bars_1d[1]["oi"] == pytest.approx(42.0)
    assert bars_1d[2]["oi"] == pytest.approx(21.0)


# ---------------------------------------------------------------------------
# 3. TradFi Alt Factors: SEC Form 4 dollar_value 兼容 + as_of_date PIT 截断
# ---------------------------------------------------------------------------
def test_tradfi_alt_factors_dollar_value_and_as_of_date_pit_cutoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pandas as pd

    pq_dir = tmp_path / "data_clean" / "pre2025"
    pq_dir.mkdir(parents=True)
    pq_file = pq_dir / "sec_form4_open_market.parquet"
    df = pd.DataFrame(
        [
            {"symbol": "AAPL", "trans_code": "P", "dollar_value": 500_000.0, "filing_date": "2025-06-10"},
            {"symbol": "AAPL", "trans_code": "S", "dollar_value": 100_000.0, "filing_date": "2025-06-12"},
            # 未来申报（2025-06-20 巨额卖出），在 as_of_date="2025-06-15" 下必须被 PIT 排除！
            {"symbol": "AAPL", "trans_code": "S", "dollar_value": 9_000_000.0, "filing_date": "2025-06-20"},
        ]
    )
    df.to_parquet(pq_file, index=False)

    snap_dir = tmp_path / "opra_snaps"
    (snap_dir / "2025-06-10").mkdir(parents=True)
    (snap_dir / "2025-06-20").mkdir(parents=True)
    (snap_dir / "2025-06-10" / "summary.json").write_text(
        json.dumps({"AAPL": {"captured_utc": "2025-06-10T18:00:00Z", "spot": 200.0, "total_net_gex_m": 40.0, "gamma_regime": "POSITIVE_PIN", "data_source": "schwab_opra"}}),
        encoding="utf-8",
    )
    (snap_dir / "2025-06-20" / "summary.json").write_text(
        json.dumps({"AAPL": {"captured_utc": "2025-06-20T18:00:00Z", "spot": 180.0, "total_net_gex_m": -80.0, "gamma_regime": "NEGATIVE_VOL", "data_source": "schwab_opra"}}),
        encoding="utf-8",
    )

    sec_8k_dir = tmp_path / "cache" / "sec_8k"
    sec_8k_dir.mkdir(parents=True)
    (sec_8k_dir / "AAPL.json").write_text(
        json.dumps(
            {
                "filings": [
                    {"filing_date": "2025-06-19", "is_material": True},
                    {"filing_date": "2025-06-05", "is_material": False},
                ]
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(tradfi_alt_factors, "ROOT", tmp_path)
    monkeypatch.setattr(tradfi_alt_factors, "CACHE_DIR", tmp_path / "cache")

    res_pit = tradfi_alt_factors.compute_tradfi_alt_overlay(
        ["AAPL"],
        options_snapshots_dir=snap_dir,
        as_of_date="2025-06-15",
    )
    assert res_pit["ok"] is True
    assert res_pit["as_of_date"] == "2025-06-15"
    assert res_pit["sec_form4_count"] == 1
    item = res_pit["items"][0]
    assert item["snapshot_date"] == "2025-06-10"
    assert item["net_gex_m"] == pytest.approx(40.0)
    assert item["insider_net_ratio"] == pytest.approx((500_000.0 - 100_000.0) / 600_000.0, abs=1e-4)
    assert item["has_material_8k"] is False

    # 不截断时能看到 2025-06-20 巨额卖出与负 Gamma 快照
    res_full = tradfi_alt_factors.compute_tradfi_alt_overlay(["AAPL"], options_snapshots_dir=snap_dir)
    assert res_full["items"][0]["snapshot_date"] == "2025-06-20"
    assert res_full["items"][0]["insider_net_ratio"] < 0.0
    assert res_full["items"][0]["has_material_8k"] is True


# ---------------------------------------------------------------------------
# 4. Factor Lab / HMM Regime / Cross-Sectional / Service
# ---------------------------------------------------------------------------
def test_factor_lab_causal_hmm_multi_trial_dsr_and_save_tradfi_50(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bars = _make_bars(160, seed=61)
    hmm_calls: list[dict[str, Any]] = []
    orig_fit = factor_lab.fit_hmm_regimes

    def _spy_fit(candles: Any, **kwargs: Any) -> dict[str, Any]:
        hmm_calls.append(dict(kwargs))
        return orig_fit(candles, **kwargs)

    monkeypatch.setattr(factor_lab, "fit_hmm_regimes", _spy_fit)
    ev = factor_lab.evaluate_factor_expression(
        bars,
        "ts_zscore(ret_5, 20)",
        interval="1h",
        market="tradfi_50",
        include_hmm=True,
    )
    assert ev["ok"] is True
    assert len(hmm_calls) == 1
    assert hmm_calls[0]["causal_only"] is True
    assert hmm_calls[0]["market"] == "tradfi"

    # 多重试验校正：中等 t_stat=1.8 在 13 次试验下不得直接把单次 92.8% 标为 DSR
    rec = factor_lab._compute_factor_recommendation(
        compass_score=70.0,
        neff_t_stat=1.8,
        rank_icir=0.6,
        lifecycle={"decay_ratio": 0.9, "stage": "promoted"},
        correlation_profile={"orthogonality_score": 90.0, "is_redundant": False},
        n_trials=13,
    )
    assert rec["single_test_confidence_pct"] > 90.0
    assert rec["dsr_proxy_pct"] < rec["single_test_confidence_pct"] - 25.0
    assert rec["multiple_testing_trials"] == 13

    # save_factor_run 支持 tradfi_50 归属 tradfi
    saved = factor_lab.save_factor_run(
        {"formula": "ts_zscore(ret_5, 20)", "market": "tradfi_50", "symbol": "SPY", "interval": "1h"},
        path=tmp_path / "saved.json",
        lock_path=tmp_path / "saved.lock",
    )
    assert saved["market"] == "tradfi"


def test_hmm_regime_refuses_silent_noncausal_degradation_when_train_end_equals_len() -> None:
    bars = _make_bars(80, seed=71)
    res = hmm_regime.fit_hmm_regimes(bars, interval="1h", train_end=len(bars), causal_only=True)
    assert res["ok"] is False
    assert res["causal_mode"] is False
    assert "causal_only=True" in res["error"]


def test_cross_sectional_purge_gap_resets_weights_and_ddof1_and_curve_tail() -> None:
    panel = _make_panel(["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "AVAXUSDT", "XRPUSDT"], 400, seed_base=81)
    h = 8
    res = cross_sectional.run_cross_sectional_momentum_analysis(
        panel,
        factor_id="csmom_vol_adj",
        forward_horizon=h,
        interval="1h",
        market="crypto",
        fee_bps_one_way=5.0,
    )
    assert res["ok"] is True
    oos_split = int(res["oos_split_idx"])
    audit = res["rebal_audit"]
    is_steps = [a for a in audit if a["t"] < oos_split]
    oos_steps = [a for a in audit if a["t"] >= oos_split]
    assert is_steps and oos_steps
    # 存在 IS->OOS purge 空白期（is_steps[-1]["t"] + h < oos_steps[0]["t"]）
    assert is_steps[-1]["t"] + h < oos_steps[0]["t"]

    # OOS 首步必须从 0 权重起步：LS 首步换手应等于首步目标总杠杆 1.0，GP 首步权重等于从 0 出发的 alpha * aim_discount * w_ls
    first_oos = oos_steps[0]
    assert first_oos["turnovers"]["ls"] == pytest.approx(1.0, abs=1e-6)
    gp_cmp = res["summary"]["gp_comparison"]
    alpha_gp = float(gp_cmp["gp_alpha"])
    aim_disc = float(gp_cmp["gp_aim_discount"])
    for sym, w_ls in first_oos["ls_weights"].items():
        expected_gp_w = alpha_gp * aim_disc * w_ls
        assert first_oos["gp_ls_weights"].get(sym, 0.0) == pytest.approx(expected_gp_w, abs=1e-5)

    # 校验 _sharpe 使用 ddof=1（与手工 ddof=1 精确一致）
    oos_ls_rets = np.asarray(res["oos_period_returns"]["ls"], dtype=np.float64)
    if oos_ls_rets.size >= 5 and float(np.std(oos_ls_rets, ddof=1)) > 1e-12:
        expected_sr_ddof1 = round(
            float((np.mean(oos_ls_rets) / np.std(oos_ls_rets, ddof=1)) * math.sqrt((365.0 * 24.0) / h)),
            2,
        )
        assert res["summary"]["ls_sharpe_oos"] == pytest.approx(expected_sr_ddof1, abs=1e-6)

    # 曲线降采样末点必须精确保真（覆盖最后一步的 exit_t）
    assert res["curves"][-1]["t"] == int(panel["BTCUSDT"][min(len(panel["BTCUSDT"]) - 1, oos_steps[-1]["exit_t"])]["t"])


@pytest.mark.parametrize("length", [180, 720, 721])
def test_service_regime_analysis_uses_unified_causal_hmm(length) -> None:
    bars = _make_bars(length, seed=91)
    res = service.run_regime_analysis_service(
        market="crypto",
        symbol="BTCUSDT",
        interval="1h",
        formula="ts_zscore(ret_5, 20)",
        candles_override=bars,
    )
    assert res["ok"] is True
    assert res["causal_mode"] is True
    assert int(res["train_end_idx"]) == int(len(bars) * 0.80)
    assert len(res["buy_hold_breakdown"]) == 4
    assert len(res["strategy_breakdown"]) == 4
    assert res["candles"][-1]["t"] == bars[-1]["t"]
    indices = res["chart_indices"]
    assert indices == sorted(set(indices)) and indices[-1] == len(bars)-1
    assert [c["t"] for c in res["candles"]] == [bars[i]["t"] for i in indices]


# ---------------------------------------------------------------------------
# 5. Shadow Paper Bridge: 扁平/嵌套 + crypto_broad + 去 Double Z-score + UNAUDITED + factor_ast PIT
# ---------------------------------------------------------------------------
def test_shadow_paper_bridge_nested_crypto_broad_double_z_unaudited_and_factor_pit(
    tmp_path: Path,
) -> None:
    bridge = shadow_paper_bridge.ShadowPaperBridge(
        base_dir=tmp_path / "sb",
        warehouse_path=tmp_path / "sb" / "wh.duckdb",
    )

    # 1) 嵌套 recipe 与 crypto_broad 白名单保真
    dep_nested = bridge.deploy_recipe(
        {
            "market": "crypto_broad",
            "interval": "1h",
            "recipe": {
                "id": "gp2013_dynamic_cta",
                "w_csmom": 0.42,
                "top_k": 5,
                "rebalance_bars": 8,
                "no_trade_band": 0.06,
                "high_vol_scale": 0.25,
                "rebalance_mode": "gp_dynamic",
            },
        }
    )
    assert dep_nested["ok"] is True
    rcp = dep_nested["recipe"]
    assert rcp["market"] == "crypto_broad"
    assert rcp["id"] == "gp2013_dynamic_cta"
    assert rcp["w_csmom"] == pytest.approx(0.42)
    assert rcp["top_k"] == 5
    assert rcp["rebalance_bars"] == 8
    assert rcp["no_trade_band"] == pytest.approx(0.06)
    assert rcp["high_vol_scale"] == pytest.approx(0.25)
    assert rcp["rebalance_mode"] == "gp_dynamic"

    # 2) UNAUDITED 状态下绝不能标为 parity_clean=True，非强制导出必须被拦截
    bridge._state["step_count"] = 8
    bridge._state["last_parity_audit"] = None
    bridge._save_state()
    st_un = bridge.get_status()
    assert st_un["live_promotion"]["parity_verdict"] == "UNAUDITED"
    assert st_un["live_promotion"]["checks"]["parity_clean"] is False
    assert st_un["live_promotion"]["ready"] is False
    promo_un = bridge.promote_to_live_candidate(force=False)
    assert promo_un["ok"] is False
    assert "UNAUDITED" in promo_un["error"]

    # 3) factor_ast：已标准化公式不强套 36-bar Double Z-score，且验毒按 last_ts 严格 PIT 截断
    dep_fac = bridge.deploy_factor_strategy(
        {
            "formula": "clip(ret_1 * 0.0 + 2.0, -4.0, 4.0)",
            "market": "crypto_broad",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "entry_z": 0.75,
            "exit_z": 0.15,
        }
    )
    assert dep_fac["ok"] is True
    assert dep_fac["recipe"]["market"] == "crypto_broad"

    bars_t0 = _make_bars(80, start_ts=1_760_000_000, step_sec=3600, seed=101)
    q_t0 = {
        "BTCUSDT": Quote(
            symbol="BTCUSDT",
            bid=bars_t0[-1]["c"] * 0.9999,
            ask=bars_t0[-1]["c"] * 1.0001,
            last=bars_t0[-1]["c"],
            timestamp=datetime.now(timezone.utc),
        )
    }
    step1 = bridge.step_forward_paper(quotes_override=q_t0, panel_override={"BTCUSDT": bars_t0})
    assert step1["ok"] is True
    # 常数 +2.0 经 clip(...) 走 _build_signal_z 必须保持 +2.0（绝不被 36-bar Double Z-score 变 0.0）
    assert step1["last_signal_z"] == pytest.approx(2.0, abs=1e-3)
    assert bridge._state["parity_history"][-1]["target_weights"].get("BTCUSDT", 0.0) > 0.5

    # 追加未来剧烈反转行情后，回放仍须按原时点截断。外部面板只供诊断。
    bridge2 = shadow_paper_bridge.ShadowPaperBridge(
        base_dir=tmp_path / "sb2",
        warehouse_path=tmp_path / "sb2" / "wh.duckdb",
    )
    bridge2.deploy_factor_strategy(
        {
            "formula": "ts_zscore(ret_5, 20)",
            "market": "crypto",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "entry_z": 0.25,
            "exit_z": 0.0,
        }
    )
    bars_up = _make_bars(100, start_ts=1_760_000_000, step_sec=3600, seed=105, drift=0.005, vol=0.003)
    q_up = {
        "BTCUSDT": Quote(
            symbol="BTCUSDT",
            bid=bars_up[-1]["c"] * 0.9999,
            ask=bars_up[-1]["c"] * 1.0001,
            last=bars_up[-1]["c"],
            timestamp=datetime.now(timezone.utc),
        )
    }
    st2 = bridge2.step_forward_paper(quotes_override=q_up, panel_override={"BTCUSDT": bars_up})
    assert st2["ok"] is True
    # 追加 15 根未来暴跌 bar（若未按 last_ts PIT 截断，重放会立刻变空仓触发 POISON_DETECTED_BLOCK）
    future_crash = _make_bars(
        15,
        start_ts=bars_up[-1]["t"] + 3600,
        step_sec=3600,
        seed=106,
        drift=-0.04,
        vol=0.01,
        base_price=bars_up[-1]["c"],
    )
    audit_pit = bridge2.audit_paper_backtest_parity(panel_override={"BTCUSDT": bars_up + future_crash})
    assert audit_pit["ok"] is True
    assert audit_pit["verdict"] == "DIAGNOSTIC_ONLY"
    assert not audit_pit["timing_verified"] and audit_pit["weight_l1_drift"] == 0
    assert audit_pit["weight_l1_drift"] == pytest.approx(0.0, abs=1e-6)


# ---------------------------------------------------------------------------
# 6. CTA Engine: DSR 真实偏度/峰度/n_obs + 纯 OOS 门禁 + ATR 真实跳空止损 + _unlisted + 实盘对齐
# ---------------------------------------------------------------------------
def test_cta_segment_metrics_uses_real_n_obs_and_skew_kurtosis() -> None:
    rng = np.random.default_rng(2026)
    n = 360
    ts = np.array([1_760_000_000 + i * 3600 for i in range(n)], dtype=np.int64)
    # 构造两个 Sharpe 近似但分布不同（正态 vs 负偏肥尾）的收益序列
    base = rng.normal(0.0012, 0.006, size=n)
    neg_skew = base.copy()
    neg_skew[::30] = -0.045
    neg_skew += float(np.mean(base) - np.mean(neg_skew))  # 对齐均值

    m_norm = cta_engine._segment_metrics(base, np.zeros(n), "1h", n_trials=12, market="crypto", timestamps=ts)
    m_fat = cta_engine._segment_metrics(neg_skew, np.zeros(n), "1h", n_trials=12, market="crypto", timestamps=ts)

    assert m_norm["n_obs"] == n
    assert m_fat["n_obs"] == n
    assert m_fat["skewness"] < -1.0
    assert m_fat["kurtosis"] > 6.0

    # 用同一 observed_sharpe 校验真实偏度/峰度确实严格压低 DSR
    dsr_norm = cta_engine._deflated_sharpe_ratio(
        2.0, n, n_trials=12, skewness=m_norm["skewness"], kurtosis=m_norm["kurtosis"], market="crypto", periods_per_year=8760.0
    )
    dsr_fat = cta_engine._deflated_sharpe_ratio(
        2.0, n, n_trials=12, skewness=m_fat["skewness"], kurtosis=m_fat["kurtosis"], market="crypto", periods_per_year=8760.0
    )
    assert dsr_fat < dsr_norm


def test_cta_atr_stop_real_gap_loss_and_no_same_bar_reentry() -> None:
    """单根暴跌 -25% 触发 ATR 止损时必须吃满真实跳空损失（不免费封顶在 -atr_stop），且同柱禁止按滞后信号重开。"""
    syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"]
    n = 200
    t0 = 1_760_000_000
    panel: dict[str, list[dict[str, Any]]] = {}
    for j, sym in enumerate(syms):
        px = 100.0
        bars: list[dict[str, Any]] = []
        for i in range(n):
            o = px
            # 稳定慢涨让 BTCUSDT/ETHUSDT 保持强多头信号与满仓，SOLUSDT/BNBUSDT 阴跌不触发多头开仓；
            # 在第 80 根（再平衡 bar: (80-26)%6==0）对全池单根跳空暴跌 -25%，确保已持仓标的止损后同柱绝不重开
            if i == 80:
                c = o * 0.75
            else:
                c = o * (1.0035 if j < 2 else 0.9990)
            bars.append(
                {
                    "t": t0 + i * 3600,
                    "o": o,
                    "h": max(o, c) * 1.001,
                    "l": min(o, c) * 0.999,
                    "c": c,
                    "v": 5000.0,
                    "qv": 5000.0 * c,
                    "tbv": 4200.0 if i != 80 else 500.0,
                    "n": 150,
                    "oi": 1_000_000.0 + i * 2000.0,
                    "funding_rate": 0.00005,
                    "taker_ls_ratio": 1.1,
                }
            )
            px = c
        panel[sym] = bars

    res = cta_engine.run_pure_math_cta_pipeline(
        panel,
        market="crypto",
        interval="1h",
        allow_short=False,
        rebalance_bars=6,
        enable_alphax_tactical=True,
        enable_orthogonal_carry=False,
        taker_fee_bps=0.0,
        maker_fee_bps=0.0,
        slippage_bps=0.0,
        funding_annual_bps=0.0,
        max_dd_halt_pct=90.0,
        fast_mode=True,
    )
    assert res["ok"] is True
    assert res["alphax_stops_triggered"] >= 1

    # 定位暴跌 bar i=80（ts = t0 + 80*3600）与紧接着的下一根 bar i=81
    curve_by_t = {c["t"]: c for c in res["curves"]}
    crash_c = curve_by_t[t0 + 80 * 3600]
    next_c = curve_by_t[t0 + 81 * 3600]
    # 若旧代码把亏损免费封顶在 -atr_stop (约 -1.2%~-2%)，则 hifi_ret 会 > -0.03；
    # 真实跳空 -25% 必须吃满真实损失，明显比 -6% 更惨！
    assert crash_c["hifi_ret"] < -0.08
    # 第 80 根恰好也是再平衡 bar ((80-26)%6==0)，止损后禁止按滞后信号 sig_t=78 同柱重开，
    # 故第 81 根持仓为 0，收益严格为 0.0！
    assert next_c["hifi_ret"] == pytest.approx(0.0, abs=1e-12)


def test_cta_oos_gate_walk_forward_unlisted_and_live_solver_parity() -> None:
    # 1) 样本外不足 4*16=64 根时，walk_forward 绝不能用全样本冒充，且 passed_oos_gate 必须为 False
    short_panel = _make_panel(["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"], 180, step_sec=3600, seed_base=120)
    res_short = cta_engine.run_pure_math_cta_pipeline(
        short_panel, market="crypto", interval="1h", fast_mode=True
    )
    assert res_short["ok"] is True
    wf = res_short["walk_forward"]
    assert wf["sample_region"] == "full_range_fallback"
    assert wf["folds"] == []
    assert wf["wf_passed"] is False
    assert "非严格 Walk-Forward" in wf["note_cn"]
    assert res_short["oos_audit"]["passed_oos_gate"] is False

    # 2) 晚上市标的（含大量 _unlisted c=0.0 占位行）注入精英因子不崩溃、无 NaN/尖峰，且曲线保真末点
    long_panel = _make_panel(["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"], 420, step_sec=3600, seed_base=130)
    long_panel["NEWUSDT"] = _make_bars(
        180,
        start_ts=long_panel["BTCUSDT"][240]["t"],
        step_sec=3600,
        seed=199,
        base_price=500.0,
    )
    res_unlisted = cta_engine.run_pure_math_cta_pipeline(
        long_panel,
        market="crypto",
        interval="1h",
        elite_factor_formulas=[{"id": "ef1", "formula": "ts_zscore(ret_1, 12)", "weight": 1.0, "sign": 1.0}],
        elite_blend_weight=0.25,
        recency_gate=True,
        fast_mode=False,
    )
    assert res_unlisted["ok"] is True
    assert res_unlisted["curves"][-1]["t"] == long_panel["BTCUSDT"][-1]["t"]
    assert res_unlisted["walk_forward"]["sample_region"] == "oos_20"
    assert res_unlisted["walk_forward"]["independent_fold_state"] is True
    assert len(res_unlisted["walk_forward"]["folds"]) == 4

    # 3) 实盘目标仓位求解器对齐 fo_filter_mode 与 no_trade_band
    hot_panel = _make_panel(["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"], 220, step_sec=3600, seed_base=150)
    # 末尾所有标的资金费率极度过热（>= 4 bps），在 breakout_moderate_oi_cool_fr 下应全部过滤
    for sym, bars in hot_panel.items():
        for b in bars:
            b["funding_rate"] = 0.0006  # 6 bps >= 4 bps
            b["oi"] = 1_000_000.0
    res_fo = cta_engine.run_pure_math_cta_pipeline(
        hot_panel,
        market="crypto",
        interval="1h",
        allow_short=False,
        enable_orthogonal_carry=False,
        funding_oi_filter_mode="breakout_moderate_oi_cool_fr",
        fast_mode=True,
    )
    assert res_fo["ok"] is True
    assert res_fo["paper_kernels"]["live_target_weights"] == {}

    # 验证 no_trade_band 在实盘目标仓位生效：若当前持仓与目标差 < band，维持 live_prev_weights
    base_live = cta_engine.run_pure_math_cta_pipeline(
        short_panel, market="crypto", interval="1h", allow_short=False, no_trade_band=0.0, fast_mode=True
    )
    w0 = base_live["paper_kernels"]["live_target_weights"]
    if w0:
        first_sym = next(iter(w0))
        prev_shifted = {k: (v + 0.01 if k == first_sym else v) for k, v in w0.items()}
        banded_live = cta_engine.run_pure_math_cta_pipeline(
            short_panel,
            market="crypto",
            interval="1h",
            allow_short=False,
            no_trade_band=0.20,
            live_prev_weights=prev_shifted,
            fast_mode=True,
        )
        assert banded_live["paper_kernels"]["live_target_weights"].get(first_sym) == pytest.approx(
            prev_shifted[first_sym], abs=1e-4
        )


# ---------------------------------------------------------------------------
# 7. AI Central Dispatcher: 因果 HMM / OOS 不变性 / b_formula / current_prob / 负夏普禁晋级 / tradfi_50->schwab / 扁平 shadow
# ---------------------------------------------------------------------------
def test_dispatcher_causal_hmm_b_formula_current_prob_negative_sr_and_tradfi50_venue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "disp.duckdb"
    syms = ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"]
    base_panel = _make_panel(syms, 220, start_ts=1_760_000_000, step_sec=3600, seed_base=210)
    for sym, bars in base_panel.items():
        data_warehouse.upsert_rich_bars("tradfi", sym, "1h", bars, db_path=db_path, source="yahoo_1h_bvc")

    hmm_spy: list[dict[str, Any]] = []
    orig_fit = ai_central_dispatcher.fit_hmm_regimes

    def _spy_hmm(candles: Any, **kwargs: Any) -> dict[str, Any]:
        hmm_spy.append({"len": len(candles), **kwargs})
        return orig_fit(candles, **kwargs)

    monkeypatch.setattr(ai_central_dispatcher, "fit_hmm_regimes", _spy_hmm)

    # 1) 验证 Stage 5 HMM 使用 80% IS (train_end=oos_split, causal_only=True) 且 OOS 扰动不改变 IS 体制与缩放
    disp1 = ai_central_dispatcher.ResearchCentralDispatcher(
        base_dir=tmp_path / "ros1",
        warehouse_path=db_path,
        proposals_path=tmp_path / "prop1.json",
    )
    disp1.update_config({"market_mode": "tradfi", "interval": "1h", "auto_sync_if_stale": False})
    rep1 = disp1.run_cycle_sync(market="tradfi", interval="1h", use_llm=False, trigger="pit_base")
    assert rep1["ok"] is True
    assert hmm_spy and hmm_spy[-1]["causal_only"] is True
    assert hmm_spy[-1]["train_end"] == int(220 * 0.80)
    assert rep1["regime"]["causal_mode"] is True
    assert "current_prob" in rep1["regime"]
    assert rep1["regime"]["confidence_pct"] == pytest.approx(rep1["regime"]["current_prob"] * 100.0, abs=0.2)

    # 极端篡改 20% OOS 末尾数据，验证 regime 与 factor_tree.kept_formulas 严格不变
    db_path2 = tmp_path / "disp_pert.duckdb"
    pert_panel = {s: [dict(b) for b in bars] for s, bars in base_panel.items()}
    oos_split = int(220 * 0.80)
    for sym, bars in pert_panel.items():
        for i in range(oos_split, len(bars)):
            bars[i]["c"] *= 3.5 if i % 2 == 0 else 0.3
            bars[i]["h"] = bars[i]["c"] * 1.4
            bars[i]["l"] = bars[i]["c"] * 0.6
        data_warehouse.upsert_rich_bars("tradfi", sym, "1h", bars, db_path=db_path2, source="yahoo_1h_bvc")

    disp2 = ai_central_dispatcher.ResearchCentralDispatcher(
        base_dir=tmp_path / "ros2",
        warehouse_path=db_path2,
        proposals_path=tmp_path / "prop2.json",
    )
    disp2.update_config({"market_mode": "tradfi", "interval": "1h", "auto_sync_if_stale": False})
    rep2 = disp2.run_cycle_sync(market="tradfi", interval="1h", use_llm=False, trigger="pit_pert")
    assert rep2["ok"] is True
    assert rep2["regime"]["current_regime"] == rep1["regime"]["current_regime"]
    assert rep2["regime"]["recommended_high_vol_scale"] == rep1["regime"]["recommended_high_vol_scale"]
    assert rep2["regime"]["current_prob"] == rep1["regime"]["current_prob"]
    assert rep2["factor_tree"]["kept_formulas"] == rep1["factor_tree"]["kept_formulas"]
    assert rep2["asymmetric_dispatch"]["elite_factors"] == rep1["asymmetric_dispatch"]["elite_factors"]
    assert rep2["cta_optimization"]["selected_recipe"] == rep1["cta_optimization"]["selected_recipe"]

    # 2) 验证 b_formula 去重、负 OOS Sharpe 禁止初代登顶、tradfi_50 提案归属 schwab、扁平化透传 shadow_paper_bridge
    captured_shadow: list[dict[str, Any]] = []
    captured_proposals: list[dict[str, Any]] = []

    def _fake_corr(bars_in: Any, formulas: list[str]) -> dict[str, Any]:
        return {
            "ok": True,
            "redundant_pairs": [{"a_formula": formulas[0], "b_formula": formulas[1], "corr": 0.96}]
            if len(formulas) >= 2
            else [],
        }

    def _fake_cta_neg(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "stage_b_in_sample_80": {"sharpe": 1.2, "max_drawdown_pct": 5.0, "total_return_pct": 12.0},
            "stage_b_oos_20": {"sharpe": -0.45, "max_drawdown_pct": 9.0, "total_return_pct": -3.2, "dsr_prob": 0.05},
            "stage_b_hifi_full": {"sharpe": 0.8, "max_drawdown_pct": 9.0, "total_return_pct": 8.0, "dsr_prob": 0.72},
            "oos_audit": {"passed_oos_gate": False, "verdict_cn": "fail"},
            "three_tier_bridge": {},
            "latest_sim_allocation": [{"symbol": "SPY", "side": "LONG", "weight_pct": 30.0}],
        }

    monkeypatch.setattr(ai_central_dispatcher, "compute_factor_correlation_matrix", _fake_corr)
    monkeypatch.setattr(ai_central_dispatcher, "run_pure_math_cta_pipeline", _fake_cta_neg)

    disp_neg = ai_central_dispatcher.ResearchCentralDispatcher(
        base_dir=tmp_path / "ros_neg",
        warehouse_path=db_path,
        proposals_path=tmp_path / "prop_neg.json",
    )
    disp_neg.update_config({"market_mode": "tradfi", "interval": "1h", "auto_sync_if_stale": False})
    rep_neg = disp_neg.run_cycle_sync(market="tradfi", interval="1h", use_llm=False, trigger="neg_sr")
    assert rep_neg["ok"] is True
    # 负 OOS Sharpe 绝对不得确立初代冠军！
    assert rep_neg["evolution"]["promoted"] is False
    assert rep_neg["evolution"]["champion"] is None
    # b_formula 去重必须真正减少保留公式数量
    assert rep_neg["factor_tree"]["pruned_redundant_pairs"] == 1
    assert len(rep_neg["factor_tree"]["kept_formulas"]) >= 1

    # 3) 验证 tradfi_50 提案归属 schwab 且 auto_shadow_sync 扁平化透传 best_recipe
    from tests.quant_system.dispatch_controls import hourly_control

    # 正面对照需要足够的小时收益。缺失重训证据仍用原始短面板检验。
    short_panel = base_panel
    replay = ai_central_dispatcher.evaluate_nested_walk_forward
    db_path = tmp_path / "route.duckdb"
    for sym, rows in _make_panel(syms, 3000, start_ts=1_760_000_000, step_sec=3600, seed_base=210).items():
        data_warehouse.upsert_rich_bars("tradfi", sym, "1h", rows, db_path=db_path, source="yahoo_1h_bvc")

    def short_replay(panel, *args):
        return replay(short_panel, *args)

    monkeypatch.setattr(ai_central_dispatcher, "evaluate_nested_walk_forward", short_replay)
    _cta_call_idx = {"n": 0}

    def _fake_cta_pass(panel, **kwargs: Any) -> dict[str, Any]:
        result = hourly_control(panel, _cta_call_idx["n"])
        _cta_call_idx["n"] += 1
        return result

    def _fake_diag(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "mode": "rules", "report": {"grade": "PASS", "headline": "ok"}}

    class _FakeBridge:
        def deploy_recipe(self, payload: dict[str, Any]) -> dict[str, Any]:
            captured_shadow.append(dict(payload))
            return {"ok": True}

    from quant_system.agent_bridge import proposal_queue

    orig_create = proposal_queue.ProposalQueue.create

    def _spy_create(self: Any, **kwargs: Any) -> dict[str, Any]:
        captured_proposals.append(dict(kwargs))
        return orig_create(self, **kwargs)

    monkeypatch.setattr(ai_central_dispatcher, "run_pure_math_cta_pipeline", _fake_cta_pass)
    monkeypatch.setattr(ai_central_dispatcher, "run_llm_diagnose_service", _fake_diag)
    monkeypatch.setattr(shadow_paper_bridge, "get_shadow_paper_bridge", lambda **kw: _FakeBridge())
    monkeypatch.setattr(proposal_queue.ProposalQueue, "create", _spy_create)

    disp_t50 = ai_central_dispatcher.ResearchCentralDispatcher(
        base_dir=tmp_path / "ros_t50",
        warehouse_path=db_path,
        proposals_path=tmp_path / "prop_t50.json",
    )
    disp_t50.update_config(
        {
            "market_mode": "tradfi_50",
            "interval": "1h",
            "auto_sync_if_stale": False,
            "auto_propose_if_pass": True,
            "auto_shadow_sync": True,
        }
    )
    blocked = disp_t50.run_cycle_sync(market="tradfi_50", interval="1h", use_llm=False, trigger="t50_short")
    assert "NESTED_WF_UNAVAILABLE" in blocked["evolution"]["scientific_gate_reasons"]
    assert not captured_proposals and not captured_shadow

    # 仅对下游路由模拟已通过的训练和空间裁决，实际重训覆盖见长面板集成测试。
    _cta_call_idx["n"] = 0
    monkeypatch.setattr(ai_central_dispatcher, "evaluate_nested_walk_forward",
                        lambda *a: {"ok": True, "passed": True, "n_folds": 5})
    other = _make_panel(["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"], 220,
                        start_ts=1_760_000_000, step_sec=3600, seed_base=820)
    for sym, bars in other.items():
        data_warehouse.upsert_rich_bars("crypto", sym, "1h", bars, db_path=db_path, source="binance_fapi_rich")
    with data_warehouse.warehouse_connection(db_path) as con:
        con.execute("""UPDATE rich_bar_versions SET available_ts=ts+3601,
                       received_ns=(ts+3601)*1000000000 WHERE interval='1h'""")
    monkeypatch.setattr(ai_central_dispatcher, "run_cross_market_blind_validation",
                        lambda *a, **kw: {"ok": True, "is_hard_gate": True, "cross_market_passed": True})
    revoked = disp_t50.run_cycle_sync(market="tradfi_50", interval="1h", use_llm=False, trigger="t50_changed")
    assert revoked["idle"] and revoked["requires_revalidation"]
    assert not captured_proposals and not captured_shadow
    # 独立的路由正控使用自身冻结的合成输入，不在撤销后重抽。
    passing = ai_central_dispatcher.ResearchCentralDispatcher(
        base_dir=tmp_path / "t50_pass", warehouse_path=db_path, proposals_path=tmp_path / "pass.json",
    )
    passing.update_config({"auto_sync_if_stale": False, "auto_propose_if_pass": True, "auto_shadow_sync": True})
    assert passing._default_config()["auto_approve_research"] is False
    passing.update_config({"auto_approve_research": True})
    rep_t50 = passing.run_cycle_sync(market="tradfi_50", interval="1h", use_llm=False, trigger="t50_pass")
    assert rep_t50["ok"] is True
    assert captured_proposals and captured_proposals[-1]["venue"] == "schwab"
    approved = proposal_queue.ProposalQueue(path=tmp_path / "pass.json").list()
    assert approved[-1]["status"] == "APPROVED" and approved[-1]["reviewed_by"] == "system:research_gate"
    assert captured_shadow and "recipe" not in captured_shadow[-1]
    assert captured_shadow[-1]["market"] == "tradfi_50"
    assert "w_csmom" in captured_shadow[-1] and "rebalance_bars" in captured_shadow[-1]


def test_review_scope(tmp_path):
    from quant_system.agent_bridge.proposal_queue import ProposalQueue

    queue = ProposalQueue(path=tmp_path / "review.json")
    args = dict(venue="schwab", symbol="TEST", side="BUY", notional_usd=200, rationale="测试")
    queue.create(**args, actor="agent:research_ai_dispatcher")
    queue.create(**args, actor="agent:other", auto_approve=True)
    queue.create(**args, actor="agent:research_ai_dispatcher", auto_approve=True)
    assert len(queue.list(status="PENDING_HUMAN_APPROVAL")) == 2
    assert len(queue.list(status="APPROVED")) == 1
