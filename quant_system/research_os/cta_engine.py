"""PrismQuant Research OS — 纯数学多资产 CTA 策略引擎（三级数学风险桥 + 截面×CTA联合 + BTC vs 非BTC实证对照）。

彻底落地工程师阿瑞 23,698 字逐字稿四大深层要点：
1. [24:43-25:15] 揭开 Strategy -> Simulation 之间的「专业与业余数学鸿沟」，显式拆成三级对照：
   - Tier 1 · Raw Strategy：业余裸信号等权满仓进出（无协方差去噪、无换手惩罚、无 HMM 风控）；
   - Tier 2 · + Math Risk Bridge：Ledoit-Wolf 协方差收缩去噪 + 换手惩罚二次规划 (QP 闭式求解) + HMM 条件波动率目标；
   - Tier 3 · + Hi-Fi Simulation：在 Tier 2 风险受控仓位上叠加 1-bar 延迟、费率、冲击滑点、资金费率与回撤熔断；
2. [26:39-27:10] 「截面选强弱 × 日内微观 CTA 精确定点择时」两级联合策略：截面挑候选池，订单流 OFI+动量做择时入场；
3. [15:48-17:20] 自动输出「BTC/主锚定单资产 vs 非BTC高弹性多资产池 vs 截面×CTA联合全池」三组实证对比；
4. 严格硬锁 80% 样本内研发区 vs 20% 样本外盲测区（OOS）。
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.research_os.cross_sectional import _align_universe_panel, compute_cs_momentum_factors
from quant_system.research_os.hmm_regime import _bars_per_year, decompose_strategy_by_regime, fit_hmm_regimes
from quant_system.research_os.two_stage_sim import _deflated_sharpe_ratio, compute_calibrated_sharpe


def _segment_metrics(
    rets: np.ndarray,
    turnover_arr: np.ndarray,
    interval: str,
    n_trials: int = 12,
    *,
    market: str = "crypto",
    timestamps: np.ndarray | Sequence[int] | None = None,
) -> dict[str, Any]:
    r = np.nan_to_num(rets, nan=0.0, posinf=0.0, neginf=0.0)
    n = r.size
    if n == 0:
        return {
            "total_return_pct": 0.0,
            "sharpe": 0.0,
            "raw_bar_sharpe": 0.0,
            "sample_days": 0.0,
            "short_window_warning": True,
            "max_drawdown_pct": 0.0,
            "win_rate_pct": 0.0,
            "turnover": 0.0,
            "dsr_prob": 0.0,
        }
    eq = np.cumprod(1.0 + np.clip(r, -0.9, 5.0))
    tot = float((eq[-1] - 1.0) * 100.0)
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    dd = (eq / np.maximum(peak, 1e-12)) - 1.0
    mdd = float(abs(np.min(dd)) * 100.0)
    sharpe, raw_bar_sr, sample_days, short_warn = compute_calibrated_sharpe(
        r, interval, market=market, timestamps=timestamps
    )
    nz = r[np.abs(r) > 1e-10]
    win = float(np.mean(nz > 0) * 100.0) if nz.size else 0.0
    return {
        "total_return_pct": round(tot, 2),
        "sharpe": round(sharpe, 2),
        "raw_bar_sharpe": round(raw_bar_sr, 2),
        "sample_days": sample_days,
        "short_window_warning": short_warn,
        "max_drawdown_pct": round(mdd, 2),
        "win_rate_pct": round(win, 1),
        "turnover": round(float(np.sum(turnover_arr)), 2),
        # 日频校准夏普的独立观测数≈样本天数；旧实现乘 4 虚增样本量，DSR 置信度被系统性高估。
        "dsr_prob": _deflated_sharpe_ratio(sharpe, max(1, int(round(sample_days))), n_trials=n_trials),
    }


def _estimate_lw_cov(ret_window: np.ndarray, n: int, shrinkage: float = 0.35) -> np.ndarray:
    """Ledoit-Wolf 收缩协方差矩阵（每 bar 尺度），供 QP 优化与全协方差组合目标波动率共享。"""
    if ret_window.shape[0] >= 12 and n > 0:
        cov_raw = np.cov(ret_window, rowvar=False)
        if cov_raw.ndim == 0:
            cov_raw = np.array([[float(cov_raw)]], dtype=np.float64)
        cov_raw = np.nan_to_num(cov_raw, nan=0.0, posinf=0.0, neginf=0.0)
        diag_cov = np.diag(np.maximum(np.diag(cov_raw), 1e-8))
        return (1.0 - shrinkage) * cov_raw + shrinkage * diag_cov
    return np.eye(n, dtype=np.float64) * 1e-4


def _interval_seconds(interval: str) -> int:
    iv = str(interval or "1h").strip().lower()
    return {
        "5m": 300,
        "15m": 900,
        "30m": 1800,
        "1h": 3600,
        "2h": 7200,
        "4h": 14400,
        "1d": 86400,
    }.get(iv, 3600)


def _compute_multi_horizon_trend(
    close: np.ndarray,
    rv: np.ndarray,
    interval: str,
) -> tuple[np.ndarray, np.ndarray]:
    """严格因果多周期趋势合成（1h 快趋势 + 4h 主波段 + 1d 宏观牛熊滤网，零前视）。

    返回:
    - mtf_score: (T, N) 归一化多周期共识趋势分 [-1, 1]
    - mtf_macro_dir: (T, N) 由 4h+1d 慢周期决定的主方向滤网 {-1.0, +1.0}
    """
    T, N = close.shape
    if T < 4 or N == 0:
        return np.zeros((T, N), dtype=np.float64), np.ones((T, N), dtype=np.float64)

    sec = _interval_seconds(interval)
    s4h = max(1, int(round(14400.0 / max(60, sec))))
    s1d = max(1, int(round(86400.0 / max(60, sec))))

    def _ema_causal(mat: np.ndarray, span: int) -> np.ndarray:
        a = 2.0 / (max(2, int(span)) + 1.0)
        out = np.copy(mat)
        for ti in range(1, T):
            out[ti] = a * mat[ti] + (1.0 - a) * out[ti - 1]
        return out

    # 1) 快周期（1h 尺度）：8 vs 24 EMA
    s_fast_short = max(4, min(24, int(round(8.0 * max(1.0, 3600.0 / max(300, sec))))))
    s_fast_long = max(s_fast_short * 2, min(72, s_fast_short * 3))
    ema_f1 = _ema_causal(close, s_fast_short)
    ema_f2 = _ema_causal(close, s_fast_long)
    fast_sig = np.tanh((ema_f1 - ema_f2) / np.maximum(close * rv * math.sqrt(float(s_fast_long)), 1e-9))

    # 2) 中周期（4h 主波段尺度）：6*4h vs 18*4h
    s_med_short = max(8, min(96, 6 * s4h))
    s_med_long = max(s_med_short * 2, min(240, 18 * s4h))
    ema_m1 = _ema_causal(close, s_med_short)
    ema_m2 = _ema_causal(close, s_med_long)
    med_sig = np.tanh((ema_m1 - ema_m2) / np.maximum(close * rv * math.sqrt(float(s_med_long)), 1e-9))

    # 3) 慢周期（1d 大趋势底色滤网）：5*1d vs 20*1d（在较短面板下自适应防冷启动全平）
    max_slow = max(24, min(480, T // 2))
    s_slow_short = max(12, min(max_slow // 2, 5 * s1d))
    s_slow_long = max(s_slow_short * 2, min(max_slow, 20 * s1d))
    ema_s1 = _ema_causal(close, s_slow_short)
    ema_s2 = _ema_causal(close, s_slow_long)
    slow_sig = np.tanh((ema_s1 - ema_s2) / np.maximum(close * rv * math.sqrt(float(s_slow_long)), 1e-9))

    mtf_score = np.clip(0.25 * fast_sig + 0.45 * med_sig + 0.30 * slow_sig, -1.0, 1.0)
    macro_blend = 0.55 * med_sig + 0.45 * slow_sig
    mtf_macro_dir = np.where(macro_blend >= 0.0, 1.0, -1.0)
    return mtf_score, mtf_macro_dir


def _precompute_alphax_tactical_overlays(
    close: np.ndarray,
    rv: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """向量化预计算严格因果的 Alpha-X v2 微结构战术增益矩阵与 Maker 限价标记矩阵。

    与实盘 pure_math_cta_crypto.evaluate_alpha_x_microstructure_overlay 保持 100% 同源：
    - 15m Kaufman 趋势效率比 (KER) 高且布林挤压共振 -> 战术增益 ×1.12
    - 20 根价格 Z-Score 过度拉伸 (|Z| >= 2.15) -> 降温 ×0.72 并标记 Maker 深限价接针
    - 锯齿低效震荡 (KER < 0.22) -> 降噪 ×0.82
    """
    T, N = close.shape
    mult = np.ones((T, N), dtype=np.float64)
    maker_flag = np.zeros((T, N), dtype=bool)
    if T < 24 or N == 0:
        return mult, maker_flag

    # 1) 向量化 Kaufman 趋势效率比 KER (window = 16，与实盘 evaluate_alpha_x_microstructure_overlay 100% 对齐)
    win = 16
    net_chg = np.zeros((T, N), dtype=np.float64)
    net_chg[win:] = np.abs(close[win:] - close[:-win])
    abs_step = np.zeros((T, N), dtype=np.float64)
    abs_step[1:] = np.abs(close[1:] - close[:-1])
    csum = np.cumsum(abs_step, axis=0)
    path_len = np.zeros((T, N), dtype=np.float64)
    path_len[win:] = csum[win:] - csum[:-win]
    ker = np.divide(net_chg, np.maximum(path_len, 1e-12))

    # 2) 向量化 20 根价格滚动 Z-Score 与波动率挤压比
    zw = 20
    c_csum = np.cumsum(close, axis=0)
    c2_csum = np.cumsum(close * close, axis=0)
    mean20 = np.copy(close)
    std20 = np.maximum(close * rv, 1e-9)
    mean20[zw:] = (c_csum[zw:] - c_csum[:-zw]) / float(zw)
    var20 = np.maximum(0.0, (c2_csum[zw:] - c2_csum[:-zw]) / float(zw) - mean20[zw:] ** 2)
    std20[zw:] = np.maximum(np.sqrt(var20), close[zw:] * 1e-4)
    z20 = (close - mean20) / np.maximum(std20, 1e-9)

    # 挤压判定：短期波动 rv 低于其 20 根中枢的 0.85 且效率比抬升
    rv_csum = np.cumsum(rv, axis=0)
    rv_ma20 = np.copy(rv)
    rv_ma20[zw:] = (rv_csum[zw:] - rv_csum[:-zw]) / float(zw)
    squeeze_sync = (rv < rv_ma20 * 0.88) & (ker >= 0.42) & (np.abs(z20) < 1.8)
    overext = np.abs(z20) >= 2.15
    chop = (ker < 0.24) & (~overext)

    mult[squeeze_sync] = 1.12
    mult[chop] = 0.82
    mult[overext] = 0.72
    maker_flag[overext] = True
    mult[:zw] = 1.0
    maker_flag[:zw] = False
    return mult, maker_flag


def _solve_math_risk_bridge_weights(
    alpha_vec: np.ndarray,
    prev_w: np.ndarray,
    ret_window: np.ndarray,
    *,
    allow_short: bool = True,
    risk_aversion: float = 4.5,
    turnover_penalty: float = 0.85,
    shrinkage: float = 0.35,
    max_single_weight: float = 0.35,
) -> np.ndarray:
    """数学风险与仓位优化桥（Portfolio Construction & Risk Bridge）：

    求解带协方差去噪（Ledoit-Wolf 收缩）与 L2 换手惩罚的均值-方差闭式目标仓位：
        max_w  alpha^T w - 0.5 * lambda * w^T Sigma_shrunk w - 0.5 * gamma * ||w - w_prev||^2
    等价线性方程组：
        (lambda * Sigma_shrunk + gamma * I) w = alpha + gamma * w_prev
    """
    n = alpha_vec.size
    if n == 0:
        return np.zeros(0, dtype=np.float64)

    # 1) 滚动收益率协方差矩阵 + Ledoit-Wolf 对角收缩去噪（防相关性飙升与病态求逆）
    cov_shrunk = _estimate_lw_cov(ret_window, n, shrinkage=shrinkage)

    # 将协方差缩放到与标准化 Alpha 同量纲
    avg_var = max(float(np.mean(np.diag(cov_shrunk))), 1e-6)
    sigma_norm = cov_shrunk / avg_var

    # 2) 求解闭式二次规划最优权重
    A_mat = float(risk_aversion) * sigma_norm + float(turnover_penalty) * np.eye(n, dtype=np.float64)
    rhs = alpha_vec + float(turnover_penalty) * prev_w
    try:
        w = np.linalg.solve(A_mat, rhs)
    except np.linalg.LinAlgError:
        w = alpha_vec / max(risk_aversion + turnover_penalty, 1.0)

    if not allow_short:
        w = np.maximum(0.0, w)

    # 3) 单标的仓位硬上限 & 总杠杆归一化 <= 1.0
    w = np.clip(w, -max_single_weight, max_single_weight)
    gross = float(np.sum(np.abs(w)))
    if gross > 1.0:
        w /= gross
    return w


def _run_subset_cta_eval(
    sub_indices: Sequence[int],
    bar_ret: np.ndarray,
    composite: np.ndarray,
    ofi_mat: np.ndarray,
    rv: np.ndarray,
    regimes: Sequence[str],
    *,
    oos_split: int,
    interval: str,
    market: str,
    allow_short: bool,
    rebal_step: int,
    high_vol_scale: float,
    fee_rate: float,
    slip_rate: float,
    fund_per_bar: float,
    timestamps: np.ndarray | Sequence[int] | None = None,
    max_gross_leverage: float = 1.0,
) -> dict[str, Any]:
    """在给定资产子集（如 BTC 单跑 vs 非 BTC 多资产）上运行同一套纯数学 CTA 规则用于公平对照。"""
    T = bar_ret.shape[0]
    idx = list(sub_indices)
    if not idx:
        return {"ok": False}
    m = len(idx)
    cur_w = np.zeros(m, dtype=np.float64)
    rets = np.zeros(T, dtype=np.float64)
    turns = np.zeros(T, dtype=np.float64)
    bpy = _bars_per_year(interval)

    for t in range(26, T):
        gross = float(np.sum(cur_w * bar_ret[t, idx]))
        hold_c = float(np.sum(np.abs(cur_w))) * fund_per_bar if market == "crypto" else float(np.sum(np.maximum(0.0, -cur_w))) * fund_per_bar
        th = 0.0
        if (t - 26) % rebal_step == 0:
            sc = composite[t - 2, idx]
            ofi_now = ofi_mat[t - 2, idx]
            reg = regimes[t - 2]
            # 微观结构 CTA 择时确认：要求信号强度过门槛且订单流未剧烈反向
            thr = 0.35 if reg == "range" else 0.22
            raw_a = np.where((sc > thr) & (ofi_now > -0.15), sc, np.where((sc < -thr) & (ofi_now < 0.15) & allow_short, sc, 0.0))
            ret_win = bar_ret[max(0, t - 60) : t - 1, idx]
            tgt = _solve_math_risk_bridge_weights(
                raw_a,
                cur_w,
                ret_win,
                allow_short=allow_short,
                max_single_weight=1.0 if m == 1 else 0.40,
            )
            cov_lw = _estimate_lw_cov(ret_win, m, shrinkage=0.35)
            port_var = float(tgt @ cov_lw @ tgt)
            port_rv = math.sqrt(max(port_var, 1e-10) * bpy)
            vol_sc = min(float(max_gross_leverage), max(0.30, 0.25 / max(port_rv, 0.06)))
            reg_sc = float(high_vol_scale) if reg == "high_vol" else (0.72 if reg == "range" else 1.0)
            tgt *= vol_sc * reg_sc
            th = float(np.sum(np.abs(tgt - cur_w)))
            cur_w = tgt
        cost = hold_c + th * (fee_rate + slip_rate)
        rets[t] = gross - cost
        turns[t] = th

    ts_full = timestamps[26:] if timestamps is not None else None
    ts_is = timestamps[26:oos_split] if timestamps is not None else None
    ts_oos = timestamps[oos_split:] if timestamps is not None else None
    return {
        "ok": True,
        "asset_count": m,
        "full": _segment_metrics(rets[26:], turns[26:], interval, market=market, timestamps=ts_full),
        "in_sample_80": _segment_metrics(rets[26:oos_split], turns[26:oos_split], interval, market=market, timestamps=ts_is),
        "oos_20": _segment_metrics(rets[oos_split:], turns[oos_split:], interval, market=market, timestamps=ts_oos),
        "equity": np.cumprod(1.0 + np.clip(rets, -0.9, 5.0)),
    }


def run_pure_math_cta_pipeline(
    panel_by_sym: Mapping[str, Sequence[dict[str, Any]]],
    *,
    market: str = "crypto",
    interval: str = "15m",
    top_k: int = 3,
    allow_short: bool = True,
    w_csmom: float = 0.35,
    w_tsmom: float = 0.35,
    w_orderflow: float = 0.20,
    w_oi_fr: float = 0.10,
    rebalance_bars: int = 6,
    no_trade_band: float = 0.0,
    mtf_trend_filter: bool = False,
    target_vol_ann: float = 0.30,
    high_vol_scale: float = 0.35,
    max_gross_leverage: float | None = None,
    enable_alphax_tactical: bool = True,
    enable_pyramiding: bool = True,
    taker_fee_bps: float = 5.0,
    slippage_bps: float = 3.0,
    funding_annual_bps: float = 900.0,
    max_dd_halt_pct: float = 15.0,
    oos_ratio: float = 0.20,
    fast_mode: bool = False,
) -> dict[str, Any]:
    """运行纯数学多资产 CTA（含三级数学风险桥对比 + 截面选强×微观CTA择时联合 + BTC vs 非BTC对照组 + 80/20盲测）。"""
    panel = _align_universe_panel(panel_by_sym)
    if not panel.get("ok"):
        return panel

    T = panel["T"]
    N = panel["N"]
    ts = panel["ts"]
    syms = panel["symbols"]
    close = panel["tensors"]["close"]
    rv = np.maximum(np.nan_to_num(panel["tensors"]["rv_14"], nan=0.003), 0.0008)
    ofi_mat = np.nan_to_num(panel["tensors"]["orderflow_imbalance"], nan=0.0)
    fr_bps_mat = np.nan_to_num(panel["tensors"]["funding_pressure"], nan=0.0)
    oi_z_mat = np.nan_to_num(panel["tensors"]["oi_change_z"], nan=0.0)
    deriv_nonzero_ratio = float(np.mean((np.abs(fr_bps_mat) > 1e-6) | (np.abs(oi_z_mat) > 1e-6)))
    fr_nonzero_ratio = float(np.mean(np.abs(fr_bps_mat) > 1e-6))
    derivatives_active = bool(deriv_nonzero_ratio >= 0.05)
    bpy = _bars_per_year(interval)
    bar_sec = _interval_seconds(interval)

    if T < 140:
        return {"ok": False, "error": f"纯数学 CTA 策略回测至少需要 140 根对齐 K 线，当前仅 {T} 根"}

    oos_split = int(T * (1.0 - max(0.10, min(0.35, float(oos_ratio)))))
    factors = compute_cs_momentum_factors(panel)

    # 归一化四因子纯数学合成信号
    w_sum = max(1e-6, abs(w_csmom) + abs(w_tsmom) + abs(w_orderflow) + abs(w_oi_fr))
    cs_part = np.nan_to_num(factors["csmom_vol_adj"], nan=0.0)
    ts_part = np.nan_to_num(factors["tsmom_multi"], nan=0.0)
    of_part = np.nan_to_num(factors["orderflow_momentum"], nan=0.0)
    oi_part = np.nan_to_num(factors["oi_funding_momentum"], nan=0.0)
    composite = (
        (w_csmom / w_sum) * cs_part
        + (w_tsmom / w_sum) * ts_part
        + (w_orderflow / w_sum) * of_part
        + (w_oi_fr / w_sum) * oi_part
    )
    composite[:25] = 0.0

    anchor_sym = "BTCUSDT" if "BTCUSDT" in syms else ("SPY" if "SPY" in syms else syms[0])
    anchor_idx = syms.index(anchor_sym)
    # 严格零前视因果 HMM：只在 80% 样本内拟合参数，对全段与 20% 盲测区执行纯前向滤波 P(S_t | X_{1:t})
    hmm_res = fit_hmm_regimes(
        panel["aligned_bars"][anchor_sym],
        interval=interval,
        train_end=oos_split,
        causal_only=True,
    )
    regimes = hmm_res.get("regimes") or ["range"] * T

    bar_ret = np.zeros((T, N), dtype=np.float64)
    bar_ret[1:] = (close[1:] - close[:-1]) / np.maximum(close[:-1], 1e-12)
    eff_max_lev = (
        float(max_gross_leverage)
        if max_gross_leverage is not None
        else (1.80 if str(market).lower() == "crypto" else 1.00)
    )
    ax_mult, ax_maker = (
        _precompute_alphax_tactical_overlays(close, rv)
        if enable_alphax_tactical
        else (np.ones((T, N), dtype=np.float64), np.zeros((T, N), dtype=bool))
    )
    ax_stops_triggered = 0

    k_slots = max(1, min(N // 2 if allow_short else N, int(top_k)))
    rebal_step = max(1, min(48, int(rebalance_bars)))
    band_thr = max(0.0, min(0.25, float(no_trade_band)))
    use_mtf = bool(mtf_trend_filter)

    # 严格因果多周期趋势合成（1h 快 + 4h 主波段 + 1d 宏观牛熊滤网）
    mtf_score = np.zeros((T, N), dtype=np.float64)
    mtf_dir = np.ones((T, N), dtype=np.float64)
    if use_mtf:
        mtf_score, mtf_dir = _compute_multi_horizon_trend(close, rv, interval)
    band_skipped_trades = 0
    funding_crowding_damped = 0
    pyramiding_adds = 0

    # =========================================================================
    # 三级递进对照：
    # Tier 1: Raw Strategy (业余裸信号等权满仓，无风险桥、无滑点)
    # Tier 2: + Math Risk Bridge (协方差去噪 + 换手惩罚 QP + HMM 风险预算，理想零滑点)
    # Tier 3: + Hi-Fi Simulation (Tier 2 仓位 + 1-bar 延迟 + 双边费率 + 冲击滑点 + 资金费率 + 熔断)
    # =========================================================================
    ret_raw = np.zeros(T, dtype=np.float64)
    turn_raw = np.zeros(T, dtype=np.float64)
    ret_bridge = np.zeros(T, dtype=np.float64)
    turn_bridge = np.zeros(T, dtype=np.float64)
    ret_hifi = np.zeros(T, dtype=np.float64)
    turn_hifi = np.zeros(T, dtype=np.float64)

    cur_w_raw = np.zeros(N, dtype=np.float64)
    cur_w_bridge = np.zeros(N, dtype=np.float64)
    cur_w_hifi = np.zeros(N, dtype=np.float64)

    cost_fee_total = 0.0
    cost_slip_total = 0.0
    cost_fund_total = 0.0
    halt_bars = 0
    eq_h = 1.0
    peak_h = 1.0
    halted = False

    fee_rate = float(taker_fee_bps) * 1e-4
    slip_rate = float(slippage_bps) * 1e-4
    fund_per_bar = (float(funding_annual_bps) * 1e-4) / max(bpy, 1.0)
    if market == "tradfi":
        fund_per_bar *= 0.3

    entry_pnl_acc = np.zeros(N, dtype=np.float64)
    peak_pnl_acc = np.zeros(N, dtype=np.float64)
    pyramided_flags = np.zeros(N, dtype=bool)

    for t in range(26, T):
        # 1) 结算上期持仓在当前 bar t 的损益（严格用期初权重 prev_w_hifi 结算，杜绝止损清零抹亏或同根加仓前视）
        g_raw = float(np.sum(cur_w_raw * bar_ret[t]))
        g_brg = float(np.sum(cur_w_bridge * bar_ret[t]))
        prev_w_hifi = cur_w_hifi.copy()
        hifi_bar_ret_vec = bar_ret[t].copy()
        stop_turnover = 0.0
        if enable_alphax_tactical:
            for j in range(N):
                wj = prev_w_hifi[j]
                if abs(wj) < 1e-6:
                    entry_pnl_acc[j] = 0.0
                    peak_pnl_acc[j] = 0.0
                    pyramided_flags[j] = False
                    continue
                dir_sign = 1.0 if wj > 0.0 else -1.0
                atr_stop = max(0.012, min(0.065, float(rv[t - 1, j]) * 2.4))
                signed_r = dir_sign * float(hifi_bar_ret_vec[j])
                # 单根剧烈逆行击穿 ATR 硬止损：本根 bar 必须真实吃满至 -atr_stop 的止损亏，并平仓离场
                if entry_pnl_acc[j] + signed_r <= -atr_stop:
                    capped = max(signed_r, -atr_stop - entry_pnl_acc[j])
                    hifi_bar_ret_vec[j] = dir_sign * capped
                    stop_turnover += abs(wj)
                    cur_w_hifi[j] = 0.0
                    entry_pnl_acc[j] = 0.0
                    peak_pnl_acc[j] = 0.0
                    pyramided_flags[j] = False
                    ax_stops_triggered += 1
                    continue
                entry_pnl_acc[j] += signed_r
                if entry_pnl_acc[j] > peak_pnl_acc[j]:
                    peak_pnl_acc[j] = entry_pnl_acc[j]
                # 赢家顺势安全加仓（反山顶追高版）：仅在非过伸/非震荡健康趋势段(ax_mult>=1.0)且浮盈 >= +1.80R 后温和加仓 +25%，下根生效
                if (
                    enable_pyramiding
                    and (not pyramided_flags[j])
                    and entry_pnl_acc[j] >= atr_stop * 1.80
                    and float(ax_mult[t - 1, j]) >= 1.0
                ):
                    add_w = abs(wj) * 0.25
                    cur_gross = float(np.sum(np.abs(cur_w_hifi)))
                    if cur_gross + add_w <= eff_max_lev and abs(wj) + add_w <= 0.55:
                        cur_w_hifi[j] = wj + dir_sign * add_w
                        stop_turnover += add_w * 0.45  # Maker 限价加仓折算摩擦
                        pyramided_flags[j] = True
                        pyramiding_adds += 1
                # 盈利达到 1.65R 后回撤超过 0.9R 触发移动止盈离场（本根按实际 bar_ret 结算，下根清仓）
                if peak_pnl_acc[j] >= atr_stop * 1.65 and entry_pnl_acc[j] <= peak_pnl_acc[j] - atr_stop * 0.9:
                    stop_turnover += abs(cur_w_hifi[j])
                    cur_w_hifi[j] = 0.0
                    entry_pnl_acc[j] = 0.0
                    peak_pnl_acc[j] = 0.0
                    pyramided_flags[j] = False
                    ax_stops_triggered += 1
        g_hifi = float(np.sum(prev_w_hifi * hifi_bar_ret_vec))
        if market == "crypto" and fr_nonzero_ratio >= 0.05:
            # 真实方向性资金费率结算（正费率：多头付、空头收 Carry；按 bar_sec / 8h 精确分摊）
            fr_dec_vec = fr_bps_mat[t - 1] * 1e-4
            hold_c = float(np.sum(prev_w_hifi * fr_dec_vec)) * (float(bar_sec) / 28800.0)
        else:
            hold_c = float(np.sum(np.abs(prev_w_hifi))) * fund_per_bar if market == "crypto" else float(np.sum(np.maximum(0.0, -prev_w_hifi))) * fund_per_bar
        cost_fund_total += hold_c

        t_raw = 0.0
        t_brg = 0.0
        t_hifi = stop_turnover
        maker_disc_ratio = 1.0

        if (t - 26) % rebal_step == 0:
            # --- Tier 1: 业余裸信号等权满仓（无协方差、无换手惩罚、无 HMM） ---
            sc_1 = composite[t - 1]
            ord_1 = np.argsort(sc_1)
            tgt_1 = np.zeros(N, dtype=np.float64)
            longs_1 = [j for j in ord_1[-k_slots:] if sc_1[j] > 0.20]
            shorts_1 = [j for j in ord_1[:k_slots] if allow_short and sc_1[j] < -0.20]
            if longs_1:
                tgt_1[longs_1] = (0.55 if shorts_1 else 1.0) / len(longs_1)
            if shorts_1:
                tgt_1[shorts_1] = -(0.45 if longs_1 else 1.0) / len(shorts_1)
            t_raw = float(np.sum(np.abs(tgt_1 - cur_w_raw)))
            cur_w_raw = tgt_1

            # --- Tier 2 & 3 共享：L1 截面选池 × L2 微观订单流 CTA 择时 + 数学风险桥 QP ---
            # Tier 2 用 t-1（理想无延迟），Tier 3 用 t-2（严格 1-bar 延迟）
            for is_hifi in (False, True):
                lag = 2 if is_hifi else 1
                sc_l = composite[t - lag]
                ofi_l = ofi_mat[t - lag]
                reg_l = regimes[t - lag]
                prev_vec = cur_w_hifi if is_hifi else cur_w_bridge

                # L1 截面选强弱候选池
                ord_l = np.argsort(sc_l)
                cand_long = set(ord_l[-max(k_slots + 1, 2):])
                cand_short = set(ord_l[:max(k_slots + 1, 2)]) if allow_short else set()

                # L2 微观结构 CTA 择时 + 多周期(1h/4h/1d)共识 + 正交资金费率拥挤度 & OI 增仓确认
                thr = 0.35 if reg_l == "range" else 0.20
                alpha_eff = np.zeros(N, dtype=np.float64)
                fr_l = fr_bps_mat[t - lag]
                oi_l = oi_z_mat[t - lag]
                for j in range(N):
                    if j in cand_long and sc_l[j] > thr and ofi_l[j] > -0.18:
                        raw_a = sc_l[j] * (1.0 + 0.25 * max(0.0, ofi_l[j]))
                        if use_mtf:
                            if mtf_dir[t - lag, j] < 0:
                                raw_a *= 0.75
                            else:
                                raw_a *= 1.0 + 0.18 * max(0.0, float(mtf_score[t - lag, j]))
                        if derivatives_active:
                            if fr_l[j] >= 5.0:
                                raw_a *= 0.55  # 多头极度拥挤防接盘
                                if is_hifi:
                                    funding_crowding_damped += 1
                            elif fr_l[j] <= -2.0:
                                raw_a *= 1.12  # 空头拥挤正 Carry 顺风
                            if oi_l[j] > 0.6:
                                raw_a *= 1.10  # 真金白银增仓确认
                            elif oi_l[j] < -1.0:
                                raw_a *= 0.85  # 缩仓反抽降温
                        alpha_eff[j] = raw_a
                    elif j in cand_short and sc_l[j] < -thr and ofi_l[j] < 0.18:
                        raw_a = sc_l[j] * (1.0 + 0.25 * max(0.0, -ofi_l[j]))
                        if use_mtf:
                            if mtf_dir[t - lag, j] > 0:
                                raw_a *= 0.75
                            else:
                                raw_a *= 1.0 + 0.18 * max(0.0, float(-mtf_score[t - lag, j]))
                        if derivatives_active:
                            if fr_l[j] <= -5.0:
                                raw_a *= 0.55  # 空头极度拥挤防轧空
                                if is_hifi:
                                    funding_crowding_damped += 1
                            elif fr_l[j] >= 2.0:
                                raw_a *= 1.12  # 多头拥挤正 Carry 顺风做空
                            if oi_l[j] > 0.6:
                                raw_a *= 1.10  # 增仓顺势下杀确认
                            elif oi_l[j] < -1.0:
                                raw_a *= 0.85  # 缩仓多头平仓防急反抽
                        alpha_eff[j] = raw_a

                # 专业数学风险桥：Ledoit-Wolf 协方差收缩去噪 + 换手惩罚二次规划
                ret_win = bar_ret[max(0, t - 60) : t - lag + 1]
                tgt_q = _solve_math_risk_bridge_weights(
                    alpha_eff,
                    prev_vec,
                    ret_win,
                    allow_short=allow_short,
                    risk_aversion=4.5,
                    turnover_penalty=0.90,
                    shrinkage=0.35,
                    max_single_weight=0.35,
                )

                # Alpha-X v2 微结构战术权重叠加（与实盘 pure_math_cta_crypto.py 同源，不改变方向）
                if enable_alphax_tactical:
                    tac_w = tgt_q * ax_mult[t - lag]
                    g_orig = float(np.sum(np.abs(tgt_q)))
                    g_new = float(np.sum(np.abs(tac_w)))
                    if g_orig > 1e-6 and g_new > 1e-6:
                        tgt_q = tac_w * (g_orig / g_new)

                # 全协方差组合目标波动率自适应杠杆（sqrt(w^T Sigma_LW w * bpy)）+ HMM 高波降杠杆 + 回撤平滑缩仓
                cov_lw = _estimate_lw_cov(ret_win, N, shrinkage=0.35)
                port_var = float(tgt_q @ cov_lw @ tgt_q)
                port_rv = math.sqrt(max(port_var, 1e-10) * bpy)
                vol_sc = min(eff_max_lev, max(0.30, float(target_vol_ann) / max(port_rv, 0.06)))
                reg_sc = float(high_vol_scale) if reg_l == "high_vol" else (0.70 if reg_l == "range" else 1.0)
                dd_now_sc = (1.0 - eq_h / max(peak_h, 1e-12)) * 100.0 if is_hifi else 0.0
                dd_sc = max(0.35, 1.0 - max(0.0, dd_now_sc - 6.0) / 14.0) if is_hifi else 1.0
                tgt_q *= vol_sc * reg_sc * dd_sc

                # 换手死区缓冲区（No-Trade Band）：单标的权重变动低于阈值时维持原仓，削减碎片交易磨损
                if band_thr > 0.0:
                    for j in range(N):
                        if abs(tgt_q[j] - prev_vec[j]) < band_thr:
                            tgt_q[j] = prev_vec[j]
                            if is_hifi:
                                band_skipped_trades += 1

                if is_hifi:
                    dd_now = (1.0 - eq_h / max(peak_h, 1e-12)) * 100.0
                    if dd_now >= float(max_dd_halt_pct):
                        halted = True
                    elif halted and dd_now < float(max_dd_halt_pct) * 0.55:
                        halted = False
                    if halted:
                        tgt_q[:] = 0.0
                        halt_bars += 1
                    dw = np.abs(tgt_q - cur_w_hifi)
                    rebal_turn = float(np.sum(dw))
                    if enable_alphax_tactical and rebal_turn > 1e-9:
                        maker_share = float(np.sum(dw[ax_maker[t - lag]])) / rebal_turn
                        maker_disc_ratio = 1.0 - 0.55 * maker_share
                    # 方向翻转或新开仓时重置该标的累计入场盈亏与加仓标记
                    for j in range(N):
                        if np.sign(tgt_q[j]) != np.sign(cur_w_hifi[j]):
                            entry_pnl_acc[j] = 0.0
                            peak_pnl_acc[j] = 0.0
                            pyramided_flags[j] = False
                    t_hifi += rebal_turn
                    cur_w_hifi = tgt_q
                else:
                    t_brg = float(np.sum(np.abs(tgt_q - cur_w_bridge)))
                    cur_w_bridge = tgt_q

        fee_raw = t_raw * (fee_rate * 0.35)
        fee_brg = t_brg * (fee_rate * 0.35)
        fee_h = t_hifi * (fee_rate * maker_disc_ratio)
        avg_rv_bps = float(np.mean(rv[t - 1])) * 1e4
        slip_h = t_hifi * (slip_rate + max(0.0, avg_rv_bps - 25.0) * 0.08 * 1e-4)
        cost_fee_total += fee_h
        cost_slip_total += slip_h

        ret_raw[t] = g_raw - fee_raw
        ret_bridge[t] = g_brg - fee_brg
        ret_hifi[t] = g_hifi - hold_c - fee_h - slip_h
        turn_raw[t] = t_raw
        turn_bridge[t] = t_brg
        turn_hifi[t] = t_hifi

        eq_h *= max(0.05, 1.0 + ret_hifi[t])
        if eq_h > peak_h:
            peak_h = eq_h

    # 全段 & 80/20 评估（统一使用日频重采样 + Lo(2002) 自相关修正夏普）
    ts_full = ts[26:]
    ts_is = ts[26:oos_split]
    ts_oos = ts[oos_split:]
    m_raw_full = _segment_metrics(ret_raw[26:], turn_raw[26:], interval, market=market, timestamps=ts_full)
    m_raw_oos = _segment_metrics(ret_raw[oos_split:], turn_raw[oos_split:], interval, market=market, timestamps=ts_oos)
    m_brg_full = _segment_metrics(ret_bridge[26:], turn_bridge[26:], interval, market=market, timestamps=ts_full)
    m_brg_oos = _segment_metrics(ret_bridge[oos_split:], turn_bridge[oos_split:], interval, market=market, timestamps=ts_oos)
    m_hifi_full = _segment_metrics(ret_hifi[26:], turn_hifi[26:], interval, market=market, timestamps=ts_full)
    m_hifi_is = _segment_metrics(ret_hifi[26:oos_split], turn_hifi[26:oos_split], interval, market=market, timestamps=ts_is)
    m_hifi_oos = _segment_metrics(ret_hifi[oos_split:], turn_hifi[oos_split:], interval, market=market, timestamps=ts_oos)

    # 4 折滚动前进验证（Walk-Forward 多折盲测切片，避免只看最后单一 20% 切分的运气波动）
    wf_folds: list[dict[str, Any]] = []
    n_wf = 4
    # Walk-Forward 必须只用样本外切片：OOS 段不足 4 窗×16 根时退回全样本滚动回放并显式标注。
    oos_wf_bars = int(T - oos_split)
    oos_region_sufficient = bool(oos_wf_bars >= n_wf * 16)
    wf_start = int(oos_split) if oos_region_sufficient else max(40, int(T * 0.35))
    wf_span = max(1, (T - wf_start) // n_wf)
    for fi in range(n_wf):
        s0 = wf_start + fi * wf_span
        s1 = T if fi == n_wf - 1 else min(T, s0 + wf_span)
        if s1 - s0 < 16:
            continue
        fm = _segment_metrics(ret_hifi[s0:s1], turn_hifi[s0:s1], interval, market=market, timestamps=ts[s0:s1])
        wf_folds.append({
            "fold": fi + 1,
            "bars": int(s1 - s0),
            "sample_days": fm["sample_days"],
            "return_pct": fm["total_return_pct"],
            "sharpe": fm["sharpe"],
            "max_drawdown_pct": fm["max_drawdown_pct"],
            "turnover": fm["turnover"],
        })
    wf_pos = sum(1 for f in wf_folds if f["sharpe"] > 0)
    walk_forward = {
        "folds": wf_folds,
        "positive_folds": wf_pos,
        "total_folds": len(wf_folds),
        "mean_oos_sharpe": round(float(np.mean([f["sharpe"] for f in wf_folds])), 2) if wf_folds else 0.0,
        "median_oos_return_pct": round(float(np.median([f["return_pct"] for f in wf_folds])), 2) if wf_folds else 0.0,
        "sample_region": "oos_20" if oos_region_sufficient else "full_range_fallback",
        "note_cn": (
            "仅使用 80/20 盲测切分后的最近 20% 样本外区间做 4 窗滚动前向验证"
            if oos_region_sufficient
            else f"样本外仅 {oos_wf_bars} 根（< {n_wf * 16} 根），退回全样本滚动回放，非严格 Walk-Forward，仅作参考"
        ),
        "wf_passed": bool(
            oos_region_sufficient and len(wf_folds) >= 3 and wf_pos >= max(2, len(wf_folds) - 1)
        ),
    }

    # BTC / 主锚定资产单跑 vs 非 BTC 多资产对照（实证阿瑞 [15:48-17:20] 洞见）
    non_anchor_indices = [j for j in range(N) if j != anchor_idx]
    if fast_mode:
        # 轻量模式：跳过两次子集回放（报告增强项），主回测指标完全不受影响
        btc_solo: dict[str, Any] = {"ok": False, "skipped": True}
        non_btc_multi: dict[str, Any] = {"ok": False, "skipped": True}
    else:
        btc_solo = _run_subset_cta_eval(
            [anchor_idx], bar_ret, composite, ofi_mat, rv, regimes,
            oos_split=oos_split, interval=interval, market=market,
            allow_short=allow_short, rebal_step=rebal_step, high_vol_scale=high_vol_scale,
            fee_rate=fee_rate, slip_rate=slip_rate, fund_per_bar=fund_per_bar,
            timestamps=ts, max_gross_leverage=eff_max_lev,
        )
        non_btc_multi = _run_subset_cta_eval(
            non_anchor_indices, bar_ret, composite, ofi_mat, rv, regimes,
            oos_split=oos_split, interval=interval, market=market,
            allow_short=allow_short, rebal_step=rebal_step, high_vol_scale=high_vol_scale,
            fee_rate=fee_rate, slip_rate=slip_rate, fund_per_bar=fund_per_bar,
            timestamps=ts, max_gross_leverage=eff_max_lev,
        )

    is_sr = m_hifi_is["sharpe"]
    oos_sr = m_hifi_oos["sharpe"]
    oos_retention_pct = round(max(-100.0, min(200.0, (oos_sr / is_sr) * 100.0)), 1) if is_sr > 0.3 else (100.0 if oos_sr >= is_sr else 0.0)
    # OOS 闸门必须先验样本量：15m 级 20% 切片若只有几天，夏普再高也只是噪声（校准夏普会顶到上限）。
    min_oos_days = 20.0
    oos_days = float(m_hifi_oos.get("sample_days") or 0.0)
    oos_sample_sufficient = bool(oos_days >= min_oos_days and not bool(m_hifi_oos.get("short_window_warning")))
    passed_oos_gate = bool(
        oos_sample_sufficient
        and oos_sr >= 0.5
        and float(m_hifi_oos["max_drawdown_pct"]) <= 18.0
        and float(m_hifi_full["dsr_prob"]) >= 0.55
    )

    eq_raw = np.cumprod(1.0 + np.clip(ret_raw, -0.9, 5.0))
    eq_brg = np.cumprod(1.0 + np.clip(ret_bridge, -0.9, 5.0))
    eq_hifi = np.cumprod(1.0 + np.clip(ret_hifi, -0.9, 5.0))
    stride = max(1, int(math.ceil((T - 26) / 280)))
    curves = []
    for i in range(26, T, stride):
        curves.append({
            "t": int(ts[i]),
            "is_oos": i >= oos_split,
            "fast_eq": round(float(eq_raw[i]), 5),
            "bridge_eq": round(float(eq_brg[i]), 5),
            "hifi_eq": round(float(eq_hifi[i]), 5),
            "regime": regimes[i],
        })

    latest_positions = []
    for j, sym in enumerate(syms):
        if abs(cur_w_hifi[j]) > 0.01:
            latest_positions.append({
                "symbol": sym,
                "side": "LONG" if cur_w_hifi[j] > 0 else "SHORT",
                "weight_pct": round(abs(float(cur_w_hifi[j])) * 100.0, 1),
                "composite_score": round(float(composite[-1, j]), 3),
            })
    latest_positions.sort(key=lambda x: x["weight_pct"], reverse=True)

    # 实时当期目标仓位（直接基于最新完整收盘 bar T-1 求解，不受历史 rebal_step 相位滞后或中途回撤熔断污染）
    sig_idx = T - 1
    sc_live = composite[sig_idx]
    ofi_live = ofi_mat[sig_idx]
    reg_live = regimes[sig_idx]
    fr_live = fr_bps_mat[sig_idx]
    oi_live = oi_z_mat[sig_idx]
    ord_live = np.argsort(sc_live)
    cand_long_live = set(ord_live[-max(k_slots + 1, 2):])
    cand_short_live = set(ord_live[:max(k_slots + 1, 2)]) if allow_short else set()
    thr_live = 0.35 if reg_live == "range" else 0.20
    alpha_live = np.zeros(N, dtype=np.float64)
    for j in range(N):
        if j in cand_long_live and sc_live[j] > thr_live and ofi_live[j] > -0.18:
            raw_a = sc_live[j] * (1.0 + 0.25 * max(0.0, ofi_live[j]))
            if use_mtf:
                if mtf_dir[sig_idx, j] < 0:
                    raw_a *= 0.75
                else:
                    raw_a *= 1.0 + 0.18 * max(0.0, float(mtf_score[sig_idx, j]))
            if derivatives_active:
                if fr_live[j] >= 5.0:
                    raw_a *= 0.55
                elif fr_live[j] <= -2.0:
                    raw_a *= 1.12
                if oi_live[j] > 0.6:
                    raw_a *= 1.10
                elif oi_live[j] < -1.0:
                    raw_a *= 0.85
            alpha_live[j] = raw_a
        elif j in cand_short_live and sc_live[j] < -thr_live and ofi_live[j] < 0.18:
            raw_a = sc_live[j] * (1.0 + 0.25 * max(0.0, -ofi_live[j]))
            if use_mtf:
                if mtf_dir[sig_idx, j] > 0:
                    raw_a *= 0.75
                else:
                    raw_a *= 1.0 + 0.18 * max(0.0, float(-mtf_score[sig_idx, j]))
            if derivatives_active:
                if fr_live[j] <= -5.0:
                    raw_a *= 0.55
                elif fr_live[j] >= 2.0:
                    raw_a *= 1.12
                if oi_live[j] > 0.6:
                    raw_a *= 1.10
                elif oi_live[j] < -1.0:
                    raw_a *= 0.85
            alpha_live[j] = raw_a

    ret_win_live = bar_ret[max(0, T - 60) : T]
    live_w = _solve_math_risk_bridge_weights(
        alpha_live,
        np.zeros(N, dtype=np.float64),
        ret_win_live,
        allow_short=allow_short,
        risk_aversion=4.5,
        turnover_penalty=0.0,
        shrinkage=0.35,
        max_single_weight=0.35,
    )
    if enable_alphax_tactical:
        tac_live = live_w * ax_mult[sig_idx]
        g_orig_l = float(np.sum(np.abs(live_w)))
        g_new_l = float(np.sum(np.abs(tac_live)))
        if g_orig_l > 1e-6 and g_new_l > 1e-6:
            live_w = tac_live * (g_orig_l / g_new_l)
    cov_lw_live = _estimate_lw_cov(ret_win_live, N, shrinkage=0.35)
    port_var_live = float(live_w @ cov_lw_live @ live_w)
    port_rv_live = math.sqrt(max(port_var_live, 1e-10) * bpy)
    vol_sc_live = min(eff_max_lev, max(0.30, float(target_vol_ann) / max(port_rv_live, 0.06)))
    reg_sc_live = float(high_vol_scale) if reg_live == "high_vol" else (0.70 if reg_live == "range" else 1.0)
    live_w *= vol_sc_live * reg_sc_live

    latest_live_positions = []
    for j, sym in enumerate(syms):
        if abs(live_w[j]) > 0.01:
            latest_live_positions.append({
                "symbol": sym,
                "side": "LONG" if live_w[j] > 0 else "SHORT",
                "weight_pct": round(abs(float(live_w[j])) * 100.0, 1),
                "composite_score": round(float(composite[sig_idx, j]), 3),
            })
    latest_live_positions.sort(key=lambda x: x["weight_pct"], reverse=True)

    return {
        "ok": True,
        "engine_version": "pure_math_cta_alphax_v2",
        "fast_mode": bool(fast_mode),
        "skipped": (["btc_vs_universe_benchmark"] if fast_mode else []),
        "causal_hmm": bool(hmm_res.get("causal_mode", True)),
        "full_cov_vol_targeting": True,
        "alphax_tactical_enabled": bool(enable_alphax_tactical),
        "alphax_stops_triggered": int(ax_stops_triggered),
        "multi_horizon_enabled": bool(use_mtf),
        "derivatives_active": bool(derivatives_active),
        "derivatives_coverage_pct": round(deriv_nonzero_ratio * 100.0, 1),
        "funding_crowding_damped_count": int(funding_crowding_damped),
        "pyramiding_enabled": bool(enable_alphax_tactical and enable_pyramiding),
        "pyramiding_adds_count": int(pyramiding_adds),
        "max_gross_leverage": round(eff_max_lev, 2),
        "walk_forward": walk_forward,
        "market": market,
        "interval": interval,
        "anchor_symbol": anchor_sym,
        "universe_size": N,
        "symbols": syms,
        "total_bars": T,
        "in_sample_bars": oos_split - 26,
        "oos_bars": T - oos_split,
        "oos_ratio": oos_ratio,
        "weights_config": {
            "csmom": round(w_csmom / w_sum, 3),
            "tsmom": round(w_tsmom / w_sum, 3),
            "orderflow": round(w_orderflow / w_sum, 3),
            "oi_funding": round(w_oi_fr / w_sum, 3),
        },
        "stage_a_fast": m_raw_full,
        "stage_b_hifi_full": m_hifi_full,
        "stage_b_in_sample_80": m_hifi_is,
        "stage_b_oos_20": m_hifi_oos,
        "three_tier_bridge": {
            "note_cn": "揭开 Strategy → Simulation 专业鸿沟：对比裸信号满仓 → 加入协方差收缩+换手惩罚QP+HMM风控桥 → 计入全套实盘延迟/滑点/费率仿真。",
            "tier1_raw_strategy": {"label_cn": "Tier 1 · 裸信号满仓 (业余)", "full": m_raw_full, "oos_20": m_raw_oos},
            "tier2_math_risk_bridge": {"label_cn": "Tier 2 · +数学风险桥 (协方差去噪+QP换手惩罚+HMM)", "full": m_brg_full, "oos_20": m_brg_oos},
            "tier3_hifi_simulation": {"label_cn": "Tier 3 · +实盘微结构仿真 (1-Bar延迟+冲击滑点+费率)", "full": m_hifi_full, "oos_20": m_hifi_oos},
            "dd_reduction_by_bridge_pct": round(m_raw_full["max_drawdown_pct"] - m_brg_full["max_drawdown_pct"], 2),
            "turnover_reduction_by_bridge_pct": round(
                ((m_raw_full["turnover"] - m_brg_full["turnover"]) / max(m_raw_full["turnover"], 1e-6)) * 100.0, 1
            ),
            "no_trade_band": round(band_thr, 4),
            "mtf_trend_filter": use_mtf,
            "band_skipped_trades": band_skipped_trades,
        },
        "btc_vs_universe_benchmark": {
            "anchor_symbol": anchor_sym,
            "skipped": bool(fast_mode),
            "note_cn": f"实证阿瑞洞见：同一套微观 CTA 规则分别跑在 {anchor_sym} 单资产 vs 非 {anchor_sym} 多资产池 vs 截面选强×微观CTA联合全池。",
            "rows": [
                {
                    "id": "anchor_solo",
                    "label_cn": f"{anchor_sym} 单资产 CTA（主观止损密集对照组）",
                    "assets": 1,
                    "full_ret_pct": btc_solo["full"]["total_return_pct"] if btc_solo.get("ok") else 0.0,
                    "oos_ret_pct": btc_solo["oos_20"]["total_return_pct"] if btc_solo.get("ok") else 0.0,
                    "oos_sharpe": btc_solo["oos_20"]["sharpe"] if btc_solo.get("ok") else 0.0,
                    "max_dd_pct": btc_solo["full"]["max_drawdown_pct"] if btc_solo.get("ok") else 0.0,
                },
                {
                    "id": "non_anchor_multi",
                    "label_cn": f"非 {anchor_sym} 高弹性多资产 CTA 池",
                    "assets": len(non_anchor_indices),
                    "full_ret_pct": non_btc_multi["full"]["total_return_pct"] if non_btc_multi.get("ok") else 0.0,
                    "oos_ret_pct": non_btc_multi["oos_20"]["total_return_pct"] if non_btc_multi.get("ok") else 0.0,
                    "oos_sharpe": non_btc_multi["oos_20"]["sharpe"] if non_btc_multi.get("ok") else 0.0,
                    "max_dd_pct": non_btc_multi["full"]["max_drawdown_pct"] if non_btc_multi.get("ok") else 0.0,
                },
                {
                    "id": "joint_cs_cta",
                    "label_cn": "截面选强 × 微观订单流 CTA 联合全池（含数学风险桥）",
                    "assets": N,
                    "full_ret_pct": m_hifi_full["total_return_pct"],
                    "oos_ret_pct": m_hifi_oos["total_return_pct"],
                    "oos_sharpe": m_hifi_oos["sharpe"],
                    "max_dd_pct": m_hifi_full["max_drawdown_pct"],
                },
            ],
        },
        "oos_audit": {
            "passed_oos_gate": passed_oos_gate,
            "sharpe_retention_pct": oos_retention_pct,
            "oos_sample_days": round(oos_days, 1),
            "min_required_oos_days": min_oos_days,
            "oos_sample_sufficient": oos_sample_sufficient,
            "verdict_cn": (
                "通过 20% 样本外盲测门槛，可进入纸盘前向观察"
                if passed_oos_gate
                else (
                    f"样本外样本不足（{oos_days:.1f} 天 < {min_oos_days:.0f} 天），无法通过 20% 盲测闸门，仅作观察（禁止实盘）"
                    if not oos_sample_sufficient
                    else "未通过 20% 样本外盲测门槛（存在过拟合或摩擦过高风险，禁止实盘）"
                )
            ),
            "dd_halt_bars": halt_bars,
        },
        "cost_breakdown": [
            {"key": "fees", "label_cn": "双边手续费损耗", "drag_pct": round(-cost_fee_total * 100.0, 2)},
            {"key": "slippage", "label_cn": "点差与波动冲击滑点", "drag_pct": round(-cost_slip_total * 100.0, 2)},
            {"key": "funding", "label_cn": "资金费率 / 借券持有成本", "drag_pct": round(-cost_fund_total * 100.0, 2)},
        ],
        "regime_breakdown": decompose_strategy_by_regime(ret_hifi[26:], regimes[26:], interval=interval),
        "latest_live_allocation": latest_live_positions,
        "latest_sim_allocation": latest_positions,
        "curves": curves,
    }
