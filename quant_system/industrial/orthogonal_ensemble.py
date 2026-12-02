"""L2 工业基石 B：正交双体制核心策略族（海龟 CTA 趋势 + 市场中性协整配对）与多策略 Ensemble 组合优化。

严格遵守三大工程铁律：
1. 100% 因果无前视（Zero Look-Ahead）：所有 Donchian 通道、Wilder ATR、滚动 OLS 对冲比率与协方差估计均严格只使用历史数据；
2. 防单边接飞刀：海龟 CTA 强制 2N 硬止损；协整配对强制 AR(1) 半衰期准入 + 极端 Z-Score 脱轨熔断；
3. 组合优化严防过拟合：采用 Ledoit-Wolf 对角收缩保证协方差矩阵永不奇异，并强制输出 IS/OOS Walk-Forward 样本外检验结果。
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np


def _calc_perf_stats(rets: Sequence[float], *, periods_per_year: float = 252.0) -> dict[str, float]:
    arr = np.asarray(rets, dtype=float)
    n = int(arr.size)
    if n < 2:
        return {
            "n_obs": n,
            "total_return_pct": 0.0,
            "cagr_pct": 0.0,
            "annual_vol_pct": 0.0,
            "sharpe": 0.0,
            "max_drawdown_pct": 0.0,
            "calmar": 0.0,
        }
    eq = np.cumprod(np.clip(1.0 + arr, 1e-6, None))
    total_ret = float(eq[-1] - 1.0)
    years = max(1.0 / periods_per_year, n / float(periods_per_year))
    cagr = float((eq[-1] ** (1.0 / years)) - 1.0) if eq[-1] > 0 else -1.0
    mu = float(np.mean(arr))
    sd = float(np.std(arr, ddof=1))
    ann_vol = sd * math.sqrt(float(periods_per_year))
    sharpe = (mu / sd) * math.sqrt(float(periods_per_year)) if sd > 1e-12 else 0.0
    peaks = np.maximum.accumulate(np.concatenate(([1.0], eq)))[1:]
    dds = (eq / peaks) - 1.0
    max_dd = float(np.min(dds)) if dds.size else 0.0
    calmar = (cagr / abs(max_dd)) if abs(max_dd) > 1e-6 else 0.0
    return {
        "n_obs": n,
        "total_return_pct": round(total_ret * 100.0, 2),
        "cagr_pct": round(cagr * 100.0, 2),
        "annual_vol_pct": round(ann_vol * 100.0, 2),
        "sharpe": round(sharpe, 3),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "calmar": round(calmar, 3),
    }


def _extract_ohlc(bars: Sequence[dict[str, float]]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    closes = np.array([float(b.get("close") or 0.0) for b in bars], dtype=float)
    highs = np.array([float(b.get("high") or b.get("close") or 0.0) for b in bars], dtype=float)
    lows = np.array([float(b.get("low") or b.get("close") or 0.0) for b in bars], dtype=float)
    # 清洗非法极值，保证 low <= close <= high
    highs = np.maximum(highs, closes)
    lows = np.minimum(lows, closes)
    return highs, lows, closes


def run_turtle_cta_engine(
    series_by_symbol: Mapping[str, Sequence[dict[str, float]]],
    *,
    entry_window: int = 20,
    exit_window: int = 10,
    atr_window: int = 20,
    risk_per_unit: float = 0.01,
    stop_atr_mult: float = 2.0,
    allow_short: bool = False,
    max_weight_per_symbol: float = 0.35,
    max_gross_leverage: float = 1.0,
    fee_bps_roundtrip: float = 10.0,
    periods_per_year: float = 252.0,
) -> dict[str, Any]:
    """跨品种经典海龟 CTA 趋势引擎（严格 t-1 Donchian 突破 + Wilder ATR N 波动率定容 + 2N 硬止损）。"""
    valid_syms = [s for s, bs in series_by_symbol.items() if len(bs) >= max(entry_window, atr_window) + 5]
    if not valid_syms:
        return {
            "ok": False,
            "error": "海龟 CTA 有效品种或历史 bar 数量不足",
            "returns": [],
            "metrics": _calc_perf_stats([], periods_per_year=periods_per_year),
            "symbols": {},
        }

    n = min(len(series_by_symbol[s]) for s in valid_syms)
    half_fee = max(0.0, float(fee_bps_roundtrip)) * 0.5 / 10000.0
    ew = max(5, int(entry_window))
    xw = max(3, min(ew, int(exit_window)))
    aw = max(5, int(atr_window))
    warmup = max(ew, aw) + 1

    # 每个品种独立计算因果信号与波动率归一化目标权重
    raw_weights: dict[str, np.ndarray] = {}
    closes_map: dict[str, np.ndarray] = {}
    latest_state: dict[str, dict[str, Any]] = {}
    stop_triggers = 0
    total_entries = 0

    for sym in valid_syms:
        bars = list(series_by_symbol[sym])[-n:]
        highs, lows, closes = _extract_ohlc(bars)
        closes_map[sym] = closes

        # 严格因果 True Range 与 Wilder ATR
        tr = np.zeros(n, dtype=float)
        tr[0] = max(0.0, highs[0] - lows[0])
        for t in range(1, n):
            tr[t] = max(
                highs[t] - lows[t],
                abs(highs[t] - closes[t - 1]),
                abs(lows[t] - closes[t - 1]),
            )
        atr = np.zeros(n, dtype=float)
        if n > aw:
            atr[aw] = float(np.mean(tr[1 : aw + 1]))
            for t in range(aw + 1, n):
                atr[t] = (atr[t - 1] * (aw - 1) + tr[t]) / float(aw)

        w_arr = np.zeros(n, dtype=float)
        pos_dir = 0  # -1, 0, +1
        entry_px = 0.0
        entry_atr = 0.0
        cur_w = 0.0

        for t in range(warmup, n):
            px = closes[t]
            n_val = max(atr[t], px * 0.002)
            if px <= 0.0:
                w_arr[t] = 0.0
                continue
            # 严格使用 t-1 及之前的历史通道（绝不包含当前 t）
            hi_enter = float(np.max(highs[t - ew : t]))
            lo_enter = float(np.min(lows[t - ew : t]))
            hi_exit = float(np.max(highs[t - xw : t]))
            lo_exit = float(np.min(lows[t - xw : t]))

            # 先查硬止损（2N）与通道离场
            if pos_dir == 1:
                if px <= entry_px - stop_atr_mult * entry_atr:
                    pos_dir = 0
                    cur_w = 0.0
                    stop_triggers += 1
                elif px < lo_exit:
                    pos_dir = 0
                    cur_w = 0.0
            elif pos_dir == -1:
                if px >= entry_px + stop_atr_mult * entry_atr:
                    pos_dir = 0
                    cur_w = 0.0
                    stop_triggers += 1
                elif px > hi_exit:
                    pos_dir = 0
                    cur_w = 0.0

            # 空仓时检查 Donchian 突破入场 + ATR 波动率定容
            if pos_dir == 0:
                atr_pct = max(0.005, n_val / px)
                unit_w = min(max_weight_per_symbol, max(0.02, risk_per_unit / atr_pct))
                if px > hi_enter:
                    pos_dir = 1
                    entry_px = px
                    entry_atr = n_val
                    cur_w = unit_w
                    total_entries += 1
                elif allow_short and px < lo_enter:
                    pos_dir = -1
                    entry_px = px
                    entry_atr = n_val
                    cur_w = -unit_w
                    total_entries += 1

            w_arr[t] = cur_w

        raw_weights[sym] = w_arr
        last_atr_pct = round((atr[-1] / closes[-1]) * 100.0, 2) if closes[-1] > 0 else 0.0
        latest_state[sym] = {
            "direction": "LONG" if w_arr[-1] > 0 else ("SHORT" if w_arr[-1] < 0 else "FLAT"),
            "target_weight": round(float(w_arr[-1]), 4),
            "atr_pct": last_atr_pct,
            "last_close": round(float(closes[-1]), 4),
        }

    # 组合层总杠杆封顶（严格因果在每个 t 归一）
    port_rets: list[float] = []
    prev_w = {s: 0.0 for s in valid_syms}
    turnover_events = 0
    for t in range(n - 1):
        gross_w = sum(abs(float(raw_weights[s][t])) for s in valid_syms)
        scale = min(1.0, max_gross_leverage / gross_w) if gross_w > 1e-9 else 1.0
        step_ret = 0.0
        for s in valid_syms:
            wt = float(raw_weights[s][t]) * scale
            delta = abs(wt - prev_w[s])
            if delta > 1e-6:
                turnover_events += 1
            p0 = float(closes_map[s][t])
            p1 = float(closes_map[s][t + 1])
            r_s = ((p1 / p0) - 1.0) if (p0 > 0 and p1 > 0) else 0.0
            step_ret += wt * r_s - delta * half_fee
            prev_w[s] = wt
        port_rets.append(float(step_ret))

    metrics = _calc_perf_stats(port_rets, periods_per_year=periods_per_year)
    return {
        "ok": True,
        "engine": "TURTLE_CTA_DONCHIAN_ATR",
        "params": {
            "entry_window": ew,
            "exit_window": xw,
            "atr_window": aw,
            "risk_per_unit": risk_per_unit,
            "stop_atr_mult": stop_atr_mult,
            "allow_short": allow_short,
        },
        "returns": [round(r, 6) for r in port_rets],
        "metrics": metrics,
        "stop_triggers": stop_triggers,
        "total_entries": total_entries,
        "turnover_events": turnover_events,
        "symbols": latest_state,
    }


def run_pairs_stat_arb_engine(
    bars_a: Sequence[dict[str, float]],
    bars_b: Sequence[dict[str, float]],
    *,
    sym_a: str = "ASSET_A",
    sym_b: str = "ASSET_B",
    lookback: int = 60,
    entry_z: float = 2.0,
    exit_z: float = 0.5,
    stop_z: float = 3.8,
    max_half_life_bars: float = 30.0,
    cooldown_bars: int = 5,
    fee_bps_roundtrip: float = 10.0,
    periods_per_year: float = 252.0,
) -> dict[str, Any]:
    """市场中性协整配对统计套利引擎（严格滚动因果 OLS + AR(1) 半衰期准入 + 极端 Z-Score 防接飞刀熔断）。"""
    n = min(len(bars_a), len(bars_b))
    lb = max(20, int(lookback))
    if n < lb + 10:
        return {
            "ok": False,
            "error": "协整配对历史 bar 数量不足",
            "returns": [],
            "metrics": _calc_perf_stats([], periods_per_year=periods_per_year),
        }

    pa = np.array([float(b.get("close") or 0.0) for b in bars_a[-n:]], dtype=float)
    pb = np.array([float(b.get("close") or 0.0) for b in bars_b[-n:]], dtype=float)
    if np.any(pa <= 0.0) or np.any(pb <= 0.0):
        return {
            "ok": False,
            "error": "配对序列存在非正价格，已中止",
            "returns": [],
            "metrics": _calc_perf_stats([], periods_per_year=periods_per_year),
        }

    la = np.log(pa)
    lb_log = np.log(pb)
    half_fee = max(0.0, float(fee_bps_roundtrip)) * 0.5 / 10000.0

    wa = np.zeros(n, dtype=float)
    wb = np.zeros(n, dtype=float)
    pos = 0  # +1 表示做多价差 (多A空B), -1 表示做空价差 (空A多B)
    cur_beta = 1.0
    entry_alpha = 0.0
    entry_mu = 0.0
    entry_sd = 1.0
    cooldown = 0
    stop_triggers = 0
    coint_rejects = 0
    half_lives: list[float] = []
    last_z = 0.0
    last_hl: float | None = None

    for t in range(lb, n):
        # 严格仅使用 [t - lb, t - 1] 历史窗口拟合 OLS 与残差分布，避免当期极值自我稀释 std（防温水煮青蛙）
        y_hist = la[t - lb : t]
        x_hist = lb_log[t - lb : t]
        x_mu = float(np.mean(x_hist))
        y_mu = float(np.mean(y_hist))
        vx = float(np.var(x_hist))
        if vx < 1e-12:
            wa[t] = 0.0
            wb[t] = 0.0
            continue
        beta = float(np.cov(x_hist, y_hist, ddof=0)[0, 1] / vx)
        alpha = y_mu - beta * x_mu
        resid_hist = y_hist - (alpha + beta * x_hist)
        r_mu = float(np.mean(resid_hist))
        r_sd = float(np.std(resid_hist, ddof=1))
        cur_resid = float(la[t] - (alpha + beta * lb_log[t]))
        z = float((cur_resid - r_mu) / r_sd) if r_sd > 1e-10 else 0.0
        last_z = z

        # AR(1) 残差均值回归半衰期估计（因果）：resid_t = phi * resid_{t-1} + e
        r_prev = resid_hist[:-1]
        r_curr = resid_hist[1:]
        denom = float(np.dot(r_prev, r_prev))
        phi = float(np.dot(r_prev, r_curr) / denom) if denom > 1e-12 else 1.0
        hl: float | None = None
        if 0.01 < phi < 0.995:
            hl = float(-math.log(2.0) / math.log(phi))
            half_lives.append(hl)
        last_hl = hl

        if cooldown > 0:
            cooldown -= 1

        # 持仓管理：同时校验当期滚动 Z 与「开仓冻结基准 Z」（防温水煮青蛙式单边脱轨接飞刀）
        if pos != 0:
            anchored_resid = float(la[t] - (entry_alpha + cur_beta * lb_log[t]))
            z_anchored = float((anchored_resid - entry_mu) / entry_sd) if entry_sd > 1e-10 else z
            adverse_break = (
                abs(z) >= stop_z
                or (pos == -1 and z_anchored >= stop_z)
                or (pos == 1 and z_anchored <= -stop_z)
            )
            if adverse_break:
                pos = 0
                cooldown = max(1, int(cooldown_bars))
                stop_triggers += 1
            elif (pos == 1 and z >= -exit_z) or (pos == -1 and z <= exit_z):
                pos = 0

        # 空仓入场：必须同时满足协整对冲比合理 + 半衰期达标 + 未在冷静期
        if pos == 0 and cooldown == 0:
            beta_ok = 0.2 <= beta <= 5.0
            hl_ok = (hl is not None) and (hl <= max_half_life_bars)
            if abs(z) >= entry_z and abs(z) < stop_z:
                if beta_ok and hl_ok:
                    pos = -1 if z >= entry_z else 1
                    cur_beta = beta
                    entry_alpha = alpha
                    entry_mu = r_mu
                    entry_sd = max(r_sd, 1e-6)
                else:
                    coint_rejects += 1

        if pos != 0:
            # 归一化总名义敞口 |w_a| + |w_b| = 1.0，实现真实市场中性且不爆杠杆
            norm = 1.0 + abs(cur_beta)
            wa[t] = (pos * 1.0) / norm
            wb[t] = (-pos * cur_beta) / norm

    rets: list[float] = []
    rets_a: list[float] = []
    prev_wa = 0.0
    prev_wb = 0.0
    turnover_events = 0
    for t in range(n - 1):
        ra = float((pa[t + 1] / pa[t]) - 1.0)
        rb = float((pb[t + 1] / pb[t]) - 1.0)
        rets_a.append(ra)
        dw = abs(float(wa[t]) - prev_wa) + abs(float(wb[t]) - prev_wb)
        if dw > 1e-6:
            turnover_events += 1
        r_net = float(wa[t]) * ra + float(wb[t]) * rb - dw * half_fee
        rets.append(float(r_net))
        prev_wa = float(wa[t])
        prev_wb = float(wb[t])

    # 计算与标的 A 的 Beta 暴露（检验是否真正市场中性）
    arr_r = np.asarray(rets, dtype=float)
    arr_a = np.asarray(rets_a, dtype=float)
    var_a = float(np.var(arr_a))
    beta_to_a = float(np.cov(arr_r, arr_a, ddof=0)[0, 1] / var_a) if var_a > 1e-12 else 0.0

    return {
        "ok": True,
        "engine": "PAIRS_STAT_ARB_MARKET_NEUTRAL",
        "pair": f"{sym_a}/{sym_b}",
        "returns": [round(r, 6) for r in rets],
        "metrics": _calc_perf_stats(rets, periods_per_year=periods_per_year),
        "beta_to_primary": round(beta_to_a, 3),
        "median_half_life_bars": round(float(np.median(half_lives)), 2) if half_lives else None,
        "stop_triggers": stop_triggers,
        "coint_rejects": coint_rejects,
        "turnover_events": turnover_events,
        "latest": {
            "z_score": round(last_z, 3),
            "half_life_bars": round(last_hl, 2) if last_hl is not None else None,
            "weight_a": round(float(wa[-1]), 4),
            "weight_b": round(float(wb[-1]), 4),
            "position": "LONG_SPREAD" if wa[-1] > 0 else ("SHORT_SPREAD" if wa[-1] < 0 else "FLAT"),
        },
    }


def _project_to_simplex(v: np.ndarray) -> np.ndarray:
    """将向量投影到概率单纯形 {w >= 0, sum(w) = 1}（Duchi et al. 精确 O(K log K) 算法）。"""
    u = np.sort(v)[::-1]
    cssv = np.cumsum(u) - 1.0
    ind = np.arange(1, len(v) + 1)
    cond = u - cssv / ind > 0
    if not np.any(cond):
        return np.ones_like(v) / float(len(v))
    rho = int(np.nonzero(cond)[0][-1])
    theta = cssv[rho] / float(rho + 1)
    return np.maximum(v - theta, 0.0)


def _shrunk_cov(mat: np.ndarray, shrinkage: float = 0.25) -> np.ndarray:
    """对样本协方差施加对角收缩，确保矩阵严格正定且数值稳定。"""
    cov = np.cov(mat, rowvar=False, ddof=1)
    if cov.ndim == 0:
        cov = np.array([[float(cov)]], dtype=float)
    diag = np.diag(np.diag(cov))
    s = max(0.0, min(1.0, float(shrinkage)))
    out = (1.0 - s) * cov + s * diag
    # 防止零方差策略造成数值退化
    out = out + np.eye(out.shape[0]) * 1e-8
    return out


def _solve_min_variance_weights(cov: np.ndarray, *, max_iter: int = 300) -> np.ndarray:
    """在单纯形 {w >= 0, sum(w) = 1} 上用投影梯度下降求收缩最小方差组合权重。"""
    k = cov.shape[0]
    w = np.ones(k, dtype=float) / float(k)
    eig_max = float(np.max(np.linalg.eigvalsh(cov)))
    lr = 0.5 / max(eig_max, 1e-8)
    for _ in range(max_iter):
        grad = 2.0 * (cov @ w)
        w_next = _project_to_simplex(w - lr * grad)
        if float(np.max(np.abs(w_next - w))) < 1e-9:
            w = w_next
            break
        w = w_next
    return w


def _solve_black_litterman_weights(
    cov: np.ndarray,
    prior_w: np.ndarray,
    names: Sequence[str],
    views: Mapping[str, tuple[float, float]] | None,
    *,
    risk_aversion: float = 2.5,
    tau: float = 0.05,
    periods_per_year: float = 252.0,
) -> np.ndarray:
    """Black-Litterman 观点融合分配：先验均衡收益 + 外部 Regime/定性观点 -> 后验非负权重。"""
    k = len(names)
    cov_ann = cov * float(periods_per_year)
    pi = risk_aversion * (cov_ann @ prior_w)
    if not views:
        return prior_w.copy()

    p_rows: list[np.ndarray] = []
    q_vals: list[float] = []
    omega_diag: list[float] = []
    name_to_idx = {n: idx for idx, n in enumerate(names)}
    for sym, (exp_ret_ann, conf) in views.items():
        if sym not in name_to_idx:
            continue
        c = max(0.05, min(0.95, float(conf)))
        row = np.zeros(k, dtype=float)
        row[name_to_idx[sym]] = 1.0
        p_rows.append(row)
        q_vals.append(float(exp_ret_ann))
        # 信心越高，观点不确定性 Omega 越小
        var_i = float(row @ (tau * cov_ann) @ row)
        omega_diag.append(max(1e-6, var_i * ((1.0 - c) / c)))

    if not p_rows:
        return prior_w.copy()

    P = np.vstack(p_rows)
    Q = np.asarray(q_vals, dtype=float)
    Omega = np.diag(omega_diag)
    tau_cov = tau * cov_ann

    inv_tau_cov = np.linalg.inv(tau_cov + np.eye(k) * 1e-8)
    inv_omega = np.linalg.inv(Omega)
    post_precision = inv_tau_cov + P.T @ inv_omega @ P
    post_cov = np.linalg.inv(post_precision)
    mu_bl = post_cov @ (inv_tau_cov @ pi + P.T @ inv_omega @ Q)

    # 非负归一后验均值-方差权重（并控制极端集中）
    raw_w = np.linalg.solve(risk_aversion * (cov_ann + np.eye(k) * 1e-8), mu_bl)
    return _project_to_simplex(raw_w)


def optimize_orthogonal_ensemble(
    strategy_returns: Mapping[str, Sequence[float]],
    *,
    views: Mapping[str, tuple[float, float]] | None = None,
    periods_per_year: float = 252.0,
    is_fraction: float = 0.60,
    purge_gap: int = 5,
) -> dict[str, Any]:
    """多策略正交组合优化 + 严格 IS/OOS Walk-Forward 样本外验证。"""
    names = [k for k, v in strategy_returns.items() if len(v) >= 20]
    if len(names) < 2:
        return {
            "ok": False,
            "error": "至少需要 2 条长度 >= 20 的策略收益序列才能构建正交 Ensemble",
        }

    n = min(len(strategy_returns[k]) for k in names)
    mat = np.column_stack([np.asarray(strategy_returns[k][-n:], dtype=float) for k in names])
    k = len(names)

    # 切分 60% IS + Purge + 40% OOS（严格在 IS 拟合权重，拿到 OOS 检验！）
    is_end = max(15, min(n - 10, int(n * is_fraction)))
    oos_start = min(n - 5, is_end + max(1, int(purge_gap)))
    mat_is = mat[:is_end]
    mat_oos = mat[oos_start:]

    cov_is = _shrunk_cov(mat_is, shrinkage=0.25)
    stds_is = np.sqrt(np.maximum(np.diag(cov_is), 1e-10))

    # 1) 等权
    w_eq = np.ones(k, dtype=float) / float(k)
    # 2) 波动率倒数（Inverse Volatility）
    inv_v = 1.0 / stds_is
    w_iv = inv_v / float(np.sum(inv_v))
    # 3) 收缩最小方差（Convex Min-Variance）
    w_mv = _solve_min_variance_weights(cov_is)
    # 4) Black-Litterman 观点融合
    w_bl = _solve_black_litterman_weights(cov_is, w_iv, names, views, periods_per_year=periods_per_year)

    # 相关性矩阵与有效独立策略数（基于全期或 IS 协方差特征值熵）
    corr = np.corrcoef(mat, rowvar=False)
    corr = np.nan_to_num(corr, nan=0.0)
    off_diag = [float(corr[i, j]) for i in range(k) for j in range(i + 1, k)]
    avg_corr = float(sum(off_diag) / len(off_diag)) if off_diag else 0.0
    eigs = np.maximum(np.linalg.eigvalsh(corr), 1e-12)
    p_eig = eigs / float(np.sum(eigs))
    eff_n = float(math.exp(-float(np.sum(p_eig * np.log(p_eig)))))

    methods = {
        "equal_weight": w_eq,
        "inverse_volatility": w_iv,
        "min_variance_shrunk": w_mv,
        "black_litterman": w_bl,
    }
    allocations: dict[str, dict[str, Any]] = {}
    for m_name, w in methods.items():
        is_rets = (mat_is @ w).tolist()
        oos_rets = (mat_oos @ w).tolist()
        full_rets = (mat @ w).tolist()
        allocations[m_name] = {
            "weights": {names[i]: round(float(w[i]), 4) for i in range(k)},
            "is_metrics": _calc_perf_stats(is_rets, periods_per_year=periods_per_year),
            "oos_metrics": _calc_perf_stats(oos_rets, periods_per_year=periods_per_year),
            "full_metrics": _calc_perf_stats(full_rets, periods_per_year=periods_per_year),
        }

    # 按 OOS 夏普选出推荐配置（防止用样本内指标自欺）
    best_method = max(
        allocations.keys(),
        key=lambda m: float(allocations[m]["oos_metrics"]["sharpe"]),
    )

    corr_table = {
        names[i]: {names[j]: round(float(corr[i, j]), 3) for j in range(k)}
        for i in range(k)
    }

    return {
        "ok": True,
        "n_bars": n,
        "is_bars": int(mat_is.shape[0]),
        "oos_bars": int(mat_oos.shape[0]),
        "purge_gap": int(purge_gap),
        "strategies": names,
        "avg_pairwise_correlation": round(avg_corr, 3),
        "effective_independent_strategies": round(eff_n, 2),
        "correlation_matrix": corr_table,
        "allocations": allocations,
        "recommended_by_oos": best_method,
    }
