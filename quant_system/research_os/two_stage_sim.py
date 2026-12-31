"""PrismQuant Research OS — 两阶段回测与微结构仿真对比引擎。

显式拆开两个不可混淆的研究阶段（量化模型与实盘微观执行风控边界）：
- Stage A · Fast Backtest（向量化快速粗筛）：仅用于秒级验证逻辑方向，不模拟队列/冲击滑点/执行延迟/资金费率/风控降仓；
- Stage B · High-Fidelity Simulation（实盘微结构仿真）：逐 bar 订单事件仿真，计入 1-bar 执行延迟、
  Maker/Taker 费率分层、平方根市场冲击滑点、限价队列排位成交率、资金费率/借券持有成本、
  波动率目标缩放、HMM `high_vol` 降杠杆保护、单日最大回撤熔断及 DSR（Deflated Sharpe Ratio）多重检验惩罚。
"""

from __future__ import annotations

import math
import threading
import time
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

import numpy as np

_NESTED_WF_HMM_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
_NESTED_WF_HMM_CACHE_LOCK = threading.Lock()
_NESTED_WF_HMM_CACHE_MAX = 128


def _fit_nested_fold_hmm_cached(
    fold_candles: Sequence[dict[str, Any]],
    *,
    interval: str,
    market: str,
    train_end: int,
) -> dict[str, Any]:
    """按折前缀 K 线完整 SHA-256 指纹缓存嵌套扩张窗口因果 HMM（零未来泄漏，热态切换因子零重复拟合）。"""
    canon_mkt = canonicalize_market(market)
    norm_iv = str(interval or "15m").strip().lower()
    fp = compute_candles_fingerprint(fold_candles)
    key = (fp, len(fold_candles), norm_iv, canon_mkt, int(train_end))
    with _NESTED_WF_HMM_CACHE_LOCK:
        hit = _NESTED_WF_HMM_CACHE.get(key)
        if hit is not None:
            return hit
    res = fit_hmm_regimes(
        fold_candles,
        interval=norm_iv,
        market=canon_mkt,
        train_end=int(train_end),
        causal_only=True,
    )
    if res.get("ok"):
        with _NESTED_WF_HMM_CACHE_LOCK:
            _NESTED_WF_HMM_CACHE[key] = res
            if len(_NESTED_WF_HMM_CACHE) > _NESTED_WF_HMM_CACHE_MAX:
                for stale in list(_NESTED_WF_HMM_CACHE)[: len(_NESTED_WF_HMM_CACHE) - _NESTED_WF_HMM_CACHE_MAX]:
                    _NESTED_WF_HMM_CACHE.pop(stale, None)
    return res

from quant_system.research_os.factor_lab import compile_and_eval_factor
from quant_system.research_os.hmm_regime import (
    REGIME_LABELS,
    _bars_per_year,
    _lag_one_correlation,
    annual_trading_days,
    canonicalize_market,
    compute_candles_fingerprint,
    compute_regimes_fingerprint,
    decompose_strategy_by_regime,
    fit_hmm_regimes,
)
from quant_system.research_os.orderflow_features import _safe_float, extract_microstructure_features
from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio


def resolve_market_friction_defaults(market: str) -> dict[str, float]:
    """按市场域返回真实微观摩擦默认值（美股 0 佣金+微监管费+真实盘口点差/冲击；加密 VIP0+资金费率）。"""
    canon = canonicalize_market(market)
    if canon == "tradfi":
        return {
            "taker_fee_bps": 0.5,
            "maker_fee_bps": 0.2,
            "base_spread_bps": 1.5,
            "impact_coeff": 1.2,
            "funding_annual_bps": 0.0,
        }
    return {
        "taker_fee_bps": 5.0,
        "maker_fee_bps": 2.0,
        "base_spread_bps": 2.0,
        "impact_coeff": 1.6,
        "funding_annual_bps": 900.0,
    }


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _bar_duration_seconds(interval: str, market: str = "crypto") -> float:
    """返回单根 K 线有效交易时长（秒），用于与执行时长一致的追价扩散模型（P1-10）。"""
    iv = str(interval or "15m").strip().lower()
    canon_mkt = canonicalize_market(market)
    if iv == "1d":
        return 23_400.0 if canon_mkt == "tradfi" else 86_400.0
    if iv == "1w":
        return (5.0 * 23_400.0) if canon_mkt == "tradfi" else (7.0 * 86_400.0)
    if iv == "1mo":
        return (21.0 * 23_400.0) if canon_mkt == "tradfi" else (30.0 * 86_400.0)
    table = {
        "1m": 60.0,
        "3m": 180.0,
        "5m": 300.0,
        "15m": 900.0,
        "30m": 1_800.0,
        "1h": 3_600.0,
        "2h": 7_200.0,
        "4h": 14_400.0,
    }
    return table.get(iv, 900.0)


def _chase_exec_horizon_seconds(interval: str, market: str = "crypto") -> float:
    """返回队列错失后撤单并完成追价执行的典型时长（秒），与周期匹配且有物理含义。"""
    iv = str(interval or "15m").strip().lower()
    canon_mkt = canonicalize_market(market)
    if iv == "1d":
        return 1_800.0 if canon_mkt == "tradfi" else 3_600.0
    if iv == "1w":
        return 3_600.0 if canon_mkt == "tradfi" else 7_200.0
    table = {
        "1m": 20.0,
        "3m": 45.0,
        "5m": 75.0,
        "15m": 180.0,
        "30m": 300.0,
        "1h": 480.0,
        "2h": 720.0,
        "4h": 1_200.0,
    }
    return table.get(iv, 180.0)


def compute_chase_slippage_bps(
    base_spread_bps: float,
    sigma_bps: float,
    bar_hl_bps: float,
    *,
    interval: str = "15m",
    market: str = "crypto",
    exec_horizon_sec: float | None = None,
) -> float:
    """基于执行时长扩散模型的队列错失追价滑点（bps），无无依据硬上限（修复 P1-10）。

    物理结构：
        chase_bps = base_spread_bps + sqrt(tau_exec / T_bar) * local_sigma_bps
    其中 local_sigma_bps = 0.5 * sigma_bps + 0.5 * (bar_hl_bps / (2 * sqrt(ln 2)))
    （条件波动率与无偏 Parkinson 区间波动率的等权估计）。
    - 高波动时随真实波动率线性增长，绝不以 8bp / 12% sigma 硬封顶漏计滑点；
    - 低波动时自然收敛至 base_spread_bps，不错误放大点差。
    """
    sp = max(0.0, float(base_spread_bps))
    sig = max(0.0, float(sigma_bps))
    hl = max(0.0, float(bar_hl_bps))
    bar_sec = max(1.0, _bar_duration_seconds(interval, market=market))
    tau_sec = (
        max(1.0, min(bar_sec, float(exec_horizon_sec)))
        if exec_horizon_sec is not None
        else min(bar_sec, _chase_exec_horizon_seconds(interval, market=market))
    )
    time_scale = math.sqrt(tau_sec / bar_sec)
    parkinson_sigma_bps = hl / (2.0 * math.sqrt(math.log(2.0)))
    local_sigma_bps = 0.5 * sig + 0.5 * parkinson_sigma_bps
    return float(sp + time_scale * local_sigma_bps)


def _validate_precomputed_hmm(
    precomputed_hmm: Mapping[str, Any] | None,
    *,
    candles: Sequence[dict[str, Any]],
    interval: str,
    market: str,
    oos_split: int,
) -> tuple[bool, str]:
    """严格验证预计算 HMM 的因果性、训练截点与完整来源指纹（修复 P1-11）。"""
    if not isinstance(precomputed_hmm, Mapping):
        return False, "missing"
    if precomputed_hmm.get("ok") is not True:
        return False, "not_ok"
    if precomputed_hmm.get("causal_mode") is not True:
        return False, "non_causal_mode"
    regimes = precomputed_hmm.get("regimes")
    n = len(candles)
    if not isinstance(regimes, Sequence) or isinstance(regimes, (str, bytes)) or len(regimes) != n:
        return False, "length_mismatch"
    if int(precomputed_hmm.get("count") or -1) != n:
        return False, "count_mismatch"

    fit_end_raw = precomputed_hmm.get("train_end_idx")
    if fit_end_raw is None or isinstance(fit_end_raw, bool):
        return False, "missing_train_end_idx"
    try:
        fit_end = int(fit_end_raw)
    except (TypeError, ValueError):
        return False, "invalid_train_end_idx"
    if fit_end < 24 or fit_end > int(oos_split) or fit_end >= n:
        return False, "train_end_exceeds_oos_split"

    canon_mkt = canonicalize_market(market)
    hmm_mkt_raw = precomputed_hmm.get("market")
    if not hmm_mkt_raw or canonicalize_market(str(hmm_mkt_raw)) != canon_mkt:
        return False, "market_mismatch"

    norm_iv = str(interval or "15m").strip().lower()
    hmm_iv = str(precomputed_hmm.get("interval") or "").strip().lower()
    if not hmm_iv or hmm_iv != norm_iv:
        return False, "interval_mismatch"

    expected_candles_fp = compute_candles_fingerprint(candles)
    if str(precomputed_hmm.get("candles_fingerprint") or "") != expected_candles_fp:
        return False, "candles_fingerprint_mismatch"

    valid_labels = set(REGIME_LABELS)
    reg_list = [str(r) for r in regimes]
    if any(r not in valid_labels for r in reg_list):
        return False, "invalid_regime_label"

    expected_prov_hash = compute_regimes_fingerprint(
        reg_list,
        candles_fingerprint=expected_candles_fp,
        market=canon_mkt,
        interval=norm_iv,
        train_end_idx=fit_end,
        causal_mode=True,
    )
    if str(precomputed_hmm.get("provenance_hash") or "") != expected_prov_hash:
        return False, "provenance_hash_mismatch"

    posteriors = precomputed_hmm.get("posteriors")
    if not isinstance(posteriors, Sequence) or len(posteriors) != n:
        return False, "posteriors_mismatch"
    return True, "accepted"


def _deflated_sharpe_ratio(
    sharpe: float,
    n_obs: int,
    n_trials: int = 12,
    *,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    periods_per_year: float | None = None,
    market: str | None = None,
    is_annualized: bool = True,
) -> float:
    """统一复用 overfit_metrics 的 Bailey & López de Prado (2014) DSR 计算（严格按市场/实际频率还原，修复 P1-5）。"""
    if n_obs < 15 or not math.isfinite(sharpe):
        return 0.0
    res = compute_deflated_sharpe_ratio(
        float(sharpe),
        n_obs=int(n_obs),
        n_trials=max(1, int(n_trials)),
        skewness=float(skewness),
        kurtosis=float(kurtosis),
        periods_per_year=periods_per_year,
        market=market,
        is_annualized=is_annualized,
    )
    return round(float(res.get("dsr_prob") or 0.0), 4)


def _build_calibrated_return_series(
    rets: np.ndarray,
    interval: str,
    *,
    market: str = "crypto",
    timestamps: np.ndarray | Sequence[int] | None = None,
) -> tuple[np.ndarray, float, float, bool]:
    """构造用于校准 Sharpe/Sortino 的同口径收益序列。

    返回: (eval_rets, annualization_factor, sample_days, is_under_3_days)
    规则（修复 Round-2 问题 3）：
    1. 有有效 timestamps 且周期 <= 1d 时按真实交易日/自然日聚合日收益，年化因子为 ann_days；
    2. 无时间戳但 exact_bpd == 1.0（日频 1d）且 n >= 3 时，直接把每根 bar 当一日观测进入日频分支；
    3. 无时间戳且 exact_bpd 为精确大于 1 的整数（如 crypto 15m/1h/4h、tradfi 15m/30m）且满 3 天时，
       按精确整数分块聚合日收益，年化因子为 ann_days；
    4. 对 tradfi 1h (6.5) / 4h (1.625) 等非整数 bars_per_day 及周/月低频且样本 >= 3 天时，
       严禁 round 后硬分组伪造自然日，直接按 bar 级序列配精确年化因子 bpy；
    5. 仅当有效样本时长真正不足 3 天时，标记 is_under_3_days=True。
    """
    n = rets.size
    canon_mkt = canonicalize_market(market)
    bpy = _bars_per_year(interval, market=canon_mkt)
    ann_days = annual_trading_days(canon_mkt)
    exact_bpd = bpy / max(ann_days, 1.0)
    is_exact_int_bpd = exact_bpd >= 1.0 and abs(exact_bpd - round(exact_bpd)) < 1e-6
    int_bpd = int(round(exact_bpd)) if is_exact_int_bpd else 0
    eff_days_est = float(n) / max(exact_bpd, 1e-6)

    # 1) 优先按真实 UTC 自然日 / 美股常规交易日复利聚合日收益
    if timestamps is not None and len(timestamps) >= n and exact_bpd >= 1.0 - 1e-6:
        ts_arr = np.asarray(timestamps[:n], dtype=np.int64)
        if ts_arr.size > 0 and int(np.max(ts_arr)) > 10_000_000_000:
            ts_arr = ts_arr // 1000
        if ts_arr.size > 0 and int(np.max(ts_arr)) > 86400:
            day_ids = ts_arr // 86400
            uniq_days, inv_idx = np.unique(day_ids, return_inverse=True)
            if uniq_days.size >= 3:
                d_list = np.empty(uniq_days.size, dtype=np.float64)
                clipped = np.clip(rets, -0.85, 3.0)
                for di in range(uniq_days.size):
                    d_list[di] = float(np.prod(1.0 + clipped[inv_idx == di]) - 1.0)
                return d_list, ann_days, float(uniq_days.size), False

    # 2) 无有效时间戳时：
    #    - 1d 日频（int_bpd == 1）：每根 bar 即一日，直接与有时间戳路径保持一致；
    #    - 精确整数日内（如 crypto 15m/1h/4h, tradfi 15m/30m）：按精确整数分块聚合；
    #    - 非整数 bars_per_day（如 tradfi 1h=6.5, 4h=1.625）及低频（1w/1mo）：直接 bar 级 sqrt(bpy) 年化
    if is_exact_int_bpd and int_bpd == 1 and n >= 3:
        daily_rets = np.clip(rets, -0.85, 3.0)
        return daily_rets, ann_days, float(n), False

    if is_exact_int_bpd and int_bpd > 1 and n >= int_bpd * 3:
        n_days_blk = n // int_bpd
        mat = rets[: n_days_blk * int_bpd].reshape(n_days_blk, int_bpd)
        daily_rets = np.prod(1.0 + np.clip(mat, -0.85, 3.0), axis=1) - 1.0
        return daily_rets, ann_days, float(daily_rets.size), False

    if n >= 3 and eff_days_est >= 3.0:
        return np.clip(rets, -0.85, 3.0), bpy, eff_days_est, False

    return rets, bpy, max(0.25, eff_days_est), True


def _compute_calibrated_sharpe_and_sortino(
    bar_returns: np.ndarray,
    interval: str,
    *,
    market: str = "crypto",
    timestamps: np.ndarray | Sequence[int] | None = None,
) -> tuple[float, float, float, float, bool]:
    """在同一校准收益序列上同步计算 Sharpe 与 Sortino，彻底保证二者符号一致（修复问题 3 / 问题 5）。

    返回: (calibrated_sharpe, calibrated_sortino, raw_bar_sharpe, sample_days, short_window_warning)
    """
    rets = np.nan_to_num(np.asarray(bar_returns, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    n = rets.size
    canon_mkt = canonicalize_market(market)
    bpy = _bars_per_year(interval, market=canon_mkt)
    if n < 2:
        return 0.0, 0.0, 0.0, 0.0, True

    mu_b = float(np.mean(rets))
    sd_b = float(np.std(rets))
    raw_bar_sharpe = float((mu_b / sd_b) * math.sqrt(bpy)) if sd_b > 1e-12 else 0.0
    raw_bar_sharpe_clamped = max(-15.0, min(15.0, raw_bar_sharpe))

    eval_rets, ann_factor, sample_days, is_under_3d = _build_calibrated_return_series(
        rets, interval, market=canon_mkt, timestamps=timestamps
    )

    if not is_under_3d and eval_rets.size >= 3:
        e_mu = float(np.mean(eval_rets))
        e_sd = float(np.std(eval_rets, ddof=1)) if eval_rets.size > 1 else 0.0
        neg_part = np.minimum(eval_rets, 0.0)
        down_dev = float(math.sqrt(float(np.mean(neg_part * neg_part)))) if eval_rets.size > 0 else 0.0
        if down_dev <= 1e-12:
            down_dev = e_sd

        rho1 = max(-0.25, min(0.65, _lag_one_correlation(eval_rets))) if e_sd > 1e-12 else 0.0
        lo_factor = math.sqrt(max(0.50, 1.0 + 2.0 * rho1))
        shrink = math.sqrt(min(1.0, sample_days / 14.0))
        sqrt_ann = math.sqrt(max(ann_factor, 1.0))

        cal_sr = float(((e_mu / e_sd) * sqrt_ann / lo_factor) * shrink) if e_sd > 1e-12 else 0.0
        cal_so = float(((e_mu / down_dev) * sqrt_ann / lo_factor) * shrink) if down_dev > 1e-12 else 0.0
        cal_sr = max(-8.0, min(8.0, cal_sr))
        cal_so = max(-8.0, min(8.0, cal_so))
        return cal_sr, cal_so, raw_bar_sharpe_clamped, round(sample_days, 1), bool(sample_days < 14.0)

    # 仅真正不足 3 天的超短片段才施加 0.45 强收缩兜底
    shrink = math.sqrt(min(1.0, sample_days / 14.0))
    cal_sr = max(-8.0, min(8.0, raw_bar_sharpe * shrink * 0.45))
    neg_b = np.minimum(rets, 0.0)
    down_b = float(math.sqrt(float(np.mean(neg_b * neg_b)))) if n > 0 else 0.0
    if down_b <= 1e-12:
        down_b = sd_b
    raw_so = float((mu_b / down_b) * math.sqrt(bpy)) if down_b > 1e-12 else 0.0
    cal_so = max(-8.0, min(8.0, raw_so * shrink * 0.45))
    return cal_sr, cal_so, raw_bar_sharpe_clamped, round(sample_days, 1), True


def compute_calibrated_sharpe(
    bar_returns: np.ndarray,
    interval: str,
    *,
    market: str = "crypto",
    timestamps: np.ndarray | Sequence[int] | None = None,
) -> tuple[float, float, float, bool]:
    """日频重采样（或非整数周期精确 bar 级）+ Lo(2002) 一阶自相关修正 + 短样本收缩阻尼夏普。

    返回: (calibrated_sharpe, raw_bar_sharpe, sample_days, short_window_warning)
    """
    cal_sr, _cal_so, raw_sr, sample_days, short_warn = _compute_calibrated_sharpe_and_sortino(
        bar_returns, interval, market=market, timestamps=timestamps
    )
    return cal_sr, raw_sr, sample_days, short_warn


def _vectorized_hysteresis_pos(
    sig_z: np.ndarray,
    ez: float,
    xz: float,
    allow_short: bool,
) -> np.ndarray:
    """稀疏事件加速滞回状态机：与逐根 bar 滞回 100% 数学等价，跳过无变化区间大幅提速 Stage A。"""
    n = sig_z.size
    pos = np.zeros(n, dtype=np.float64)
    if n <= 1:
        return pos
    z_prev = sig_z[:-1]

    # 快速路径：将三类确定事件直接编码，减少 Python 循环分支开销
    # +2: >= ez (必入多/反手多), -2: <= -ez (必入空/反手空), 0: 位于 (-xz, xz) 必平仓
    # 其余只剩 (xz, ez) 仅对空头平仓、(-ez, -xz) 仅对多头平仓
    cur_p = 0.0
    if not allow_short:
        # 纯多头滞回：纯 NumPy 无 Python 循环！
        ev = np.full(n - 1, np.nan, dtype=np.float64)
        ev[z_prev >= ez] = 1.0
        ev[z_prev <= xz] = 0.0
        valid = ~np.isnan(ev)
        if np.any(valid):
            idx = np.where(valid, np.arange(n - 1), 0)
            np.maximum.accumulate(idx, out=idx)
            filled = ev[idx]
            filled[~np.maximum.accumulate(valid)] = 0.0
            pos[1:] = filled
        return pos

    # 双向滞回：当 xz == 0 时也可以无循环；通用情形采用紧致事件跃迁
    enter_long = z_prev >= ez
    enter_short = z_prev <= -ez
    exit_long = z_prev <= xz
    exit_short = z_prev >= -xz
    # 只在可能改变状态的点遍历（对于强单边信号跳过大量持仓中段）
    # 进一步：如果 xz < ez，中间两段仅在反转边缘才需检查
    cand_idx = np.flatnonzero(enter_long | enter_short | exit_long | exit_short)
    if cand_idx.size == 0:
        return pos
    last_i = 0
    for k in cand_idx:
        i = int(k) + 1
        if i > last_i + 1 and cur_p != 0.0:
            pos[last_i + 1 : i] = cur_p
        zp = float(z_prev[k])
        if cur_p == 0.0:
            if zp >= ez:
                cur_p = 1.0
            elif zp <= -ez:
                cur_p = -1.0
        elif cur_p > 0.0:
            if zp <= xz:
                cur_p = -1.0 if zp <= -ez else 0.0
        else:
            if zp >= -xz:
                cur_p = 1.0 if zp >= ez else 0.0
        pos[i] = cur_p
        last_i = i
    if last_i < n - 1 and cur_p != 0.0:
        pos[last_i + 1 :] = cur_p
    return pos


def _compute_perf_stats(
    bar_returns: np.ndarray,
    positions: np.ndarray,
    interval: str,
    *,
    n_trials: int = 12,
    market: str = "crypto",
    timestamps: np.ndarray | Sequence[int] | None = None,
    executed_trades: int | None = None,
    total_turnover_override: float | None = None,
) -> dict[str, Any]:
    rets = np.nan_to_num(bar_returns, nan=0.0, posinf=0.0, neginf=0.0)
    n = rets.size
    canon_mkt = canonicalize_market(market)
    bpy = _bars_per_year(interval, market=canon_mkt)
    eq = np.cumprod(1.0 + np.maximum(rets, -1.0))
    total_ret = float((eq[-1] - 1.0) * 100.0) if n > 0 else 0.0
    years = max(n / max(bpy, 1.0), 1e-4)
    cagr = (math.pow(max(eq[-1], 1e-6), 1.0 / years) - 1.0) * 100.0 if n > 0 and years >= 0.05 else total_ret

    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    dd = (eq / np.maximum(peak, 1e-12)) - 1.0
    max_dd = float(abs(np.min(dd)) * 100.0) if dd.size else 0.0

    sharpe, sortino, raw_bar_sharpe, sample_days, short_warn = _compute_calibrated_sharpe_and_sortino(
        rets, interval, market=canon_mkt, timestamps=timestamps
    )
    calmar = float(cagr / max(max_dd, 0.5)) if max_dd > 0 else sharpe

    dpos = np.abs(np.diff(positions, prepend=0.0))
    trades = int(executed_trades) if executed_trades is not None else int(np.sum(dpos > 1e-6))
    turnover = float(total_turnover_override) if total_turnover_override is not None else float(np.sum(dpos))
    pos_arr = np.asarray(positions, dtype=np.float64)
    prev_pos = np.zeros_like(pos_arr)
    if pos_arr.size > 1:
        prev_pos[1:] = pos_arr[:-1]
    # 计入平仓离场 bar（入 bar 前持仓 prev_pos != 0 或本 bar 产生实际交易收益），避免漏计收盘清仓 bar 的盈亏
    active_mask = (np.abs(pos_arr) > 1e-6) | (np.abs(prev_pos) > 1e-6) | (np.abs(rets) > 1e-12)
    active = rets[active_mask]
    win_rate = float(np.mean(active > 0) * 100.0) if active.size else 0.0
    gains = float(np.sum(active[active > 0])) if active.size else 0.0
    losses = float(abs(np.sum(active[active < 0]))) if active.size else 0.0
    profit_factor = gains / max(losses, 1e-9) if losses > 1e-9 else (3.0 if gains > 0 else 0.0)

    raw_rets_arr = np.asarray(bar_returns, dtype=np.float64)
    finite_rets = raw_rets_arr[np.isfinite(raw_rets_arr)]
    n_obs_dsr = int(finite_rets.size)
    real_skew = 0.0
    real_kurt = 3.0
    if n_obs_dsr >= 8:
        mu_f = float(np.mean(finite_rets))
        centered_f = finite_rets - mu_f
        var_f = float(np.mean(centered_f * centered_f))
        if var_f > 1e-18:
            sd_f = math.sqrt(var_f)
            z_f = centered_f / sd_f
            sk_f = float(np.mean(z_f ** 3))
            ku_f = float(np.mean(z_f ** 4))
            if math.isfinite(sk_f):
                real_skew = sk_f
            if math.isfinite(ku_f) and ku_f >= 1.0:
                real_kurt = ku_f

    # 保守单侧尾部高阶矩：严格计入真实负偏与超额峰度惩罚，不因正偏/轻尾抽样噪声放松过拟合门禁
    dsr_skew = min(0.0, real_skew)
    dsr_kurt = max(3.0, real_kurt)

    return {
        "total_return_pct": round(total_ret, 3),
        "cagr_pct": round(max(-99.9, min(999.0, cagr)), 2),
        "sharpe": round(sharpe, 2),
        "raw_bar_sharpe": round(raw_bar_sharpe, 2),
        "sample_days": sample_days,
        "short_window_warning": short_warn,
        "sortino": round(sortino, 2),
        "calmar": round(max(-15.0, min(15.0, calmar)), 2),
        "max_drawdown_pct": round(max_dd, 2),
        "win_rate_pct": round(win_rate, 1),
        "profit_factor": round(min(99.0, profit_factor), 2),
        "trade_count": trades,
        "total_turnover": round(turnover, 2),
        "n_obs": n_obs_dsr,
        "skewness": round(real_skew, 3),
        "kurtosis": round(real_kurt, 3),
        "dsr_prob": _deflated_sharpe_ratio(
            sharpe,
            n_obs_dsr,
            n_trials=n_trials,
            skewness=dsr_skew,
            kurtosis=dsr_kurt,
            market=canon_mkt,
            periods_per_year=bpy,
        ),
        "equity_curve": eq,
    }


def _has_outer_standardizer(formula: str) -> bool:
    """纯静态语法前缀检测：识别外层已做过因果标准化/截尾的公式，避免强套第二层 Z-score 引发换手爆炸。"""
    s = str(formula or "").strip()
    while s.startswith(("+", "-", "(")) and len(s) > 1:
        if s.startswith("(") and s.endswith(")"):
            s = s[1:-1].strip()
        elif s[0] in ("+", "-"):
            s = s[1:].strip()
        else:
            break
    low = s.lower()
    return low.startswith(("ts_zscore(", "winsorize(", "clip("))


def _build_signal_z(formula: str, fields: dict[str, np.ndarray], signal_direction: int) -> np.ndarray:
    raw = compile_and_eval_factor(formula, fields)
    n = raw.size
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    arr = np.asarray(raw, dtype=np.float64)
    sign_mult = float(1 if signal_direction >= 0 else -1)
    if _has_outer_standardizer(formula):
        # 外层已是因果标准化/限幅量纲：温和截尾保留原半衰期，杜绝 Double Z-score 制造高频洗仓
        z = np.where(np.isfinite(arr), np.clip(arr, -4.5, 4.5), 0.0)
        return z * sign_mult

    w = 60
    # 向量化因果滚动 60 根 Z-score（固定窗口不依赖样本总长，保证严格 OOS 前缀不变性）
    padded = np.concatenate([np.full(w - 1, np.nan, dtype=np.float64), arr])
    win = np.lib.stride_tricks.sliding_window_view(padded, w)
    fin = np.isfinite(win)
    cnt = np.sum(fin, axis=1)
    safe = np.where(fin, win, 0.0)
    mu = np.divide(np.sum(safe, axis=1), np.maximum(cnt, 1), dtype=np.float64)
    diff = np.where(fin, win - mu[:, None], 0.0)
    sd = np.sqrt(np.divide(np.sum(diff * diff, axis=1), np.maximum(cnt, 1), dtype=np.float64))

    z = np.zeros(n, dtype=np.float64)
    valid = np.isfinite(arr) & (cnt >= 8) & (sd > 1e-12)
    z[valid] = np.clip((arr[valid] - mu[valid]) / sd[valid], -4.5, 4.5)
    return z * sign_mult


def _bar_value(bar: Mapping[str, Any], key: str, alias: str) -> float:
    raw = bar.get(key, bar.get(alias))
    value = _safe_float(raw)
    if isinstance(raw, (bool, np.bool_)) or value <= 0:
        return math.nan
    if alias in bar and (isinstance(bar[alias], (bool, np.bool_)) or _safe_float(bar[alias]) != value):
        return math.nan
    return value


def _simulate_stage_a_next_open(
    opens: np.ndarray,
    closes: np.ndarray,
    pos_target: np.ndarray,
    *,
    fast_fee: float,
    close_observed: np.ndarray | None = None,
    start_idx: int = 1,
    end_idx: int | None = None,
    liquidate_end: bool = True,
) -> tuple[np.ndarray, np.ndarray, int, float]:
    """Stage A 统一 Next-Bar Open 执行引擎（与 Stage B 严格对齐信号时点、成交价与收益起点，修复 P0-3 / P1-7）。"""
    n = closes.size
    hi = n if end_idx is None else min(n, int(end_idx))
    lo = max(1, int(start_idx))
    pos_out = np.zeros(n, dtype=np.float64)
    ret_out = np.zeros(n, dtype=np.float64)
    if lo >= hi:
        return pos_out, ret_out, 0, 0.0

    eq = 1.0
    cur_pos = 0.0
    ruined = False
    trades = 0
    turnover = 0.0
    for i in range(lo, hi):
        if ruined:
            pos_out[i] = 0.0
            ret_out[i] = 0.0
            continue
        c_prev = max(float(closes[i - 1]), 1e-12)
        can_fill = math.isfinite(opens[i]) and opens[i] > 1e-12
        o_i = float(opens[i]) if can_fill else c_prev
        c_i = max(float(closes[i]), 1e-12)
        gap_ret = (o_i - c_prev) / c_prev
        intraday_ret = (c_i - o_i) / o_i

        eq_prev = eq
        raw_denom_gap = 1.0 + cur_pos * gap_ret
        if raw_denom_gap <= 0.0:
            ruined = True
            cur_pos = 0.0
            eq = 0.0
            pos_out[i] = 0.0
            ret_out[i] = -1.0
            continue
        eq_open = eq_prev * raw_denom_gap
        w_open_pre = (cur_pos * (1.0 + gap_ret)) / raw_denom_gap
        if abs(w_open_pre) < 1e-12:
            w_open_pre = 0.0

        new_pos = float(pos_target[i]) if can_fill else w_open_pre
        delta = abs(new_pos - w_open_pre)
        if delta > 1e-12:
            trades += 1
            turnover += delta
        fee_cost = delta * fast_fee
        net_fee_mult = 1.0 - fee_cost
        if net_fee_mult <= 0.0:
            ruined = True
            cur_pos = 0.0
            eq = 0.0
            pos_out[i] = 0.0
            ret_out[i] = -1.0
            continue
        eq_after_cost = eq_open * net_fee_mult
        raw_denom_close = 1.0 + new_pos * intraday_ret
        if raw_denom_close <= 0.0:
            ruined = True
            cur_pos = 0.0
            eq = 0.0
            pos_out[i] = 0.0
            ret_out[i] = -1.0
            continue
        eq_close = eq_after_cost * raw_denom_close
        w_close = (new_pos * (1.0 + intraday_ret)) / raw_denom_close
        if abs(w_close) < 1e-12:
            w_close = 0.0
        cur_pos = w_close

        if (can_fill and liquidate_end and i == hi - 1 and abs(cur_pos) > 1e-12
                and (close_observed is None or close_observed[i])):
            liq_d = abs(cur_pos)
            trades += 1
            turnover += liq_d
            liq_mult = 1.0 - liq_d * fast_fee
            if liq_mult <= 0.0:
                ruined = True
                eq_close = 0.0
            else:
                eq_close *= liq_mult
            cur_pos = 0.0

        pos_out[i] = cur_pos
        ret_out[i] = -1.0 if eq_close <= 0.0 else (eq_close / max(eq_prev, 1e-12)) - 1.0
        eq = max(0.0, eq_close)
        if eq <= 0.0:
            ruined = True
            cur_pos = 0.0

    return pos_out, ret_out, trades, turnover


def _causal_rolling_median_notional(bar_notionals: np.ndarray, window: int = 60) -> np.ndarray:
    """严格因果滚动历史中位数成交额：第 i 项仅使用 bar_notionals[max(0, i-window) : i]（绝不含 i 及之后未来成交量）。"""
    n = bar_notionals.size
    out = np.empty(n, dtype=np.float64)
    if n == 0:
        return out
    out[0] = float(bar_notionals[0])
    w = max(1, int(window))
    early_end = min(n, w + 1)
    for i in range(1, early_end):
        out[i] = float(np.median(bar_notionals[:i]))
    if n > early_end:
        win_view = np.lib.stride_tricks.sliding_window_view(bar_notionals[:-1], w)
        # win_view[k] 覆盖 bar_notionals[k : k + w]，对应 bar 索引 i = k + w
        out[w:] = np.median(win_view, axis=1)
    return out


def _run_stage_b_sim_core(
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    vols: np.ndarray,
    rv_14: np.ndarray,
    pos_target: np.ndarray,
    regimes: Sequence[str],
    *,
    interval: str,
    market: str,
    taker_fee_bps: float,
    maker_fee_bps: float,
    base_spread_bps: float,
    impact_coeff: float,
    queue_fill_prob: float,
    funding_annual_bps: float,
    target_vol_ann: float,
    high_vol_scale: float,
    max_dd_halt_pct: float,
    start_idx: int = 1,
    end_idx: int | None = None,
    initial_position: float = 0.0,
    liquidate_end: bool = True,
    funding_rates: np.ndarray | None = None,
    close_observed: np.ndarray | None = None,
    min_hold_bars: int = 0,
) -> dict[str, Any]:
    """Stage B 高保真微结构仿真核心（独立可复用于主仿真与嵌套 Walk-Forward 折边界重置）。

    严格满足：
    - P0-3 / P1-7 / Round-2 问题 1:
      * 订单规模、参与率、排队判定与滑点均严格仅使用 <=i-1 历史数据与开盘当下已知的 open[i]（gap_ret），
        禁止使用当前 bar 未走完的 high[i]/low[i]/close[i]/volume[i] 及全切片未来中位数；
      * 开盘队列命中：在 open[i] 成交，新仓位承担 open[i]->close[i] 盘中收益；
      * 开盘队列错失（追价成交）：在 bar 末 close[i] 完成追价成交，open[i]->close[i] 整段收益严格归属
        开盘前旧仓位 prev_sim（绝不把整段开盘到收盘涨幅白送给未在开盘成交的追价单）；
    - P1-4: 统一 canonicalize_market 与 `_bars_per_year(interval, market=canon_mkt)`，tradfi 0.35 折扣仅应用一次；
    - P1-8: 熔断回撤永久锁定真实历史峰值 `peak_sim`，冷却期满绝不重置高水位；
    - P1-9: 减仓/归零/熔断交易绕过 4% 死区，小残余与样本末强制清零并计入交易笔数；
    - P1-10: 追价滑点使用无硬上限的 `compute_chase_slippage_bps` 执行时长扩散模型（仅用 <=i-1 波动率与区间）。
    """
    n = closes.size
    hi = n if end_idx is None else min(n, int(end_idx))
    lo = max(1, int(start_idx))

    canon_mkt = canonicalize_market(market)
    is_crypto = canon_mkt == "crypto"
    bpy = _bars_per_year(interval, market=canon_mkt)

    pos_sim_list = [0.0] * n
    ret_sim_list = [0.0] * n
    cost_fee_acc = 0.0
    cost_slip_acc = 0.0
    cost_queue_acc = 0.0
    cost_funding_acc = 0.0
    risk_scale_drag_acc = 0.0
    halt_bars = 0
    halt_triggered_count = 0
    queue_misses = 0
    queue_attempts = 0
    executed_trades = 0
    total_turnover = 0.0
    terminal_liq_delta = 0.0

    safe_vols = np.maximum(vols, 1e-6)
    bar_notionals = np.maximum(1.0, closes * safe_vols)
    # 严格因果滚动 60 根历史成交额中位数：第 i 根仅依赖 bar_notionals[:i]，绝不使用未来或整切片中位数
    causal_med_notional_arr = _causal_rolling_median_notional(bar_notionals, window=60)
    sim_order_notional_arr = np.clip(causal_med_notional_arr * 0.002, 5_000.0, 25_000.0)

    funding_per_bar = (float(funding_annual_bps) * 1e-4) / max(bpy, 1.0)
    if canon_mkt == "tradfi":
        funding_per_bar *= 0.35
    _iv_sec_map = {
        "1m": 60.0,
        "3m": 180.0,
        "5m": 300.0,
        "15m": 900.0,
        "30m": 1800.0,
        "1h": 3600.0,
        "2h": 7200.0,
        "4h": 14400.0,
        "1d": 86400.0,
        "1w": 604800.0,
        "1mo": 2592000.0,
    }
    bar_fr_scale = _iv_sec_map.get(str(interval or "1h").strip().lower(), 3600.0) / 28800.0
    # 每根独立选取上期已知费率。缺值沿用配置，明确的零费率仍为零。
    bar_rates = [funding_per_bar] * hi
    if is_crypto and funding_rates is not None and abs(float(funding_annual_bps)) > 1e-12:
        for j, rate in enumerate(funding_rates[:hi]):
            if math.isfinite(rate):
                bar_rates[j] = float(rate) * bar_fr_scale

    sqrt_bpy = math.sqrt(bpy)
    ann_vol_arr = np.maximum(0.05, rv_14 * sqrt_bpy)
    vol_scale_arr = np.clip(float(target_vol_ann) / ann_vol_arr, 0.20, 1.0)
    bar_hl_bps_arr = (np.maximum(0.0, highs - lows) / np.maximum(closes, 1e-12)) * 1e4
    sigma_bps_arr = np.maximum(3.0, rv_14 * 1e4)

    opens_l = opens.tolist()
    closes_l = closes.tolist()
    pos_target_l = pos_target.tolist()
    vol_scale_l = vol_scale_arr.tolist()
    causal_med_notional_l = causal_med_notional_arr.tolist()
    sim_order_notional_l = sim_order_notional_arr.tolist()
    bar_hl_bps_l = bar_hl_bps_arr.tolist()
    sigma_bps_l = sigma_bps_arr.tolist()
    hv_sc = float(high_vol_scale)
    reg_scale_l = [hv_sc if r == "high_vol" else (0.75 if r == "range" else 1.0) for r in regimes]

    dd_halt_thr = float(max_dd_halt_pct)
    q_fill_prob = float(queue_fill_prob)
    taker_fee_rate = float(taker_fee_bps) * 1e-4
    maker_mix_fee_rate = (0.65 * float(maker_fee_bps) + 0.35 * float(taker_fee_bps)) * 1e-4
    base_sp_bps = float(base_spread_bps)
    half_sp_bps = base_sp_bps * 0.5
    imp_coeff = float(impact_coeff)
    sqrt_fn = math.sqrt

    eq_sim = 1.0
    peak_sim = 1.0
    ruined_sim = False
    cur_sim = float(initial_position)
    if lo > 0 and lo - 1 < n:
        pos_sim_list[lo - 1] = cur_sim
    dd_halted = False
    halt_cooldown_rem = 0
    cooldown_bars = 10 if str(interval).lower() in {"4h", "1d"} else 24
    min_hold = max(0, int(min_hold_bars))
    hold_bars = 0
    min_hold_suppressed = 0

    for i in range(lo, hi):
        if ruined_sim:
            pos_sim_list[i] = 0.0
            ret_sim_list[i] = 0.0
            continue
        c_prev = closes_l[i - 1] if closes_l[i - 1] > 1e-12 else 1e-12
        o_raw = opens_l[i]
        can_fill = math.isfinite(o_raw) and o_raw > 1e-12
        can_close = close_observed is None or close_observed[i]
        o_i = o_raw if can_fill else c_prev
        c_i = closes_l[i] if closes_l[i] > 1e-12 else o_i
        gap_ret = (o_i - c_prev) / c_prev
        intraday_ret = (c_i - o_i) / o_i

        eq_prev = eq_sim
        prev_sim = cur_sim
        # 1) 跨 bar 跳空收益严格归属开盘前既有仓位 prev_sim，并将实际权重盯市到 open[i]；穿仓即永久归零破产
        raw_denom_gap = 1.0 + prev_sim * gap_ret
        if raw_denom_gap <= 0.0:
            ruined_sim = True
            eq_sim = 0.0
            cur_sim = 0.0
            pos_sim_list[i] = 0.0
            ret_sim_list[i] = -1.0
            continue
        eq_open = eq_prev * raw_denom_gap
        w_open_pre = (prev_sim * (1.0 + gap_ret)) / raw_denom_gap
        if abs(w_open_pre) < 1e-12:
            w_open_pre = 0.0
        if eq_open > peak_sim:
            peak_sim = eq_open

        # 2) 真实峰值回撤熔断检查（P1-8：永不用当前净值覆盖 peak_sim，杜绝连续复利 12% 崩盘）
        dd_now = (1.0 - eq_open / (peak_sim if peak_sim > 1e-12 else 1e-12)) * 100.0
        if dd_now >= dd_halt_thr:
            if not dd_halted:
                halt_triggered_count += 1
            dd_halted = True
            halt_cooldown_rem = cooldown_bars
        elif dd_halted:
            if halt_cooldown_rem > 0:
                halt_cooldown_rem -= 1
            if halt_cooldown_rem <= 0 and dd_now < dd_halt_thr:
                dd_halted = False

        # 3) 与 Stage A 同 bar 对齐的目标仓位（pos_target[i] 仅依赖 <= i-1 信号；vol/regime 亦仅用 i-1）
        raw_target = pos_target_l[i]
        if dd_halted:
            target_pending = 0.0
            halt_bars += 1
        else:
            target_pending = raw_target * vol_scale_l[i - 1] * reg_scale_l[i - 1]

        diff_rt = raw_target - target_pending
        if diff_rt > 1e-6 or diff_rt < -1e-6:
            risk_scale_drag_acc += diff_rt * intraday_ret

        # 3.5) 严格因果最小持仓期（min_hold_bars > 0）：仅抑制常规信号微弱回落触发的平仓/换手，
        #      绝不阻断任何风控平仓（破产防线 eq_open <= 0.05、回撤熔断 dd_halted、波动率/HMM 强制降杠杆）
        prev_side = 1 if w_open_pre > 1e-12 else (-1 if w_open_pre < -1e-12 else 0)
        if min_hold > 0 and (not dd_halted) and eq_open > 0.05 and prev_side != 0 and hold_bars < min_hold:
            risk_cap = vol_scale_l[i - 1] * reg_scale_l[i - 1]
            abs_w_pre = w_open_pre if w_open_pre >= 0.0 else -w_open_pre
            if abs_w_pre > risk_cap + 1e-12:
                # 波动率或高波体制要求降杠杆时，允许减仓至风控上限，但仍不因普通信号回落平到 0 或反手
                guarded_target = float(prev_side) * risk_cap
                if (target_pending * float(prev_side)) < risk_cap - 1e-12:
                    target_pending = guarded_target
                    min_hold_suppressed += 1
            elif abs(target_pending - w_open_pre) > 1e-12:
                target_pending = w_open_pre
                min_hold_suppressed += 1

        # 4) 风险降低 / 归零 / 熔断平仓绕过 4% 死区（P1-9）；开盘撮合基于实际盯市权重 w_open_pre 且仅用 <=i-1 信息与 open[i]
        delta_req = target_pending - w_open_pre
        abs_d = delta_req if delta_req >= 0.0 else -delta_req
        abs_cur = w_open_pre if w_open_pre >= 0.0 else -w_open_pre
        abs_tgt = target_pending if target_pending >= 0.0 else -target_pending
        is_flattening = abs_tgt <= 1e-12 and abs_cur > 1e-12
        is_risk_reducing = dd_halted or is_flattening or (abs_tgt < abs_cur - 1e-12)
        deadband = 1e-12 if is_risk_reducing else 0.04

        trade_fee = 0.0
        trade_slip = 0.0
        filled_delta = 0.0
        is_chase_miss = False
        chase_slip_bps = 0.0
        impact_bps = 0.0
        fee_rate = maker_mix_fee_rate
        exp_notional_i = causal_med_notional_l[i]
        ord_notional_i = sim_order_notional_l[i]

        if can_fill and abs_d > deadband:
            queue_attempts += 1
            part = (ord_notional_i * abs_d) / (exp_notional_i if exp_notional_i > 1.0 else 1.0)
            if part > 0.25:
                part = 0.25
            sigma_bps = sigma_bps_l[i - 1]
            impact_bps = half_sp_bps + imp_coeff * sigma_bps * sqrt_fn(part)
            # 开盘排队仅使用开盘当下已知的跨 bar 跳空 gap_ret，禁止偷看当前 bar 的 intraday_ret/high/low/vol
            signed_gap = gap_ret if delta_req > 0.0 else -gap_ret
            eff_fill_prob = q_fill_prob * (0.55 if signed_gap > (sigma_bps * 0.65e-4) else 1.05)
            det_u = ((i * 2654435761) % 1000) * 0.001
            if det_u > eff_fill_prob:
                is_chase_miss = can_close
                queue_misses += 1
                chase_slip_bps = compute_chase_slippage_bps(
                    base_sp_bps,
                    sigma_bps,
                    bar_hl_bps_l[i - 1],
                    interval=interval,
                    market=canon_mkt,
                )
                fee_rate = taker_fee_rate
            else:
                filled_delta = delta_req
                abs_fd = abs_d
                fee_rate = maker_mix_fee_rate
                chase_slip_bps = 0.0
                trade_fee = abs_fd * fee_rate
                trade_slip = abs_fd * impact_bps * 1e-4
                cost_fee_acc += trade_fee
                cost_slip_acc += trade_slip
                executed_trades += 1
                total_turnover += abs_fd

        # 5) 按实际成交时点归属盘中收益与收盘盯市权重（Round-2 问题 1 & Round-3 P1-1 & 常规路径收盘盯市）：
        #    - 开盘队列命中或死区未成交：在 open[i] 确定开盘成交后权重 w_open_post = w_open_pre + filled_delta，
        #      承担 open[i]->close[i] 盘中收益与 hold_cost 后，将收盘实际盯市权重存入 cur_sim；
        #    - 开盘队列错失（追价）：未在开盘成交，open[i]->close[i] 盘中收益归属开盘前实际权重 w_open_pre，
        #      在 close[i] 先将旧仓位权重按收盘价与 hold_cost 盯市为 w_ret，再基于 delta_close = target_pending - w_ret
        #      计算 65% 追价成交量 abs_fd 与收盘权益计费，并将收盘实际权重 w_ret + filled_delta 存入 cur_sim。
        if is_chase_miss:
            if is_crypto:
                # 永续方向敏感资金费率：正费率时多头支付、空头收取 Carry（负成本=正收益）
                hold_cost = w_open_pre * bar_rates[i - 1]
            else:
                hold_cost = (-w_open_pre * funding_per_bar) if w_open_pre < 0.0 else 0.0
            cost_funding_acc += hold_cost
            raw_denom_chase = 1.0 + w_open_pre * intraday_ret - hold_cost
            if raw_denom_chase <= 0.0:
                ruined_sim = True
                eq_sim = 0.0
                cur_sim = 0.0
                pos_sim_list[i] = 0.0
                ret_sim_list[i] = -1.0
                continue
            eq_before_chase = eq_open * raw_denom_chase
            w_ret = (w_open_pre * (1.0 + intraday_ret)) / raw_denom_chase
            delta_close = target_pending - w_ret
            abs_d_close = delta_close if delta_close >= 0.0 else -delta_close
            abs_w_ret = w_ret if w_ret >= 0.0 else -w_ret
            is_flattening_close = abs_tgt <= 1e-12 and abs_w_ret > 1e-12
            is_risk_reducing_close = dd_halted or is_flattening_close or (abs_tgt < abs_w_ret - 1e-12)
            # 对减险/归零碎股（<=0.04）不再无限 65% 衰减残留，直接市价追单彻底清零（P1-9）
            if is_risk_reducing_close and abs_d_close <= 0.04 + 1e-12:
                filled_delta = delta_close
                abs_fd = abs_d_close
            else:
                filled_delta = delta_close * 0.65
                abs_fd = abs_d_close * 0.65
            trade_fee = abs_fd * fee_rate
            trade_slip = abs_fd * (impact_bps + chase_slip_bps) * 1e-4
            cost_fee_acc += trade_fee
            cost_slip_acc += abs_fd * impact_bps * 1e-4
            cost_queue_acc += abs_fd * chase_slip_bps * 1e-4
            if abs_fd > 1e-12:
                executed_trades += 1
                total_turnover += abs_fd
            net_chase_mult = 1.0 - trade_fee - trade_slip
            if net_chase_mult <= 0.0:
                ruined_sim = True
                eq_close = 0.0
                cur_sim = 0.0
            else:
                eq_close = eq_before_chase * net_chase_mult
                # 全量市价追单减险/清零时直接收敛到目标权重；部分追价时扣费后旧仓按新净值重新归一化
                if is_risk_reducing_close and abs_d_close <= 0.04 + 1e-12:
                    cur_sim = target_pending
                else:
                    cur_sim = (w_ret / net_chase_mult) + filled_delta
                if abs(cur_sim) < 1e-12:
                    cur_sim = 0.0
        else:
            w_open_post = w_open_pre + filled_delta
            if abs(w_open_post) < 1e-12:
                w_open_post = 0.0
            net_open_mult = 1.0 - trade_fee - trade_slip
            if net_open_mult <= 0.0:
                ruined_sim = True
                eq_close = 0.0
                cur_sim = 0.0
            else:
                eq_after_cost = eq_open * net_open_mult
                if is_crypto:
                    hold_cost = w_open_post * bar_rates[i - 1]
                else:
                    hold_cost = (-w_open_post * funding_per_bar) if w_open_post < 0.0 else 0.0
                cost_funding_acc += hold_cost
                raw_denom_close = 1.0 + w_open_post * intraday_ret - hold_cost
                if raw_denom_close <= 0.0:
                    ruined_sim = True
                    eq_close = 0.0
                    cur_sim = 0.0
                else:
                    eq_close = eq_after_cost * raw_denom_close
                    cur_sim = (w_open_post * (1.0 + intraday_ret)) / raw_denom_close
                    if abs(cur_sim) < 1e-12:
                        cur_sim = 0.0

        # 6) 样本末强制清仓（P1-9 & Round-3 P1-1）：Step 5 结束后 cur_sim 已严格是收盘盯市后的实际权重
        if can_fill and can_close and not ruined_sim and liquidate_end and i == hi - 1 and abs(cur_sim) > 1e-12:
            liq_d = abs(cur_sim)
            terminal_liq_delta = liq_d
            sigma_bps_end = sigma_bps_l[i - 1]
            part_end = min(0.25, (ord_notional_i * liq_d) / (exp_notional_i if exp_notional_i > 1.0 else 1.0))
            impact_end_bps = half_sp_bps + imp_coeff * sigma_bps_end * sqrt_fn(part_end)
            liq_fee = liq_d * taker_fee_rate
            liq_slip = liq_d * impact_end_bps * 1e-4
            cost_fee_acc += liq_fee
            cost_slip_acc += liq_slip
            net_liq_mult = 1.0 - liq_fee - liq_slip
            if net_liq_mult <= 0.0:
                ruined_sim = True
                eq_close = 0.0
            else:
                eq_close *= net_liq_mult
            cur_sim = 0.0
            executed_trades += 1
            total_turnover += liq_d

        pos_sim_list[i] = cur_sim
        if ruined_sim or eq_close <= 0.0:
            ruined_sim = True
            eq_close = 0.0
            cur_sim = 0.0
            pos_sim_list[i] = 0.0
            ret_sim_list[i] = -1.0
        else:
            ret_sim_list[i] = (eq_close / max(eq_prev, 1e-12)) - 1.0
        eq_sim = eq_close
        if eq_sim > peak_sim:
            peak_sim = eq_sim
        if min_hold > 0:
            new_side = 1 if cur_sim > 1e-12 else (-1 if cur_sim < -1e-12 else 0)
            if new_side == 0:
                hold_bars = 0
            elif new_side != prev_side:
                hold_bars = 1
            else:
                hold_bars += 1

    return {
        "pos_sim": np.asarray(pos_sim_list, dtype=np.float64),
        "ret_sim": np.asarray(ret_sim_list, dtype=np.float64),
        "cost_fee_acc": cost_fee_acc,
        "cost_slip_acc": cost_slip_acc,
        "cost_queue_acc": cost_queue_acc,
        "cost_funding_acc": cost_funding_acc,
        "risk_scale_drag_acc": risk_scale_drag_acc,
        "halt_bars": halt_bars,
        "halt_triggered_count": halt_triggered_count,
        "queue_misses": queue_misses,
        "queue_attempts": queue_attempts,
        "executed_trades": executed_trades,
        "total_turnover": total_turnover,
        "terminal_position": cur_sim,
        "terminal_liquidation_delta": terminal_liq_delta,
        "peak_equity": peak_sim,
        "final_equity": eq_sim,
        "funding_per_bar": funding_per_bar,
        "bars_per_year": bpy,
        "canonical_market": canon_mkt,
        "vol_scale_arr": vol_scale_arr,
        "min_hold_bars": min_hold,
        "min_hold_suppressed_bars": min_hold_suppressed,
    }


def run_two_stage_simulation(
    candles: Sequence[dict[str, Any]],
    *,
    formula: str = "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
    interval: str = "15m",
    market: str = "crypto",
    entry_z: float = 1.15,
    exit_z: float = 0.25,
    allow_short: bool = True,
    signal_direction: int = 1,
    taker_fee_bps: float | None = None,
    maker_fee_bps: float | None = None,
    base_spread_bps: float | None = None,
    impact_coeff: float | None = None,
    queue_fill_prob: float = 0.80,
    funding_annual_bps: float | None = None,
    target_vol_ann: float = 0.25,
    high_vol_scale: float = 0.35,
    max_dd_halt_pct: float = 20.0,
    n_trials_audit: int = 15,
    min_hold_bars: int = 0,
    precomputed_extracted: Mapping[str, Any] | None = None,
    precomputed_hmm: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """同时运行 Stage A Fast Backtest 与 Stage B High-Fidelity Simulation 并输出 Reality Gap 鸿沟诊断。"""
    t_sim_start = time.perf_counter()
    n = len(candles)
    if n < 60:
        return {"ok": False, "error": f"两阶段仿真至少需要 60 根 K 线，当前仅 {n} 根"}

    canon_mkt = canonicalize_market(market)
    friction_defaults = resolve_market_friction_defaults(canon_mkt)
    eff_taker_fee_bps = float(friction_defaults["taker_fee_bps"] if taker_fee_bps is None else taker_fee_bps)
    eff_maker_fee_bps = float(friction_defaults["maker_fee_bps"] if maker_fee_bps is None else maker_fee_bps)
    eff_base_spread_bps = float(friction_defaults["base_spread_bps"] if base_spread_bps is None else base_spread_bps)
    eff_impact_coeff = float(friction_defaults["impact_coeff"] if impact_coeff is None else impact_coeff)
    eff_funding_annual_bps = float(
        friction_defaults["funding_annual_bps"] if funding_annual_bps is None else funding_annual_bps
    )
    eff_min_hold_bars = max(0, int(min_hold_bars))
    applied_friction = {
        "market": canon_mkt,
        "taker_fee_bps": eff_taker_fee_bps,
        "maker_fee_bps": eff_maker_fee_bps,
        "base_spread_bps": eff_base_spread_bps,
        "impact_coeff": eff_impact_coeff,
        "funding_annual_bps": eff_funding_annual_bps,
        "min_hold_bars": eff_min_hold_bars,
    }
    # 停牌和明确无成交时只延续上次可信估值，复牌跳空留到复牌时结算。旧数据可缺量。
    bars = list(candles)
    opens = np.full(n, np.nan)
    close_observed = np.zeros(n, dtype=bool)
    mark = math.nan
    for i, bar in enumerate(candles):
        volume = _bar_value(bar, "v", "volume")
        frozen = (bar.get("halted") or bar.get("suspended") or bar.get("tradable", True) is not True
                  or (("v" in bar or "volume" in bar) and not math.isfinite(volume)))
        if not frozen:
            opens[i] = _bar_value(bar, "o", "open")
            close = _bar_value(bar, "c", "close")
            if math.isfinite(close):
                close_observed[i] = True
                mark = close
                if "c" in bar and "o" in bar and math.isfinite(opens[i]) and ("v" in bar or "volume" not in bar):
                    continue
                bars[i] = {**bar, "o": opens[i] if math.isfinite(opens[i]) else close, "c": close, "v": volume}
                precomputed_extracted = None
                continue
            # 缺收盘不回溯取消真实开盘成交，也不能据此追价或期末清仓。
            if math.isfinite(opens[i]):
                mark = opens[i]
        if not math.isfinite(mark):
            return {"ok": False, "error": "首根行情缺少可信的估值价格"}
        bars[i] = {"t": bar.get("t"), "o": mark, "h": mark, "l": mark, "c": mark, "v": 0.0}
        # 报价缺失不否定独立费率。明确停牌或零量的整根记录仍不可信。
        if not frozen and "funding_rate" in bar:
            bars[i]["funding_rate"] = bar["funding_rate"]
        precomputed_extracted = None
    candles = bars
    extracted = precomputed_extracted if precomputed_extracted is not None else extract_microstructure_features(candles)
    fields = extracted["fields"]
    ts = extracted["ts"]
    if len(ts) != n or np.any(ts[1:] <= ts[:-1]) or any(
        _safe_float(bar.get("t"), math.nan) != stamp for bar, stamp in zip(candles, ts)
    ):
        return {"ok": False, "error": "两阶段仿真要求每根行情有唯一且严格递增的时间戳"}
    closes = fields["close"]
    highs = fields["high"]
    lows = fields["low"]
    vols = fields["volume"]
    rv_14 = fields["rv_14"]
    real_funding_arr = None
    if canon_mkt == "crypto":
        real_funding_arr = np.array([_safe_float(c.get("funding_rate"), math.nan) for c in candles])

    try:
        sig_z = _build_signal_z(formula, fields, signal_direction)
    except ValueError as err:
        return {"ok": False, "error": str(err)}

    oos_split = max(36, int(n * 0.80))
    precomp_ok, precomp_reason = _validate_precomputed_hmm(
        precomputed_hmm,
        candles=candles,
        interval=interval,
        market=canon_mkt,
        oos_split=oos_split,
    )
    if precomp_ok and precomputed_hmm is not None:
        hmm_res = precomputed_hmm
    else:
        hmm_res = fit_hmm_regimes(
            candles,
            interval=interval,
            market=canon_mkt,
            train_end=oos_split,
            causal_only=True,
        )
    regimes = hmm_res.get("regimes") or ["range"] * n
    bpy = _bars_per_year(interval, market=canon_mkt)

    ez = max(0.15, min(3.5, float(entry_z)))
    xz = max(0.0, min(ez * 0.9, float(exit_z)))

    # =========================================================================
    # Stage A: Fast Backtest（Next-Bar Open 统一执行规则，与 Stage B 同信号/同成交 bar 对齐）
    # =========================================================================
    pos_target = _vectorized_hysteresis_pos(sig_z, ez, xz, allow_short)
    fast_fee = (eff_maker_fee_bps * 0.5) * 1e-4  # 粗筛常低估摩擦
    pos_fast, ret_fast, fast_trades, fast_turnover = _simulate_stage_a_next_open(
        opens,
        closes,
        pos_target,
        fast_fee=fast_fee,
        close_observed=close_observed,
        start_idx=1,
        end_idx=n,
        liquidate_end=True,
    )

    # =========================================================================
    # Stage B: High-Fidelity Simulation（同 Next-Bar Open 规则 + 完整微结构/风控仿真）
    # =========================================================================
    sim_core = _run_stage_b_sim_core(
        opens,
        highs,
        lows,
        closes,
        vols,
        rv_14,
        pos_target,
        regimes,
        interval=interval,
        market=canon_mkt,
        taker_fee_bps=eff_taker_fee_bps,
        maker_fee_bps=eff_maker_fee_bps,
        base_spread_bps=eff_base_spread_bps,
        impact_coeff=eff_impact_coeff,
        queue_fill_prob=queue_fill_prob,
        funding_annual_bps=eff_funding_annual_bps,
        target_vol_ann=target_vol_ann,
        high_vol_scale=high_vol_scale,
        max_dd_halt_pct=max_dd_halt_pct,
        start_idx=1,
        end_idx=n,
        liquidate_end=True,
        funding_rates=real_funding_arr,
        close_observed=close_observed,
        min_hold_bars=eff_min_hold_bars,
    )
    pos_sim = sim_core["pos_sim"]
    ret_sim = sim_core["ret_sim"]
    cost_fee_acc = sim_core["cost_fee_acc"]
    cost_slip_acc = sim_core["cost_slip_acc"]
    cost_queue_acc = sim_core["cost_queue_acc"]
    cost_funding_acc = sim_core["cost_funding_acc"]
    risk_scale_drag_acc = sim_core["risk_scale_drag_acc"]
    halt_bars = sim_core["halt_bars"]
    queue_misses = sim_core["queue_misses"]
    queue_attempts = sim_core["queue_attempts"]

    stats_fast = _compute_perf_stats(
        ret_fast,
        pos_fast,
        interval,
        n_trials=n_trials_audit,
        market=canon_mkt,
        timestamps=ts,
        executed_trades=fast_trades,
        total_turnover_override=fast_turnover,
    )
    stats_sim = _compute_perf_stats(
        ret_sim,
        pos_sim,
        interval,
        n_trials=n_trials_audit,
        market=canon_mkt,
        timestamps=ts,
        executed_trades=sim_core["executed_trades"],
        total_turnover_override=sim_core["total_turnover"],
    )

    # =========================================================================
    # 严格 OOS 扩张窗口嵌套重训 Walk-Forward（P1-12）
    # 所有被标为 OOS 的折均严格满足 start_idx >= oos_split；
    # 每折仅使用 candles[:s1] 并在 train_end=s0 重训因果 HMM、独立截断因果特征，在 s0 重置仓位/资金/风控。
    # 注：extract_microstructure_features 与 _build_signal_z 均为逐 bar 严格因果算子，[:s1] 切片与单独在
    # candles[:s1] 上重算 100% 等价；嵌套 HMM 按 fold_candles[:s1] 完整内容哈希独立拟合与缓存。
    # =========================================================================
    wf_folds: list[dict[str, Any]] = []
    oos_len = max(0, n - oos_split)
    n_wf = min(4, max(1, oos_len // 12)) if oos_len >= 12 else 0
    if n_wf > 0:
        wf_span = max(1, oos_len // n_wf)
        for fi in range(n_wf):
            s0 = oos_split + fi * wf_span
            s1 = n if fi == n_wf - 1 else min(n, s0 + wf_span)
            if s1 - s0 < 12 or s0 < oos_split:
                continue
            fold_candles = candles[:s1]
            fold_hmm = _fit_nested_fold_hmm_cached(
                fold_candles,
                interval=interval,
                market=canon_mkt,
                train_end=s0,
            )
            fold_regimes = fold_hmm.get("regimes") or ["range"] * s1
            # 折边界独立重置滞回状态机：仅从 s0 处空仓起算目标仓位，杜绝继承训练期/前一折的滞回记忆
            fold_pos_target = np.zeros(s1, dtype=np.float64)
            fold_pos_local = _vectorized_hysteresis_pos(sig_z[s0 - 1 : s1], ez, xz, allow_short)
            fold_pos_target[s0:s1] = fold_pos_local[1:]
            fold_sim = _run_stage_b_sim_core(
                opens[:s1],
                highs[:s1],
                lows[:s1],
                closes[:s1],
                vols[:s1],
                rv_14[:s1],
                fold_pos_target,
                fold_regimes,
                interval=interval,
                market=canon_mkt,
                taker_fee_bps=eff_taker_fee_bps,
                maker_fee_bps=eff_maker_fee_bps,
                base_spread_bps=eff_base_spread_bps,
                impact_coeff=eff_impact_coeff,
                queue_fill_prob=queue_fill_prob,
                funding_annual_bps=eff_funding_annual_bps,
                target_vol_ann=target_vol_ann,
                high_vol_scale=high_vol_scale,
                max_dd_halt_pct=max_dd_halt_pct,
                start_idx=s0,
                end_idx=s1,
                initial_position=0.0,
                liquidate_end=True,
                funding_rates=real_funding_arr[:s1] if real_funding_arr is not None else None,
                close_observed=close_observed[:s1],
                min_hold_bars=eff_min_hold_bars,
            )
            f_st = _compute_perf_stats(
                fold_sim["ret_sim"][s0:s1],
                fold_sim["pos_sim"][s0:s1],
                interval,
                n_trials=n_trials_audit,
                market=canon_mkt,
                timestamps=ts[s0:s1],
                executed_trades=fold_sim["executed_trades"],
                total_turnover_override=fold_sim["total_turnover"],
            )
            f_st.pop("equity_curve", None)
            wf_folds.append({
                "fold": fi + 1,
                "start_idx": int(s0),
                "end_idx": int(s1),
                "train_end_idx": int(fold_hmm.get("train_end_idx") or s0),
                "is_strict_oos": True,
                "nested_retrain": True,
                "state_reset": True,
                "hmm_causal_mode": bool(fold_hmm.get("causal_mode", False)),
                "hmm_provenance_hash": fold_hmm.get("provenance_hash"),
                "hmm_log_likelihood": fold_hmm.get("log_likelihood"),
                "bars": int(s1 - s0),
                "terminal_position": fold_sim["terminal_position"],
                "return_pct": f_st["total_return_pct"],
                "sharpe": f_st["sharpe"],
                "max_drawdown_pct": f_st["max_drawdown_pct"],
                "sample_days": f_st["sample_days"],
            })
    wf_pos = sum(1 for f in wf_folds if f["sharpe"] > 0)
    wf_summary = {
        "mode": "expanding_window_nested_oos",
        "oos_split_idx": int(oos_split),
        "strict_oos_only": True,
        "folds": wf_folds,
        "positive_folds": wf_pos,
        "total_folds": len(wf_folds),
        "mean_oos_sharpe": round(float(np.mean([f["sharpe"] for f in wf_folds])), 2) if wf_folds else 0.0,
        "median_oos_return_pct": round(float(np.median([f["return_pct"] for f in wf_folds])), 2) if wf_folds else 0.0,
        "wf_passed": bool(
            len(wf_folds) >= 3 and wf_pos >= max(2, len(wf_folds) - 1)
            and all(abs(f["terminal_position"]) <= 1e-12 for f in wf_folds)
        ),
    }

    # 降采样两条净值曲线（上限 300 点；若未命中末点则补入最后一个点保真期末净值与清仓状态）
    eq_f = stats_fast.pop("equity_curve")
    eq_s = stats_sim.pop("equity_curve")
    stride = max(1, int(math.ceil(n / 300)))
    sample_indices = list(range(0, n, stride))
    if n > 0 and (n - 1) % stride != 0:
        sample_indices.append(n - 1)
    curves: list[dict[str, Any]] = []
    for i in sample_indices:
        curves.append({
            "idx": i,
            "t": int(ts[i]),
            "fast_eq": round(float(eq_f[i]), 5),
            "sim_eq": round(float(eq_s[i]), 5),
            "fast_pos": round(float(pos_fast[i]), 6),
            "sim_pos": round(float(pos_sim[i]), 6),
            "fast_ret": round(float(ret_fast[i]), 8),
            "sim_ret": round(float(ret_sim[i]), 8),
            "regime": regimes[i],
        })

    # Reality Gap 鸿沟诊断瀑布
    ret_gap_pct = round(stats_sim["total_return_pct"] - stats_fast["total_return_pct"], 3)
    sharpe_gap = round(stats_sim["sharpe"] - stats_fast["sharpe"], 2)
    total_friction_pct = round((cost_fee_acc + cost_slip_acc + cost_queue_acc + cost_funding_acc) * 100.0, 2)
    waterfall = [
        {"key": "fees", "label_cn": "Maker/Taker 手续费", "label_en": "Trading Fees", "drag_pct": round(-cost_fee_acc * 100.0, 3)},
        {"key": "impact", "label_cn": "点差与市场冲击滑点", "label_en": "Spread & Impact Slippage", "drag_pct": round(-cost_slip_acc * 100.0, 3)},
        {"key": "queue", "label_cn": "队列错失与追价损耗", "label_en": "Queue Miss & Chase", "drag_pct": round(-cost_queue_acc * 100.0, 3)},
        {"key": "funding", "label_cn": "资金费率 / 借券持有费", "label_en": "Funding / Borrow Carry", "drag_pct": round(-cost_funding_acc * 100.0, 3)},
        {"key": "risk_guard", "label_cn": "风控降杠杆 / 熔断效应", "label_en": "Vol & Regime Risk Guard", "drag_pct": round(-risk_scale_drag_acc * 100.0, 3)},
    ]

    # 纯 20% OOS 区间独立绩效统计（彻底杜绝 80% IS 狂赚掩盖 20% OOS 全亏）
    oos_rets_slice = ret_sim[oos_split:n] if oos_split < n else np.zeros(0, dtype=np.float64)
    oos_pos_slice = pos_sim[oos_split:n] if oos_split < n else np.zeros(0, dtype=np.float64)
    oos_ts_slice = ts[oos_split:n] if oos_split < n else None
    stats_oos = _compute_perf_stats(
        oos_rets_slice,
        oos_pos_slice,
        interval,
        n_trials=n_trials_audit,
        market=canon_mkt,
        timestamps=oos_ts_slice,
    )
    stats_oos.pop("equity_curve", None)

    # 准入判定：模拟盘必须同时通过全样本红线、严格嵌套 OOS Walk-Forward 门禁与纯 OOS 正向表现
    wf_gate_ok = bool(wf_summary.get("wf_passed") is True)
    oos_gate_ok = (
        float(stats_oos["sharpe"]) > 0.0
        and float(stats_oos["total_return_pct"]) > 0.0
        and float(wf_summary.get("mean_oos_sharpe", 0.0)) > 0.0
        and float(wf_summary.get("median_oos_return_pct", 0.0)) > 0.0
    )
    passed_sim = bool(
        stats_sim["sharpe"] >= 0.8
        and stats_sim["max_drawdown_pct"] <= 20.0
        and stats_sim["dsr_prob"] >= 0.60
        and stats_sim["trade_count"] >= 8
        and abs(sim_core["terminal_position"]) <= 1e-12
        and wf_gate_ok
        and oos_gate_ok
    )

    start_ts_actual = int(ts[0]) if n > 0 else 0
    end_ts_actual = int(ts[-1]) if n > 0 else 0
    span_days = round(max(0.0, (end_ts_actual - start_ts_actual) / 86400.0), 1) if end_ts_actual > start_ts_actual else 0.0
    compute_ms = round((time.perf_counter() - t_sim_start) * 1000.0, 2)

    return {
        "ok": True,
        "formula": str(formula).strip(),
        "interval": interval,
        "market": market,
        "canonical_market": canon_mkt,
        "applied_friction": applied_friction,
        "bars_per_year": bpy,
        "execution_rule": "next_bar_open",
        "oos_split_idx": oos_split,
        "sample_bars": n,
        "compute_ms": compute_ms,
        "date_range": {
            "start_ts": start_ts_actual,
            "end_ts": end_ts_actual,
            "start_date": datetime.fromtimestamp(start_ts_actual, tz=timezone.utc).strftime("%Y-%m-%d") if start_ts_actual > 0 else "",
            "end_date": datetime.fromtimestamp(end_ts_actual, tz=timezone.utc).strftime("%Y-%m-%d") if end_ts_actual > 0 else "",
            "span_days": span_days,
            "short_window_caution": bool(span_days < 14.0),
        },
        "stage_a_fast": {
            "badge": "FAST SCREEN ONLY · NOT LIVE-GRADE",
            "warning_cn": "快速回测未计入队列排位、冲击滑点与资金费率，仅用于秒级证伪想法，严禁直接当实盘依据。",
            "warning_en": "Fast vectorized screen ignores queue priority, market impact slippage, and funding carry — use only for rapid falsification, never as live-grade evidence.",
            "metrics": stats_fast,
            "regime_breakdown": decompose_strategy_by_regime(
                ret_fast, regimes, interval=interval, market=canon_mkt, positions=pos_fast, timestamps=ts
            ),
        },
        "stage_b_simulation": {
            "badge": "HIGH-FIDELITY MICROSTRUCTURE SIM",
            "passed_gate": passed_sim,
            "gate_verdict_cn": "通过高保真仿真门槛，可送入纸盘前向验收" if passed_sim else "未通过高保真仿真门槛（需优化因子/降换手/调风控）",
            "gate_verdict_en": "Passed High-Fidelity Simulation gate — eligible for paper forward validation" if passed_sim else "Failed High-Fidelity Simulation gate (improve factor, lower turnover, or tune risk controls)",
            "metrics": stats_sim,
            "oos_metrics": stats_oos,
            "execution_diagnostics": {
                "canonical_market": canon_mkt,
                "bars_per_year": bpy,
                "funding_per_bar": sim_core["funding_per_bar"],
                "queue_attempts": queue_attempts,
                "queue_misses": queue_misses,
                "queue_fill_rate_pct": round((1.0 - queue_misses / max(1, queue_attempts)) * 100.0, 1),
                "dd_halt_bars": halt_bars,
                "dd_halt_triggers": sim_core["halt_triggered_count"],
                "terminal_position": sim_core["terminal_position"],
                "terminal_liquidation_delta": round(sim_core["terminal_liquidation_delta"], 6),
                "total_cost_pct": total_friction_pct,
                "min_hold_bars": eff_min_hold_bars,
                "min_hold_suppressed_bars": int(sim_core.get("min_hold_suppressed_bars", 0)),
            },
            "regime_breakdown": decompose_strategy_by_regime(
                ret_sim, regimes, interval=interval, market=canon_mkt, positions=pos_sim, timestamps=ts
            ),
        },
        "reality_gap": {
            "return_gap_pct": ret_gap_pct,
            "sharpe_gap": sharpe_gap,
            "cost_drag_pct": total_friction_pct,
            "waterfall": waterfall,
        },
        "causal_hmm": bool(hmm_res.get("causal_mode", False)),
        "hmm_train_end_idx": int(hmm_res.get("train_end_idx") or oos_split),
        "hmm_provenance_hash": hmm_res.get("provenance_hash"),
        "precomputed_hmm_accepted": bool(precomp_ok),
        "precomputed_hmm_status": precomp_reason,
        "walk_forward": wf_summary,
        "curves": curves,
    }
