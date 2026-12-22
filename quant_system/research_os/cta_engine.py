"""PrismQuant Research OS — 纯数学多资产 CTA 策略引擎（三级数学风险桥 + 截面×CTA联合 + 基准对比对照）。

纯数学多资产微观 CTA 引擎核心设计要点：
1. 显式拆解 Strategy -> Simulation 之间的数学与执行边界，构建三级对比对照：
   - Tier 1 · Raw Strategy：业余裸信号等权满仓进出（无协方差去噪、无换手惩罚、无 HMM 风控）；
   - Tier 2 · + Math Risk Bridge：Ledoit-Wolf 协方差收缩去噪 + 换手惩罚二次规划 (QP 闭式求解) + HMM 条件波动率目标；
   - Tier 3 · + Hi-Fi Simulation：在 Tier 2 风险受控仓位上叠加 1-bar 延迟、费率、冲击滑点、资金费率与回撤熔断；
2. [26:39-27:10] 「截面选强弱 × 日内微观 CTA 精确定点择时」两级联合策略：截面挑候选池，订单流 OFI+动量做择时入场；
3. [15:48-17:20] 自动输出「BTC/主锚定单资产 vs 非BTC高弹性多资产池 vs 截面×CTA联合全池」三组实证对比；
4. 严格硬锁 80% 样本内研发区 vs 20% 样本外盲测区（OOS）。
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.research_os.cross_sectional import _align_universe_panel, compute_cs_momentum_factors
from quant_system.research_os.cta_execution import (
    compute_correlation_cluster_weights,
    compute_extreme_vol_deleverage_scale,
    evaluate_execution_timing_window,
)
from quant_system.research_os.hmm_regime import (
    _bars_per_year,
    canonicalize_market,
    decompose_strategy_by_regime,
    fit_hmm_regimes,
)
from quant_system.research_os.two_stage_sim import _deflated_sharpe_ratio, compute_calibrated_sharpe


def _min_required_oos_days(interval: str) -> float:
    iv = str(interval or "15m").strip().lower()
    if iv in {"1m", "5m", "15m", "30m"}:
        return 20.0
    if iv in {"1h", "2h"}:
        return 25.0
    if iv == "4h":
        return 35.0
    return 60.0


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
    eq = np.cumprod(1.0 + np.clip(r, -1.0, 5.0))
    tot = float((eq[-1] - 1.0) * 100.0)
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    dd = (eq / np.maximum(peak, 1e-12)) - 1.0
    mdd = float(abs(np.min(dd)) * 100.0)
    sharpe, raw_bar_sr, sample_days, short_warn = compute_calibrated_sharpe(
        r, interval, market=market, timestamps=timestamps
    )
    nz = r[np.abs(r) > 1e-10]
    win = float(np.mean(nz > 0) * 100.0) if nz.size else 0.0
    sd_r = float(np.std(r))
    if n >= 4 and sd_r > 1e-12:
        z_r = (r - float(np.mean(r))) / sd_r
        skew_r = float(np.clip(np.mean(z_r ** 3), -10.0, 10.0))
        kurt_r = float(np.clip(np.mean(z_r ** 4), 1.0, 50.0))
    else:
        skew_r = 0.0
        kurt_r = 3.0
    canon_mkt = canonicalize_market(market)
    bpy_m = _bars_per_year(interval, market=canon_mkt)
    return {
        "total_return_pct": round(tot, 2),
        "sharpe": round(sharpe, 2),
        "raw_bar_sharpe": round(raw_bar_sr, 2),
        "sample_days": sample_days,
        "n_obs": int(n),
        "skewness": round(skew_r, 3),
        "kurtosis": round(kurt_r, 3),
        "short_window_warning": short_warn,
        "max_drawdown_pct": round(mdd, 2),
        "win_rate_pct": round(win, 1),
        "turnover": round(float(np.sum(turnover_arr)), 2),
        # 传入真实 bar 观测数 n_obs、真实偏度/峰度与对应 bar 级年化频率 bpy（量纲自洽，不再拿 sample_days 冒充 n_obs）
        "dsr_prob": _deflated_sharpe_ratio(
            sharpe,
            int(n),
            n_trials=n_trials,
            skewness=skew_r,
            kurtosis=kurt_r,
            market=canon_mkt,
            periods_per_year=bpy_m,
        ),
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


def man_ahl_bell_response(z: np.ndarray, *, scale: float = 0.89) -> np.ndarray:
    """Man AHL (Baz et al., 2015) 非单调钟形响应函数 u(z) = z * exp(-z^2 / 4) / scale。

    在 |z| = sqrt(2) ≈ 1.414 处达到极值，当趋势过热 (|z| > 2.5) 时响应值主动回落减仓，
    抑制极端暴拉/暴跌插针后的动量崩溃回撤。
    """
    z_arr = np.asarray(z, dtype=np.float64)
    z_clip = np.clip(np.nan_to_num(z_arr, nan=0.0, posinf=6.0, neginf=-6.0), -6.0, 6.0)
    denom = max(1e-6, float(scale))
    return (z_clip * np.exp(-0.25 * (z_clip ** 2))) / denom


def _causal_expanding_rolling_std(mat: np.ndarray, window: int = 252) -> np.ndarray:
    """严格因果滚动标准差（t 时刻仅使用 [max(0, t-window+1), t] 的有限历史，不依赖全样本长度 T）。"""
    t_len, n_cols = mat.shape
    w = max(8, int(window))
    out = np.ones((t_len, n_cols), dtype=np.float64)
    for ti in range(t_len):
        s0 = max(0, ti - w + 1)
        seg = mat[s0 : ti + 1]
        if seg.shape[0] < 4:
            out[ti] = 1.0
            continue
        if np.all(np.isfinite(seg)):
            sd = np.std(seg, axis=0)
            out[ti] = np.where(sd > 1e-6, sd, 1.0)
        else:
            for j in range(n_cols):
                col = seg[:, j]
                fin = col[np.isfinite(col)]
                if fin.size >= 4:
                    sd_j = float(np.std(fin))
                    out[ti, j] = sd_j if sd_j > 1e-6 else 1.0
                else:
                    out[ti, j] = 1.0
    return out


def _compute_multi_horizon_trend(
    close: np.ndarray,
    rv: np.ndarray,
    interval: str,
    *,
    response_mode: str = "tanh",
) -> tuple[np.ndarray, np.ndarray]:
    """严格因果多周期趋势合成（1h 快趋势 + 4h 主波段 + 1d 宏观牛熊滤网，零前视、不依赖全样本长度 T）。

    支持两种响应映射：
    - "tanh": 默认平滑单调饱和（100% 向后兼容）
    - "man_ahl_bell": Man AHL (2015) 双重波动率归一化 + 钟形防过热响应函数 z*exp(-z^2/4)/0.89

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
    mode = str(response_mode or "tanh").strip().lower()
    valid_px = np.isfinite(close) & (close > 0.0)

    def _ema_causal(mat: np.ndarray, span: int) -> np.ndarray:
        a = 2.0 / (max(2, int(span)) + 1.0)
        if np.all(np.isfinite(mat)):
            out = np.copy(mat)
            for ti in range(1, T):
                out[ti] = a * mat[ti] + (1.0 - a) * out[ti - 1]
            return out
        out = np.full((T, N), np.nan, dtype=np.float64)
        for j in range(N):
            prev = math.nan
            for ti in range(T):
                v = float(mat[ti, j])
                if not math.isfinite(v):
                    if math.isfinite(prev):
                        out[ti, j] = prev
                    continue
                prev = v if not math.isfinite(prev) else (a * v + (1.0 - a) * prev)
                out[ti, j] = prev
        return out

    def _map_response(raw_diff: np.ndarray, long_span: int) -> np.ndarray:
        denom = np.where(valid_px, np.maximum(close * rv * math.sqrt(float(long_span)), 1e-9), np.nan)
        vol_norm = np.where(valid_px & np.isfinite(raw_diff), raw_diff / denom, np.nan)
        if mode == "man_ahl_bell":
            # Man AHL (2015) Step 2 + Step 3：固定 252 期因果扩张/滚动波动率归一化（严禁读取全样本长度 T）
            roll_w = 252
            z_double = vol_norm / _causal_expanding_rolling_std(vol_norm, window=roll_w)
            mapped = np.clip(man_ahl_bell_response(z_double), -1.0, 1.0)
            return np.where(valid_px, mapped, 0.0)
        return np.where(valid_px & np.isfinite(vol_norm), np.tanh(np.nan_to_num(vol_norm, nan=0.0)), 0.0)

    # 1) 快周期（1h 尺度）：8 vs 24 EMA
    s_fast_short = max(4, min(24, int(round(8.0 * max(1.0, 3600.0 / max(300, sec))))))
    s_fast_long = max(s_fast_short * 2, min(72, s_fast_short * 3))
    ema_f1 = _ema_causal(close, s_fast_short)
    ema_f2 = _ema_causal(close, s_fast_long)
    fast_sig = _map_response(ema_f1 - ema_f2, s_fast_long)

    # 2) 中周期（4h 主波段尺度）：6*4h vs 18*4h
    s_med_short = max(8, min(96, 6 * s4h))
    s_med_long = max(s_med_short * 2, min(240, 18 * s4h))
    ema_m1 = _ema_causal(close, s_med_short)
    ema_m2 = _ema_causal(close, s_med_long)
    med_sig = _map_response(ema_m1 - ema_m2, s_med_long)

    # 3) 慢周期（1d 大趋势底色滤网）：5*1d vs 20*1d，仅由 bar 周期与固定上限决定，严禁依赖全样本长度 T
    max_slow = 480
    s_slow_short = max(12, min(max_slow // 2, 5 * s1d))
    s_slow_long = max(s_slow_short * 2, min(max_slow, 20 * s1d))
    ema_s1 = _ema_causal(close, s_slow_short)
    ema_s2 = _ema_causal(close, s_slow_long)
    slow_sig = _map_response(ema_s1 - ema_s2, s_slow_long)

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
    if T <= 20 or N == 0:
        return mult, maker_flag

    # 对含未上市 NaN 或非正价格的面板按列切片独立因果计算，上市后缺口严格因果前向填充（ffill），绝不回填首日价格
    if not np.all(np.isfinite(close) & (close > 0.0)):
        for j in range(N):
            fin_idx = np.where(np.isfinite(close[:, j]) & (close[:, j] > 0.0))[0]
            if fin_idx.size == 0:
                continue
            s0 = int(fin_idx[0])
            c_col = np.array(close[s0:, j], dtype=np.float64, copy=True)
            valid_c = np.isfinite(c_col) & (c_col > 0.0)
            if not np.all(valid_c):
                last_c = float(c_col[0])
                for ti in range(c_col.size):
                    if valid_c[ti]:
                        last_c = float(c_col[ti])
                    else:
                        c_col[ti] = last_c
            c_sub = c_col.reshape(-1, 1)
            rv_col = np.array(rv[s0:, j], dtype=np.float64, copy=True)
            valid_rv = np.isfinite(rv_col) & (rv_col > 0.0)
            if not np.all(valid_rv):
                last_rv = float(rv_col[0]) if valid_rv[0] else 0.003
                for ti in range(rv_col.size):
                    if valid_rv[ti]:
                        last_rv = float(rv_col[ti])
                    else:
                        rv_col[ti] = last_rv
            rv_sub = rv_col.reshape(-1, 1)
            m_sub, mk_sub = _precompute_alphax_tactical_overlays(c_sub, rv_sub)
            mult[s0:, j] = m_sub[:, 0]
            maker_flag[s0:, j] = mk_sub[:, 0]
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


_VALID_FUNDING_INTERVALS_SEC: frozenset[int] = frozenset({3600, 7200, 14400, 28800})


def _compute_causal_derivatives_state(
    fr_bps_mat: np.ndarray,
    oi_z_mat: np.ndarray,
    listed_mask: np.ndarray | None = None,
    *,
    threshold: float = 0.05,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """严格因果扩张衍生品覆盖率与门控（第 k 行仅使用 [0..k] 已上市历史，严禁读取全样本 T）。

    返回: (deriv_cov_causal, fr_cov_causal, deriv_active_causal, fr_active_causal)，均为 shape (T,)。
    """
    T, N = fr_bps_mat.shape
    if T == 0 or N == 0:
        z_f = np.zeros(T, dtype=np.float64)
        z_b = np.zeros(T, dtype=bool)
        return z_f, z_f, z_b, z_b
    mask = np.asarray(listed_mask, dtype=bool) if listed_mask is not None else np.ones((T, N), dtype=bool)
    fr_valid = mask & np.isfinite(fr_bps_mat) & (np.abs(fr_bps_mat) > 1e-6)
    oi_valid = mask & np.isfinite(oi_z_mat) & (np.abs(oi_z_mat) > 1e-6)
    deriv_valid = fr_valid | oi_valid
    listed_cum = np.cumsum(np.sum(mask, axis=1), dtype=np.float64)
    denom = np.maximum(listed_cum, 1.0)
    deriv_cov = np.cumsum(np.sum(deriv_valid, axis=1), dtype=np.float64) / denom
    fr_cov = np.cumsum(np.sum(fr_valid, axis=1), dtype=np.float64) / denom
    return deriv_cov, fr_cov, (deriv_cov >= threshold), (fr_cov >= threshold)


def _build_causal_funding_interval_matrix(
    panel_by_sym: Mapping[str, Sequence[dict[str, Any]]],
    syms: Sequence[str],
    ts: np.ndarray,
    funding_intervals_sec: Mapping[str, int] | None = None,
    *,
    default_sec: int = 28_800,
) -> tuple[np.ndarray, dict[str, int]]:
    """构造逐 bar 严格因果的资金费结算周期矩阵 (T, N)：仅使用截至当前时间戳已知的元数据前向填充，绝不读取末 bar 回填历史。"""
    T = int(ts.shape[0])
    N = len(syms)
    fr_iv_mat = np.full((T, N), float(default_sec), dtype=np.float64)
    funding_iv_map: dict[str, int] = {}

    for j, sym in enumerate(syms):
        if funding_intervals_sec and sym in funding_intervals_sec:
            iv_cand = int(funding_intervals_sec[sym] or 0)
            eff_iv = iv_cand if iv_cand in _VALID_FUNDING_INTERVALS_SEC else default_sec
            fr_iv_mat[:, j] = float(eff_iv)
            funding_iv_map[sym] = eff_iv
            continue

        raw_sym_bars = sorted(
            (panel_by_sym.get(sym) or []),
            key=lambda b: int(b.get("t") or 0),
        )
        cur_iv = default_sec
        r_idx = 0
        n_raw = len(raw_sym_bars)
        for i_t in range(T):
            cur_ts = int(ts[i_t])
            while r_idx < n_raw and int(raw_sym_bars[r_idx].get("t") or 0) <= cur_ts:
                iv_cand = int(raw_sym_bars[r_idx].get("funding_interval_sec") or 0)
                if iv_cand in _VALID_FUNDING_INTERVALS_SEC:
                    cur_iv = iv_cand
                r_idx += 1
            fr_iv_mat[i_t, j] = float(cur_iv)
        funding_iv_map[sym] = int(fr_iv_mat[-1, j]) if T > 0 else default_sec

    return fr_iv_mat, funding_iv_map


def _compute_orthogonal_carry_matrix(
    syms: Sequence[str],
    close: np.ndarray,
    rv: np.ndarray,
    fr_bps_mat: np.ndarray,
    oi_z_mat: np.ndarray,
    *,
    market: str,
    derivatives_active: bool | np.ndarray,
    allow_short: bool,
    listed_mask: np.ndarray | None = None,
    return_source_series: bool = False,
) -> tuple[np.ndarray, str] | tuple[np.ndarray, str, list[str]]:
    """计算严格因果的经济学正交 Carry / 期限结构因子矩阵 (T, N)。

    设计理念（与单一价格动量正交互补，在震荡市独立供血）：
    - Crypto 永续合约：逐时点依据严格因果 derivatives_active[t] 切换：
      有效时用因果滚动资金费率均值 + OI 稳定性捕捉对手盘付息溢价（funding_rate_basis）；
      未激活时使用短期 vs 中长期已实现波动率期限结构代理（vol_term_structure_proxy），绝不读取未来 bar 覆盖早期历史。
    - TradFi 美股：基于短期/长期实现波动率期限比（仅对当日已上市标的求市场均值）。
    """
    T, N = close.shape
    carry = np.zeros((T, N), dtype=np.float64)
    if T < 30 or N == 0:
        src_series = ["insufficient_bars"] * T
        if return_source_series:
            return carry, "insufficient_bars", src_series
        return carry, "insufficient_bars"

    mask = np.asarray(listed_mask, dtype=bool) if listed_mask is not None else np.isfinite(close)

    # 因果滚动均值助手（严格仅使用 <= t 的已上市数据）
    def _causal_ma(mat: np.ndarray, win: int) -> np.ndarray:
        w = max(2, int(win))
        if np.all(mask) and np.all(np.isfinite(mat)):
            csum = np.cumsum(mat, axis=0)
            out = np.copy(mat)
            for ti in range(1, min(w, T)):
                out[ti] = csum[ti] / float(ti + 1)
            if T > w:
                out[w:] = (csum[w:] - csum[:-w]) / float(w)
            return out
        out = np.zeros((T, N), dtype=np.float64)
        for j in range(N):
            buf: list[float] = []
            run_s = 0.0
            for ti in range(T):
                if not bool(mask[ti, j]):
                    continue
                v = float(mat[ti, j])
                if not math.isfinite(v):
                    v = 0.0
                buf.append(v)
                run_s += v
                if len(buf) > w:
                    run_s -= buf.pop(0)
                out[ti, j] = run_s / float(len(buf))
        return out

    mkt = canonicalize_market(market)
    rv_short = _causal_ma(rv, 6)
    rv_long = np.maximum(_causal_ma(rv, 36), 1e-6)
    vol_term_ratio = np.where(mask, rv_short / rv_long, 1.0)

    if mkt == "tradfi":
        defensive_syms = {"SHY", "IEF", "TLT", "AGG", "LQD", "GLD", "BIL", "SGOV"}
        is_def = np.array([str(s).upper() in defensive_syms for s in syms], dtype=bool)
        mkt_term = np.ones((T, 1), dtype=np.float64)
        for ti in range(T):
            m_row = mask[ti]
            if np.any(m_row):
                mkt_term[ti, 0] = float(np.mean(vol_term_ratio[ti, m_row]))
        contango_score = np.clip((1.02 - vol_term_ratio) * 2.2, -0.45, 0.85)
        crisis_weight = np.clip((mkt_term - 1.08) / 0.20, 0.0, 1.0)
        for j in range(N):
            if is_def[j]:
                carry[:, j] = 0.25 + 0.70 * crisis_weight[:, 0]
            else:
                carry[:, j] = contango_score[:, j] * (1.0 - 0.85 * crisis_weight[:, 0])
        if not allow_short:
            carry = np.maximum(0.0, carry)
        carry = np.where(mask, np.clip(carry, -1.0, 1.0), 0.0)
        carry[:25] = 0.0
        src_series = ["vol_term_structure_carry"] * T
        if return_source_series:
            return carry, "vol_term_structure_carry", src_series
        return carry, "vol_term_structure_carry"

    # Crypto 两条因果分支：资金费率基差 Carry vs 波动率期限结构代理 Carry
    fr_ma = _causal_ma(fr_bps_mat, 12)
    oi_calm = (np.abs(oi_z_mat) <= 2.4).astype(np.float64)
    carry_fr = -np.tanh(fr_ma / 2.8) * oi_calm
    carry_fr = np.where(np.abs(fr_ma) >= 0.35, carry_fr, 0.0)
    if not allow_short:
        carry_fr = np.maximum(0.0, carry_fr)
    carry_fr = np.where(mask, np.clip(carry_fr, -1.0, 1.0), 0.0)
    carry_fr[:25] = 0.0

    term_dev = 1.0 - vol_term_ratio
    carry_vol = np.where(np.abs(term_dev) >= 0.08, np.clip(term_dev * 2.0, -0.5, 0.75), 0.0)
    if not allow_short:
        carry_vol = np.maximum(0.0, carry_vol)
    carry_vol = np.where(mask, carry_vol, 0.0)
    carry_vol[:25] = 0.0

    if isinstance(derivatives_active, np.ndarray):
        deriv_arr = np.asarray(derivatives_active, dtype=bool).reshape(-1)
        if deriv_arr.size < T:
            deriv_arr = np.pad(deriv_arr, (0, T - deriv_arr.size), mode="edge")
        deriv_arr = deriv_arr[:T]
        carry = np.where(deriv_arr[:, None], carry_fr, carry_vol)
        src_series = ["funding_rate_basis" if bool(flag) else "vol_term_structure_proxy" for flag in deriv_arr]
        latest_src = src_series[-1]
        if return_source_series:
            return carry, latest_src, src_series
        return carry, latest_src

    if bool(derivatives_active):
        src_series = ["funding_rate_basis"] * T
        if return_source_series:
            return carry_fr, "funding_rate_basis", src_series
        return carry_fr, "funding_rate_basis"

    src_series = ["vol_term_structure_proxy"] * T
    if return_source_series:
        return carry_vol, "vol_term_structure_proxy", src_series
    return carry_vol, "vol_term_structure_proxy"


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
    corr_cluster_threshold: float = 0.70,
    enable_cluster_decrowd: bool = True,
    return_diagnostics: bool = False,
    gp_alpha: float | None = None,
    gp_aim_discount: float = 1.0,
) -> np.ndarray | tuple[np.ndarray, dict[str, Any]]:
    """数学风险与仓位优化桥（Portfolio Construction & Risk Bridge）：

    求解带协方差去噪（Ledoit-Wolf 收缩）、L2 换手惩罚与跨品种相关性聚类降权的闭式目标仓位：
        max_w  alpha^T w - 0.5 * lambda * w^T Sigma_shrunk w - 0.5 * gamma * ||w - w_prev||^2
    后接相关性聚类去拥挤层（Correlation Cluster De-Crowding），防止多只高度同涨同跌资产叠满 Beta。
    """
    n = alpha_vec.size
    if n == 0:
        empty = np.zeros(0, dtype=np.float64)
        if return_diagnostics:
            return empty, {
                "cluster_count": 0,
                "max_cluster_size": 0,
                "effective_n_bets": 0.0,
                "mean_abs_corr": 0.0,
                "crowding_haircut_pct": 0.0,
            }
        return empty

    # 1) 滚动收益率协方差矩阵 + Ledoit-Wolf 对角收缩去噪（防相关性飙升与病态求逆）
    cov_shrunk = _estimate_lw_cov(ret_window, n, shrinkage=shrinkage)

    # 将协方差缩放到与标准化 Alpha 同量纲
    avg_var = max(float(np.mean(np.diag(cov_shrunk))), 1e-6)
    sigma_norm = cov_shrunk / avg_var

    # 2) 求解闭式二次规划最优权重（可选 Gârleanu-Pedersen 2013 动态平滑部分调仓）
    if gp_alpha is not None:
        from quant_system.research_os.gp_rebalancer import step_gp_weights

        try:
            w_markowitz = np.linalg.solve(float(risk_aversion) * sigma_norm + 1e-4 * np.eye(n, dtype=np.float64), alpha_vec)
        except np.linalg.LinAlgError:
            w_markowitz = alpha_vec / max(float(risk_aversion), 1.0)
        if not allow_short:
            w_markowitz = np.maximum(0.0, w_markowitz)
        w_markowitz = np.clip(w_markowitz, -max_single_weight, max_single_weight)
        gross_m = float(np.sum(np.abs(w_markowitz)))
        if gross_m > 1.0:
            w_markowitz /= gross_m
        w = step_gp_weights(
            prev_w,
            w_markowitz,
            alpha=float(gp_alpha),
            aim_discount=float(gp_aim_discount),
            max_gross=1.0,
            max_single_weight=max_single_weight,
        )
    else:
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

    # 4) 跨品种相关性聚类降权（Pillar A：防止同时重仓多只同源高相关标的）
    cluster_diag: dict[str, Any] = {
        "cluster_count": int(np.sum(np.abs(w) > 1e-6)),
        "max_cluster_size": 1 if np.any(np.abs(w) > 1e-6) else 0,
        "effective_n_bets": float(np.sum(np.abs(w) > 1e-6)),
        "mean_abs_corr": 0.0,
        "crowding_haircut_pct": 0.0,
    }
    if enable_cluster_decrowd and n >= 2 and ret_window.shape[0] >= 12:
        c_res = compute_correlation_cluster_weights(
            ret_window,
            w,
            corr_threshold=corr_cluster_threshold,
            max_cluster_gross=max(0.60, float(max_single_weight) * 1.65),
        )
        w = np.asarray(c_res["weights"], dtype=np.float64)
        cluster_diag = c_res

    if return_diagnostics:
        return w, cluster_diag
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
    active_mask: np.ndarray | None = None,
) -> dict[str, Any]:
    """在给定资产子集（如 BTC 单跑 vs 非 BTC 多资产）上运行同一套纯数学 CTA 规则用于公平对照（严格遵守 listed/active 掩码）。"""
    T = bar_ret.shape[0]
    idx = list(sub_indices)
    if not idx:
        return {"ok": False}
    m = len(idx)
    cur_w = np.zeros(m, dtype=np.float64)
    rets = np.zeros(T, dtype=np.float64)
    turns = np.zeros(T, dtype=np.float64)
    canon_mkt = canonicalize_market(market)
    bpy = _bars_per_year(interval, market=canon_mkt)

    for t in range(26, T):
        gross = float(np.sum(cur_w * bar_ret[t, idx]))
        hold_c = float(np.sum(np.abs(cur_w))) * fund_per_bar if canon_mkt == "crypto" else float(np.sum(np.maximum(0.0, -cur_w))) * fund_per_bar
        th = 0.0
        if (t - 26) % rebal_step == 0:
            sc = composite[t - 2, idx]
            ofi_now = ofi_mat[t - 2, idx]
            reg = regimes[t - 2]
            sub_act = (
                np.asarray(active_mask[t - 2, idx], dtype=bool)
                if active_mask is not None
                else np.ones(m, dtype=bool)
            )
            act_local = np.where(sub_act)[0]
            tgt = np.zeros(m, dtype=np.float64)
            if act_local.size > 0:
                # 微观结构 CTA 择时确认：要求信号强度过门槛且订单流未剧烈反向（仅在已上市活跃子空间计算）
                thr = 0.35 if reg == "range" else 0.22
                sc_a = sc[act_local]
                ofi_a = ofi_now[act_local]
                raw_a = np.where(
                    (sc_a > thr) & (ofi_a > -0.15),
                    sc_a,
                    np.where((sc_a < -thr) & (ofi_a < 0.15) & allow_short, sc_a, 0.0),
                )
                ret_win_a = bar_ret[max(0, t - 60) : t - 1, [idx[k] for k in act_local]]
                tgt_a = _solve_math_risk_bridge_weights(
                    raw_a,
                    cur_w[act_local],
                    ret_win_a,
                    allow_short=allow_short,
                    max_single_weight=1.0 if act_local.size == 1 else 0.40,
                )
                cov_lw = _estimate_lw_cov(ret_win_a, act_local.size, shrinkage=0.35)
                port_var = float(tgt_a @ cov_lw @ tgt_a)
                port_rv = math.sqrt(max(port_var, 1e-10) * bpy)
                vol_sc = min(float(max_gross_leverage), max(0.30, 0.25 / max(port_rv, 0.06)))
                reg_sc = float(high_vol_scale) if reg == "high_vol" else (0.72 if reg == "range" else 1.0)
                tgt[act_local] = tgt_a * (vol_sc * reg_sc)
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
        "full": _segment_metrics(rets[26:], turns[26:], interval, market=canon_mkt, timestamps=ts_full),
        "in_sample_80": _segment_metrics(rets[26:oos_split], turns[26:oos_split], interval, market=canon_mkt, timestamps=ts_is),
        "oos_20": _segment_metrics(rets[oos_split:], turns[oos_split:], interval, market=canon_mkt, timestamps=ts_oos),
        "equity": np.cumprod(1.0 + np.clip(rets, -1.0, 5.0)),
    }


def _resolve_live_prev_weights(
    syms: Sequence[str],
    sim_last_weights: np.ndarray,
    live_prev_weights: Mapping[str, float] | Sequence[float] | None,
    rebalance_mode: str,
) -> tuple[np.ndarray, str]:
    """解析实时目标求解器使用的上一期持仓向量 prev_w 及来源标记。

    规则：
    - 若调用方显式传入 live_prev_weights（按标的符号映射或与 syms 等长的序列），优先采用；
    - 否则当 rebalance_mode == "gp_dynamic" 时，采用与回测一致的上一期仿真持仓 sim_last_weights（绝不默默置零）；
    - 当 rebalance_mode == "qp_static" 且未传 live_prev_weights 时，维持零初值静态单期求解（向后兼容）。
    """
    n = len(syms)
    if live_prev_weights is not None:
        vec = np.zeros(n, dtype=np.float64)
        if isinstance(live_prev_weights, Mapping):
            for j, sym in enumerate(syms):
                raw_v = live_prev_weights.get(sym, 0.0)
                try:
                    fv = float(raw_v)
                except (TypeError, ValueError):
                    fv = 0.0
                vec[j] = fv if math.isfinite(fv) else 0.0
        else:
            arr = np.asarray(live_prev_weights, dtype=np.float64).reshape(-1)
            if arr.size != n:
                raise ValueError(f"live_prev_weights 长度 ({arr.size}) 与标的数 ({n}) 不一致")
            vec = np.where(np.isfinite(arr), arr, 0.0)
        return vec, "caller_supplied"
    if str(rebalance_mode or "qp_static").strip().lower() == "gp_dynamic":
        return np.array(sim_last_weights, dtype=np.float64, copy=True), "sim_hifi_last_state"
    return np.zeros(n, dtype=np.float64), "zero_static_default"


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
    w_carry: float = 0.15,
    enable_orthogonal_carry: bool = True,
    corr_cluster_threshold: float = 0.70,
    rebalance_bars: int = 6,
    no_trade_band: float = 0.0,
    mtf_trend_filter: bool = False,
    recency_gate: bool = False,
    elite_factor_formulas: Sequence[Mapping[str, Any]] | None = None,
    elite_blend_weight: float = 0.28,
    target_vol_ann: float = 0.30,
    high_vol_scale: float = 0.35,
    max_gross_leverage: float | None = None,
    enable_alphax_tactical: bool = True,
    enable_pyramiding: bool = True,
    maker_execution_mode: bool = True,
    taker_fee_bps: float = 5.0,
    maker_fee_bps: float = 2.0,
    slippage_bps: float = 3.0,
    funding_annual_bps: float = 900.0,
    max_dd_halt_pct: float = 15.0,
    oos_ratio: float = 0.20,
    n_trials_dsr: int | None = None,
    fast_mode: bool = False,
    funding_intervals_sec: Mapping[str, int] | None = None,
    pit_active_windows: Mapping[str, tuple[int, int | None]] | None = None,
    funding_oi_filter_mode: str = "default",
    rebalance_mode: str = "qp_static",
    trend_response_mode: str = "tanh",
    live_prev_weights: Mapping[str, float] | Sequence[float] | None = None,
    validation_window: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """运行多资产回测。validation_window 为训练结束和测试开始的左闭右开边界。

    指定边界时仅返回独立空仓高保真执行路径，供逐折重训与配对消融使用。
    """
    panel = _align_universe_panel(panel_by_sym)
    if not panel.get("ok"):
        return panel

    T = panel["T"]
    N = panel["N"]
    ts = panel["ts"]
    syms = panel["symbols"]
    close = panel["tensors"]["close"]
    listed_mask = (
        np.asarray(panel.get("listed_mask"), dtype=bool)
        if panel.get("listed_mask") is not None
        else (np.isfinite(close) & (close > 0.0))
    )
    rv = np.maximum(np.nan_to_num(panel["tensors"]["rv_14"], nan=0.003), 0.0008)
    ofi_mat = np.where(listed_mask, np.nan_to_num(panel["tensors"]["orderflow_imbalance"], nan=0.0), 0.0)
    fr_bps_mat = np.where(listed_mask, np.nan_to_num(panel["tensors"]["funding_pressure"], nan=0.0), 0.0)
    oi_z_mat = np.where(listed_mask, np.nan_to_num(panel["tensors"]["oi_change_z"], nan=0.0), 0.0)
    # 严格逐时点扩张因果衍生品覆盖率与门控（绝不读取全样本 T 影响早期回测分支）
    deriv_cov_causal, fr_cov_causal, deriv_active_causal, fr_active_causal = _compute_causal_derivatives_state(
        fr_bps_mat,
        oi_z_mat,
        listed_mask,
        threshold=0.05,
    )
    canon_mkt = canonicalize_market(market)
    bpy = _bars_per_year(interval, market=canon_mkt)
    bar_sec = _interval_seconds(interval)

    # 逐 bar 严格因果资金费结算周期矩阵 (T, N)（1h/2h/4h/8h，仅用当前及历史已知元数据前向填充，绝不读末 bar 回填历史）
    fr_iv_mat, funding_iv_map = _build_causal_funding_interval_matrix(
        panel_by_sym,
        syms,
        ts,
        funding_intervals_sec=funding_intervals_sec,
    )

    # 时点(PIT)活跃合约掩码并与 listed_mask 合并：未上市或已下架合约绝不参与选池与交易
    pit_mask: np.ndarray | None = None
    if pit_active_windows:
        pit_mask = np.ones((T, N), dtype=bool)
        for j, sym in enumerate(syms):
            win = pit_active_windows.get(sym)
            if not win:
                continue
            onboard_ts = int(win[0] or 0)
            delist_ts = int(win[1]) if win[1] is not None else None
            if onboard_ts > 0:
                pit_mask[:, j] &= ts >= onboard_ts
            if delist_ts is not None and delist_ts > 0:
                pit_mask[:, j] &= ts <= delist_ts
    eff_active_mask = (pit_mask & listed_mask) if pit_mask is not None else listed_mask
    fo_filter_mode = str(funding_oi_filter_mode or "default").strip().lower()

    if T < 140:
        return {"ok": False, "error": f"纯数学 CTA 策略回测至少需要 140 根对齐 K 线，当前仅 {T} 根"}

    oos_split = int(T * (1.0 - max(0.10, min(0.35, float(oos_ratio)))))
    if validation_window is not None:
        oos_split, test_start = validation_window
        if not (80 <= oos_split <= test_start - 12 and test_start < T):
            raise ValueError("训练边界、隔离带或测试窗口无效")
    factors = compute_cs_momentum_factors(panel, oos_split=oos_split)

    # 归一化四因子纯数学合成信号（美股/TradFi 屏蔽伪 OI-FR 合成字段，避免常数 VIX 代理污染横截面排序）
    eff_w_oi_fr = 0.0 if canon_mkt == "tradfi" else float(w_oi_fr)
    w_sum = max(1e-6, abs(w_csmom) + abs(w_tsmom) + abs(w_orderflow) + abs(eff_w_oi_fr))
    cs_part = np.nan_to_num(factors["csmom_vol_adj"], nan=0.0)
    ts_part = np.nan_to_num(factors["tsmom_multi"], nan=0.0)
    of_part = np.nan_to_num(factors["orderflow_momentum"], nan=0.0)
    oi_part = np.nan_to_num(factors["oi_funding_momentum"], nan=0.0)
    composite = (
        (w_csmom / w_sum) * cs_part
        + (w_tsmom / w_sum) * ts_part
        + (w_orderflow / w_sum) * of_part
        + (eff_w_oi_fr / w_sum) * oi_part
    )

    # 可选：融合不公平 AI 调度台选出的 Tier S 精英正交因子（受控动态注入权重 [0.0, 0.35] + 严格因果滚动标准化）
    elite_injected_ids: list[str] = []
    eff_elite_blend = max(0.0, min(0.35, float(elite_blend_weight)))
    if elite_factor_formulas and eff_elite_blend > 1e-6:
        from quant_system.research_os.factor_lab import compile_and_eval_panel_factor
        from quant_system.research_os.panel_alpha_algebra import build_aligned_feature_panel

        # 保留发现阶段的二维语义，截面排名不能退化为单标的时间序列排名。
        bundle = build_aligned_feature_panel(panel_by_sym, market=canon_mkt, interval=interval,
                                             pit_active_windows=pit_active_windows)
        row = np.searchsorted(bundle.timestamps, ts)
        col = [bundle.symbols.index(sym) for sym in syms if sym in bundle.symbols]
        dest = [j for j, sym in enumerate(syms) if sym in bundle.symbols]
        elite_mat = np.zeros((T, N), dtype=np.float64)
        used_weight = 0.0
        present = np.isin(ts, bundle.timestamps)
        for ef in elite_factor_formulas:
            weight = float(ef.get("weight", 0.0))
            if weight <= 0 or not ef.get("formula"):
                continue
            try:
                values = compile_and_eval_panel_factor(str(ef["formula"]), bundle)
            except ValueError:
                if validation_window is not None:
                    raise
                continue
            valid = bundle.tradable_mask & np.isfinite(values)
            safe = np.where(valid, values, 0.0)
            count = np.cumsum(valid, axis=0)
            mean = np.cumsum(safe, axis=0) / np.maximum(count, 1)
            var = np.cumsum(safe * safe, axis=0) / np.maximum(count, 1) - mean * mean
            z = np.clip((safe - mean) / np.sqrt(np.maximum(var, 1e-8)), -3.0, 3.0)
            z = np.where(valid & (count >= 2), z, 0.0)
            sign = 1.0 if float(ef.get("sign", 1.0)) >= 0 else -1.0
            elite_mat[np.ix_(present, dest)] += sign * weight * z[np.ix_(row[present], col)]
            used_weight += weight
            elite_injected_ids.append(str(ef.get("id") or ef["formula"][:24]))
        if used_weight:
            composite = (1.0 - eff_elite_blend) * composite + eff_elite_blend * elite_mat / used_weight

    # 可选：时空成交量近期度真趋势门控（对应 sig_0522 泛化；仅在已上市区间计算避免未上市零成交污染）
    if recency_gate:
        from quant_system.research_os.factor_lab import _op_ts_recency

        vol_mat = np.nan_to_num(panel["tensors"].get("volume", np.ones((T, N))), nan=0.0)
        gate_mat = np.ones((T, N), dtype=np.float64)
        for j in range(N):
            l_idx = np.where(listed_mask[:, j])[0]
            if l_idx.size == 0:
                continue
            rec8 = np.nan_to_num(_op_ts_recency(vol_mat[l_idx, j], 8), nan=3.5)
            gate_mat[l_idx, j] = np.clip(0.55 + 0.16 * rec8, 0.55, 1.20)
        composite = composite * gate_mat

    composite = np.where(listed_mask, composite, 0.0)
    composite[:25] = 0.0

    # 锚定标的严格仅依样本内 [:oos_split] 上市覆盖率选择，禁止任何 >= oos_split 数据进入选择（零 OOS 泄漏）
    preferred_anchor = "BTCUSDT" if "BTCUSDT" in syms else ("SPY" if "SPY" in syms else syms[0])
    pref_idx = syms.index(preferred_anchor)
    is_listed_mask = listed_mask[:oos_split]
    if bool(np.all(is_listed_mask[:, pref_idx])):
        anchor_sym = preferred_anchor
        anchor_idx = pref_idx
    else:
        cov_counts = [int(np.sum(is_listed_mask[:, j])) for j in range(N)]
        anchor_idx = int(np.argmax(cov_counts))
        anchor_sym = syms[anchor_idx]
    # 严格零前视因果 HMM：只在 80% 样本内拟合参数，对全段与 20% 盲测区执行纯前向滤波 P(S_t | X_{1:t})
    hmm_res = fit_hmm_regimes(
        panel["aligned_bars"][anchor_sym],
        interval=interval,
        market=canon_mkt,
        train_end=oos_split,
        causal_only=True,
    )
    regimes = hmm_res.get("regimes") or ["range"] * T

    bar_ret = np.zeros((T, N), dtype=np.float64)
    valid_step = listed_mask[1:] & listed_mask[:-1] & np.isfinite(close[1:]) & np.isfinite(close[:-1]) & (close[:-1] > 1e-12)
    bar_ret[1:] = np.where(valid_step, (close[1:] - close[:-1]) / np.where(valid_step, close[:-1], 1.0), 0.0)
    eff_max_lev = (
        float(max_gross_leverage)
        if max_gross_leverage is not None
        else (1.80 if canon_mkt == "crypto" else 1.00)
    )
    ax_mult, ax_maker = (
        _precompute_alphax_tactical_overlays(close, rv)
        if enable_alphax_tactical
        else (np.ones((T, N), dtype=np.float64), np.zeros((T, N), dtype=bool))
    )
    ax_stops_triggered = 0

    rebal_step = max(1, min(48, int(rebalance_bars)))
    band_thr = max(0.0, min(0.25, float(no_trade_band)))
    use_mtf = bool(mtf_trend_filter)

    # 严格因果多周期趋势合成（1h 快 + 4h 主波段 + 1d 宏观牛熊滤网；支持 Man AHL 2015 钟形防过热映射）
    eff_trend_resp = str(trend_response_mode or "tanh").strip().lower()
    if eff_trend_resp not in {"tanh", "man_ahl_bell"}:
        eff_trend_resp = "tanh"
    eff_rebal_mode = str(rebalance_mode or "qp_static").strip().lower()
    if eff_rebal_mode not in {"qp_static", "gp_dynamic"}:
        eff_rebal_mode = "qp_static"

    mtf_score = np.zeros((T, N), dtype=np.float64)
    mtf_dir = np.ones((T, N), dtype=np.float64)
    overheat_damped_bar_pct = 0.0
    if use_mtf or eff_trend_resp == "man_ahl_bell":
        mtf_score, mtf_dir = _compute_multi_horizon_trend(
            close,
            rv,
            interval,
            response_mode=eff_trend_resp,
        )
        if eff_trend_resp == "man_ahl_bell":
            # 同步将 composite 温和融合 Man AHL 钟形响应，防止极端暴拉/暴跌追高踩踏
            raw_z_abs = np.abs(composite)
            listed_cnt_all = max(1, int(np.sum(listed_mask)))
            overheat_damped_bar_pct = round(float(np.sum(listed_mask & (raw_z_abs > 2.2))) / float(listed_cnt_all) * 100.0, 2)
            composite = np.where(listed_mask, np.clip(0.65 * man_ahl_bell_response(composite) + 0.35 * mtf_score, -2.5, 2.5), 0.0)

    gp_cta_params: dict[str, Any] = {}
    cta_gp_alpha: float | None = None
    cta_gp_aim_disc = 1.0
    if eff_rebal_mode == "gp_dynamic":
        from quant_system.research_os.gp_rebalancer import build_gp_schedule_params

        eff_fee_bps = float(maker_fee_bps if maker_execution_mode else taker_fee_bps) + float(slippage_bps)
        composite_for_gp = np.where(listed_mask, composite, np.nan)
        gp_cta_params = build_gp_schedule_params(
            composite_for_gp,
            oos_split,
            fee_bps_one_way=eff_fee_bps,
            step=rebal_step,
        )
        cta_gp_alpha = float(gp_cta_params["alpha"])
        cta_gp_aim_disc = float(gp_cta_params["aim_discount"])

    # 经济学正交 Carry / 期限结构矩阵（严格逐时点因果，使用 deriv_active_causal，绝不以全样本覆盖率回溯切换）
    carry_mat, carry_source, carry_source_series = _compute_orthogonal_carry_matrix(
        syms,
        close,
        rv,
        fr_bps_mat,
        oi_z_mat,
        market=canon_mkt,
        derivatives_active=deriv_active_causal,
        allow_short=allow_short,
        listed_mask=listed_mask,
        return_source_series=True,
    )
    eff_w_carry = max(0.0, min(0.40, float(w_carry))) if enable_orthogonal_carry else 0.0
    eff_cluster_thr = max(0.35, min(0.95, float(corr_cluster_threshold)))
    eff_trials_dsr = max(12, int(n_trials_dsr)) if n_trials_dsr is not None else 12

    band_skipped_trades = 0
    funding_crowding_damped = 0
    pyramiding_adds = 0
    cluster_eff_bets_samples: list[float] = []
    cluster_haircut_samples: list[float] = []
    extreme_vol_triggers = 0
    corr_crisis_triggers = 0
    carry_range_active_bars = 0
    carry_contrib_cum = 0.0
    cur_carry_proxy_w = np.zeros(N, dtype=np.float64)
    mom_history_vecs: list[np.ndarray] = []
    carry_history_vecs: list[np.ndarray] = []
    pin_windows_guarded = 0
    taker_baseline_cost_total = 0.0
    actual_exec_cost_total = 0.0
    rebal_turns_cum = 0.0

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
    ruined_h = False
    halted = False
    halt_cooldown_base = 10 if str(interval).lower() in {"4h", "1d"} else 24
    halt_cooldown_rem = 0
    in_recovery_mode = False
    reentry_peak_eq = 1.0
    halt_reentry_count = 0

    fee_rate = float(taker_fee_bps) * 1e-4
    maker_rate = max(0.0, float(maker_fee_bps)) * 1e-4
    slip_rate = float(slippage_bps) * 1e-4
    fund_per_bar = (float(funding_annual_bps) * 1e-4) / max(bpy, 1.0)
    if canon_mkt == "tradfi":
        fund_per_bar *= 0.3

    entry_pnl_acc = np.zeros(N, dtype=np.float64)
    peak_pnl_acc = np.zeros(N, dtype=np.float64)
    pyramided_flags = np.zeros(N, dtype=bool)

    # 分折只执行下方独立空仓模拟，不继承训练段持仓和熔断状态。
    for t in range(26, T) if validation_window is None else ():
        if ruined_h:
            ret_hifi[t] = 0.0
            turn_hifi[t] = 0.0
            cur_w_hifi[:] = 0.0
            continue
        if halted and halt_cooldown_rem > 0:
            halt_cooldown_rem -= 1
        # 归因统计：跟踪独立正交 Carry 腿损益（严格仅使用截至 t-1 已知的因果资金费开关与结算周期）
        fr_on_prev = bool(fr_active_causal[t - 1])
        fr_iv_prev = fr_iv_mat[t - 1]
        if eff_w_carry > 0.0 and np.any(np.abs(cur_carry_proxy_w) > 1e-8):
            c_ret = float(np.sum(cur_carry_proxy_w * bar_ret[t]))
            if canon_mkt == "crypto" and fr_on_prev:
                c_ret -= float(np.sum(cur_carry_proxy_w * (fr_bps_mat[t - 1] * 1e-4) * (float(bar_sec) / fr_iv_prev)))
            carry_contrib_cum += c_ret
        # 1) 结算上期持仓在当前 bar t 的损益（严格用期初权重 prev_w_hifi 结算，杜绝止损清零抹亏或同根加仓前视）
        g_raw = float(np.sum(cur_w_raw * bar_ret[t]))
        g_brg = float(np.sum(cur_w_bridge * bar_ret[t]))
        prev_w_hifi = cur_w_hifi.copy()
        hifi_bar_ret_vec = bar_ret[t].copy()
        stop_turnover = 0.0
        stopped_out_this_bar = np.zeros(N, dtype=bool)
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
                # 单根剧烈逆行击穿 ATR 硬止损：按真实跳空/穿损收盘价计入全额真实损失（不再免费封顶在 -atr_stop），
                # 平仓离场并标记 stopped_out_this_bar 禁止当根 bar 按滞后信号同柱重开原仓
                if entry_pnl_acc[j] + signed_r <= -atr_stop:
                    stop_turnover += abs(wj)
                    cur_w_hifi[j] = 0.0
                    entry_pnl_acc[j] = 0.0
                    peak_pnl_acc[j] = 0.0
                    pyramided_flags[j] = False
                    stopped_out_this_bar[j] = True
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
                # 盈利达到 1.65R 后回撤超过 0.9R 触发移动止盈离场（本根按实际 bar_ret 结算，清仓且同柱禁止重开）
                if peak_pnl_acc[j] >= atr_stop * 1.65 and entry_pnl_acc[j] <= peak_pnl_acc[j] - atr_stop * 0.9:
                    stop_turnover += abs(cur_w_hifi[j])
                    cur_w_hifi[j] = 0.0
                    entry_pnl_acc[j] = 0.0
                    peak_pnl_acc[j] = 0.0
                    pyramided_flags[j] = False
                    stopped_out_this_bar[j] = True
                    ax_stops_triggered += 1
        g_hifi = float(np.sum(prev_w_hifi * hifi_bar_ret_vec))
        if canon_mkt == "crypto" and fr_on_prev:
            # 真实方向性资金费率结算（正费率：多头付、空头收 Carry；按截至 t-1 已知的逐 bar 因果结算周期精确分摊）
            fr_dec_vec = fr_bps_mat[t - 1] * 1e-4
            hold_c = float(np.sum(prev_w_hifi * fr_dec_vec * (float(bar_sec) / fr_iv_prev)))
        else:
            hold_c = float(np.sum(np.abs(prev_w_hifi))) * fund_per_bar if canon_mkt == "crypto" else float(np.sum(np.maximum(0.0, -prev_w_hifi))) * fund_per_bar
        cost_fund_total += hold_c

        t_raw = 0.0
        t_brg = 0.0
        t_hifi = stop_turnover
        rebal_turn_bar = 0.0
        pin_window_hit_bar = False
        maker_disc_ratio = 1.0

        if (t - 26) % rebal_step == 0:
            # --- Tier 1: 业余裸信号等权满仓（仅从 t-1 已上市活跃标的中选择） ---
            sc_1 = composite[t - 1]
            act_1 = [j for j in range(N) if bool(eff_active_mask[t - 1, j])]
            k_slots_1 = max(1, min((len(act_1) // 2) if allow_short else len(act_1), int(top_k))) if act_1 else 1
            ord_1 = sorted(act_1, key=lambda idx: float(sc_1[idx]))
            tgt_1 = np.zeros(N, dtype=np.float64)
            longs_1 = [j for j in ord_1[-k_slots_1:] if sc_1[j] > 0.20]
            shorts_1 = [j for j in ord_1[:k_slots_1] if allow_short and sc_1[j] < -0.20]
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
                sig_t = t - lag
                sc_l = composite[sig_t]
                ofi_l = ofi_mat[sig_t]
                reg_l = regimes[sig_t]
                prev_vec = cur_w_hifi if is_hifi else cur_w_bridge
                deriv_on_sig = bool(deriv_active_causal[sig_t])

                # L1 截面选强弱候选池（严格遵守时点 PIT + listed_mask 活跃合约掩码；Hi-Fi 触发止损当根 bar 禁止同柱重开原仓）
                active_row = (eff_active_mask[sig_t] & (~stopped_out_this_bar)) if is_hifi else eff_active_mask[sig_t]
                active_indices = [j for j in range(N) if bool(active_row[j])]
                k_slots_l = (
                    max(1, min((len(active_indices) // 2) if allow_short else len(active_indices), int(top_k)))
                    if active_indices
                    else 1
                )
                ord_l = sorted(active_indices, key=lambda idx: float(sc_l[idx]))
                cand_long = set(ord_l[-max(k_slots_l + 1, 2):]) if ord_l else set()
                cand_short = set(ord_l[:max(k_slots_l + 1, 2)]) if (allow_short and ord_l) else set()

                # L2 微观结构 CTA 择时 + 多周期(1h/4h/1d)共识 + 正交资金费率拥挤度 & OI 增仓确认
                thr = 0.35 if reg_l == "range" else 0.20
                alpha_eff = np.zeros(N, dtype=np.float64)
                fr_l = fr_bps_mat[sig_t]
                oi_l = oi_z_mat[sig_t]
                for j in active_indices:
                    if j in cand_long and sc_l[j] > thr and ofi_l[j] > -0.18:
                        if fo_filter_mode == "breakout_moderate_oi_cool_fr" and deriv_on_sig:
                            if fr_l[j] >= 4.0 or oi_l[j] < -0.25 or oi_l[j] > 2.5:
                                continue
                        raw_a = sc_l[j] * (1.0 + 0.25 * max(0.0, ofi_l[j]))
                        if use_mtf:
                            if mtf_dir[sig_t, j] < 0:
                                raw_a *= 0.75
                            else:
                                raw_a *= 1.0 + 0.18 * max(0.0, float(mtf_score[sig_t, j]))
                        if deriv_on_sig:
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
                        if fo_filter_mode == "breakout_moderate_oi_cool_fr" and deriv_on_sig:
                            if fr_l[j] <= -4.0 or oi_l[j] < -0.25 or oi_l[j] > 2.5:
                                continue
                        raw_a = sc_l[j] * (1.0 + 0.25 * max(0.0, -ofi_l[j]))
                        if use_mtf:
                            if mtf_dir[sig_t, j] > 0:
                                raw_a *= 0.75
                            else:
                                raw_a *= 1.0 + 0.18 * max(0.0, float(-mtf_score[sig_t, j]))
                        if deriv_on_sig:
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

                # 与动量正交的 Carry / 期限结构腿融合（震荡市独立补位，未上市标的置零）
                carry_l = np.where(active_row, carry_mat[sig_t], 0.0)
                if not allow_short:
                    carry_l = np.maximum(0.0, carry_l)
                if is_hifi:
                    mom_history_vecs.append(alpha_eff.copy())
                    carry_history_vecs.append(carry_l.copy())
                if eff_w_carry > 0.0:
                    c_blend = eff_w_carry * (1.25 if reg_l == "range" else (0.70 if reg_l == "high_vol" else 0.90))
                    c_blend = min(0.40, max(0.0, c_blend))
                    if is_hifi and reg_l == "range" and bool(np.any(np.abs(carry_l) > 0.12)):
                        carry_range_active_bars += 1
                    alpha_eff = (1.0 - c_blend) * alpha_eff + c_blend * carry_l
                    if is_hifi:
                        cur_carry_proxy_w = c_blend * carry_l * 0.35
                elif is_hifi:
                    cur_carry_proxy_w[:] = 0.0

                # 专业数学风险桥：仅在当前已上市活跃子空间求解 Ledoit-Wolf 协方差收缩 + QP/GP + 相关性聚类去拥挤
                ret_win_full = bar_ret[max(0, t - 60) : sig_t + 1]
                tgt_q = np.zeros(N, dtype=np.float64)
                c_diag: dict[str, Any] = {
                    "cluster_count": 0,
                    "max_cluster_size": 0,
                    "effective_n_bets": 0.0,
                    "mean_abs_corr": 0.0,
                    "crowding_haircut_pct": 0.0,
                }
                if active_indices:
                    act_arr = np.array(active_indices, dtype=np.int64)
                    ret_win_act = ret_win_full[:, act_arr]
                    tgt_act, c_diag = _solve_math_risk_bridge_weights(
                        alpha_eff[act_arr],
                        prev_vec[act_arr],
                        ret_win_act,
                        allow_short=allow_short,
                        risk_aversion=4.5,
                        turnover_penalty=0.90,
                        shrinkage=0.35,
                        max_single_weight=0.35,
                        corr_cluster_threshold=eff_cluster_thr,
                        enable_cluster_decrowd=True,
                        return_diagnostics=True,
                        gp_alpha=cta_gp_alpha,
                        gp_aim_discount=cta_gp_aim_disc,
                    )
                    tgt_q[act_arr] = tgt_act
                if is_hifi and c_diag.get("effective_n_bets", 0.0) > 0.0:
                    cluster_eff_bets_samples.append(float(c_diag["effective_n_bets"]))
                    cluster_haircut_samples.append(float(c_diag.get("crowding_haircut_pct", 0.0)))

                # Alpha-X v2 微结构战术权重叠加（与实盘 pure_math_cta_crypto.py 同源，不改变方向）
                if enable_alphax_tactical:
                    tac_w = tgt_q * ax_mult[sig_t]
                    g_orig = float(np.sum(np.abs(tgt_q)))
                    g_new = float(np.sum(np.abs(tac_w)))
                    if g_orig > 1e-6 and g_new > 1e-6:
                        tgt_q = tac_w * (g_orig / g_new)

                # 全协方差组合目标波动率自适应杠杆（仅在活跃子空间计算，绝不受未上市标的干扰）
                if active_indices:
                    act_arr = np.array(active_indices, dtype=np.int64)
                    ret_win_act = ret_win_full[:, act_arr]
                    tgt_act_v = tgt_q[act_arr]
                    cov_lw = _estimate_lw_cov(ret_win_act, act_arr.size, shrinkage=0.35)
                    port_var = float(tgt_act_v @ cov_lw @ tgt_act_v)
                    g_unit = float(np.sum(np.abs(tgt_act_v)))
                    port_ret_win = ret_win_act @ (tgt_act_v / g_unit) if g_unit > 1e-9 else np.zeros(ret_win_act.shape[0], dtype=np.float64)
                else:
                    port_var = 0.0
                    port_ret_win = np.zeros(ret_win_full.shape[0], dtype=np.float64)
                port_rv = math.sqrt(max(port_var, 1e-10) * bpy)
                vol_sc = min(eff_max_lev, max(0.30, float(target_vol_ann) / max(port_rv, 0.06)))
                s_vol = float(np.std(port_ret_win[-12:])) if port_ret_win.size >= 12 else float(np.std(port_ret_win))
                b_vol = max(1e-8, float(np.std(port_ret_win)))
                tail_res = compute_extreme_vol_deleverage_scale(
                    port_rv,
                    float(target_vol_ann),
                    short_long_vol_ratio=(s_vol / b_vol) if port_ret_win.size >= 12 else 1.0,
                    mean_abs_corr=float(c_diag.get("mean_abs_corr", 0.0)),
                )
                if is_hifi:
                    if tail_res["tail_triggered"]:
                        extreme_vol_triggers += 1
                    if tail_res["corr_crisis_triggered"]:
                        corr_crisis_triggers += 1
                reg_sc = float(high_vol_scale) if reg_l == "high_vol" else (0.70 if reg_l == "range" else 1.0)
                dd_now_sc = (1.0 - eq_h / max(peak_h, 1e-12)) * 100.0 if is_hifi else 0.0
                dd_sc = max(0.35, 1.0 - max(0.0, dd_now_sc - 6.0) / 14.0) if is_hifi else 1.0
                tgt_q *= vol_sc * reg_sc * dd_sc * float(tail_res["tail_scale"])
                tgt_q = np.where(active_row, tgt_q, 0.0)

                # 换手死区缓冲区（No-Trade Band）：单标的权重变动低于阈值时维持原仓，削减碎片交易磨损
                if band_thr > 0.0:
                    for j in range(N):
                        if not bool(active_row[j]):
                            continue
                        if abs(tgt_q[j] - prev_vec[j]) < band_thr:
                            tgt_q[j] = prev_vec[j]
                            if is_hifi:
                                band_skipped_trades += 1

                if is_hifi:
                    dd_now = (1.0 - eq_h / max(peak_h, 1e-12)) * 100.0
                    if halted:
                        if halt_cooldown_rem <= 0:
                            # 冷却期满后进入保守半仓恢复态（绝不重置历史高水位 peak_h）
                            halted = False
                            in_recovery_mode = True
                            reentry_peak_eq = eq_h
                            halt_reentry_count += 1
                    elif in_recovery_mode:
                        if eq_h > reentry_peak_eq:
                            reentry_peak_eq = eq_h
                        if dd_now < float(max_dd_halt_pct) * 0.55:
                            in_recovery_mode = False
                        else:
                            reentry_dd = (1.0 - eq_h / max(reentry_peak_eq, 1e-12)) * 100.0
                            if reentry_dd >= float(max_dd_halt_pct) * 0.50:
                                halted = True
                                halt_cooldown_rem = halt_cooldown_base * min(4, 1 << min(2, halt_reentry_count))
                    elif dd_now >= float(max_dd_halt_pct):
                        halted = True
                        halt_cooldown_rem = halt_cooldown_base

                    if halted:
                        tgt_q[:] = 0.0
                        halt_bars += 1
                    elif in_recovery_mode:
                        tgt_q *= 0.50
                    dw = np.abs(tgt_q - cur_w_hifi)
                    rebal_turn = float(np.sum(dw))
                    rebal_turn_bar = rebal_turn
                    if rebal_turn > 1e-9:
                        rebal_turns_cum += rebal_turn
                        timing_check = evaluate_execution_timing_window(
                            int(ts[t]), market=canon_mkt, is_protective_exit=False
                        )
                        if not timing_check.get("allow_immediate", True):
                            pin_window_hit_bar = True
                            pin_windows_guarded += 1
                    if enable_alphax_tactical and rebal_turn > 1e-9:
                        maker_share = float(np.sum(dw[ax_maker[sig_t]])) / rebal_turn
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
        rv_listed_prev = rv[t - 1][listed_mask[t - 1]]
        avg_rv_bps = float(np.mean(rv_listed_prev)) * 1e4 if rv_listed_prev.size > 0 else 30.0
        slip_unit = slip_rate + max(0.0, avg_rv_bps - 25.0) * 0.08 * 1e-4
        taker_base_bar = t_hifi * (fee_rate + slip_unit)
        if maker_execution_mode and rebal_turn_bar > 1e-9:
            # 主动调仓转为 Maker Post-Only + TWAP 切片（严格对传入 taker_fee_bps / slippage_bps 保持单调增）；
            # 止损平仓部分 stop_turnover 仍按全额 Taker+冲击核算，绝不美化风险平仓成本
            if fee_rate <= 8e-4:
                eff_rebal_fee = min(fee_rate, 0.25 * fee_rate + 0.75 * maker_rate)
            else:
                eff_rebal_fee = min(fee_rate, maker_rate * (fee_rate / 5e-4) * 0.40 + 0.45 * fee_rate)
            rebal_fee = rebal_turn_bar * (eff_rebal_fee * maker_disc_ratio)
            stop_fee = stop_turnover * fee_rate
            fee_h = rebal_fee + stop_fee
            pin_penalty = 1.12 if pin_window_hit_bar else 1.0
            slip_h = rebal_turn_bar * (slip_unit * 0.88 * pin_penalty) + stop_turnover * slip_unit
        else:
            fee_h = t_hifi * (fee_rate * maker_disc_ratio)
            slip_h = t_hifi * slip_unit
        taker_baseline_cost_total += taker_base_bar
        actual_exec_cost_total += fee_h + slip_h
        cost_fee_total += fee_h
        cost_slip_total += slip_h

        ret_raw[t] = g_raw - fee_raw
        ret_bridge[t] = g_brg - fee_brg
        ret_hifi[t] = g_hifi - hold_c - fee_h - slip_h
        turn_raw[t] = t_raw
        turn_bridge[t] = t_brg
        turn_hifi[t] = t_hifi

        if 1.0 + ret_hifi[t] <= 0.0:
            ret_hifi[t] = -1.0
            eq_h = 0.0
            ruined_h = True
            halted = True
            cur_w_hifi[:] = 0.0
        else:
            eq_h *= 1.0 + ret_hifi[t]
            if eq_h > peak_h:
                peak_h = eq_h

    # 复用同一高保真模拟器，独立重置每折的持仓、高水位、回撤和熔断状态。
    if validation_window is not None:
        weights = np.zeros((T - test_start, N))
        slippage = np.zeros(T - test_start)

    def _simulate_hifi_fold(fold_start: int, fold_end: int) -> tuple[np.ndarray, np.ndarray]:
        f_len = max(0, int(fold_end) - int(fold_start))
        f_rets = np.zeros(f_len, dtype=np.float64)
        f_turns = np.zeros(f_len, dtype=np.float64)
        if f_len == 0:
            return f_rets, f_turns
        f_w = np.zeros(N, dtype=np.float64)
        f_eq = 1.0
        f_peak = 1.0
        f_ruined = False
        f_halted = False
        f_halt_cd = 0
        f_in_rec = False
        f_reentry_peak = 1.0
        f_reentry_cnt = 0
        f_entry_pnl = np.zeros(N, dtype=np.float64)
        f_peak_pnl = np.zeros(N, dtype=np.float64)
        f_pyr = np.zeros(N, dtype=bool)
        for fi_off, t_f in enumerate(range(fold_start, fold_end)):
            if t_f < 26 or f_ruined:
                continue
            if f_halted and f_halt_cd > 0:
                f_halt_cd -= 1
            fr_on_f = bool(fr_active_causal[t_f - 1])
            fr_iv_f = fr_iv_mat[t_f - 1]
            prev_w_f = f_w.copy()
            f_bar_ret = bar_ret[t_f].copy()
            f_stop_turn = 0.0
            f_stopped = np.zeros(N, dtype=bool)
            if enable_alphax_tactical:
                for j in range(N):
                    wj = prev_w_f[j]
                    if abs(wj) < 1e-6:
                        f_entry_pnl[j] = 0.0
                        f_peak_pnl[j] = 0.0
                        f_pyr[j] = False
                        continue
                    dir_sign = 1.0 if wj > 0.0 else -1.0
                    atr_stop = max(0.012, min(0.065, float(rv[t_f - 1, j]) * 2.4))
                    signed_r = dir_sign * float(f_bar_ret[j])
                    if f_entry_pnl[j] + signed_r <= -atr_stop:
                        f_stop_turn += abs(wj)
                        f_w[j] = 0.0
                        f_entry_pnl[j] = 0.0
                        f_peak_pnl[j] = 0.0
                        f_pyr[j] = False
                        f_stopped[j] = True
                        continue
                    f_entry_pnl[j] += signed_r
                    if f_entry_pnl[j] > f_peak_pnl[j]:
                        f_peak_pnl[j] = f_entry_pnl[j]
                    if (
                        enable_pyramiding
                        and (not f_pyr[j])
                        and f_entry_pnl[j] >= atr_stop * 1.80
                        and float(ax_mult[t_f - 1, j]) >= 1.0
                    ):
                        add_w = abs(wj) * 0.25
                        cur_gross = float(np.sum(np.abs(f_w)))
                        if cur_gross + add_w <= eff_max_lev and abs(wj) + add_w <= 0.55:
                            f_w[j] = wj + dir_sign * add_w
                            f_stop_turn += add_w * 0.45
                            f_pyr[j] = True
                    if f_peak_pnl[j] >= atr_stop * 1.65 and f_entry_pnl[j] <= f_peak_pnl[j] - atr_stop * 0.9:
                        f_stop_turn += abs(f_w[j])
                        f_w[j] = 0.0
                        f_entry_pnl[j] = 0.0
                        f_peak_pnl[j] = 0.0
                        f_pyr[j] = False
                        f_stopped[j] = True
            g_f = float(np.sum(prev_w_f * f_bar_ret))
            if canon_mkt == "crypto" and fr_on_f:
                hold_f = float(np.sum(prev_w_f * (fr_bps_mat[t_f - 1] * 1e-4) * (float(bar_sec) / fr_iv_f)))
            else:
                hold_f = (
                    float(np.sum(np.abs(prev_w_f))) * fund_per_bar
                    if canon_mkt == "crypto"
                    else float(np.sum(np.maximum(0.0, -prev_w_f))) * fund_per_bar
                )
            t_f_turn = f_stop_turn
            f_rebal_turn = 0.0
            f_pin_hit = False
            f_maker_disc = 1.0
            if fi_off == 0 or (t_f - 26) % rebal_step == 0:
                sig_t = t_f - 2
                sc_l = composite[sig_t]
                ofi_l = ofi_mat[sig_t]
                reg_l = regimes[sig_t]
                deriv_on_sig = bool(deriv_active_causal[sig_t])
                active_row = eff_active_mask[sig_t] & (~f_stopped)
                active_indices = [j for j in range(N) if bool(active_row[j])]
                k_slots_l = (
                    max(1, min((len(active_indices) // 2) if allow_short else len(active_indices), int(top_k)))
                    if active_indices
                    else 1
                )
                ord_l = sorted(active_indices, key=lambda idx: float(sc_l[idx]))
                cand_long = set(ord_l[-max(k_slots_l + 1, 2):]) if ord_l else set()
                cand_short = set(ord_l[:max(k_slots_l + 1, 2)]) if (allow_short and ord_l) else set()
                thr = 0.35 if reg_l == "range" else 0.20
                alpha_eff = np.zeros(N, dtype=np.float64)
                fr_l = fr_bps_mat[sig_t]
                oi_l = oi_z_mat[sig_t]
                for j in active_indices:
                    if j in cand_long and sc_l[j] > thr and ofi_l[j] > -0.18:
                        if fo_filter_mode == "breakout_moderate_oi_cool_fr" and deriv_on_sig:
                            if fr_l[j] >= 4.0 or oi_l[j] < -0.25 or oi_l[j] > 2.5:
                                continue
                        raw_a = sc_l[j] * (1.0 + 0.25 * max(0.0, ofi_l[j]))
                        if use_mtf:
                            if mtf_dir[sig_t, j] < 0:
                                raw_a *= 0.75
                            else:
                                raw_a *= 1.0 + 0.18 * max(0.0, float(mtf_score[sig_t, j]))
                        if deriv_on_sig:
                            if fr_l[j] >= 5.0:
                                raw_a *= 0.55
                            elif fr_l[j] <= -2.0:
                                raw_a *= 1.12
                            if oi_l[j] > 0.6:
                                raw_a *= 1.10
                            elif oi_l[j] < -1.0:
                                raw_a *= 0.85
                        alpha_eff[j] = raw_a
                    elif j in cand_short and sc_l[j] < -thr and ofi_l[j] < 0.18:
                        if fo_filter_mode == "breakout_moderate_oi_cool_fr" and deriv_on_sig:
                            if fr_l[j] <= -4.0 or oi_l[j] < -0.25 or oi_l[j] > 2.5:
                                continue
                        raw_a = sc_l[j] * (1.0 + 0.25 * max(0.0, -ofi_l[j]))
                        if use_mtf:
                            if mtf_dir[sig_t, j] > 0:
                                raw_a *= 0.75
                            else:
                                raw_a *= 1.0 + 0.18 * max(0.0, float(-mtf_score[sig_t, j]))
                        if deriv_on_sig:
                            if fr_l[j] <= -5.0:
                                raw_a *= 0.55
                            elif fr_l[j] >= 2.0:
                                raw_a *= 1.12
                            if oi_l[j] > 0.6:
                                raw_a *= 1.10
                            elif oi_l[j] < -1.0:
                                raw_a *= 0.85
                        alpha_eff[j] = raw_a
                carry_l = np.where(active_row, carry_mat[sig_t], 0.0)
                if not allow_short:
                    carry_l = np.maximum(0.0, carry_l)
                if eff_w_carry > 0.0:
                    c_blend = min(0.40, max(0.0, eff_w_carry * (1.25 if reg_l == "range" else (0.70 if reg_l == "high_vol" else 0.90))))
                    alpha_eff = (1.0 - c_blend) * alpha_eff + c_blend * carry_l
                ret_win_full = bar_ret[max(0, t_f - 60) : sig_t + 1]
                tgt_q = np.zeros(N, dtype=np.float64)
                c_diag_f: dict[str, Any] = {"mean_abs_corr": 0.0}
                if active_indices:
                    act_arr = np.array(active_indices, dtype=np.int64)
                    ret_win_act = ret_win_full[:, act_arr]
                    tgt_act, c_diag_f = _solve_math_risk_bridge_weights(
                        alpha_eff[act_arr],
                        f_w[act_arr],
                        ret_win_act,
                        allow_short=allow_short,
                        risk_aversion=4.5,
                        turnover_penalty=0.90,
                        shrinkage=0.35,
                        max_single_weight=0.35,
                        corr_cluster_threshold=eff_cluster_thr,
                        enable_cluster_decrowd=True,
                        return_diagnostics=True,
                        gp_alpha=cta_gp_alpha,
                        gp_aim_discount=cta_gp_aim_disc,
                    )
                    tgt_q[act_arr] = tgt_act
                if enable_alphax_tactical:
                    tac_w = tgt_q * ax_mult[sig_t]
                    g_orig = float(np.sum(np.abs(tgt_q)))
                    g_new = float(np.sum(np.abs(tac_w)))
                    if g_orig > 1e-6 and g_new > 1e-6:
                        tgt_q = tac_w * (g_orig / g_new)
                if active_indices:
                    act_arr = np.array(active_indices, dtype=np.int64)
                    ret_win_act = ret_win_full[:, act_arr]
                    tgt_act_v = tgt_q[act_arr]
                    cov_lw = _estimate_lw_cov(ret_win_act, act_arr.size, shrinkage=0.35)
                    port_var = float(tgt_act_v @ cov_lw @ tgt_act_v)
                    g_unit = float(np.sum(np.abs(tgt_act_v)))
                    port_ret_win = ret_win_act @ (tgt_act_v / g_unit) if g_unit > 1e-9 else np.zeros(ret_win_act.shape[0], dtype=np.float64)
                else:
                    port_var = 0.0
                    port_ret_win = np.zeros(ret_win_full.shape[0], dtype=np.float64)
                port_rv = math.sqrt(max(port_var, 1e-10) * bpy)
                vol_sc = min(eff_max_lev, max(0.30, float(target_vol_ann) / max(port_rv, 0.06)))
                s_vol = float(np.std(port_ret_win[-12:])) if port_ret_win.size >= 12 else float(np.std(port_ret_win))
                b_vol = max(1e-8, float(np.std(port_ret_win)))
                tail_res = compute_extreme_vol_deleverage_scale(
                    port_rv,
                    float(target_vol_ann),
                    short_long_vol_ratio=(s_vol / b_vol) if port_ret_win.size >= 12 else 1.0,
                    mean_abs_corr=float(c_diag_f.get("mean_abs_corr", 0.0)),
                )
                reg_sc = float(high_vol_scale) if reg_l == "high_vol" else (0.70 if reg_l == "range" else 1.0)
                dd_now_sc = (1.0 - f_eq / max(f_peak, 1e-12)) * 100.0
                dd_sc = max(0.35, 1.0 - max(0.0, dd_now_sc - 6.0) / 14.0)
                tgt_q *= vol_sc * reg_sc * dd_sc * float(tail_res["tail_scale"])
                tgt_q = np.where(active_row, tgt_q, 0.0)
                if band_thr > 0.0:
                    for j in range(N):
                        if not bool(active_row[j]):
                            continue
                        if abs(tgt_q[j] - f_w[j]) < band_thr:
                            tgt_q[j] = f_w[j]
                dd_now = (1.0 - f_eq / max(f_peak, 1e-12)) * 100.0
                if f_halted:
                    if f_halt_cd <= 0:
                        f_halted = False
                        f_in_rec = True
                        f_reentry_peak = f_eq
                        f_reentry_cnt += 1
                elif f_in_rec:
                    if f_eq > f_reentry_peak:
                        f_reentry_peak = f_eq
                    if dd_now < float(max_dd_halt_pct) * 0.55:
                        f_in_rec = False
                    else:
                        reentry_dd = (1.0 - f_eq / max(f_reentry_peak, 1e-12)) * 100.0
                        if reentry_dd >= float(max_dd_halt_pct) * 0.50:
                            f_halted = True
                            f_halt_cd = halt_cooldown_base * min(4, 1 << min(2, f_reentry_cnt))
                elif dd_now >= float(max_dd_halt_pct):
                    f_halted = True
                    f_halt_cd = halt_cooldown_base
                if f_halted:
                    tgt_q[:] = 0.0
                elif f_in_rec:
                    tgt_q *= 0.50
                dw = np.abs(tgt_q - f_w)
                f_rebal_turn = float(np.sum(dw))
                if f_rebal_turn > 1e-9:
                    timing_check = evaluate_execution_timing_window(
                        int(ts[t_f]), market=canon_mkt, is_protective_exit=False
                    )
                    if not timing_check.get("allow_immediate", True):
                        f_pin_hit = True
                if enable_alphax_tactical and f_rebal_turn > 1e-9:
                    maker_share = float(np.sum(dw[ax_maker[sig_t]])) / f_rebal_turn
                    f_maker_disc = 1.0 - 0.55 * maker_share
                for j in range(N):
                    if np.sign(tgt_q[j]) != np.sign(f_w[j]):
                        f_entry_pnl[j] = 0.0
                        f_peak_pnl[j] = 0.0
                        f_pyr[j] = False
                t_f_turn += f_rebal_turn
                f_w = tgt_q
            rv_listed_f = rv[t_f - 1][listed_mask[t_f - 1]]
            avg_rv_bps_f = float(np.mean(rv_listed_f)) * 1e4 if rv_listed_f.size > 0 else 30.0
            slip_unit_f = slip_rate + max(0.0, avg_rv_bps_f - 25.0) * 0.08 * 1e-4
            if maker_execution_mode and f_rebal_turn > 1e-9:
                if fee_rate <= 8e-4:
                    eff_rebal_fee_f = min(fee_rate, 0.25 * fee_rate + 0.75 * maker_rate)
                else:
                    eff_rebal_fee_f = min(fee_rate, maker_rate * (fee_rate / 5e-4) * 0.40 + 0.45 * fee_rate)
                fee_f = f_rebal_turn * (eff_rebal_fee_f * f_maker_disc) + f_stop_turn * fee_rate
                pin_pen_f = 1.12 if f_pin_hit else 1.0
                slip_f = f_rebal_turn * (slip_unit_f * 0.88 * pin_pen_f) + f_stop_turn * slip_unit_f
            else:
                fee_f = t_f_turn * (fee_rate * f_maker_disc)
                slip_f = t_f_turn * slip_unit_f
            if validation_window is not None:
                if t_f == fold_end - 1:
                    exit_turn = float(np.sum(np.abs(f_w)))
                    t_f_turn += exit_turn
                    fee_f += exit_turn * fee_rate
                    slip_f += exit_turn * slip_unit_f
                    f_w[:] = 0.0
                weights[fi_off] = f_w
                slippage[fi_off] = slip_f
            f_rets[fi_off] = g_f - hold_f - fee_f - slip_f
            f_turns[fi_off] = t_f_turn
            if 1.0 + f_rets[fi_off] <= 0.0:
                f_rets[fi_off] = -1.0
                f_eq = 0.0
                f_ruined = True
                f_halted = True
                f_w[:] = 0.0
            else:
                f_eq *= 1.0 + f_rets[fi_off]
                if f_eq > f_peak:
                    f_peak = f_eq
        return f_rets, f_turns

    if validation_window is not None:
        if not hmm_res.get("ok") or hmm_res.get("train_end_idx") != oos_split:
            raise ValueError("分折模型未在指定训练区间完成拟合")
        returns, turnover = _simulate_hifi_fold(test_start, T)
        return {"ok": True, "returns": returns, "turnover": turnover, "weights": weights,
                "slippage": slippage, "injected": elite_injected_ids, "timestamps": ts[test_start:]}

    # 全段 & 80/20 评估（统一使用日频重采样 + Lo(2002) 自相关修正夏普）
    ts_full = ts[26:]
    ts_is = ts[26:oos_split]
    ts_oos = ts[oos_split:]
    m_raw_full = _segment_metrics(ret_raw[26:], turn_raw[26:], interval, market=canon_mkt, timestamps=ts_full)
    m_raw_oos = _segment_metrics(ret_raw[oos_split:], turn_raw[oos_split:], interval, market=canon_mkt, timestamps=ts_oos)
    m_brg_full = _segment_metrics(ret_bridge[26:], turn_bridge[26:], interval, market=canon_mkt, timestamps=ts_full)
    m_brg_oos = _segment_metrics(ret_bridge[oos_split:], turn_bridge[oos_split:], interval, market=canon_mkt, timestamps=ts_oos)
    m_hifi_full = _segment_metrics(ret_hifi[26:], turn_hifi[26:], interval, n_trials=eff_trials_dsr, market=canon_mkt, timestamps=ts_full)
    m_hifi_is = _segment_metrics(ret_hifi[26:oos_split], turn_hifi[26:oos_split], interval, n_trials=eff_trials_dsr, market=canon_mkt, timestamps=ts_is)
    m_hifi_oos = _segment_metrics(ret_hifi[oos_split:], turn_hifi[oos_split:], interval, n_trials=eff_trials_dsr, market=canon_mkt, timestamps=ts_oos)

    wf_folds: list[dict[str, Any]] = []
    n_wf = 4
    # Walk-Forward 严格只用样本外切片：OOS 段不足 4 窗×16 根时绝不用含 IS 全样本冒充
    oos_wf_bars = int(T - oos_split)
    oos_region_sufficient = bool(oos_wf_bars >= n_wf * 16)
    if oos_region_sufficient:
        wf_start = int(oos_split)
        wf_span = max(1, (T - wf_start) // n_wf)
        for fi in range(n_wf):
            s0 = wf_start + fi * wf_span
            s1 = T if fi == n_wf - 1 else min(T, s0 + wf_span)
            if s1 - s0 < 16:
                continue
            fold_rets, fold_turns = _simulate_hifi_fold(s0, s1)
            fm = _segment_metrics(
                fold_rets,
                fold_turns,
                interval,
                n_trials=eff_trials_dsr,
                market=canon_mkt,
                timestamps=ts[s0:s1],
            )
            wf_folds.append({
                "fold": fi + 1,
                "bars": int(s1 - s0),
                "sample_days": fm["sample_days"],
                "return_pct": fm["total_return_pct"],
                "sharpe": fm["sharpe"],
                "max_drawdown_pct": fm["max_drawdown_pct"],
                "turnover": fm["turnover"],
                "dsr_prob": fm["dsr_prob"],
            })
    wf_pos = sum(1 for f in wf_folds if f["sharpe"] > 0)
    walk_forward = {
        "folds": wf_folds,
        "positive_folds": wf_pos,
        "total_folds": len(wf_folds),
        "mean_oos_sharpe": round(float(np.mean([f["sharpe"] for f in wf_folds])), 2) if wf_folds else 0.0,
        "median_oos_return_pct": round(float(np.median([f["return_pct"] for f in wf_folds])), 2) if wf_folds else 0.0,
        "sample_region": "oos_20" if oos_region_sufficient else "full_range_fallback",
        "independent_fold_state": True,
        "note_cn": (
            "仅使用 80/20 盲测切分后的最近 20% 样本外区间做 4 窗独立重置状态滚动前向验证"
            if oos_region_sufficient
            else f"样本外仅 {oos_wf_bars} 根（< {n_wf * 16} 根），拒绝用含样本内全样本冒充（非严格 Walk-Forward，已清空折指标并标 wf_passed=False）"
        ),
        "wf_passed": bool(
            oos_region_sufficient and len(wf_folds) >= 3 and wf_pos >= max(2, len(wf_folds) - 1)
        ),
    }

    # BTC / 主锚定资产单跑 vs 非 BTC 多资产对照实验（严格遵守 eff_active_mask / listed_mask）
    non_anchor_indices = [j for j in range(N) if j != anchor_idx]
    if fast_mode:
        # 轻量模式：跳过两次子集回放（报告增强项），主回测指标完全不受影响
        btc_solo: dict[str, Any] = {"ok": False, "skipped": True}
        non_btc_multi: dict[str, Any] = {"ok": False, "skipped": True}
    else:
        btc_solo = _run_subset_cta_eval(
            [anchor_idx], bar_ret, composite, ofi_mat, rv, regimes,
            oos_split=oos_split, interval=interval, market=canon_mkt,
            allow_short=allow_short, rebal_step=rebal_step, high_vol_scale=high_vol_scale,
            fee_rate=fee_rate, slip_rate=slip_rate, fund_per_bar=fund_per_bar,
            timestamps=ts, max_gross_leverage=eff_max_lev, active_mask=eff_active_mask,
        )
        non_btc_multi = _run_subset_cta_eval(
            non_anchor_indices, bar_ret, composite, ofi_mat, rv, regimes,
            oos_split=oos_split, interval=interval, market=canon_mkt,
            allow_short=allow_short, rebal_step=rebal_step, high_vol_scale=high_vol_scale,
            fee_rate=fee_rate, slip_rate=slip_rate, fund_per_bar=fund_per_bar,
            timestamps=ts, max_gross_leverage=eff_max_lev, active_mask=eff_active_mask,
        )

    is_sr = m_hifi_is["sharpe"]
    oos_sr = m_hifi_oos["sharpe"]
    oos_retention_pct = round(max(-100.0, min(200.0, (oos_sr / is_sr) * 100.0)), 1) if is_sr > 0.3 else (100.0 if oos_sr >= is_sr else 0.0)
    # OOS 闸门必须先验样本量、检验纯 OOS DSR（非全样本 DSR）并要求独立 Walk-Forward 通过
    min_oos_days = _min_required_oos_days(interval)
    oos_days = float(m_hifi_oos.get("sample_days") or 0.0)
    oos_sample_sufficient = bool(oos_days >= min_oos_days and not bool(m_hifi_oos.get("short_window_warning")))
    passed_oos_gate = bool(
        oos_sample_sufficient
        and oos_sr >= 0.5
        and float(m_hifi_oos["max_drawdown_pct"]) <= 18.0
        and float(m_hifi_oos["dsr_prob"]) >= 0.55
        and walk_forward["sample_region"] == "oos_20"
        and bool(walk_forward["wf_passed"])
    )

    eq_raw = np.cumprod(1.0 + np.clip(ret_raw, -1.0, 5.0))
    eq_brg = np.cumprod(1.0 + np.clip(ret_bridge, -1.0, 5.0))
    eq_hifi = np.cumprod(1.0 + np.clip(ret_hifi, -1.0, 5.0))
    stride = max(1, int(math.ceil((T - 26) / 280)))
    sample_indices = list(range(26, T, stride))
    if T > 26 and (not sample_indices or sample_indices[-1] != T - 1):
        sample_indices.append(T - 1)
    curves = []
    prev_sample_i: int | None = None
    for i in sample_indices:
        if prev_sample_i is None:
            interval_turn = float(turn_hifi[i])
        else:
            interval_turn = float(np.sum(turn_hifi[prev_sample_i + 1 : i + 1]))
        prev_sample_i = i
        curves.append({
            "t": int(ts[i]),
            "is_oos": i >= oos_split,
            "fast_eq": round(float(eq_raw[i]), 5),
            "bridge_eq": round(float(eq_brg[i]), 5),
            "hifi_eq": round(float(eq_hifi[i]), 5),
            "hifi_ret": float(ret_hifi[i]),
            "hifi_turn": interval_turn,
            "derivatives_active": bool(deriv_active_causal[i]),
            "carry_source": carry_source_series[i],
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

    # 实时当期目标仓位（直接基于最新完整收盘 bar T-1 求解，仅使用截至最新可得 bar 的信息）
    sig_idx = T - 1
    sc_live = composite[sig_idx]
    ofi_live = ofi_mat[sig_idx]
    reg_live = regimes[sig_idx]
    fr_live = fr_bps_mat[sig_idx]
    oi_live = oi_z_mat[sig_idx]
    deriv_live_on = bool(deriv_active_causal[sig_idx])
    live_active_row = eff_active_mask[sig_idx]
    live_active_indices = [j for j in range(N) if bool(live_active_row[j])]
    k_slots_live = (
        max(1, min((len(live_active_indices) // 2) if allow_short else len(live_active_indices), int(top_k)))
        if live_active_indices
        else 1
    )
    ord_live = sorted(live_active_indices, key=lambda idx: float(sc_live[idx]))
    cand_long_live = set(ord_live[-max(k_slots_live + 1, 2):]) if ord_live else set()
    cand_short_live = set(ord_live[:max(k_slots_live + 1, 2)]) if (allow_short and ord_live) else set()
    thr_live = 0.35 if reg_live == "range" else 0.20
    alpha_live = np.zeros(N, dtype=np.float64)
    for j in live_active_indices:
        if j in cand_long_live and sc_live[j] > thr_live and ofi_live[j] > -0.18:
            if fo_filter_mode == "breakout_moderate_oi_cool_fr" and deriv_live_on:
                if fr_live[j] >= 4.0 or oi_live[j] < -0.25 or oi_live[j] > 2.5:
                    continue
            raw_a = sc_live[j] * (1.0 + 0.25 * max(0.0, ofi_live[j]))
            if use_mtf:
                if mtf_dir[sig_idx, j] < 0:
                    raw_a *= 0.75
                else:
                    raw_a *= 1.0 + 0.18 * max(0.0, float(mtf_score[sig_idx, j]))
            if deriv_live_on:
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
            if fo_filter_mode == "breakout_moderate_oi_cool_fr" and deriv_live_on:
                if fr_live[j] <= -4.0 or oi_live[j] < -0.25 or oi_live[j] > 2.5:
                    continue
            raw_a = sc_live[j] * (1.0 + 0.25 * max(0.0, -ofi_live[j]))
            if use_mtf:
                if mtf_dir[sig_idx, j] > 0:
                    raw_a *= 0.75
                else:
                    raw_a *= 1.0 + 0.18 * max(0.0, float(-mtf_score[sig_idx, j]))
            if deriv_live_on:
                if fr_live[j] <= -5.0:
                    raw_a *= 0.55
                elif fr_live[j] >= 2.0:
                    raw_a *= 1.12
                if oi_live[j] > 0.6:
                    raw_a *= 1.10
                elif oi_live[j] < -1.0:
                    raw_a *= 0.85
            alpha_live[j] = raw_a

    # 融合实盘期 Carry 腿，避免实盘空跑震荡期
    carry_live_vec = np.where(live_active_row, carry_mat[sig_idx], 0.0)
    if not allow_short:
        carry_live_vec = np.maximum(0.0, carry_live_vec)
    if eff_w_carry > 0.0:
        c_live_blend = min(0.40, eff_w_carry * (1.25 if reg_live == "range" else (0.70 if reg_live == "high_vol" else 0.90)))
        alpha_live = (1.0 - c_live_blend) * alpha_live + c_live_blend * carry_live_vec

    ret_win_live_full = bar_ret[max(0, T - 60) : T]
    live_prev_vec, live_prev_source = _resolve_live_prev_weights(
        syms, cur_w_hifi, live_prev_weights, eff_rebal_mode
    )
    live_prev_vec = np.where(live_active_row, live_prev_vec, 0.0)
    eff_live_turnover_penalty = (
        0.90 if (eff_rebal_mode == "gp_dynamic" or live_prev_weights is not None) else 0.0
    )
    live_w = np.zeros(N, dtype=np.float64)
    live_w_bridge = np.zeros(N, dtype=np.float64)
    live_cluster_diag: dict[str, Any] = {
        "cluster_count": 0,
        "max_cluster_size": 0,
        "effective_n_bets": 0.0,
        "mean_abs_corr": 0.0,
        "crowding_haircut_pct": 0.0,
    }
    if live_active_indices:
        live_act_arr = np.array(live_active_indices, dtype=np.int64)
        ret_win_live_act = ret_win_live_full[:, live_act_arr]
        live_w_act, live_cluster_diag = _solve_math_risk_bridge_weights(
            alpha_live[live_act_arr],
            live_prev_vec[live_act_arr],
            ret_win_live_act,
            allow_short=allow_short,
            risk_aversion=4.5,
            turnover_penalty=eff_live_turnover_penalty,
            shrinkage=0.35,
            max_single_weight=0.35,
            corr_cluster_threshold=eff_cluster_thr,
            enable_cluster_decrowd=True,
            return_diagnostics=True,
            gp_alpha=cta_gp_alpha,
            gp_aim_discount=cta_gp_aim_disc,
        )
        live_w[live_act_arr] = live_w_act
        live_w_bridge[live_act_arr] = live_w_act
    if enable_alphax_tactical:
        tac_live = live_w * ax_mult[sig_idx]
        g_orig_l = float(np.sum(np.abs(live_w)))
        g_new_l = float(np.sum(np.abs(tac_live)))
        if g_orig_l > 1e-6 and g_new_l > 1e-6:
            live_w = tac_live * (g_orig_l / g_new_l)
    if live_active_indices:
        live_act_arr = np.array(live_active_indices, dtype=np.int64)
        ret_win_live_act_v = ret_win_live_full[:, live_act_arr]
        cov_lw_live = _estimate_lw_cov(ret_win_live_act_v, live_act_arr.size, shrinkage=0.35)
        lw_act = live_w[live_act_arr]
        port_var_live = float(lw_act @ cov_lw_live @ lw_act)
        g_unit_live = float(np.sum(np.abs(lw_act)))
        port_ret_win_live = (
            ret_win_live_act_v @ (lw_act / g_unit_live)
            if g_unit_live > 1e-9
            else np.zeros(ret_win_live_act_v.shape[0], dtype=np.float64)
        )
    else:
        port_var_live = 0.0
        port_ret_win_live = np.zeros(ret_win_live_full.shape[0], dtype=np.float64)
    port_rv_live = math.sqrt(max(port_var_live, 1e-10) * bpy)
    vol_sc_live = min(eff_max_lev, max(0.30, float(target_vol_ann) / max(port_rv_live, 0.06)))
    s_vol_live = float(np.std(port_ret_win_live[-12:])) if port_ret_win_live.size >= 12 else float(np.std(port_ret_win_live))
    b_vol_live = max(1e-8, float(np.std(port_ret_win_live)))
    tail_live = compute_extreme_vol_deleverage_scale(
        port_rv_live,
        float(target_vol_ann),
        short_long_vol_ratio=(s_vol_live / b_vol_live) if port_ret_win_live.size >= 12 else 1.0,
        mean_abs_corr=float(live_cluster_diag.get("mean_abs_corr", 0.0)),
    )
    reg_sc_live = float(high_vol_scale) if reg_live == "high_vol" else (0.70 if reg_live == "range" else 1.0)
    live_w *= vol_sc_live * reg_sc_live * float(tail_live["tail_scale"])
    live_w = np.where(live_active_row, live_w, 0.0)
    # 对齐回测换手死区缓冲（No-Trade Band）：单标的变动低于阈值时维持上一期持仓
    if band_thr > 0.0:
        for j in range(N):
            if not bool(live_active_row[j]):
                continue
            if abs(live_w[j] - live_prev_vec[j]) < band_thr:
                live_w[j] = live_prev_vec[j]
    live_gross_after = float(np.sum(np.abs(live_w)))
    if eff_max_lev > 0.0 and live_gross_after > eff_max_lev:
        live_w *= eff_max_lev / live_gross_after
    live_w = np.where(live_active_row, live_w, 0.0)

    # 正交 Carry 与动量相关系数审计
    mom_carry_corr = 0.0
    if mom_history_vecs and carry_history_vecs:
        mv_flat = np.concatenate(mom_history_vecs)
        cv_flat = np.concatenate(carry_history_vecs)
        if mv_flat.size >= 8 and float(np.std(mv_flat)) > 1e-9 and float(np.std(cv_flat)) > 1e-9:
            c_mat = np.corrcoef(mv_flat, cv_flat)
            if np.isfinite(c_mat[0, 1]):
                mom_carry_corr = float(c_mat[0, 1])

    saved_exec_cost = max(0.0, taker_baseline_cost_total - actual_exec_cost_total)
    avg_saved_turn_bps = (saved_exec_cost / max(rebal_turns_cum, 1e-6)) * 1e4 if rebal_turns_cum > 1e-6 else 0.0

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
        "elite_injected_ids": elite_injected_ids,
        "full_cov_vol_targeting": True,
        "alphax_tactical_enabled": bool(enable_alphax_tactical),
        "alphax_stops_triggered": int(ax_stops_triggered),
        "multi_horizon_enabled": bool(use_mtf),
        "derivatives_active": bool(deriv_active_causal[-1]),
        "funding_intervals_sec": funding_iv_map,
        "pit_mask_applied": bool(pit_mask is not None),
        "funding_oi_filter_mode": fo_filter_mode,
        "derivatives_coverage_pct": round(float(deriv_cov_causal[-1]) * 100.0, 1),
        "funding_crowding_damped_count": int(funding_crowding_damped),
        "pyramiding_enabled": bool(enable_alphax_tactical and enable_pyramiding),
        "pyramiding_adds_count": int(pyramiding_adds),
        "max_gross_leverage": round(eff_max_lev, 2),
        "walk_forward": walk_forward,
        "market": market,
        "canonical_market": canon_mkt,
        "interval": interval,
        "bars_per_year": float(bpy),
        "oos_bar_returns": [float(x) for x in ret_hifi[oos_split:]],
        "oos_bar_turnover": [float(x) for x in turn_hifi[oos_split:]],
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
            "oi_funding": round(eff_w_oi_fr / w_sum, 3),
            "orthogonal_carry": round(eff_w_carry, 3),
        },
        "n_trials_dsr": int(eff_trials_dsr),
        "portfolio_risk_layer": {
            "corr_cluster_threshold": round(eff_cluster_thr, 2),
            "avg_effective_n_bets": round(float(np.mean(cluster_eff_bets_samples)), 2) if cluster_eff_bets_samples else 0.0,
            "latest_effective_n_bets": float(live_cluster_diag.get("effective_n_bets", 0.0)),
            "latest_cluster_count": int(live_cluster_diag.get("cluster_count", 0)),
            "avg_crowding_haircut_pct": round(float(np.mean(cluster_haircut_samples)), 2) if cluster_haircut_samples else 0.0,
            "extreme_vol_triggers": int(extreme_vol_triggers),
            "corr_crisis_triggers": int(corr_crisis_triggers),
        },
        "orthogonal_carry_attribution": {
            "enabled": bool(eff_w_carry > 0.0),
            "w_carry": round(eff_w_carry, 3),
            "carry_source": carry_source,
            "momentum_vs_carry_corr": round(mom_carry_corr, 3),
            "range_active_bars": int(carry_range_active_bars),
            "carry_leg_cum_ret_pct": round(carry_contrib_cum * 100.0, 2),
        },
        "execution_optimization": {
            "maker_execution_mode": bool(maker_execution_mode),
            "taker_baseline_cost_pct": round(taker_baseline_cost_total * 100.0, 3),
            "maker_twap_cost_pct": round(actual_exec_cost_total * 100.0, 3),
            "deterministic_saved_pct": round(saved_exec_cost * 100.0, 3),
            "avg_saved_per_turn_bps": round(avg_saved_turn_bps, 2),
            "pin_windows_guarded": int(pin_windows_guarded),
        },
        "paper_kernels": {
            "rebalance_mode": eff_rebal_mode,
            "gp_params": gp_cta_params,
            "trend_response_mode": eff_trend_resp,
            "overheat_damped_bar_pct": overheat_damped_bar_pct,
            "live_gp_applied": bool(eff_rebal_mode == "gp_dynamic" and cta_gp_alpha is not None),
            "live_prev_weights_source": live_prev_source,
            "live_prev_weights": {
                syms[j]: round(float(live_prev_vec[j]), 6)
                for j in range(N)
                if abs(live_prev_vec[j]) > 1e-9
            },
            "live_bridge_weights": {
                syms[j]: round(float(live_w_bridge[j]), 6)
                for j in range(N)
                if abs(live_w_bridge[j]) > 1e-9
            },
            "live_target_weights": {
                syms[j]: round(float(live_w[j]), 6)
                for j in range(N)
                if abs(live_w[j]) > 1e-9
            },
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
            "note_cn": f"多资产对照实验：同一套纯数学微观 CTA 规则分别跑在 {anchor_sym} 单资产 vs 非 {anchor_sym} 多资产池 vs 截面选强×微观 CTA 联合全池。",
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
            "oos_dsr_prob": float(m_hifi_oos["dsr_prob"]),
            "wf_passed": bool(walk_forward["wf_passed"]),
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
        "regime_breakdown": decompose_strategy_by_regime(ret_hifi[26:], regimes[26:], interval=interval, market=canon_mkt),
        "latest_live_allocation": latest_live_positions,
        "latest_sim_allocation": latest_positions,
        "curves": curves,
    }


def run_cross_market_blind_validation(
    source_panel: Mapping[str, Sequence[dict[str, Any]]],
    target_panel: Mapping[str, Sequence[dict[str, Any]]],
    *,
    source_market: str = "tradfi",
    target_market: str = "crypto",
    interval: str = "15m",
    frozen_recipe: Mapping[str, Any] | None = None,
    validation_scope: str = "auto",
) -> dict[str, Any]:
    """跨市场/跨品种「一字不改」空间盲测验证（Pillar C）。

    在源市场定死所有超参数（冻结指纹 SHA-256），一字不改地直接运行到从未参与调参的对侧市场。
    仅切换目标市场物理交易规则（是否允许做空与市场基础费率/资金成本制度），用于冷酷鉴别普适 CTA
    物理规律 vs 单一市场历史噪音过拟合。
    """
    rcp = dict(frozen_recipe or {})
    frozen_params = {
        "top_k": int(rcp.get("top_k", 3)),
        "w_csmom": float(rcp.get("w_csmom", 0.35)),
        "w_tsmom": float(rcp.get("w_tsmom", 0.35)),
        "w_orderflow": float(rcp.get("w_orderflow", 0.20)),
        "w_oi_fr": float(rcp.get("w_oi_fr", 0.10)),
        "w_carry": float(rcp.get("w_carry", 0.15)),
        "rebalance_bars": int(rcp.get("rebalance_bars", 6)),
        "no_trade_band": float(rcp.get("no_trade_band", 0.04)),
        "mtf_trend_filter": bool(rcp.get("mtf_trend_filter", True)),
        "target_vol_ann": float(rcp.get("target_vol_ann", 0.25)),
        "high_vol_scale": float(rcp.get("high_vol_scale", 0.35)),
        "corr_cluster_threshold": float(rcp.get("corr_cluster_threshold", 0.70)),
        "rebalance_mode": str(rcp.get("rebalance_mode", "qp_static")),
        "trend_response_mode": str(rcp.get("trend_response_mode", "tanh")),
        "recency_gate": bool(rcp.get("recency_gate", False)),
        "elite_blend_weight": float(rcp.get("elite_blend_weight", 0.28)),
        "elite_factor_formulas": [
            dict(f) for f in (rcp.get("elite_factor_formulas") or []) if isinstance(f, Mapping)
        ],
    }
    fp_sha256 = hashlib.sha256(
        json.dumps(frozen_params, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]

    src_mkt = canonicalize_market(source_market)
    tgt_mkt = canonicalize_market(target_market)
    if validation_scope == "same_domain_out_of_pool" or (validation_scope == "auto" and src_mkt == tgt_mkt):
        eff_scope = "same_domain_out_of_pool"
        is_hard_gate = True
    elif validation_scope == "cross_asset_reference":
        eff_scope = "cross_asset_reference"
        is_hard_gate = False
    else:
        eff_scope = "cross_market_universal"
        is_hard_gate = True
    is_same_domain = eff_scope == "same_domain_out_of_pool"

    src_res = run_pure_math_cta_pipeline(
        source_panel,
        market=src_mkt,
        interval=interval,
        allow_short=(src_mkt == "crypto"),
        fast_mode=True,
        **frozen_params,
    )
    if not src_res.get("ok"):
        return {"ok": False, "error": f"源市场 ({src_mkt}) 面板不足: {src_res.get('error', '')}"}

    tgt_res = run_pure_math_cta_pipeline(
        target_panel,
        market=tgt_mkt,
        interval=interval,
        allow_short=(tgt_mkt == "crypto"),
        fast_mode=True,
        **frozen_params,
    )
    if not tgt_res.get("ok"):
        return {"ok": False, "error": f"对侧盲测市场 ({tgt_mkt}) 面板不足: {tgt_res.get('error', '')}"}

    src_oos = src_res.get("stage_b_oos_20") or {}
    src_full = src_res.get("stage_b_hifi_full") or {}
    tgt_oos = tgt_res.get("stage_b_oos_20") or {}
    tgt_full = tgt_res.get("stage_b_hifi_full") or {}

    tgt_full_sr = float(tgt_full.get("sharpe") or 0.0)
    tgt_oos_sr = float(tgt_oos.get("sharpe") or 0.0)
    tgt_mdd = float(tgt_full.get("max_drawdown_pct") or 99.0)
    src_full_sr = float(src_full.get("sharpe") or 0.0)

    # 普适存活门槛：对侧盲测全段与尾部 OOS 不能崩溃，且回撤受控
    passed = bool((tgt_full_sr > 0.0 or (tgt_oos_sr > 0.15 and tgt_full_sr >= -0.05)) and tgt_mdd <= 22.0)
    retention = (
        max(-1.0, min(2.0, tgt_full_sr / max(abs(src_full_sr), 0.25)))
        if passed
        else max(-1.0, tgt_full_sr / max(abs(src_full_sr), 0.5))
    )
    gen_score = round(max(0.0, min(100.0, 50.0 + tgt_full_sr * 25.0 + tgt_oos_sr * 15.0 - max(0.0, tgt_mdd - 8.0) * 1.8)), 1)

    if passed:
        verdict_code = "SAME_DOMAIN_POOL_PASSED" if is_same_domain else "UNIVERSAL_CTA_PASSED"
        if is_same_domain:
            verdict_cn = f"通过同域跨池空间盲测（{src_mkt.upper()} 独立未见过标的池参数零改动 · 盲测夏普 {tgt_full_sr:.2f} / MaxDD {tgt_mdd:.1f}%）"
            verdict_en = f"Passed same-domain out-of-pool blind test ({src_mkt.upper()} unseen symbols frozen Sharpe {tgt_full_sr:.2f} / MaxDD {tgt_mdd:.1f}%)"
        else:
            verdict_cn = f"通过跨市场空间盲测（{src_mkt.upper()} → {tgt_mkt.upper()} 参数零改动 · 对侧盲测夏普 {tgt_full_sr:.2f} / MaxDD {tgt_mdd:.1f}%）"
            verdict_en = f"Passed zero-retune cross-market blind test ({src_mkt.upper()} -> {tgt_mkt.upper()} frozen Sharpe {tgt_full_sr:.2f} / MaxDD {tgt_mdd:.1f}%)"
    else:
        if eff_scope == "same_domain_out_of_pool":
            verdict_code = "SAME_DOMAIN_OVERFIT_REJECTED"
            verdict_cn = f"同域跨池盲测枪毙（{src_mkt.upper()} 参数移至独立未见过标的池后夏普跌至 {tgt_full_sr:.2f} / 回撤 {tgt_mdd:.1f}% · 判定为局部标的过拟合）"
            verdict_en = f"Rejected by same-domain out-of-pool blind test ({src_mkt.upper()} unseen symbols Sharpe {tgt_full_sr:.2f} / MaxDD {tgt_mdd:.1f}%)"
        elif eff_scope == "cross_market_universal":
            verdict_code = "SINGLE_MARKET_OVERFIT_REJECTED"
            verdict_cn = f"跨市场盲测枪毙（{src_mkt.upper()} 参数移至 {tgt_mkt.upper()} 后夏普跌至 {tgt_full_sr:.2f} / 回撤 {tgt_mdd:.1f}% · 判定为过拟合）"
            verdict_en = f"Rejected by zero-retune cross-market blind test ({src_mkt.upper()} -> {tgt_mkt.upper()} Sharpe {tgt_full_sr:.2f} / MaxDD {tgt_mdd:.1f}%)"
        else:
            verdict_code = "CROSS_ASSET_DIAGNOSTIC_DIVERGENCE"
            verdict_cn = f"跨资产普适性诊断偏离（{src_mkt.upper()} → {tgt_mkt.upper()} 资产制度不同，对侧夏普 {tgt_full_sr:.2f} / 回撤 {tgt_mdd:.1f}%，仅作诊断参考不误杀同域方案）"
            verdict_en = f"Cross-asset diagnostic divergence ({src_mkt.upper()} -> {tgt_mkt.upper()} Sharpe {tgt_full_sr:.2f} / MaxDD {tgt_mdd:.1f}% — reference only)"

    return {
        "ok": True,
        "source_market": src_mkt,
        "target_market": tgt_mkt,
        "validation_scope": eff_scope,
        "is_hard_gate": is_hard_gate,
        "interval": interval,
        "frozen_params_sha256": fp_sha256,
        "frozen_params": frozen_params,
        "cross_market_passed": passed,
        "verdict_code": verdict_code,
        "spatial_generalization_score": gen_score,
        "sharpe_transfer_ratio": round(retention, 3),
        "verdict_cn": verdict_cn,
        "verdict_en": verdict_en,
        "source_metrics": {
            "bars": int(src_res.get("total_bars") or 0),
            "full_sharpe": float(src_full.get("sharpe") or 0.0),
            "full_return_pct": float(src_full.get("total_return_pct") or 0.0),
            "oos_sharpe": float(src_oos.get("sharpe") or 0.0),
            "max_drawdown_pct": float(src_full.get("max_drawdown_pct") or 0.0),
        },
        "target_metrics": {
            "bars": int(tgt_res.get("total_bars") or 0),
            "full_sharpe": tgt_full_sr,
            "full_return_pct": float(tgt_full.get("total_return_pct") or 0.0),
            "oos_sharpe": tgt_oos_sr,
            "oos_return_pct": float(tgt_oos.get("total_return_pct") or 0.0),
            "max_drawdown_pct": tgt_mdd,
        },
    }
