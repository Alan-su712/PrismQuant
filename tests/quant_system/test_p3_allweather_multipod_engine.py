"""PrismQuant Phase III 机构组合引擎扩展测试套件（Maker 混合摩擦 + All-Weather 避风港 HRP + Multi-Pod 风险平价）。

覆盖：
1. `resolve_execution_fee_bps` 与 `maker_mixed` 精确摩擦（TradFi 0.655 bps / Crypto 3.05 bps）及 2× 压测（6.10 bps）单调性；
2. `bridgewater_antonacci_allweather` 未来篡改 & 面板截断双黄金零前视测试（`max abs diff == 0.0`）与晚上市 PIT 保护；
3. `bridgewater_antonacci_allweather` 熊市自动泊入 `SHY/GLD`、股债金全杀退守 `SHY`、纯多头零负权重、总杠杆 <= 1.0 及无避风港面板优雅退化；
4. `run_multi_pod_risk_parity_allocator` 低/负相关双 Pod `diversification_ratio > 1.15`、未来篡改 `max abs diff == 0.0`、纯 JSON 契约；
5. 跨市场异步时间戳（美股 5d 日频 + 加密 7d 4h）UTC 日频复利聚合对齐与短公共窗口 CSCV/PBO 优雅降级；
6. 端到端串联 `run_institutional_portfolio_backtest` → `run_multi_pod_risk_parity_allocator`。
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
from typing import Any

import numpy as np
import pytest

from quant_system.research_os.institutional_portfolio_engine import (
    EXECUTION_FEE_MODES,
    INSTITUTIONAL_STRATEGY_PRESETS,
    SAFE_HAVEN_SYMBOLS,
    resolve_execution_fee_bps,
    run_institutional_portfolio_backtest,
    run_multi_pod_risk_parity_allocator,
)


def _assert_pure_json_native(obj: Any, path: str = "root") -> None:
    """递归断言对象仅包含原生 JSON 类型，绝无 numpy ndarray 或标量泄漏。"""
    assert not isinstance(obj, (np.ndarray, np.generic)), f"发现 numpy 泄漏于 {path}: {type(obj)}"
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert isinstance(k, str), f"非字符串键于 {path}: {type(k)}"
            _assert_pure_json_native(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_pure_json_native(item, f"{path}[{idx}]")
    else:
        assert obj is None or isinstance(obj, (bool, int, float, str)), (
            f"非 JSON 原生类型于 {path}: {type(obj)}"
        )


def _make_allweather_panel(
    *,
    n_bars: int = 400,
    seed: int = 3101,
    risk_drift: np.ndarray | None = None,
    safe_drifts: dict[str, float] | None = None,
    late_gld_bar: int = 0,
    include_safe_havens: bool = True,
    weekdays_only: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """生成含 6 个风险资产与 4 个避风港资产（SHY/IEF/TLT/GLD）的离线确定性日线面板。"""
    rng = np.random.default_rng(seed)
    start_date = dt.datetime(2023, 1, 2, tzinfo=dt.timezone.utc)
    timestamps: list[int] = []
    cur = start_date
    while len(timestamps) < n_bars:
        if (not weekdays_only) or (cur.weekday() < 5):
            timestamps.append(int(cur.timestamp()))
        cur += dt.timedelta(days=1)

    if risk_drift is None:
        risk_drift = np.concatenate([
            np.full(n_bars // 2, 0.0028, dtype=np.float64),
            np.full(n_bars - (n_bars // 2), -0.0045, dtype=np.float64),
        ])

    mkt_shock = rng.normal(0.0, 0.010, size=n_bars)
    risk_syms = ["SPY", "QQQ", "IWM", "XLK", "EFA", "VNQ"]
    panel: dict[str, list[dict[str, Any]]] = {}

    for j, sym in enumerate(risk_syms):
        px = 100.0 + 15.0 * j
        beta = 0.80 + 0.08 * (j % 3)
        idio = rng.normal(0.0, 0.008 + 0.002 * (j % 3), size=n_bars)
        bars: list[dict[str, Any]] = []
        for t in range(n_bars):
            r_t = float(risk_drift[t] + beta * mkt_shock[t] + idio[t])
            r_t = max(-0.20, min(0.20, r_t))
            px = max(1.0, px * math.exp(r_t))
            bars.append({
                "t": timestamps[t],
                "o": round(px * 0.999, 6),
                "h": round(px * 1.005, 6),
                "l": round(px * 0.995, 6),
                "c": round(px, 6),
                "v": round(float(5e5 * (1.0 + abs(r_t) * 15.0)), 2),
            })
        panel[sym] = bars

    if include_safe_havens:
        default_safe = {
            "SHY": (0.00018, 0.0008),
            "IEF": (0.00010, 0.0040),
            "TLT": (-0.00120, 0.0085),
            "GLD": (0.00150, 0.0070),
        }
        for sym, (d_mu, d_vol) in default_safe.items():
            mu = d_mu if (safe_drifts is None or sym not in safe_drifts) else float(safe_drifts[sym])
            px = 80.0 if sym == "SHY" else 120.0
            shocks = rng.normal(0.0, d_vol, size=n_bars)
            start_bar = late_gld_bar if sym == "GLD" else 0
            bars = []
            for t in range(n_bars):
                r_t = max(-0.15, min(0.15, float(mu + shocks[t])))
                px = max(1.0, px * math.exp(r_t))
                if t < start_bar:
                    continue
                bars.append({
                    "t": timestamps[t],
                    "o": round(px * 0.9995, 6),
                    "h": round(px * 1.002, 6),
                    "l": round(px * 0.998, 6),
                    "c": round(px, 6),
                    "v": 200000.0,
                })
            panel[sym] = bars

    return panel


def _make_crypto_4h_panel(
    *,
    n_syms: int = 8,
    n_bars: int = 420,
    seed: int = 4401,
    start_dt: dt.datetime | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """生成 7×24 加密 4h 衍生品合成面板（含 funding_rate 与 oi_usd）。"""
    rng = np.random.default_rng(seed)
    t0 = start_dt or dt.datetime(2023, 1, 2, 0, 0, tzinfo=dt.timezone.utc)
    base_ts = int(t0.timestamp())
    iv_sec = 14400

    mkt_shock = rng.normal(0.0002, 0.009, size=n_bars)
    panel: dict[str, list[dict[str, Any]]] = {}
    for j in range(n_syms):
        sym = f"CRYP{j:02d}"
        px = 50.0 + 12.0 * j
        oi_usd = 4e7 * (1.0 + 0.15 * j)
        idio = rng.normal(0.00015 * ((j % 3) - 1), 0.008, size=n_bars)
        bars: list[dict[str, Any]] = []
        for t in range(n_bars):
            r_t = max(-0.20, min(0.20, float(0.7 * mkt_shock[t] + idio[t])))
            px = max(1.0, px * math.exp(r_t))
            phase = 2.0 * math.pi * (t / 72.0) + 0.6 * j
            fr = 0.00018 * math.sin(phase) + 0.00005 * ((j % 3) - 1)
            oi_usd = max(1e6, oi_usd * math.exp(0.3 * r_t + float(rng.normal(0.0, 0.012))))
            bars.append({
                "t": base_ts + t * iv_sec,
                "o": round(px * 0.999, 6),
                "h": round(px * 1.006, 6),
                "l": round(px * 0.994, 6),
                "c": round(px, 6),
                "v": round(float(3e5 * (1.0 + abs(r_t) * 18.0)), 2),
                "funding_rate": round(fr, 7),
                "oi_usd": round(oi_usd, 2),
            })
        panel[sym] = bars
    return panel


def _tamper_panel_after_cut(
    panel: dict[str, list[dict[str, Any]]],
    cut_ts: int,
) -> dict[str, list[dict[str, Any]]]:
    """恶意篡改 `t >= cut_ts` 的全部未来价格与成交量。"""
    tampered = copy.deepcopy(panel)
    for j, sym in enumerate(sorted(tampered.keys())):
        for k, bar in enumerate(tampered[sym]):
            if int(bar["t"]) >= cut_ts:
                mult = 3.4 if ((k + j) % 2 == 0) else 0.22
                bar["c"] = round(max(0.5, float(bar["c"]) * mult), 6)
                bar["v"] = float(bar.get("v", 0.0)) * 9.0 + 777.0
    return tampered


def test_resolve_execution_fee_bps_and_maker_mixed_stress_2x_monotonicity() -> None:
    """校验 Maker 混合摩擦精确数值（3.05 bps / 0.655 bps）、2× 压测（6.10 bps）与单调性。"""
    assert SAFE_HAVEN_SYMBOLS == ("SHY", "IEF", "TLT", "GLD")
    assert EXECUTION_FEE_MODES == ("taker", "maker_mixed")
    assert "bridgewater_antonacci_allweather" in INSTITUTIONAL_STRATEGY_PRESETS
    assert len(INSTITUTIONAL_STRATEGY_PRESETS) == 4

    assert resolve_execution_fee_bps("tradfi", "taker") == pytest.approx(1.5, abs=1e-12)
    assert resolve_execution_fee_bps("tradfi_50", "taker") == pytest.approx(1.5, abs=1e-12)
    assert resolve_execution_fee_bps("crypto", "taker") == pytest.approx(5.0, abs=1e-12)
    assert resolve_execution_fee_bps("crypto_broad", "taker") == pytest.approx(5.0, abs=1e-12)
    assert resolve_execution_fee_bps("tradfi", "maker_mixed") == pytest.approx(0.655, abs=1e-12)
    assert resolve_execution_fee_bps("tradfi_50", "maker_mixed") == pytest.approx(0.655, abs=1e-12)
    assert resolve_execution_fee_bps("crypto", "maker_mixed") == pytest.approx(3.05, abs=1e-12)
    assert resolve_execution_fee_bps("crypto_broad", "maker_mixed") == pytest.approx(3.05, abs=1e-12)

    for bad_mode in ("maker_only", "", "TAKER_PLUS", None):
        with pytest.raises(ValueError, match="未知执行摩擦模式"):
            resolve_execution_fee_bps("crypto", bad_mode)  # type: ignore[arg-type]

    panel = _make_crypto_4h_panel(n_syms=8, n_bars=380, seed=5102)

    res_maker = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="lopez_meta_crypto_carry_trend",
        market="crypto_broad",
        interval="4h",
        execution_fee_mode="maker_mixed",
        rebalance_bars=4,
        vol_target_ann=0.14,
        run_pbo_audit=False,
        run_stress_2x=True,
    )
    res_maker_2x_direct = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="lopez_meta_crypto_carry_trend",
        market="crypto_broad",
        interval="4h",
        execution_fee_mode="maker_mixed",
        slippage_mult=2.0,
        rebalance_bars=4,
        vol_target_ann=0.14,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    res_taker = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="lopez_meta_crypto_carry_trend",
        market="crypto_broad",
        interval="4h",
        execution_fee_mode="taker",
        rebalance_bars=4,
        vol_target_ann=0.14,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    res_override = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="lopez_meta_crypto_carry_trend",
        market="crypto_broad",
        interval="4h",
        execution_fee_mode="maker_mixed",
        fee_bps_one_way=4.25,
        rebalance_bars=4,
        vol_target_ann=0.14,
        run_pbo_audit=False,
        run_stress_2x=False,
    )

    assert res_maker["ok"] and res_maker_2x_direct["ok"] and res_taker["ok"] and res_override["ok"]
    assert res_maker["execution_fee_mode"] == "maker_mixed"
    assert res_maker["fee_bps_one_way"] == pytest.approx(3.05, abs=1e-9)
    assert res_taker["execution_fee_mode"] == "taker"
    assert res_taker["fee_bps_one_way"] == pytest.approx(5.0, abs=1e-9)
    assert res_override["fee_bps_one_way"] == pytest.approx(4.25, abs=1e-9)

    assert res_maker["summary"]["total_turnover"] > 0.5
    s2 = res_maker["stress_2x"]
    assert s2["slippage_mult"] == pytest.approx(2.0, abs=1e-9)
    assert s2["effective_fee_bps"] == pytest.approx(6.10, abs=1e-9)

    # 2× 压测严格单调下降（6.10 bps 净收益 < 3.05 bps 净收益），且与独立 slippage_mult=2.0 精确一致
    assert s2["full_net_return_pct"] < res_maker["summary"]["full_net_return_pct"]
    assert s2["full_net_return_pct"] == pytest.approx(
        res_maker_2x_direct["summary"]["full_net_return_pct"],
        abs=1e-6,
    )
    assert s2["oos_net_return_pct"] == pytest.approx(
        res_maker_2x_direct["summary"]["oos_net_return_pct"],
        abs=1e-6,
    )
    assert s2["oos_sharpe"] == pytest.approx(
        res_maker_2x_direct["summary"]["oos_sharpe"],
        abs=1e-6,
    )

    # 返回字典新增 Multi-Pod 消费字段与纯 JSON 序列化
    assert len(res_maker["net_returns_series"]) == res_maker["aligned_bars"]
    assert len(res_maker["timestamps_series"]) == res_maker["aligned_bars"]
    assert res_maker["net_returns_series"] == res_maker["net_returns"]
    json_payload = {k: v for k, v in res_maker.items() if k != "target_weights_history"}
    _assert_pure_json_native(json_payload)
    assert len(json.dumps(json_payload)) > 200

    with pytest.raises(ValueError, match="未知执行摩擦模式"):
        run_institutional_portfolio_backtest(
            panel,
            strategy_preset="aqr_man_hrp_vol_trend",
            execution_fee_mode="bad_fee_mode",
        )


def test_allweather_zero_lookahead_gold_standard() -> None:
    """All-Weather 避风港未来篡改 + 截断黄金零前视测试（`max abs diff == 0.0`）与晚上市 PIT 保护。"""
    late_gld = 140
    panel = _make_allweather_panel(n_bars=360, seed=6201, late_gld_bar=late_gld)
    cut = 240
    all_ts = sorted({int(b["t"]) for bars in panel.values() for b in bars})
    cut_ts = all_ts[cut]

    panel_tampered = _tamper_panel_after_cut(panel, cut_ts)
    panel_truncated = {
        sym: [copy.deepcopy(b) for b in bars if int(b["t"]) < cut_ts]
        for sym, bars in panel.items()
    }

    res_orig = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=5,
        vol_target_ann=0.10,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    res_tamp = run_institutional_portfolio_backtest(
        panel_tampered,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=5,
        vol_target_ann=0.10,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    res_trunc = run_institutional_portfolio_backtest(
        panel_truncated,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=5,
        vol_target_ann=0.10,
        run_pbo_audit=False,
        run_stress_2x=False,
    )

    assert res_orig["ok"] and res_tamp["ok"] and res_trunc["ok"]

    w_orig = np.asarray(res_orig["target_weights_history"], dtype=np.float64)
    w_tamp = np.asarray(res_tamp["target_weights_history"], dtype=np.float64)
    w_trunc = np.asarray(res_trunc["target_weights_history"], dtype=np.float64)
    r_orig = np.asarray(res_orig["net_returns_series"], dtype=np.float64)
    r_tamp = np.asarray(res_tamp["net_returns_series"], dtype=np.float64)
    r_trunc = np.asarray(res_trunc["net_returns_series"], dtype=np.float64)
    eq_orig = np.asarray(res_orig["equity_curve"], dtype=np.float64)
    eq_tamp = np.asarray(res_tamp["equity_curve"], dtype=np.float64)

    assert res_orig["summary"]["avg_safe_haven_weight"] > 0.10
    assert float(np.max(np.abs(r_orig[cut:] - r_tamp[cut:]))) > 1e-4

    # 黄金零前视断言：t < cut 严格逐位一致（max abs diff == 0.0）
    assert float(np.max(np.abs(w_orig[:cut] - w_tamp[:cut]))) == 0.0
    assert float(np.max(np.abs(r_orig[:cut] - r_tamp[:cut]))) == 0.0
    assert float(np.max(np.abs(eq_orig[:cut] - eq_tamp[:cut]))) == 0.0
    assert float(np.max(np.abs(w_orig[:cut] - w_trunc))) == 0.0
    assert float(np.max(np.abs(r_orig[:cut] - r_trunc))) == 0.0

    # PIT 晚上市验证：GLD 上市前严格 0 权重
    gld_idx = res_orig["symbols"].index("GLD")
    assert float(np.max(np.abs(w_orig[:late_gld, gld_idx]))) == 0.0


def test_allweather_bear_parking_shy_gld_long_only_and_leverage_cap() -> None:
    """验证 All-Weather 熊市自动泊入 SHY/GLD、股债金全杀退守 SHY、纯多头 <= 1.0 及无避风港优雅退化。"""
    n_bars = 420
    drift = np.concatenate([
        np.full(200, 0.0040, dtype=np.float64),
        np.full(220, -0.0065, dtype=np.float64),
    ])
    panel = _make_allweather_panel(
        n_bars=n_bars,
        seed=7301,
        risk_drift=drift,
        safe_drifts={"SHY": 0.00025, "IEF": -0.00080, "TLT": -0.00200, "GLD": 0.00220},
    )

    res = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=5,
        vol_target_ann=0.10,
        use_hrp=True,
        run_pbo_audit=True,
        run_stress_2x=True,
    )
    assert res["ok"] is True
    assert res["cscv_pbo"]["ok"] is True
    assert res["cscv_pbo"]["n_variants"] == 9
    assert res["summary"]["avg_safe_haven_weight"] > 0.15

    w = np.asarray(res["target_weights_history"], dtype=np.float64)
    syms = res["symbols"]
    safe_idx = [syms.index(s) for s in SAFE_HAVEN_SYMBOLS if s in syms]
    risk_idx = [i for i in range(len(syms)) if i not in safe_idx]
    shy_idx = syms.index("SHY")
    gld_idx = syms.index("GLD")
    tlt_idx = syms.index("TLT")

    # 1) 纯多头零负权重 & 总杠杆严格 <= 1.0
    assert float(np.min(w)) >= 0.0
    assert res["summary"]["min_weight_actual"] >= 0.0
    gross = np.sum(np.abs(w), axis=1)
    assert float(np.max(gross)) <= 1.0 + 1e-12
    assert res["summary"]["max_gross_exposure"] <= 1.0 + 1e-12

    # 2) 熊市段自动撤离风险资产并泊入正动量避风港 SHY / GLD
    bull_risk = float(np.mean(np.sum(w[90:195, risk_idx], axis=1)))
    bear_risk = float(np.mean(np.sum(w[280:410, risk_idx], axis=1)))
    bull_safe = float(np.mean(np.sum(w[90:195, safe_idx], axis=1)))
    bear_safe = float(np.mean(np.sum(w[280:410, safe_idx], axis=1)))
    bear_shy = float(np.mean(w[280:410, shy_idx]))
    bear_gld = float(np.mean(w[280:410, gld_idx]))
    bear_tlt = float(np.mean(w[280:410, tlt_idx]))

    assert bull_risk > 0.30
    assert bear_risk < bull_risk * 0.45
    assert bear_safe > bull_safe + 0.15
    assert bear_safe > 0.55
    assert bear_shy > 0.15
    assert bear_gld > 0.02
    assert (bear_shy + bear_gld) > bear_tlt * 5.0

    # 3) 股债金三杀（全部避风港 60 期动量为负）自动退守短期美债 SHY
    panel_all_neg_safe = _make_allweather_panel(
        n_bars=260,
        seed=7309,
        risk_drift=np.full(260, -0.0055, dtype=np.float64),
        safe_drifts={"SHY": -0.00015, "IEF": -0.0018, "TLT": -0.0030, "GLD": -0.0022},
    )
    res_shy_fallback = run_institutional_portfolio_backtest(
        panel_all_neg_safe,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=5,
        vol_target_ann=0.10,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res_shy_fallback["ok"] is True
    w_fb = np.asarray(res_shy_fallback["target_weights_history"], dtype=np.float64)
    shy_fb_idx = res_shy_fallback["symbols"].index("SHY")
    assert float(np.mean(w_fb[120:, shy_fb_idx])) > 0.70

    # 4) 无避风港标的面板优雅退化为标准纯多头 HRP 趋势并保持现金闲置
    panel_no_safe = _make_allweather_panel(n_bars=260, seed=7311, include_safe_havens=False)
    res_aw_deg = run_institutional_portfolio_backtest(
        panel_no_safe,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=5,
        vol_target_ann=0.12,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    res_aqr_ref = run_institutional_portfolio_backtest(
        panel_no_safe,
        strategy_preset="aqr_man_hrp_vol_trend",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=5,
        vol_target_ann=0.12,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res_aw_deg["ok"] and res_aqr_ref["ok"]
    assert res_aw_deg["summary"]["avg_safe_haven_weight"] == 0.0
    assert float(
        np.max(
            np.abs(
                np.asarray(res_aw_deg["target_weights_history"])
                - np.asarray(res_aqr_ref["target_weights_history"])
            )
        )
    ) == 0.0


def test_multi_pod_diversification_ratio_and_zero_lookahead() -> None:
    """Multi-Pod 风险平价母组合：低/负相关双 Pod DR > 1.15、未来篡改 `max abs diff == 0.0` 与纯 JSON 契约。"""
    rng = np.random.default_rng(8401)
    n_days = 320
    z1 = rng.normal(0.0, 1.0, size=n_days)
    z2 = rng.normal(0.0, 1.0, size=n_days)
    # 构造真实负相关（rho ≈ -0.35）双 Pod 收益序列
    rho = -0.35
    pod_a = 0.00055 + 0.0085 * z1
    pod_b = 0.00045 + 0.0095 * (rho * z1 + math.sqrt(1.0 - rho * rho) * z2)

    pod_map = {"pod_alpha_tradfi": pod_a.tolist(), "pod_beta_crypto": pod_b.tolist()}
    res = run_multi_pod_risk_parity_allocator(
        pod_map,
        rebalance_bars=5,
        vol_window=30,
        oos_ratio=0.20,
        periods_per_year=252.0,
        n_trials_audit=12,
    )

    assert res["ok"] is True
    assert res["alignment_mode"] == "index_aligned"
    assert res["pod_ids"] == ["pod_alpha_tradfi", "pod_beta_crypto"]
    assert res["diversification_ratio"] > 1.15
    assert res["summary"]["diversification_ratio"] == pytest.approx(res["diversification_ratio"], abs=1e-9)

    # 相关性矩阵与权重契约
    corr = res["pod_correlation_matrix"]
    assert corr["pod_alpha_tradfi"]["pod_alpha_tradfi"] == pytest.approx(1.0)
    assert corr["pod_beta_crypto"]["pod_beta_crypto"] == pytest.approx(1.0)
    assert corr["pod_alpha_tradfi"]["pod_beta_crypto"] == pytest.approx(
        corr["pod_beta_crypto"]["pod_alpha_tradfi"]
    )
    assert corr["pod_alpha_tradfi"]["pod_beta_crypto"] < -0.10

    avg_w = res["avg_pod_weights"]
    assert sum(avg_w.values()) == pytest.approx(1.0, abs=1e-3)
    assert all(0.0 <= v <= 0.80 + 1e-6 for v in avg_w.values())

    # 80/20 OOS、DSR、9 邻域 CSCV/PBO
    summ = res["summary"]
    for k in (
        "oos_sharpe",
        "is_sharpe",
        "oos_net_return_pct",
        "oos_max_dd_pct",
        "full_net_return_pct",
        "full_max_dd_pct",
    ):
        assert k in summ and math.isfinite(float(summ[k]))
    assert 0.0 <= float(res["dsr"]["dsr_prob"]) <= 1.0
    assert res["cscv_pbo"]["ok"] is True
    assert res["cscv_pbo"]["n_variants"] == 9

    # 纯 JSON 原生类型（零 ndarray 泄漏）
    _assert_pure_json_native(res)
    assert len(json.dumps(res)) > 200

    # 黄金零前视测试：篡改 cut 之后收益 + 截断序列，t < cut 严格 max abs diff == 0.0
    cut = 210
    pod_a_tamp = pod_a.copy()
    pod_b_tamp = pod_b.copy()
    pod_a_tamp[cut:] = np.where(np.arange(n_days - cut) % 2 == 0, 0.14, -0.12)
    pod_b_tamp[cut:] = np.where(np.arange(n_days - cut) % 2 == 0, -0.15, 0.16)

    res_tamp = run_multi_pod_risk_parity_allocator(
        {"pod_alpha_tradfi": pod_a_tamp.tolist(), "pod_beta_crypto": pod_b_tamp.tolist()},
        rebalance_bars=5,
        vol_window=30,
        oos_ratio=0.20,
        periods_per_year=252.0,
    )
    res_trunc = run_multi_pod_risk_parity_allocator(
        {"pod_alpha_tradfi": pod_a[:cut].tolist(), "pod_beta_crypto": pod_b[:cut].tolist()},
        rebalance_bars=5,
        vol_window=30,
        oos_ratio=0.20,
        periods_per_year=252.0,
    )
    assert res_tamp["ok"] and res_trunc["ok"]

    pr_orig = np.asarray(res["portfolio_returns"], dtype=np.float64)
    pr_tamp = np.asarray(res_tamp["portfolio_returns"], dtype=np.float64)
    pr_trunc = np.asarray(res_trunc["portfolio_returns"], dtype=np.float64)
    pw_orig = np.asarray(res["pod_weights_history"], dtype=np.float64)
    pw_tamp = np.asarray(res_tamp["pod_weights_history"], dtype=np.float64)
    pw_trunc = np.asarray(res_trunc["pod_weights_history"], dtype=np.float64)

    assert float(np.max(np.abs(pr_orig[cut:] - pr_tamp[cut:]))) > 1e-3
    assert float(np.max(np.abs(pr_orig[:cut] - pr_tamp[:cut]))) == 0.0
    assert float(np.max(np.abs(pw_orig[:cut] - pw_tamp[:cut]))) == 0.0
    assert float(np.max(np.abs(pr_orig[:cut] - pr_trunc))) == 0.0
    assert float(np.max(np.abs(pw_orig[:cut] - pw_trunc))) == 0.0


def test_multi_pod_cross_market_timestamp_aggregation_tradfi_5d_crypto_7d_4h() -> None:
    """校验美股 5d 日频 + 加密 7d 4h 异步时间戳安全 UTC 日频复利聚合、零前视与短窗口优雅返回。"""
    rng = np.random.default_rng(9501)
    # 构造 160 个自然日（涵盖约 114 个美股工作日 + 160 天 7×24 加密 4h = 960 根）
    base_day = dt.datetime(2024, 1, 1, 0, 0, tzinfo=dt.timezone.utc)

    tradfi_ts: list[int] = []
    tradfi_rets: list[float] = []
    crypto_ts: list[int] = []
    crypto_rets: list[float] = []

    # 加密提前 10 天启动、晚 8 天结束，校验公共重叠区间并集日历
    for d_off in range(-10, 168):
        day_dt = base_day + dt.timedelta(days=d_off)
        if 0 <= d_off < 160 and day_dt.weekday() < 5:
            tradfi_ts.append(int((day_dt + dt.timedelta(hours=21)).timestamp()))
            tradfi_rets.append(float(rng.normal(0.0005, 0.008)))
        for h_slot in range(6):
            bar_dt = day_dt + dt.timedelta(hours=4 * h_slot)
            crypto_ts.append(int(bar_dt.timestamp()))
            # 周末注入明确正漂移以验证加密周末收益不丢失
            mu_c = 0.0012 if day_dt.weekday() >= 5 else 0.0001
            crypto_rets.append(float(rng.normal(mu_c, 0.004)))

    res = run_multi_pod_risk_parity_allocator(
        {"pod_tradfi_5d": tradfi_rets, "pod_crypto_4h": crypto_rets},
        pod_timestamps_map={"pod_tradfi_5d": tradfi_ts, "pod_crypto_4h": crypto_ts},
        rebalance_bars=5,
        vol_window=25,
        oos_ratio=0.20,
        periods_per_year=365.0,
    )
    assert res["ok"] is True
    assert res["alignment_mode"] == "utc_daily_union_overlap"
    # 并集重叠日历天数必须显著大于美股工作日数量（包含周末加密交易日）
    assert res["aligned_bars"] > len(tradfi_ts) + 20
    assert res["diversification_ratio"] > 1.15
    _assert_pure_json_native(res)

    # 精确检验首个周六（美股休市填 0.0 + 加密 6 根 4h 按 prod(1+r_i)-1 复利合成 + 预热等权 t+1 执行）
    aligned_ts = res["aligned_timestamps"]
    assert aligned_ts is not None
    sat_dt = base_day + dt.timedelta(days=5)  # 2024-01-06 Saturday
    sat_ts = int(sat_dt.timestamp())
    sat_idx = aligned_ts.index(sat_ts)
    sat_crypto_bars = [
        r for ts, r in zip(crypto_ts, crypto_rets) if (ts // 86400) == (sat_ts // 86400)
    ]
    assert len(sat_crypto_bars) == 6
    expected_sat_crypto = math.prod(1.0 + r for r in sat_crypto_bars) - 1.0
    assert res["portfolio_returns"][sat_idx] == pytest.approx(0.5 * expected_sat_crypto, abs=1e-12)

    # 异步时间戳场景下的黄金未来篡改测试
    cut_dt = base_day + dt.timedelta(days=105)
    cut_day_ts = int(cut_dt.timestamp())
    tradfi_rets_tamp = [
        (-0.18 if ts >= cut_day_ts else r) for ts, r in zip(tradfi_ts, tradfi_rets)
    ]
    crypto_rets_tamp = [
        (0.09 if ts >= cut_day_ts else r) for ts, r in zip(crypto_ts, crypto_rets)
    ]
    res_tamp = run_multi_pod_risk_parity_allocator(
        {"pod_tradfi_5d": tradfi_rets_tamp, "pod_crypto_4h": crypto_rets_tamp},
        pod_timestamps_map={"pod_tradfi_5d": tradfi_ts, "pod_crypto_4h": crypto_ts},
        rebalance_bars=5,
        vol_window=25,
        oos_ratio=0.20,
        periods_per_year=365.0,
    )
    assert res_tamp["ok"] is True
    cut_idx = next(i for i, ts in enumerate(aligned_ts) if ts >= cut_day_ts)
    pr_a = np.asarray(res["portfolio_returns"], dtype=np.float64)
    pr_b = np.asarray(res_tamp["portfolio_returns"], dtype=np.float64)
    pw_a = np.asarray(res["pod_weights_history"], dtype=np.float64)
    pw_b = np.asarray(res_tamp["pod_weights_history"], dtype=np.float64)
    assert float(np.max(np.abs(pr_a[:cut_idx] - pr_b[:cut_idx]))) == 0.0
    assert float(np.max(np.abs(pw_a[:cut_idx] - pw_b[:cut_idx]))) == 0.0
    assert float(np.max(np.abs(pr_a[cut_idx:] - pr_b[cut_idx:]))) > 1e-3

    # 短公共窗口（45 天）：主指标正常返回，CSCV/PBO 自动优雅降级不抛异常
    res_short = run_multi_pod_risk_parity_allocator(
        {"pod_a": tradfi_rets[:45], "pod_b": crypto_rets[:45]},
        rebalance_bars=5,
        vol_window=20,
    )
    assert res_short["ok"] is True
    assert res_short["cscv_pbo"]["ok"] is False
    assert res_short["cscv_pbo"]["verdict"] == "INSUFFICIENT_SAMPLE"
    _assert_pure_json_native(res_short)
    assert len(json.dumps(res_short)) > 100

    # 边界错误输入检查
    assert run_multi_pod_risk_parity_allocator({"only_one": tradfi_rets[:40]})["ok"] is False
    assert run_multi_pod_risk_parity_allocator(
        {"a": tradfi_rets[:40], "b": tradfi_rets[:30]}
    )["ok"] is False
    with pytest.raises(ValueError, match="periods_per_year"):
        run_multi_pod_risk_parity_allocator(
            {"a": tradfi_rets[:40], "b": tradfi_rets[:40]},
            periods_per_year=0.0,
        )


def test_end_to_end_backtest_to_multi_pod_pipeline() -> None:
    """端到端串联：TradFi All-Weather (1d 5d) + Crypto Carry Meta (4h 7d Maker-Mix) → Multi-Pod 母组合器。"""
    panel_tradfi = _make_allweather_panel(n_bars=180, seed=9911, weekdays_only=True)
    panel_crypto = _make_crypto_4h_panel(
        n_syms=6,
        n_bars=1080,
        seed=9912,
        start_dt=dt.datetime(2023, 1, 2, 0, 0, tzinfo=dt.timezone.utc),
    )

    r_tradfi = run_institutional_portfolio_backtest(
        panel_tradfi,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        execution_fee_mode="taker",
        rebalance_bars=10,
        vol_target_ann=0.10,
        run_pbo_audit=False,
        run_stress_2x=True,
    )
    r_crypto = run_institutional_portfolio_backtest(
        panel_crypto,
        strategy_preset="lopez_meta_crypto_carry_trend",
        market="crypto_broad",
        interval="4h",
        execution_fee_mode="maker_mixed",
        rebalance_bars=4,
        vol_target_ann=0.12,
        run_pbo_audit=False,
        run_stress_2x=True,
    )
    assert r_tradfi["ok"] and r_crypto["ok"]

    mp = run_multi_pod_risk_parity_allocator(
        {
            "H_MS05_ALLWEATHER": r_tradfi["net_returns_series"],
            "H_MS04_CRYPTO_4H_META": r_crypto["net_returns_series"],
        },
        pod_timestamps_map={
            "H_MS05_ALLWEATHER": r_tradfi["timestamps_series"],
            "H_MS04_CRYPTO_4H_META": r_crypto["timestamps_series"],
        },
        rebalance_bars=5,
        vol_window=30,
        oos_ratio=0.20,
        periods_per_year=252.0,
    )
    assert mp["ok"] is True
    assert mp["alignment_mode"] == "utc_daily_union_overlap"
    assert mp["aligned_bars"] >= 150
    assert mp["diversification_ratio"] > 1.0
    assert mp["cscv_pbo"]["ok"] is True
    _assert_pure_json_native(mp)
    assert len(json.dumps(mp)) > 200
