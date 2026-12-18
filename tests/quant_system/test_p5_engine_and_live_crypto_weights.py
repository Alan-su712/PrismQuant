"""Phase V Lane 2 离线回归测试：OI 拥挤度特征、PIT 宏观风险平价滤网、加密 H_MS04 同源实时权重与 12 条假说库治理。

100% 离线确定性，无任何外部网络调用。重点验证：
1. `compute_live_crypto_meta_carry_weights()` 与 `run_institutional_portfolio_backtest` 末期目标权重严格一致（max abs diff == 0.0），
   未来 K 线篡改与截断均满足零前视红线（max abs diff == 0.0），且异常/样本不足输入安全 fail-closed；
2. 加密 `lopez_meta_crypto_carry_trend` 在真实 OI 覆盖率 >= 30% 时启用严格因果 48 期对数 OI 变化截面拥挤度特征
   （`oi_crowding_enabled=True` 且零前视），< 30% 时 100% 保持旧行为向后兼容；
3. `bridgewater_antonacci_allweather` 的可选 `macro_pit_series` 滤网严格按 `available_ts <= bar_ts`（仅有 `obs_date` 按 T+1）
   对齐，曲线深度倒挂 (< -0.25%) 或 HY OAS 突破因果 252 期 90 分位 (> 4.5%) 时压缩风险预算至 0.60 并自动泊入避风港，
   篡改未来宏观数据不影响历史任意一期输出（max abs diff == 0.0），`macro_pit_series=None` 与 Phase IV 逐位恒等；
4. `configs/hypothesis_registry.yaml` 12 条预注册假说完整保留既有 10 条 + 新增 H_MS06 (DATA_BUILDING) & H_MS07 (use_macro_pit=True)，
   懒导入 DuckDB 优雅降级且全局 `n_trials_audit` 诚实累加。
"""

from __future__ import annotations

import copy
import datetime as dt
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.research_os import data_warehouse as dw_mod
from quant_system.research_os import hypothesis_registry as hr_mod
from quant_system.research_os.data_warehouse import upsert_rich_bars
from quant_system.research_os.edfs.adapters import PrismQuantL0Adapter
from quant_system.research_os.edfs.ledger import AppendOnlyTrialLedger
from quant_system.research_os.edfs.models import (
    AirGapMode,
    FunnelStage,
    TrialRecord,
    TrialStatus,
    TriggerEventType,
    validate_hypothesis_task_strict,
)
from quant_system.research_os.hypothesis_registry import (
    assess_hypothesis_data_readiness,
    build_edfs_tasks_from_registry,
    load_hypothesis_registry,
    run_registry_falsification_audit,
    validate_hypothesis_entry,
)
from quant_system.research_os.institutional_portfolio_engine import (
    _align_institutional_panel,
    _prepare_preset_signals,
    compute_live_allweather_hrp_target_weights,
    compute_live_crypto_meta_carry_weights,
    run_institutional_portfolio_backtest,
)


def _make_crypto_4h_panel(
    *,
    n_syms: int = 8,
    n_bars: int = 260,
    seed: int = 202605,
    oi_start_bar: int = 0,
    include_oi: bool = True,
) -> dict[str, list[dict[str, Any]]]:
    """生成 100% 确定性 4h 加密永续合成面板（含真实结构资金费率与可控 OI 覆盖区间）。"""
    rng = np.random.default_rng(seed)
    base_ts = 1_710_000_000
    iv_sec = 14400
    mkt = rng.normal(0.0002, 0.011, size=n_bars)
    panel: dict[str, list[dict[str, Any]]] = {}

    for j in range(n_syms):
        sym = f"CRYPTO{j:02d}USDT"
        beta = 0.75 if j < n_syms // 2 else 0.35
        idio_drift = 0.0003 * ((j % 5) - 2)
        shocks = rng.normal(0.0, 0.012 + 0.002 * (j % 3), size=n_bars)
        px = 40.0 + 15.0 * j
        oi_usd = 8e7 * (1.0 + 0.25 * j)
        bars: list[dict[str, Any]] = []

        for t in range(n_bars):
            r_t = max(-0.20, min(0.20, float(idio_drift + beta * mkt[t] + shocks[t])))
            px = max(0.5, px * math.exp(r_t))
            phase = 2.0 * math.pi * (t / 64.0) + 0.8 * j
            fr = 0.00018 * math.sin(phase) + 0.00006 * ((j % 3) - 1)
            oi_usd = max(1e6, oi_usd * math.exp(0.40 * r_t + float(rng.normal(0.0, 0.025))))
            bar: dict[str, Any] = {
                "t": base_ts + t * iv_sec,
                "o": round(px * 0.998, 6),
                "h": round(px * 1.006, 6),
                "l": round(px * 0.994, 6),
                "c": round(px, 6),
                "v": round(float(2e5 * (1.0 + abs(r_t) * 15.0)), 2),
                "funding_rate": round(fr, 7),
            }
            if include_oi and t >= oi_start_bar:
                bar["oi_usd"] = round(oi_usd, 2)
            else:
                bar["oi_usd"] = 0.0
            bars.append(bar)
        panel[sym] = bars
    return panel


def _make_tradfi_allweather_panel(
    *,
    n_bars: int = 300,
    seed: int = 202607,
) -> tuple[dict[str, list[dict[str, Any]]], list[int]]:
    """生成含 8 只强趋势风险股 + 4 只避风港 ETF (SHY/IEF/TLT/GLD) 的美股日频面板。"""
    rng = np.random.default_rng(seed)
    start_dt = dt.datetime(2023, 1, 2, tzinfo=dt.timezone.utc)
    timestamps: list[int] = []
    cur = start_dt
    while len(timestamps) < n_bars:
        if cur.weekday() < 5:
            timestamps.append(int(cur.timestamp()))
        cur += dt.timedelta(days=1)

    risk_syms = ("SPY", "QQQ", "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL")
    safe_syms = ("SHY", "IEF", "TLT", "GLD")
    mkt = rng.normal(0.0014, 0.0055, size=n_bars)
    panel: dict[str, list[dict[str, Any]]] = {}

    for j, sym in enumerate(risk_syms):
        px = 120.0 + 18.0 * j
        idio = rng.normal(0.0004, 0.0045, size=n_bars)
        bars: list[dict[str, Any]] = []
        for t in range(n_bars):
            r_t = max(-0.08, min(0.08, float(0.8 * mkt[t] + idio[t])))
            px = max(2.0, px * math.exp(r_t))
            bars.append(
                {
                    "t": timestamps[t],
                    "o": round(px * 0.999, 4),
                    "h": round(px * 1.004, 4),
                    "l": round(px * 0.996, 4),
                    "c": round(px, 4),
                    "v": float(1_500_000 + j * 100_000),
                }
            )
        panel[sym] = bars

    safe_drifts = {"SHY": 0.00018, "IEF": 0.00028, "TLT": 0.00035, "GLD": 0.00042}
    safe_vols = {"SHY": 0.0006, "IEF": 0.0025, "TLT": 0.0045, "GLD": 0.0035}
    for sym in safe_syms:
        px = 95.0
        shocks = rng.normal(safe_drifts[sym], safe_vols[sym], size=n_bars)
        bars = []
        for t in range(n_bars):
            r_t = max(-0.05, min(0.05, float(shocks[t])))
            px = max(2.0, px * math.exp(r_t))
            bars.append(
                {
                    "t": timestamps[t],
                    "o": round(px * 0.9995, 4),
                    "h": round(px * 1.002, 4),
                    "l": round(px * 0.998, 4),
                    "c": round(px, 4),
                    "v": 900_000.0,
                }
            )
        panel[sym] = bars

    return panel, timestamps


def _tamper_crypto_panel_after_cut(
    panel: dict[str, list[dict[str, Any]]],
    cut_ts: int,
) -> dict[str, list[dict[str, Any]]]:
    tampered = copy.deepcopy(panel)
    for j, sym in enumerate(sorted(tampered.keys())):
        for k, bar in enumerate(tampered[sym]):
            if int(bar["t"]) >= cut_ts:
                mult = 2.9 if ((k + j) % 2 == 0) else 0.31
                bar["c"] = round(max(0.2, float(bar["c"]) * mult), 6)
                bar["v"] = float(bar.get("v", 0.0)) * 9.0 + 777.0
                bar["funding_rate"] = -0.0035 if (j % 2 == 0) else 0.0042
                if float(bar.get("oi_usd", 0.0)) > 0.0:
                    bar["oi_usd"] = round(float(bar["oi_usd"]) * (3.8 if (k % 2 == 0) else 0.25), 2)
    return tampered


def _seed_tradfi_duckdb(db_path: Path, *, n_bars: int = 280) -> tuple[Path, list[int]]:
    panel, timestamps = _make_tradfi_allweather_panel(n_bars=n_bars, seed=202611)
    for sym, bars in panel.items():
        upsert_rich_bars(
            market="tradfi",
            symbol=sym,
            interval="1d",
            bars=bars,
            source="p5_offline_seed",
            db_path=db_path,
        )
    return db_path, timestamps


def test_live_crypto_meta_carry_weights_exact_parity_zero_lookahead_and_fail_closed() -> None:
    """验证 compute_live_crypto_meta_carry_weights 与回测末期权重逐位一致、零前视、契约完备且 fail-closed。"""
    panel = _make_crypto_4h_panel(n_syms=8, n_bars=260, seed=5011, include_oi=True)

    # 1) 同参数 (gp_alpha=0.35) 下，live 末期权重与 run_institutional_portfolio_backtest 逐位一致
    live_res = compute_live_crypto_meta_carry_weights(
        panel,
        interval="4h",
        rebalance_bars=4,
        vol_target_ann=0.15,
        max_gross=1.0,
        gp_alpha=0.35,
        use_meta_sizer=True,
    )
    bt_res = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="lopez_meta_crypto_carry_trend",
        market="crypto_broad",
        interval="4h",
        rebalance_bars=4,
        vol_target_ann=0.15,
        execution_fee_mode="maker_mixed",
        gp_alpha=0.35,
        max_gross=1.0,
        use_hrp=True,
        use_meta_labeling=True,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert live_res["ok"] is True
    assert bt_res["ok"] is True
    assert live_res["error"] is None
    assert live_res["preset"] == "lopez_meta_crypto_carry_trend"
    assert live_res["bars_used"] == bt_res["aligned_bars"] == 260
    assert live_res["symbols_evaluated"] == bt_res["universe_size"] == 8
    assert live_res["as_of_ts"] == bt_res["timestamps_series"][-1]
    assert live_res["oi_coverage_pct"] == pytest.approx(100.0)
    assert live_res["oi_crowding_enabled"] is False
    assert live_res["meta_active"] is True
    assert live_res["gross_exposure"] > 0.05
    assert live_res["gross_exposure"] <= 1.0 + 1e-6
    assert live_res["effective_n"] >= 1.0

    # long_weights / short_weights 拆分精确一致
    assert all(w > 0.0 for w in live_res["long_weights"].values())
    assert all(w < 0.0 for w in live_res["short_weights"].values())
    assert {**live_res["long_weights"], **live_res["short_weights"]} == live_res["target_weights"]
    assert live_res["net_exposure"] == pytest.approx(sum(live_res["target_weights"].values()), abs=1e-6)
    assert live_res["gross_exposure"] == pytest.approx(sum(abs(w) for w in live_res["target_weights"].values()), abs=1e-6)

    bt_last = np.asarray(bt_res["target_weights_history"], dtype=np.float64)[-1]
    bt_syms = list(bt_res["symbols"])
    diffs = [abs(float(live_res["target_weights"].get(sym, 0.0)) - float(bt_last[j])) for j, sym in enumerate(bt_syms)]
    assert max(diffs) == 0.0

    # 2) gp_alpha=None 时与默认 maker_mixed 回测末期权重也逐位一致
    live_default_gp = compute_live_crypto_meta_carry_weights(
        panel,
        interval="4h",
        rebalance_bars=4,
        vol_target_ann=0.12,
        max_gross=1.0,
        gp_alpha=None,
        use_meta_sizer=True,
    )
    bt_default_gp = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="lopez_meta_crypto_carry_trend",
        market="crypto_broad",
        interval="4h",
        rebalance_bars=4,
        vol_target_ann=0.12,
        execution_fee_mode="maker_mixed",
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    bt_def_last = np.asarray(bt_default_gp["target_weights_history"], dtype=np.float64)[-1]
    diffs_def = [
        abs(float(live_default_gp["target_weights"].get(sym, 0.0)) - float(bt_def_last[j]))
        for j, sym in enumerate(bt_default_gp["symbols"])
    ]
    assert max(diffs_def) == 0.0

    # 3) use_meta_sizer=False 诚实标记 meta_active=False
    live_no_meta = compute_live_crypto_meta_carry_weights(
        panel,
        interval="4h",
        rebalance_bars=4,
        vol_target_ann=0.15,
        gp_alpha=0.35,
        use_meta_sizer=False,
    )
    assert live_no_meta["ok"] is True
    assert live_no_meta["meta_active"] is False

    # 4) 零未来函数测试：截断至 cut 与未来 K 线篡改均保持 max abs diff == 0.0
    cut = 210
    all_ts = sorted({int(b["t"]) for bars in panel.values() for b in bars})
    cut_ts = all_ts[cut]
    panel_tamp = _tamper_crypto_panel_after_cut(panel, cut_ts)
    panel_trunc = {sym: [copy.deepcopy(b) for b in bars if int(b["t"]) < cut_ts] for sym, bars in panel.items()}

    bt_tamp = run_institutional_portfolio_backtest(
        panel_tamp,
        strategy_preset="lopez_meta_crypto_carry_trend",
        market="crypto_broad",
        interval="4h",
        rebalance_bars=4,
        vol_target_ann=0.15,
        execution_fee_mode="maker_mixed",
        gp_alpha=0.35,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    w_orig = np.asarray(bt_res["target_weights_history"], dtype=np.float64)
    w_tamp = np.asarray(bt_tamp["target_weights_history"], dtype=np.float64)
    assert float(np.max(np.abs(w_orig[:cut] - w_tamp[:cut]))) == 0.0
    assert float(np.max(np.abs(w_orig[cut:] - w_tamp[cut:]))) > 1e-4

    live_trunc = compute_live_crypto_meta_carry_weights(
        panel_trunc,
        interval="4h",
        rebalance_bars=4,
        vol_target_ann=0.15,
        gp_alpha=0.35,
        use_meta_sizer=True,
    )
    assert live_trunc["ok"] is True
    diffs_trunc = [
        abs(float(live_trunc["target_weights"].get(sym, 0.0)) - float(w_orig[cut - 1, j]))
        for j, sym in enumerate(bt_syms)
    ]
    assert max(diffs_trunc) == 0.0

    # 5) 兼容 dataclass Bar + camelCase 衍生品字段
    @dataclass
    class _BarObj:
        timestamp: int
        close: float
        volume: float
        fundingRate: float
        openInterestUsd: float

    obj_panel = {
        sym: [
            _BarObj(
                timestamp=int(b["t"]),
                close=float(b["c"]),
                volume=float(b["v"]),
                fundingRate=float(b["funding_rate"]),
                openInterestUsd=float(b["oi_usd"]),
            )
            for b in bars
        ]
        for sym, bars in panel.items()
    }
    live_obj = compute_live_crypto_meta_carry_weights(
        obj_panel,  # type: ignore[arg-type]
        interval="4h",
        rebalance_bars=4,
        vol_target_ann=0.15,
        gp_alpha=0.35,
        use_meta_sizer=True,
    )
    assert live_obj["ok"] is True
    assert live_obj["target_weights"] == live_res["target_weights"]

    # 6) 数据不足与非法参数 fail-closed 返回 ok=False 且 target_weights={}
    for bad_input, kw in [
        ({}, {}),
        ({"BTCUSDT": panel["CRYPTO00USDT"]}, {}),
        ({k: v[:20] for k, v in panel.items()}, {}),
        (panel, {"max_gross": -0.5}),
    ]:
        bad_res = compute_live_crypto_meta_carry_weights(bad_input, **kw)
        assert bad_res["ok"] is False
        assert bad_res["target_weights"] == {}
        assert bad_res["error"]


def test_oi_crowding_coverage_gate_causal_and_backward_compatible() -> None:
    """验证 OI 覆盖率 >= 30% 时启用严格因果 OI 拥挤度特征并入 meta_features；< 30% 时 100% 兼容旧行为。"""
    # 1) 全零 OI (0%) 与稀疏 OI (末尾 10% < 30%)：关闭 OI 特征且两者权重逐位 100% 恒等
    panel_zero_oi = _make_crypto_4h_panel(n_syms=8, n_bars=240, seed=5022, include_oi=False)
    panel_low_oi = _make_crypto_4h_panel(n_syms=8, n_bars=240, seed=5022, include_oi=True, oi_start_bar=216)

    sig_zero = _prepare_preset_signals(
        _align_institutional_panel(panel_zero_oi),
        strategy_preset="lopez_meta_crypto_carry_trend",
        db_market="crypto",
        interval="4h",
        use_oi_crowding=True,
    )
    sig_low = _prepare_preset_signals(
        _align_institutional_panel(panel_low_oi),
        strategy_preset="lopez_meta_crypto_carry_trend",
        db_market="crypto",
        interval="4h",
        use_oi_crowding=True,
    )
    assert sig_zero["oi_crowding_enabled"] is False
    assert sig_low["oi_crowding_enabled"] is False
    assert sig_low["oi_coverage_pct"] == pytest.approx(10.0, abs=0.5)
    assert sig_zero["meta_features"].shape[1] == 3
    assert sig_low["meta_features"].shape[1] == 3
    assert float(np.max(np.abs(sig_zero["meta_features"] - sig_low["meta_features"]))) == 0.0

    res_zero = run_institutional_portfolio_backtest(
        panel_zero_oi,
        strategy_preset="lopez_meta_crypto_carry_trend",
        market="crypto_broad",
        interval="4h",
        rebalance_bars=4,
        vol_target_ann=0.12,
        use_oi_crowding=True,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    res_low = run_institutional_portfolio_backtest(
        panel_low_oi,
        strategy_preset="lopez_meta_crypto_carry_trend",
        market="crypto_broad",
        interval="4h",
        rebalance_bars=4,
        vol_target_ann=0.12,
        use_oi_crowding=True,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res_zero["oi_crowding_enabled"] is False
    assert res_low["oi_crowding_enabled"] is False
    assert res_low["oi_coverage_pct"] < 30.0
    assert float(np.max(np.abs(res_zero["target_weights_history"] - res_low["target_weights_history"]))) == 0.0

    # 2) 高 OI 覆盖率 (>= 30%，此处 75%)：显式启用 OI 拥挤度特征并验证严格因果零前视（默认关闭不污染既有 H_MS04 基准）
    panel_high_oi = _make_crypto_4h_panel(n_syms=8, n_bars=260, seed=5022, include_oi=True, oi_start_bar=65)
    sig_high_default = _prepare_preset_signals(
        _align_institutional_panel(panel_high_oi),
        strategy_preset="lopez_meta_crypto_carry_trend",
        db_market="crypto",
        interval="4h",
    )
    assert sig_high_default["oi_crowding_enabled"] is False
    assert sig_high_default["meta_features"].shape[1] == 3

    sig_high = _prepare_preset_signals(
        _align_institutional_panel(panel_high_oi),
        strategy_preset="lopez_meta_crypto_carry_trend",
        db_market="crypto",
        interval="4h",
        use_oi_crowding=True,
    )
    assert sig_high["oi_crowding_enabled"] is True
    assert sig_high["oi_coverage_pct"] == pytest.approx(75.0, abs=0.5)
    assert sig_high["meta_features"].shape[1] == 4
    # 前 65+48=113 根前无 48 期对数 OI 差分为 0，之后非退化
    assert float(np.max(np.abs(sig_high["meta_features"][:113, 3]))) == 0.0
    assert float(np.std(sig_high["meta_features"][120:, 3])) > 0.05

    cut = 200
    all_ts = sorted({int(b["t"]) for bars in panel_high_oi.values() for b in bars})
    cut_ts = all_ts[cut]
    panel_high_tamp = _tamper_crypto_panel_after_cut(panel_high_oi, cut_ts)

    res_hi = run_institutional_portfolio_backtest(
        panel_high_oi,
        strategy_preset="lopez_meta_crypto_carry_trend",
        market="crypto_broad",
        interval="4h",
        rebalance_bars=4,
        vol_target_ann=0.12,
        use_oi_crowding=True,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    res_hi_tamp = run_institutional_portfolio_backtest(
        panel_high_tamp,
        strategy_preset="lopez_meta_crypto_carry_trend",
        market="crypto_broad",
        interval="4h",
        rebalance_bars=4,
        vol_target_ann=0.12,
        use_oi_crowding=True,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res_hi["oi_crowding_enabled"] is True
    assert res_hi["summary"]["oi_crowding_enabled"] is True
    assert res_hi["oi_coverage_pct"] >= 30.0
    assert float(np.max(np.abs(res_hi["target_weights_history"][:cut] - res_hi_tamp["target_weights_history"][:cut]))) == 0.0


def test_allweather_macro_pit_filter_causality_safe_haven_shift_and_none_parity() -> None:
    """验证 All-Weather PIT 宏观滤网：None 100% 恒等、倒挂/HY 飙升提升避风港权重、未来宏观篡改零泄漏。"""
    panel, timestamps = _make_tradfi_allweather_panel(n_bars=300, seed=5033)
    n_bars = len(timestamps)

    # 1) macro_pit_series=None 与空 dict {} 完全恒等
    res_none = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=10,
        vol_target_ann=0.12,
        run_pbo_audit=False,
        run_stress_2x=False,
        macro_pit_series=None,
    )
    res_empty = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=10,
        vol_target_ann=0.12,
        run_pbo_audit=False,
        run_stress_2x=False,
        macro_pit_series={},
    )
    assert res_none["ok"] is True
    assert res_none["macro_pit_active"] is False
    assert res_none["macro_stress_bar_ratio"] == 0.0
    assert res_empty["macro_pit_active"] is False
    assert float(np.max(np.abs(res_none["target_weights_history"] - res_empty["target_weights_history"]))) == 0.0

    # 2) 正常宏观环境（正斜率曲线 + 低 HY OAS）：激活 PIT 但 0 压力期，权重与 None 100% 恒等
    macro_calm = {
        "DGS2": [{"available_ts": ts, "value": 3.80} for ts in timestamps],
        "DGS10": [{"available_ts": ts, "value": 4.60} for ts in timestamps],
        "BAMLH0A0HYM2": [{"available_ts": ts, "value": 3.20} for ts in timestamps],
    }
    res_calm = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=10,
        vol_target_ann=0.12,
        run_pbo_audit=False,
        run_stress_2x=False,
        macro_pit_series=macro_calm,
    )
    assert res_calm["macro_pit_active"] is True
    assert res_calm["macro_stress_bar_ratio"] == 0.0
    assert float(np.max(np.abs(res_none["target_weights_history"] - res_calm["target_weights_history"]))) == 0.0

    # 3) 2Y-10Y 曲线深度倒挂 (< -0.25%)：压力期将风险股预算压缩至 <= 0.60 并显著抬升避风港权重
    cut = 160
    macro_inv = {
        "DGS2": [{"available_ts": ts, "value": 4.00 if i < cut else 5.10} for i, ts in enumerate(timestamps)],
        "DGS10": [{"available_ts": ts, "value": 4.70 if i < cut else 4.40} for i, ts in enumerate(timestamps)],
    }
    res_inv = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=10,
        vol_target_ann=0.12,
        run_pbo_audit=False,
        run_stress_2x=False,
        macro_pit_series=macro_inv,
    )
    assert res_inv["macro_pit_active"] is True
    assert res_inv["macro_stress_bar_ratio"] == pytest.approx((n_bars - cut) / float(n_bars), abs=0.01)

    # 倒挂开始前（t < cut）与无压力基线完全一致（零前视）
    w_calm = np.asarray(res_calm["target_weights_history"], dtype=np.float64)
    w_inv = np.asarray(res_inv["target_weights_history"], dtype=np.float64)
    assert float(np.max(np.abs(w_calm[:cut] - w_inv[:cut]))) == 0.0

    # 倒挂期避风港平均权重显著上升
    syms = list(res_inv["symbols"])
    safe_idx = [i for i, s in enumerate(syms) if s in {"SHY", "IEF", "TLT", "GLD"}]
    calm_safe_post = float(np.mean(np.sum(w_calm[cut:, safe_idx], axis=1)))
    inv_safe_post = float(np.mean(np.sum(w_inv[cut:, safe_idx], axis=1)))
    assert inv_safe_post > calm_safe_post + 0.10
    assert float(res_inv["summary"]["avg_safe_haven_weight"]) > float(res_calm["summary"]["avg_safe_haven_weight"])

    # 4) HY OAS 突破因果 252 期 (min_periods=60) 90 分位且 > 4.5%
    hy_cut = 180
    macro_hy = {
        "BAMLH0A0HYM2": [
            {"available_ts": ts, "value": (3.10 + 0.002 * (i % 15)) if i < hy_cut else 5.85}
            for i, ts in enumerate(timestamps)
        ]
    }
    res_hy = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=10,
        vol_target_ann=0.12,
        run_pbo_audit=False,
        run_stress_2x=False,
        macro_pit_series=macro_hy,
    )
    assert res_hy["macro_pit_active"] is True
    assert res_hy["macro_stress_bar_ratio"] > 0.30
    w_hy = np.asarray(res_hy["target_weights_history"], dtype=np.float64)
    # 飙升前与无压力基线 0 diff
    assert float(np.max(np.abs(w_calm[:hy_cut] - w_hy[:hy_cut]))) == 0.0
    # 飙升后避风港权重显著上升
    hy_safe_post = float(np.mean(np.sum(w_hy[hy_cut:, safe_idx], axis=1)))
    assert hy_safe_post > float(np.mean(np.sum(w_calm[hy_cut:, safe_idx], axis=1))) + 0.10

    # 5) 篡改未来宏观数据 (available_ts >= timestamps[cut]) 不改变历史 t < cut 任意权重；
    #    且仅提供 obs_date 时严格 T+1 生效，篡改 obs_date == date[cut-1] 不影响 t <= cut-1
    macro_obs_only = {
        "DGS2": [
            {
                "obs_date": dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d"),
                "value": 3.80,
            }
            for ts in timestamps
        ],
        "DGS10": [
            {
                "obs_date": dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d"),
                "value": 4.60,
            }
            for ts in timestamps
        ],
    }
    macro_obs_tamp = copy.deepcopy(macro_obs_only)
    # 篡改 cut - 1 当日及之后的 obs_date（T+1 下最早只能影响 cut 当日，绝不污染 cut - 1）
    for i in range(cut - 1, n_bars):
        macro_obs_tamp["DGS2"][i]["value"] = 7.50
        macro_obs_tamp["DGS10"][i]["value"] = 3.00

    res_obs_a = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=10,
        vol_target_ann=0.12,
        run_pbo_audit=False,
        run_stress_2x=False,
        macro_pit_series=macro_obs_only,
    )
    res_obs_b = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=10,
        vol_target_ann=0.12,
        run_pbo_audit=False,
        run_stress_2x=False,
        macro_pit_series=macro_obs_tamp,
    )
    assert float(
        np.max(np.abs(res_obs_a["target_weights_history"][:cut] - res_obs_b["target_weights_history"][:cut]))
    ) == 0.0
    assert float(
        np.max(np.abs(res_obs_a["target_weights_history"][cut:] - res_obs_b["target_weights_history"][cut:]))
    ) > 0.05

    # 6) compute_live_allweather_hrp_target_weights 透传 macro_pit_series，None 与无参 100% 一致
    live_base = compute_live_allweather_hrp_target_weights(panel, vol_target_ann=0.12, rebalance_bars=10)
    live_none = compute_live_allweather_hrp_target_weights(
        panel, vol_target_ann=0.12, rebalance_bars=10, macro_pit_series=None
    )
    live_inv = compute_live_allweather_hrp_target_weights(
        panel, vol_target_ann=0.12, rebalance_bars=10, macro_pit_series=macro_inv
    )
    assert live_base == live_none
    safe_base_sum = sum(v for k, v in live_base.items() if k in {"SHY", "IEF", "TLT", "GLD"})
    safe_inv_sum = sum(v for k, v in live_inv.items() if k in {"SHY", "IEF", "TLT", "GLD"})
    assert safe_inv_sum > safe_base_sum + 0.10


def test_twelve_hypotheses_schema_h_ms06_data_building_h_ms07_macro_pit_and_honest_trials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 14 条假说完整契约（保留既有 12 条 + H_MS06 DATA_BUILDING + H_MS07 宏观滤网透传与优雅降级 + H_MS08/H_MS09 + 诚实试错计数）。"""
    hyps = load_hypothesis_registry()
    assert len(hyps) == 14
    by_id = {h.hypothesis_id: h for h in hyps}

    # 1) 既有 10 条完整保留
    legacy_ids = {
        "H_GS01_CRYPTO_FUNDING_CROWDING",
        "H_GS02_CRYPTO_OI_DELEVERAGE",
        "H_GS03_TRADFI_VOL_MANAGED_MOM",
        "H_GS04_TRADFI_OPRA_SKEW_DEFENSE",
        "H_GS05_PRED_DERIBIT_MISPRICING",
        "H_MS01_AQR_MAN_HRP_VOL_TREND",
        "H_MS02_TWOSIGMA_ORTHO_MULTI_ALPHA",
        "H_MS03_LP_META_CRYPTO_CARRY_TREND",
        "H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META",
        "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM",
    }
    assert legacy_ids.issubset(by_id.keys())

    # 2) H_MS06 精确契约
    h6 = by_id["H_MS06_TRADFI_SHADOW_PERP_L2_BASIS"]
    assert h6.title_en == "TradFi 7x24 Shadow-Perp Overnight L2 & Basis Probe"
    assert h6.market_track == "tradfi_shadow_perp"
    assert h6.universe == "tradfi_shadow_perp"
    assert h6.interval == "1d"
    assert h6.free_params == 3
    assert h6.min_required_days == 60
    assert h6.status_hint == "DATA_BUILDING"
    assert h6.use_macro_pit is False

    # 3) H_MS07 精确契约
    h7 = by_id["H_MS07_BRIDGEWATER_MACRO_ALLWEATHER_HRP"]
    assert h7.title_en == "Bridgewater Macro Credit-Curve x All-Weather HRP"
    assert h7.market_track == "tradfi"
    assert h7.universe == "tradfi_50"
    assert h7.interval == "1d"
    assert h7.evaluation_mode == "institutional_portfolio"
    assert h7.strategy_preset == "bridgewater_antonacci_allweather"
    assert h7.rebalance_bars == 10
    assert h7.vol_target_ann == pytest.approx(0.10)
    assert h7.execution_fee_mode == "taker"
    assert h7.use_macro_pit is True
    assert h7.free_params == 4
    assert h7.to_dict()["use_macro_pit"] is True

    # 4) 全部 14 条编译为 EDFS HypothesisTask 通过严格契约与 L0 静态物理门禁
    tasks = build_edfs_tasks_from_registry(air_gap_mode=AirGapMode.ROLLING)
    assert len(tasks) == 14
    l0 = PrismQuantL0Adapter()
    for t in tasks:
        validate_hypothesis_task_strict(t, allow_none_params=False)
        res = l0.run(t, max_free_params=4)
        assert res.passed is True, f"{t.hypothesis_id} failed L0: {res.detail}"

    # 5) use_macro_pit 与 min_required_days 非法类型严格拒绝
    base_raw: dict[str, Any] = {
        "hypothesis_id": "H_TEST_P5_VAL",
        "title_cn": "验证测试",
        "title_en": "Validation Test",
        "market_track": "tradfi_shadow_perp",
        "universe": "tradfi_shadow_perp",
        "interval": "1d",
        "economic_mechanism": "测试新字段类型校验",
        "counterparty": "测试对手盘",
        "required_data": ["tradfi_shadow_perp_snapshots"],
        "formula_or_factor": "tradfi_shadow_perp_overnight_l2_basis",
        "signal_direction": 1,
        "expected_half_life_bars": 5,
        "free_params": 2,
        "kill_criteria": {"min_oos_sharpe": 0.4},
        "status": "DATA_BUILDING",
    }
    assert validate_hypothesis_entry(base_raw).min_required_days == 60
    for bad_macro in ("true", 1, 0, []):
        c = copy.deepcopy(base_raw)
        c["use_macro_pit"] = bad_macro
        with pytest.raises(ValueError, match="use_macro_pit"):
            validate_hypothesis_entry(c)
    for bad_days in (-1, True, 12.5, "60"):
        c = copy.deepcopy(base_raw)
        c["min_required_days"] = bad_days
        with pytest.raises(ValueError, match="min_required_days"):
            validate_hypothesis_entry(c)

    # 6) 离线 DuckDB：H_MS06 核验 distinct_dates 未满 60 天诚实输出 DATA_BUILDING + collected_days/required_days
    db_path, timestamps = _seed_tradfi_duckdb(tmp_path / "p5_hyp.duckdb", n_bars=280)
    monkeypatch.setattr(
        dw_mod,
        "query_tradfi_shadow_perp_snapshots",
        lambda *, db_path=None, **kwargs: {
            "ok": True,
            "rows": [{"us_symbol": "SPY"}] * 24,
            "distinct_dates": 12,
            "latest_captured_utc": "2026-12-16T08:00:00Z",
            "symbols": ["SPY", "QQQ", "NVDA"],
            "non_rth_rows": 18,
        },
        raising=False,
    )
    rd_h6 = assess_hypothesis_data_readiness(h6, warehouse_path=db_path)
    assert rd_h6["ready"] is False
    assert rd_h6["status"] == "DATA_BUILDING"
    assert rd_h6["collected_days"] == 12
    assert rd_h6["required_days"] == 60
    assert rd_h6["readiness_pct"] == pytest.approx(20.0)

    audit_h6 = run_registry_falsification_audit(
        warehouse_path=db_path,
        hypothesis_ids=["H_MS06_TRADFI_SHADOW_PERP_L2_BASIS"],
        ledger_path=tmp_path / "empty_edfs.csv",
    )
    assert audit_h6["ok"] is True
    assert audit_h6["n_trials_audit"] == 42  # 14 * 3 诚实试错下限
    rec6 = audit_h6["results"][0]
    assert rec6["verdict"] == "DATA_BUILDING"
    assert rec6["status"] == "DATA_BUILDING"
    assert rec6["collected_days"] == 12
    assert rec6["required_days"] == 60

    # 7) H_MS07 在 DuckDB 尚无 macro_pit_series 表/函数返回空时优雅降级不抛错
    monkeypatch.setattr(
        dw_mod,
        "query_macro_pit_series",
        lambda *, db_path=None, **kwargs: (_ for _ in ()).throw(RuntimeError("table missing")),
        raising=False,
    )
    audit_h7_graceful = run_registry_falsification_audit(
        warehouse_path=db_path,
        hypothesis_ids=["H_MS07_BRIDGEWATER_MACRO_ALLWEATHER_HRP"],
        ledger_path=tmp_path / "empty_edfs.csv",
    )
    assert audit_h7_graceful["ok"] is True
    rec7_g = audit_h7_graceful["results"][0]
    assert rec7_g["verdict"] in {"SURVIVED", "FALSIFIED"}
    assert rec7_g["metrics"]["macro_pit_active"] is False

    # 8) H_MS07 在存在宏观数据时懒导入 query_macro_pit_series 透传至引擎，且全局 n_trials_audit 随历史账本诚实累加
    macro_stress_data = {
        "DGS2": [{"available_ts": ts, "value": 5.20} for ts in timestamps],
        "DGS10": [{"available_ts": ts, "value": 4.30} for ts in timestamps],
    }
    monkeypatch.setattr(
        dw_mod,
        "query_macro_pit_series",
        lambda *, db_path=None, **kwargs: macro_stress_data,
        raising=False,
    )

    ledger_path = tmp_path / "edfs_accum.csv"
    ledger = AppendOnlyTrialLedger(ledger_path)
    for i in range(50):
        ledger.append(
            TrialRecord(
                trial_id=f"p5_hist_{i:03d}",
                batch_id="p5_hist",
                trigger_event=TriggerEventType.MANUAL_HYPOTHESIS.value,
                hypothesis_id="H_HIST",
                parent_trial_id="",
                mutation_depth=0,
                max_stage_reached=FunnelStage.L3_REDTEAM.value,
                status=TrialStatus.KILLED_L3.value,
                kill_reason_code="KILLED_TEST",
                effective_n_weight=1.0,
                sharpe_raw=0.05,
                dsr_score=0.1,
                token_cost=0,
                timestamp_utc="2026-12-10T00:00:00Z",
                code_fingerprint=f"p5_fp_{i:03d}",
            )
        )

    captured_macro_arg: list[Any] = []
    orig_bt = hr_mod.run_institutional_portfolio_backtest

    def _spy_bt(panel: Any, **kwargs: Any) -> dict[str, Any]:
        captured_macro_arg.append(kwargs.get("macro_pit_series"))
        return orig_bt(panel, **kwargs)

    monkeypatch.setattr(hr_mod, "run_institutional_portfolio_backtest", _spy_bt)

    audit_h7_macro = run_registry_falsification_audit(
        warehouse_path=db_path,
        hypothesis_ids=["H_MS07_BRIDGEWATER_MACRO_ALLWEATHER_HRP"],
        ledger_path=ledger_path,
    )
    assert audit_h7_macro["ok"] is True
    assert audit_h7_macro["n_trials_audit"] == 50  # 严格累加，不重置清零
    assert len(captured_macro_arg) == 1 and captured_macro_arg[0] is not None
    rec7_m = audit_h7_macro["results"][0]
    assert rec7_m["verdict"] in {"SURVIVED", "FALSIFIED"}
    assert rec7_m["metrics"]["macro_pit_active"] is True
    assert rec7_m["metrics"]["macro_stress_bar_ratio"] == pytest.approx(1.0)
    assert rec7_m["metrics"]["avg_safe_haven_weight"] > rec7_g["metrics"]["avg_safe_haven_weight"]
