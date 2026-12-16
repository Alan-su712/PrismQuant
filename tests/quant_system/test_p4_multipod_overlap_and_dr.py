"""PrismQuant Phase IV Multi-Pod 共同重叠期数学封口 + 去共线精选 + 同源实时 All-Weather 权重测试套件。

覆盖：
1. 10 年 + 2 年异步双 Pod 与 10 年 + 10 年 + 2 年异步三 Pod（防旧公式 `DR < 1.0` 回归）：
   - Choueifaty-Coignard `diversification_ratio >= 1.0` 数学恒等式与独立协方差核验；
   - `overlap_only_audit` 精确锁定 2 年共同重叠期独立跑 HRP + OOS + DSR + CSCV/PBO；
   - `current_causal_pod_weights` 合法归一化与零前视；
2. `select_orthogonal_pods` 3 高相关 + 1 零相关自动精炼至 2 个正交核心 Pod、剔除原因与确定性排序；
3. `compute_live_allweather_hrp_target_weights` 兼容 `dict` bars（`date` 字符串）与 dataclass `Bar` 对象
   （`.timestamp` 与 `.date`）、篡改未来无泄漏（单步前移核验）、熊市自动泊入 `SHY/GLD`、
   低敞口保真不拉满与 `max_positions` 裁剪约束；
4. `compute_cscv_pbo_and_cpcv` 坦诚输出 `variant_sharpe_spread` / `cpcv_all_paths_positive` /
   `plateau_flatness_note` 且原 `pbo` 计算公式一字未改。
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import itertools
import json
import math
from typing import Any

import numpy as np
import pytest
from scipy.stats import rankdata

from quant_system.data.bars import Bar
from quant_system.research_os.institutional_math import compute_cscv_pbo_and_cpcv
from quant_system.research_os.institutional_portfolio_engine import (
    compute_live_allweather_hrp_target_weights,
    run_institutional_portfolio_backtest,
    run_multi_pod_risk_parity_allocator,
    select_orthogonal_pods,
)


@dataclass(frozen=True)
class _DateBar:
    """仅含 `.date` 字符串与 `.close`/`.volume` 属性的轻量 dataclass K 线对象。"""

    date: str
    close: float
    volume: float = 100_000.0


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


def _generate_weekdays(start: dt.date, end: dt.date) -> list[dt.date]:
    days: list[dt.date] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            days.append(cur)
        cur += dt.timedelta(days=1)
    return days


def _generate_calendar_days(start: dt.date, end: dt.date) -> list[dt.date]:
    days: list[dt.date] = []
    cur = start
    while cur <= end:
        days.append(cur)
        cur += dt.timedelta(days=1)
    return days


def _make_live_allweather_panel(
    *,
    n_bars: int = 280,
    seed: int = 4101,
    risk_syms: list[str] | None = None,
    risk_drift: np.ndarray | None = None,
    safe_drifts: dict[str, float] | None = None,
    include_safe_havens: bool = True,
) -> tuple[list[dt.date], dict[str, list[dict[str, Any]]]]:
    """构造带日期序列与完整 dict K 线的合成 All-Weather 面板。"""
    rng = np.random.default_rng(seed)
    dates: list[dt.date] = []
    cur = dt.date(2024, 1, 2)
    while len(dates) < n_bars:
        if cur.weekday() < 5:
            dates.append(cur)
        cur += dt.timedelta(days=1)

    if risk_syms is None:
        risk_syms = ["SPY", "QQQ", "IWM", "XLK", "EFA", "VNQ"]

    if risk_drift is None:
        risk_drift = np.concatenate([
            np.full(n_bars // 2, 0.0026, dtype=np.float64),
            np.full(n_bars - (n_bars // 2), -0.0048, dtype=np.float64),
        ])

    mkt_shock = rng.normal(0.0, 0.0095, size=n_bars)
    panel: dict[str, list[dict[str, Any]]] = {}

    for j, sym in enumerate(risk_syms):
        px = 100.0 + 8.0 * j
        beta = 0.75 + 0.06 * (j % 4)
        idio = rng.normal(0.0, 0.0075 + 0.0015 * (j % 3), size=n_bars)
        bars: list[dict[str, Any]] = []
        for t in range(n_bars):
            r_t = max(-0.18, min(0.18, float(risk_drift[t] + beta * mkt_shock[t] + idio[t])))
            px = max(1.0, px * math.exp(r_t))
            bars.append({
                "date": dates[t].isoformat(),
                "close": round(px, 6),
                "volume": round(float(4e5 * (1.0 + abs(r_t) * 12.0)), 2),
            })
        panel[sym] = bars

    if include_safe_havens:
        default_safe = {
            "SHY": (0.00022, 0.0007),
            "IEF": (0.00008, 0.0038),
            "TLT": (-0.00120, 0.0080),
            "GLD": (0.00160, 0.0068),
        }
        for sym, (d_mu, d_vol) in default_safe.items():
            mu = d_mu if (safe_drifts is None or sym not in safe_drifts) else float(safe_drifts[sym])
            px = 82.0 if sym == "SHY" else 180.0
            shocks = rng.normal(0.0, d_vol, size=n_bars)
            bars = []
            for t in range(n_bars):
                r_t = max(-0.12, min(0.12, float(mu + shocks[t])))
                px = max(1.0, px * math.exp(r_t))
                bars.append({
                    "date": dates[t].isoformat(),
                    "close": round(px, 6),
                    "volume": 250_000.0,
                })
            panel[sym] = bars

    return dates, panel


# ---------------------------------------------------------------------------
# 1. Multi-Pod 共同重叠期 Choueifaty-Coignard DR >= 1.0 + overlap_only_audit
# ---------------------------------------------------------------------------


def test_multipod_async_10y_plus_2y_dr_and_overlap_only_audit() -> None:
    """验证 10 年 + 2 年异步双 Pod 与 10 年 + 10 年 + 2 年异步三 Pod 的 DR >= 1.0 与共同重叠期独立审计。"""
    rng = np.random.default_rng(20261216)

    # 10 年美股工作日（2016-01-01 ~ 2025-12-31）与 2 年加密日历（2024-01-01 ~ 2025-12-31）
    days_10y = _generate_weekdays(dt.date(2016, 1, 1), dt.date(2025, 12, 31))
    days_2y = _generate_calendar_days(dt.date(2024, 1, 1), dt.date(2025, 12, 31))
    ts_10y = [int(dt.datetime(d.year, d.month, d.day, 21, 0, tzinfo=dt.timezone.utc).timestamp()) for d in days_10y]
    ts_2y = [int(dt.datetime(d.year, d.month, d.day, 12, 0, tzinfo=dt.timezone.utc).timestamp()) for d in days_2y]

    # 构造 10 年美股 Pod A（另配 Pod A2 复现 10y+10y+2y 异步场景）、2 年加密 Pod B（高波动但与美股近似零相关）
    ret_10y_a = rng.normal(0.00045, 0.0085, size=len(days_10y))
    ret_10y_a2 = 0.85 * ret_10y_a + rng.normal(0.0001, 0.0045, size=len(days_10y))
    ret_2y_crypto = rng.normal(0.00075, 0.0190, size=len(days_2y))

    # --- 场景 A：10 年 + 2 年异步双 Pod ---
    res_2pod = run_multi_pod_risk_parity_allocator(
        {
            "pod_tradfi_10y": ret_10y_a.tolist(),
            "pod_crypto_2y": ret_2y_crypto.tolist(),
        },
        pod_timestamps_map={
            "pod_tradfi_10y": ts_10y,
            "pod_crypto_2y": ts_2y,
        },
        rebalance_bars=5,
        vol_window=30,
        oos_ratio=0.20,
        periods_per_year=252.0,
    )
    assert res_2pod["ok"] is True
    assert res_2pod["diversification_ratio"] >= 1.0
    assert res_2pod["diversification_ratio"] > 1.15
    assert res_2pod["summary"]["diversification_ratio"] == pytest.approx(res_2pod["diversification_ratio"], abs=1e-9)

    ov2 = res_2pod["overlap_only_audit"]
    assert ov2["ok"] is True
    # 2024(闰年 366) + 2025(365) = 731 自然日，精确锁定 2 年共同重叠期（绝非 10 年 ~2520 天）
    assert 700 <= ov2["overlap_days"] <= 735
    assert ov2["overlap_days"] == res_2pod["aligned_bars"]
    assert ov2["overlap_oos_bars"] == int(ov2["overlap_days"] - int(ov2["overlap_days"] * 0.80))
    assert ov2["diversification_ratio"] >= 1.0
    assert ov2["diversification_ratio"] == pytest.approx(res_2pod["diversification_ratio"], abs=1e-9)
    assert res_2pod["summary"]["overlap_days"] == ov2["overlap_days"]
    assert res_2pod["summary"]["overlap_oos_sharpe"] == ov2["oos_sharpe"]
    assert res_2pod["summary"]["overlap_diversification_ratio"] == ov2["diversification_ratio"]

    required_ov_keys = {
        "ok",
        "overlap_days",
        "overlap_oos_bars",
        "oos_sharpe",
        "is_sharpe",
        "oos_net_return_pct",
        "oos_max_dd_pct",
        "full_sharpe",
        "full_net_return_pct",
        "diversification_ratio",
        "avg_pod_weights",
        "pod_correlation_matrix",
        "dsr",
        "cscv_pbo",
    }
    assert required_ov_keys.issubset(set(ov2.keys()))
    assert ov2["cscv_pbo"]["ok"] is True
    assert 0.0 <= float(ov2["dsr"]["dsr_prob"]) <= 1.0

    # current_causal_pod_weights 合法归一化且等于 weights_hist[-1]
    cur_w = res_2pod["current_causal_pod_weights"]
    assert set(cur_w.keys()) == {"pod_tradfi_10y", "pod_crypto_2y"}
    assert all(0.0 <= v <= 1.0 for v in cur_w.values())
    assert sum(cur_w.values()) == pytest.approx(1.0, abs=1e-5)
    last_row = res_2pod["pod_weights_history"][-1]
    for idx, pid in enumerate(res_2pod["pod_ids"]):
        assert cur_w[pid] == pytest.approx(last_row[idx], abs=1e-5)

    _assert_pure_json_native(res_2pod)
    assert len(json.dumps(res_2pod)) > 200

    # --- 场景 B：10 年 + 10 年 + 2 年异步三 Pod（最易触发旧公式 DR < 1.0 与 OOS 时间错位）---
    res_3pod = run_multi_pod_risk_parity_allocator(
        {
            "pod_tradfi_10y_a": ret_10y_a.tolist(),
            "pod_tradfi_10y_b": ret_10y_a2.tolist(),
            "pod_crypto_2y": ret_2y_crypto.tolist(),
        },
        pod_timestamps_map={
            "pod_tradfi_10y_a": ts_10y,
            "pod_tradfi_10y_b": ts_10y,
            "pod_crypto_2y": ts_2y,
        },
        rebalance_bars=5,
        vol_window=30,
        oos_ratio=0.20,
        periods_per_year=252.0,
    )
    assert res_3pod["ok"] is True
    # 全并集约 2500+ 天，但共同重叠期严格锁定在 2 年 (~731 天)
    assert res_3pod["aligned_bars"] > 2400
    ov3 = res_3pod["overlap_only_audit"]
    assert ov3["ok"] is True
    assert 700 <= ov3["overlap_days"] <= 735
    assert ov3["overlap_days"] < res_3pod["aligned_bars"] // 2
    assert res_3pod["diversification_ratio"] >= 1.0
    assert ov3["diversification_ratio"] >= 1.0
    assert res_3pod["summary"]["overlap_days"] == ov3["overlap_days"]
    assert res_3pod["summary"]["overlap_oos_sharpe"] == ov3["oos_sharpe"]
    assert res_3pod["summary"]["overlap_diversification_ratio"] == ov3["diversification_ratio"]
    assert required_ov_keys.issubset(set(ov3.keys()))
    assert ov3["cscv_pbo"]["ok"] is True
    assert 0.0 <= float(ov3["dsr"]["dsr_prob"]) <= 1.0
    assert sum(res_3pod["current_causal_pod_weights"].values()) == pytest.approx(1.0, abs=1e-5)
    _assert_pure_json_native(res_3pod)

    # --- 场景 C：极端完美共线（rho == 1.0）与常量零方差 Pod 仍严格满足 DR >= 1.0 ---
    perfect_col = rng.normal(0.0005, 0.01, size=180)
    res_collinear = run_multi_pod_risk_parity_allocator(
        {"p1": perfect_col.tolist(), "p2": (2.0 * perfect_col).tolist()},
        rebalance_bars=5,
        vol_window=20,
    )
    assert res_collinear["ok"] is True
    assert res_collinear["diversification_ratio"] == pytest.approx(1.0, abs=1e-4)
    assert res_collinear["diversification_ratio"] >= 1.0
    assert res_collinear["overlap_only_audit"]["diversification_ratio"] >= 1.0


# ---------------------------------------------------------------------------
# 2. select_orthogonal_pods 去共线精选
# ---------------------------------------------------------------------------


def test_select_orthogonal_pods_prunes_three_collinear_to_two_orthogonal() -> None:
    """3 个高相关美股 Pod + 1 个零相关加密 Pod 应自动精炼至 2 个正交核心 Pod 并记录剔除原因。"""
    rng = np.random.default_rng(4202)
    n_days = 300
    base_ts = int(dt.datetime(2024, 1, 1, tzinfo=dt.timezone.utc).timestamp())
    ts_all = [base_ts + i * 86400 for i in range(n_days)]

    f_us = rng.normal(0.0005, 0.010, size=n_days)
    # 3 个高度共线美股 Pod（两两相关性 ~0.92）
    us_best = f_us + rng.normal(0.0003, 0.0035, size=n_days)
    us_mid = 0.95 * f_us + rng.normal(0.0001, 0.0038, size=n_days)
    us_low = 0.90 * f_us + rng.normal(-0.0001, 0.0040, size=n_days)
    # 1 个独立零相关加密 Pod（且启动略晚 40 天，检验共同重叠期相关性计算）
    crypto_indep = rng.normal(0.0006, 0.014, size=n_days - 40)

    res = select_orthogonal_pods(
        {
            "H_MS05_US_ALLWEATHER": us_best.tolist(),
            "H_MS01_US_TREND": us_mid.tolist(),
            "H_MS02_US_ORTHO": us_low.tolist(),
            "H_MS04_CRYPTO_4H": crypto_indep.tolist(),
        },
        pod_timestamps_map={
            "H_MS05_US_ALLWEATHER": ts_all,
            "H_MS01_US_TREND": ts_all,
            "H_MS02_US_ORTHO": ts_all,
            "H_MS04_CRYPTO_4H": ts_all[40:],
        },
        pod_scores={
            "H_MS05_US_ALLWEATHER": 1.45,
            "H_MS04_CRYPTO_4H": 1.20,
            "H_MS01_US_TREND": 0.95,
            "H_MS02_US_ORTHO": 0.70,
        },
        max_corr=0.55,
    )

    assert res["ok"] is True
    assert res["max_corr_threshold"] == pytest.approx(0.55)
    assert res["selected_pod_ids"] == ["H_MS05_US_ALLWEATHER", "H_MS04_CRYPTO_4H"]

    dropped = res["dropped_collinear_pods"]
    assert len(dropped) == 2
    dropped_ids = [d["pod_id"] for d in dropped]
    assert dropped_ids == ["H_MS01_US_TREND", "H_MS02_US_ORTHO"]
    for item in dropped:
        assert item["conflicted_with"] == "H_MS05_US_ALLWEATHER"
        assert abs(float(item["corr"])) > 0.55

    sel_corr = res["selected_correlation_matrix"]
    assert set(sel_corr.keys()) == {"H_MS05_US_ALLWEATHER", "H_MS04_CRYPTO_4H"}
    assert abs(sel_corr["H_MS05_US_ALLWEATHER"]["H_MS04_CRYPTO_4H"]) <= 0.55
    assert set(res["full_correlation_matrix"].keys()) == {
        "H_MS05_US_ALLWEATHER",
        "H_MS04_CRYPTO_4H",
        "H_MS01_US_TREND",
        "H_MS02_US_ORTHO",
    }
    _assert_pure_json_native(res)
    assert len(json.dumps(res)) > 100

    # 缺省 pod_scores 时按全期 Sharpe 降序、同分按 pod_id 字典序确定性排列
    tied = rng.normal(0.0005, 0.01, size=120)
    res_tie = select_orthogonal_pods(
        {"pod_b": tied.tolist(), "pod_a": tied.tolist()},
        pod_scores={"pod_b": 1.0, "pod_a": 1.0},
        max_corr=0.55,
    )
    assert res_tie["ok"] is True
    assert res_tie["selected_pod_ids"] == ["pod_a"]
    assert res_tie["dropped_collinear_pods"][0]["pod_id"] == "pod_b"
    assert res_tie["dropped_collinear_pods"][0]["conflicted_with"] == "pod_a"


# ---------------------------------------------------------------------------
# 3. compute_live_allweather_hrp_target_weights 兼容对象、无泄漏、熊市泊车与上限裁剪
# ---------------------------------------------------------------------------


def test_live_allweather_hrp_weights_compat_zero_leak_bear_and_caps() -> None:
    """验证实时 All-Weather 权重兼容 dict 与 dataclass Bar、无未来泄漏、熊市泊 SHY/GLD 及上限裁剪。"""
    n_bars = 280
    drift = np.concatenate([
        np.full(130, 0.0038, dtype=np.float64),
        np.full(150, -0.0062, dtype=np.float64),
    ])
    dates, dict_panel = _make_live_allweather_panel(
        n_bars=n_bars,
        seed=4301,
        risk_drift=drift,
        safe_drifts={"SHY": 0.00028, "IEF": -0.0009, "TLT": -0.0022, "GLD": 0.0024},
    )

    # 1) 构造 3 种等价输入：dict(date 字符串) / quant_system.data.bars.Bar(.timestamp) / _DateBar(.date)
    bar_obj_panel: dict[str, list[Bar]] = {}
    date_bar_panel: dict[str, list[_DateBar]] = {}
    for sym, rows in dict_panel.items():
        bar_obj_panel[sym] = [
            Bar(
                symbol=sym,
                timestamp=dt.datetime(
                    dates[i].year, dates[i].month, dates[i].day, 0, 0, tzinfo=dt.timezone.utc
                ),
                open=float(r["close"]),
                high=float(r["close"]),
                low=float(r["close"]),
                close=float(r["close"]),
                volume=float(r["volume"]),
            )
            for i, r in enumerate(rows)
        ]
        date_bar_panel[sym] = [
            _DateBar(date=str(r["date"]), close=float(r["close"]), volume=float(r["volume"]))
            for r in rows
        ]

    w_dict = compute_live_allweather_hrp_target_weights(
        dict_panel,
        vol_target_ann=0.10,
        max_positions=12,
        rebalance_bars=10,
    )
    w_bar = compute_live_allweather_hrp_target_weights(
        bar_obj_panel,
        vol_target_ann=0.10,
        max_positions=12,
        rebalance_bars=10,
    )
    w_date_bar = compute_live_allweather_hrp_target_weights(
        date_bar_panel,
        vol_target_ann=0.10,
        max_positions=12,
        rebalance_bars=10,
    )

    assert w_dict == w_bar == w_date_bar
    assert len(w_dict) >= 1
    assert len(w_dict) <= 12
    assert all(v > 1e-4 for v in w_dict.values())
    assert 0.0 <= sum(w_dict.values()) <= 1.0 + 1e-12

    # 熊市末端必须自动泊入 SHY / GLD 避风港（占主导仓位）
    safe_weight = w_dict.get("SHY", 0.0) + w_dict.get("GLD", 0.0)
    assert safe_weight > 0.65

    # 2) 单步前移 + 篡改未来零泄漏核验
    cut = 120  # 牛市段末期
    panel_cut = {sym: rows[:cut] for sym, rows in dict_panel.items()}
    panel_cut_plus1 = {sym: rows[: cut + 1] for sym, rows in dict_panel.items()}

    # 剧烈篡改 cut 及之后的未来数据，验证与完整回测 weights_hist[cut - 1] 逐位一致
    panel_tamp_ts: dict[str, list[dict[str, Any]]] = {}
    for sym, rows in dict_panel.items():
        tamp_rows: list[dict[str, Any]] = []
        for idx, r in enumerate(rows):
            t_sec = int(dt.datetime.fromisoformat(r["date"]).replace(tzinfo=dt.timezone.utc).timestamp())
            c_val = float(r["close"]) * (3.5 if idx % 2 == 0 else 0.15) if idx >= cut else float(r["close"])
            tamp_rows.append({"t": t_sec, "c": c_val, "v": float(r["volume"])})
        panel_tamp_ts[sym] = tamp_rows

    bt_tamp = run_institutional_portfolio_backtest(
        panel_tamp_ts,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        execution_fee_mode="taker",
        rebalance_bars=10,
        vol_target_ann=0.10,
        use_hrp=True,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert bt_tamp["ok"] is True
    w_hist_at_cut = bt_tamp["target_weights_history"][cut - 1]
    expected_at_cut = {
        bt_tamp["symbols"][j]: round(float(w_hist_at_cut[j]), 6)
        for j in range(len(bt_tamp["symbols"]))
        if float(w_hist_at_cut[j]) > 1e-4
    }

    w_live_cut = compute_live_allweather_hrp_target_weights(
        panel_cut,
        vol_target_ann=0.10,
        max_positions=12,
        rebalance_bars=10,
    )
    w_live_cut_p1 = compute_live_allweather_hrp_target_weights(
        panel_cut_plus1,
        vol_target_ann=0.10,
        max_positions=12,
        rebalance_bars=10,
    )
    assert w_live_cut == expected_at_cut
    # 单步前移（cut=120 为调仓日索引 120）在合法范围内产生因果更新
    assert 0.0 <= sum(w_live_cut_p1.values()) <= 1.0 + 1e-12

    # 3) max_positions 截断与低敞口防御保真（绝不把低敞口拉回 1.0）
    many_syms = [f"STK{i:02d}" for i in range(18)]
    _d2, bull_18 = _make_live_allweather_panel(
        n_bars=160,
        seed=4309,
        risk_syms=many_syms,
        risk_drift=np.full(160, 0.0025, dtype=np.float64),
        include_safe_havens=False,
    )
    w_full_18 = compute_live_allweather_hrp_target_weights(
        bull_18,
        vol_target_ann=0.05,  # 低波动目标迫使总敞口显著 < 1.0
        max_positions=18,
        rebalance_bars=10,
    )
    w_cap_6 = compute_live_allweather_hrp_target_weights(
        bull_18,
        vol_target_ann=0.05,
        max_positions=6,
        rebalance_bars=10,
    )
    assert len(w_full_18) > 6
    orig_gross = sum(w_full_18.values())
    assert 0.0 < orig_gross < 0.85  # 确认确为低敞口防御仓位
    assert len(w_cap_6) <= 6
    assert 0.0 < sum(w_cap_6.values()) <= orig_gross + 1e-5
    assert sum(w_cap_6.values()) < 0.90  # 低敞口绝不被强行拉回 1.0

    # 4) 数据不足优雅返回空字典
    assert compute_live_allweather_hrp_target_weights({}) == {}
    short_panel = {sym: rows[:25] for sym, rows in dict_panel.items()}
    assert compute_live_allweather_hrp_target_weights(short_panel) == {}


# ---------------------------------------------------------------------------
# 4. compute_cscv_pbo_and_cpcv 坦诚诊断字段 & 原 pbo 一字未改
# ---------------------------------------------------------------------------


def test_cscv_pbo_plateau_flatness_diagnostics_without_altering_pbo() -> None:
    """验证新增 3 个坦诚诊断字段准确无误，且原始 pbo 计算公式一字未改。"""
    rng = np.random.default_rng(4404)
    t_len, n_variants = 400, 9

    # 构造强稳健平坦高原变体池：共享强正 alpha 基底 + 极小独立噪声（各变体全期 Sharpe 极差 <= 0.15，
    # 全部 CPCV 路径 OOS 均显著为正，但微弱排序噪声仍会被原始 pbo 诚实记录）
    base_alpha = rng.normal(0.0022, 0.0080, size=t_len)
    plateau_mat = np.column_stack([
        base_alpha + rng.normal(0.0, 0.00035, size=t_len) for _ in range(n_variants)
    ])

    res_plateau = compute_cscv_pbo_and_cpcv(
        plateau_mat,
        n_blocks=8,
        purge_bars=5,
        embargo_bars=5,
        periods_per_year=252.0,
    )
    assert res_plateau["ok"] is True
    assert res_plateau["cpcv_all_paths_positive"] is True
    assert res_plateau["oos_sharpe_p05"] >= 0.40
    assert 0.0 <= res_plateau["variant_sharpe_spread"] <= 0.15
    assert res_plateau["plateau_flatness_note"] == "FLAT_ROBUST_PLATEAU_RANK_NOISE"

    # 独立复算原始 Bailey et al. (2017) CSCV/PBO 公式，严格证明原 pbo 一字未改
    sqrt_ppy = math.sqrt(252.0)
    splits = np.array_split(np.arange(t_len, dtype=np.int64), 8)
    bounds = [(int(idx[0]), int(idx[-1]) + 1) for idx in splits]
    ref_logits: list[float] = []
    for train_comb in itertools.combinations(range(8), 4):
        train_set = set(train_comb)
        tr_parts = []
        for b in train_comb:
            s_b, e_b = bounds[b]
            adj_s = s_b + (5 if (b - 1) >= 0 and (b - 1) not in train_set else 0)
            adj_e = e_b - (5 if (b + 1) < 8 and (b + 1) not in train_set else 0)
            tr_parts.append(plateau_mat[adj_s:adj_e])
        te_parts = [plateau_mat[bounds[b][0] : bounds[b][1]] for b in range(8) if b not in train_set]
        tr_m = np.concatenate(tr_parts, axis=0)
        te_m = np.concatenate(te_parts, axis=0)
        is_sr = (np.mean(tr_m, axis=0) / np.std(tr_m, axis=0, ddof=1)) * sqrt_ppy
        oos_sr = (np.mean(te_m, axis=0) / np.std(te_m, axis=0, ddof=1)) * sqrt_ppy
        n_star = int(np.argmax(is_sr))
        rank0 = float(rankdata(oos_sr, method="average")[n_star]) - 1.0
        omega = (rank0 + 0.5) / float(n_variants)
        ref_logits.append(math.log(omega / (1.0 - omega)))
    expected_pbo = round(float(np.mean(np.asarray(ref_logits) < 0.0)), 6)
    assert res_plateau["pbo"] == expected_pbo

    # 拉大极差（> 0.15）后 plateau_flatness_note 必须为 ""
    wide_mat = plateau_mat.copy()
    wide_mat[:, 0] = base_alpha + 0.0018
    res_wide = compute_cscv_pbo_and_cpcv(
        wide_mat,
        n_blocks=8,
        purge_bars=5,
        embargo_bars=5,
        periods_per_year=252.0,
    )
    assert res_wide["ok"] is True
    assert res_wide["variant_sharpe_spread"] > 0.15
    assert res_wide["plateau_flatness_note"] == ""

    # 纯随机零均值噪声池：存在负路径、高 PBO 且 plateau_flatness_note 为 ""
    noise_rng = np.random.default_rng(20260401)
    noise_mat = noise_rng.normal(0.0, 0.01, size=(640, 16))
    res_noise = compute_cscv_pbo_and_cpcv(
        noise_mat,
        n_blocks=8,
        purge_bars=5,
        embargo_bars=5,
        periods_per_year=252.0,
    )
    assert res_noise["ok"] is True
    assert res_noise["cpcv_all_paths_positive"] is False
    assert res_noise["plateau_flatness_note"] == ""
    assert res_noise["pbo"] > 0.45

    # 全路径正但 oos_sharpe_p05 < 0.40（弱正收益）时，plateau_flatness_note 仍必须为 ""
    weak_base = np.full(t_len, 0.00018, dtype=np.float64) + rng.normal(0.0, 0.0080, size=t_len)
    # 轻微抬升确保各块均值微弱为正但 p05 < 0.40
    weak_base = weak_base - np.mean(weak_base) + 0.00012
    weak_mat = np.column_stack([
        weak_base + rng.normal(0.0, 0.0001, size=t_len) for _ in range(n_variants)
    ])
    res_weak = compute_cscv_pbo_and_cpcv(
        weak_mat,
        n_blocks=8,
        purge_bars=5,
        embargo_bars=5,
        periods_per_year=252.0,
    )
    assert res_weak["ok"] is True
    assert res_weak["oos_sharpe_p05"] < 0.40
    assert res_weak["plateau_flatness_note"] == ""
