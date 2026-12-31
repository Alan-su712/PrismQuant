"""Purged & Embargoed 抗过拟合验证与反退化门禁（L2 纯数学验证层）。

严格复用既有单一事实源：
- `quant_system.research_os.institutional_math.compute_cscv_pbo_and_cpcv`（逐期 `(T, M)` 收益矩阵）
- `quant_system.research_os.overfit_metrics.compute_deflated_sharpe_ratio`（Bailey-López de Prado DSR）

提供 7 项核心统计验证原语及 Ledoit-Wolf (2008) HAC 稳健夏普差检验：
1. `causal_vol_target_returns`: 严格滞后 `<= t-1` 滚动波动率目标化缩放（零前视）。
2. `check_anti_degeneracy`: 猎杀低暴露/低波动/微收益/负夏普/截断上限假冠军。
3. `audit_legacy_champions_fail_closed`: 对历史旧冠军账本实行 Fail-Closed 审查与退位留痕。
4. `evaluate_purged_walk_forward`: 严格不重叠 Purged & Embargoed Walk-Forward 切分与 2x 滑点压测。
5. `evaluate_cpcv_pbo_with_benchmarks`: 强制 `M >= 4` 堵死跳过 PBO 漏洞的 CSCV/CPCV 评估。
6. `evaluate_multiple_testing_gate`: DSR + Harvey-Liu-Zhu (2016) 多重检验门槛组合门禁。
7. `diebold_mariano_paired_test`: 纯 NumPy 配对损失差 Newey-West HAC 单侧 DM 检验。
8. `ledoit_wolf_sharpe_diff_test`: Ledoit-Wolf (2008) HAC 稳健夏普差检验（供多槽前向竞技场复用）。
"""

from __future__ import annotations

import copy
import math
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.research_os.institutional_math import compute_cscv_pbo_and_cpcv
from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio

__all__ = [
    "causal_vol_target_returns",
    "check_anti_degeneracy",
    "audit_legacy_champions_fail_closed",
    "evaluate_purged_walk_forward",
    "evaluate_cpcv_pbo_with_benchmarks",
    "evaluate_multiple_testing_gate",
    "diebold_mariano_paired_test",
    "ledoit_wolf_sharpe_diff_test",
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _normal_upper_tail(z: float) -> float:
    """高精度计算标准正态上尾概率 P(Z >= z) = 1 - Phi(z)。"""
    if not math.isfinite(z):
        return 0.0 if z > 0 else 1.0
    return float(0.5 * math.erfc(z / math.sqrt(2.0)))


def _annualized_sharpe_1d(arr: np.ndarray, periods_per_year: float) -> float:
    """计算一维净收益序列的年化夏普；零方差正/负常量返回正/负无穷以触发上界或负值拦截。"""
    n = arr.size
    if n < 2:
        return 0.0
    mu = float(np.mean(arr))
    sd = float(np.std(arr, ddof=1))
    if sd <= 1e-12:
        if mu > 1e-12:
            return float("inf")
        if mu < -1e-12:
            return float("-inf")
        return 0.0
    return float((mu / sd) * math.sqrt(periods_per_year))


def _compound_return_pct(arr: np.ndarray) -> float:
    """计算一维简单收益率序列的复利累计净收益百分比。"""
    if arr.size == 0:
        return 0.0
    factors = np.maximum(1.0 + arr, 0.0)
    if bool(np.any(factors <= 0.0)):
        return -100.0
    return float((float(np.prod(factors)) - 1.0) * 100.0)


def _newey_west_long_run_variance(centered: np.ndarray, max_lag: int | None = None) -> tuple[float, int]:
    """计算中心化一维序列的 Newey-West (1987) Bartlett 核长期方差估计。"""
    n = centered.size
    if n < 2:
        return 0.0, 0
    if max_lag is None:
        auto_lag = int(math.floor(4.0 * ((float(n) / 100.0) ** (2.0 / 9.0))))
        lag = max(1, auto_lag)
    else:
        lag = max(0, int(max_lag))
    lag = min(lag, max(0, n - 2))

    gamma0 = float(np.dot(centered, centered) / float(n))
    lrv = gamma0
    for k in range(1, lag + 1):
        weight = 1.0 - (float(k) / float(lag + 1))
        gamma_k = float(np.dot(centered[k:], centered[:-k]) / float(n))
        lrv += 2.0 * weight * gamma_k

    # Bartlett 核理论半正定；仅对微小浮点负误差做保护
    if lrv < 0.0:
        lrv = max(0.0, gamma0)
    return float(lrv), int(lag)


def causal_vol_target_returns(
    returns: np.ndarray,
    *,
    target_vol_ann: float = 0.15,
    lookback: int = 60,
    periods_per_year: float = 252.0,
    max_leverage: float = 2.0,
) -> dict[str, Any]:
    """严格因果滞后波动率目标化收益缩放（零前视）。

    第 `t` 期的杠杆缩放系数 `scales[t]` 仅使用滞后窗口 `returns[max(0, t - lookback) : t]`
    （严格 `<= t-1`）估计的年化实现波动率计算，绝不触碰第 `t` 期及未来任何观测。
    """
    t_vol = float(target_vol_ann)
    ppy = float(periods_per_year)
    max_lev = float(max_leverage)
    lb = max(2, int(lookback))

    if not math.isfinite(t_vol) or t_vol <= 0.0:
        raise ValueError(f"target_vol_ann 必须为正有限数值，收到: {target_vol_ann!r}")
    if not math.isfinite(ppy) or ppy <= 0.0:
        raise ValueError(f"periods_per_year 必须为正有限数值，收到: {periods_per_year!r}")
    if not math.isfinite(max_lev) or max_lev <= 0.0:
        raise ValueError(f"max_leverage 必须为正有限数值，收到: {max_leverage!r}")

    raw = np.asarray(returns, dtype=np.float64).reshape(-1)
    clean = np.where(np.isfinite(raw), raw, 0.0)
    t_len = clean.size

    if t_len == 0:
        empty = np.empty(0, dtype=np.float64)
        return {
            "ok": True,
            "scaled_returns": empty,
            "scales": empty.copy(),
            "realized_vol_ann": empty.copy(),
            "target_vol_ann": t_vol,
            "lookback": lb,
            "periods_per_year": ppy,
            "max_leverage": max_lev,
            "avg_leverage": 0.0,
            "max_leverage_applied": 0.0,
            "raw_ann_vol": 0.0,
            "scaled_ann_vol": 0.0,
            "raw_sharpe": 0.0,
            "scaled_sharpe": 0.0,
            "causal_verified": True,
        }

    sqrt_ppy = math.sqrt(ppy)
    fallback_scale = min(1.0, max_lev)
    scales = np.empty(t_len, dtype=np.float64)
    realized_vol_ann = np.zeros(t_len, dtype=np.float64)

    for t in range(t_len):
        if t < 2:
            scales[t] = fallback_scale
            realized_vol_ann[t] = 0.0
            continue
        hist_start = max(0, t - lb)
        hist_win = clean[hist_start:t]
        sd_hist = float(np.std(hist_win, ddof=1))
        vol_ann = sd_hist * sqrt_ppy
        realized_vol_ann[t] = vol_ann
        if vol_ann <= 1e-12 or not math.isfinite(vol_ann):
            scales[t] = fallback_scale
        else:
            scales[t] = float(np.clip(t_vol / vol_ann, 0.0, max_lev))

    scaled_returns = clean * scales
    raw_ann_vol = float(np.std(clean, ddof=1) * sqrt_ppy) if t_len >= 2 else 0.0
    scaled_ann_vol = float(np.std(scaled_returns, ddof=1) * sqrt_ppy) if t_len >= 2 else 0.0
    raw_sharpe = _annualized_sharpe_1d(clean, ppy)
    scaled_sharpe = _annualized_sharpe_1d(scaled_returns, ppy)

    return {
        "ok": True,
        "scaled_returns": scaled_returns,
        "scales": scales,
        "realized_vol_ann": realized_vol_ann,
        "target_vol_ann": t_vol,
        "lookback": lb,
        "periods_per_year": ppy,
        "max_leverage": max_lev,
        "avg_leverage": round(float(np.mean(scales)), 6),
        "max_leverage_applied": round(float(np.max(scales)), 6),
        "raw_ann_vol": round(raw_ann_vol, 6),
        "scaled_ann_vol": round(scaled_ann_vol, 6),
        "raw_sharpe": round(raw_sharpe, 4) if math.isfinite(raw_sharpe) else raw_sharpe,
        "scaled_sharpe": round(scaled_sharpe, 4) if math.isfinite(scaled_sharpe) else scaled_sharpe,
        "causal_verified": True,
    }


def check_anti_degeneracy(
    oos_returns: np.ndarray,
    *,
    position_series: np.ndarray | None = None,
    turnover_series: np.ndarray | None = None,
    active_trades: int | None = None,
    periods_per_year: float = 252.0,
    target_vol_ann: float = 0.15,
    min_oos_trades: int = 12,
    min_exposure_ratio: float = 0.15,
    min_vol_ratio: float = 0.20,
    min_meaningful_return_pct: float = 0.50,
    max_sane_sharpe: float = 7.95,
) -> dict[str, Any]:
    """反退化硬门禁：拦截低交易次数、近空仓、极低波动、微薄收益及负/截断假夏普冠军。"""
    ppy = float(periods_per_year)
    t_vol = float(target_vol_ann)
    if not math.isfinite(ppy) or ppy <= 0.0:
        raise ValueError(f"periods_per_year 必须为正有限数值，收到: {periods_per_year!r}")
    if not math.isfinite(t_vol) or t_vol <= 0.0:
        raise ValueError(f"target_vol_ann 必须为正有限数值，收到: {target_vol_ann!r}")

    raw = np.asarray(oos_returns, dtype=np.float64).reshape(-1)
    clean = np.where(np.isfinite(raw), raw, 0.0)
    t_len = clean.size

    # 1) 暴露比例与活跃交易数（严禁将非零收益 bar 伪充交易笔数）
    missing_pos_or_turn = False
    if position_series is not None:
        pos_arr = np.asarray(position_series, dtype=np.float64)
        pos_clean = np.where(np.isfinite(pos_arr), pos_arr, 0.0)
        if pos_clean.ndim == 2:
            gross_pos = np.sum(np.abs(pos_clean), axis=1)
            rebal_deltas = np.sum(np.abs(np.diff(pos_clean, axis=0, prepend=0.0)), axis=1)
            inferred_trades = int(np.sum(rebal_deltas > 1e-3))
        else:
            pos_1d = pos_clean.reshape(-1)
            gross_pos = np.abs(pos_1d)
            rebal_deltas = np.abs(np.diff(pos_1d, prepend=0.0))
            inferred_trades = int(np.sum(rebal_deltas > 1e-4))
        oos_exposure_ratio = float(np.mean(gross_pos > 1e-6)) if gross_pos.size > 0 else 0.0
    elif turnover_series is not None:
        to_raw = np.asarray(turnover_series, dtype=np.float64).reshape(-1)
        if to_raw.size != t_len:
            raise ValueError(f"turnover_series 长度 {to_raw.size} 与 oos_returns 长度 {t_len} 不一致")
        to_clean = np.abs(np.where(np.isfinite(to_raw), to_raw, 0.0))
        inferred_trades = int(np.sum(to_clean > 1e-6))
        nonzero_mask = np.abs(clean) > 1e-10
        oos_exposure_ratio = float(np.mean(nonzero_mask)) if t_len > 0 else 0.0
    else:
        nonzero_mask = np.abs(clean) > 1e-10
        oos_exposure_ratio = float(np.mean(nonzero_mask)) if t_len > 0 else 0.0
        inferred_trades = 0
        if active_trades is None:
            missing_pos_or_turn = True

    oos_active_trades = max(0, int(active_trades)) if active_trades is not None else inferred_trades

    # 2) 年化波动率、扣费复利净收益、原始与波动率目标化夏普
    oos_ann_vol = float(np.std(clean, ddof=1) * math.sqrt(ppy)) if t_len >= 2 else 0.0
    oos_net_return_pct = _compound_return_pct(clean)
    oos_raw_sharpe = _annualized_sharpe_1d(clean, ppy)

    vt = causal_vol_target_returns(
        clean,
        target_vol_ann=t_vol,
        periods_per_year=ppy,
    )
    oos_vt_sharpe = float(vt["scaled_sharpe"])

    vol_floor_ann = float(min_vol_ratio) * t_vol
    reason_codes: list[str] = []

    if missing_pos_or_turn:
        reason_codes.append("MISSING_POSITION_OR_TURNOVER_SERIES")
    if oos_active_trades < int(min_oos_trades):
        reason_codes.append("INSUFFICIENT_ACTIVE_TRADES")
    if oos_exposure_ratio < float(min_exposure_ratio):
        reason_codes.append("DEGENERATE_LOW_EXPOSURE")
    if oos_ann_vol < vol_floor_ann:
        reason_codes.append("DEGENERATE_LOW_VOL")
    if oos_net_return_pct <= float(min_meaningful_return_pct):
        reason_codes.append("INSUFFICIENT_NET_RETURN")

    max_sr = float(max_sane_sharpe)
    raw_sr_ok = math.isfinite(oos_raw_sharpe) and 0.0 < oos_raw_sharpe < max_sr
    vt_sr_ok = math.isfinite(oos_vt_sharpe) and 0.0 < oos_vt_sharpe < max_sr
    if not (raw_sr_ok and vt_sr_ok):
        reason_codes.append("DEGENERATE_NONPOSITIVE_OR_CAPPED_SHARPE")

    passed = len(reason_codes) == 0
    return {
        "passed": passed,
        "anti_degeneracy_verified": passed,
        "reason_codes": reason_codes,
        "metrics": {
            "n_obs": int(t_len),
            "oos_active_trades": int(oos_active_trades),
            "oos_exposure_ratio": round(float(oos_exposure_ratio), 6),
            "oos_ann_vol": round(float(oos_ann_vol), 6),
            "vol_floor_ann": round(float(vol_floor_ann), 6),
            "oos_net_return_pct": round(float(oos_net_return_pct), 4),
            "oos_raw_sharpe": round(float(oos_raw_sharpe), 4) if math.isfinite(oos_raw_sharpe) else None,
            "oos_vol_targeted_sharpe": round(float(oos_vt_sharpe), 4) if math.isfinite(oos_vt_sharpe) else None,
            "target_vol_ann": t_vol,
            "periods_per_year": ppy,
        },
        "thresholds": {
            "min_oos_trades": int(min_oos_trades),
            "min_exposure_ratio": float(min_exposure_ratio),
            "min_vol_ratio": float(min_vol_ratio),
            "min_meaningful_return_pct": float(min_meaningful_return_pct),
            "max_sane_sharpe": max_sr,
        },
    }


def audit_legacy_champions_fail_closed(
    champions: dict[str, dict[str, Any]],
    *,
    min_meaningful_return_pct: float = 0.50,
    min_dsr_prob: float = 0.50,
    max_sane_sharpe: float = 7.95,
) -> dict[str, Any]:
    """对历史冠军账本实行 Fail-Closed 审查，退位所有不达标或无反退化签章的旧冠军并完整保留原记录。"""
    now_iso = _utc_now_iso()
    kept_champions: dict[str, dict[str, Any]] = {}
    dethroned_records: list[dict[str, Any]] = []

    src_map = champions if isinstance(champions, Mapping) else {}
    min_ret = float(min_meaningful_return_pct)
    min_dsr = float(min_dsr_prob)
    max_sr = float(max_sane_sharpe)

    for key, rec in src_map.items():
        slot_key = str(key)
        if not isinstance(rec, Mapping):
            dethroned_records.append(
                {
                    "key": slot_key,
                    "dethroned_at_utc": now_iso,
                    "reason_codes": ["INVALID_CHAMPION_RECORD"],
                    "original_record": copy.deepcopy(rec),
                }
            )
            continue

        reasons: list[str] = []
        oos_sharpe = _safe_finite_float(rec.get("oos_sharpe"))
        oos_return_pct = _safe_finite_float(rec.get("oos_return_pct"))
        full_dsr_prob = _safe_finite_float(rec.get("full_dsr_prob"))
        has_seal = rec.get("anti_degeneracy_verified") is True

        if oos_sharpe is None or oos_sharpe <= 0.0:
            reasons.append("NONPOSITIVE_OOS_SHARPE")
        if oos_sharpe is not None and abs(oos_sharpe) >= max_sr:
            reasons.append("CAPPED_OR_INSANE_SHARPE")
        if full_dsr_prob is None:
            reasons.append("MISSING_FULL_DSR_PROB")
        elif full_dsr_prob < min_dsr:
            reasons.append("INSUFFICIENT_FULL_DSR_PROB")
        if oos_return_pct is None or oos_return_pct <= min_ret:
            reasons.append("INSUFFICIENT_OOS_RETURN")
        if not has_seal:
            reasons.append("MISSING_ANTI_DEGENERACY_SEAL")

        rec_copy = copy.deepcopy(dict(rec))
        if reasons:
            dethroned_records.append(
                {
                    "key": slot_key,
                    "dethroned_at_utc": now_iso,
                    "reason_codes": reasons,
                    "original_record": rec_copy,
                }
            )
        else:
            kept_champions[slot_key] = rec_copy

    return {
        "ok": True,
        "audited_at_utc": now_iso,
        "total_audited": len(src_map),
        "kept_count": len(kept_champions),
        "dethroned_count": len(dethroned_records),
        "kept_champions": kept_champions,
        "dethroned_records": dethroned_records,
        "thresholds": {
            "min_meaningful_return_pct": min_ret,
            "min_dsr_prob": min_dsr,
            "max_sane_sharpe": max_sr,
        },
    }


def _resolve_turnover_series(
    clean_returns: np.ndarray,
    *,
    position_series: np.ndarray | None,
    turnover_series: np.ndarray | None,
) -> tuple[np.ndarray, str]:
    """解析逐期换手序列用于 2x 滑点压测。"""
    t_len = clean_returns.size
    if turnover_series is not None:
        to = np.asarray(turnover_series, dtype=np.float64).reshape(-1)
        if to.size != t_len:
            raise ValueError(f"turnover_series 长度 {to.size} 与 returns 长度 {t_len} 不一致")
        return np.abs(np.where(np.isfinite(to), to, 0.0)), "explicit"

    if position_series is not None:
        pos = np.asarray(position_series, dtype=np.float64)
        pos_clean = np.where(np.isfinite(pos), pos, 0.0)
        if pos_clean.ndim == 2:
            if pos_clean.shape[0] != t_len:
                raise ValueError(f"position_series 行数 {pos_clean.shape[0]} 与 returns 长度 {t_len} 不一致")
            to = np.sum(np.abs(np.diff(pos_clean, axis=0, prepend=0.0)), axis=1)
        else:
            pos_1d = pos_clean.reshape(-1)
            if pos_1d.size != t_len:
                raise ValueError(f"position_series 长度 {pos_1d.size} 与 returns 长度 {t_len} 不一致")
            to = np.abs(np.diff(pos_1d, prepend=0.0))
        return to, "position_series"

    # 无显式换手/仓位时的保守代理：由零转非零或收益翻号记 1.0，其余活跃期记 0.10
    active = np.abs(clean_returns) > 1e-10
    signs = np.where(active, np.sign(clean_returns), 0.0)
    prev_signs = np.concatenate(([0.0], signs[:-1]))
    flipped = active & (signs != prev_signs)
    proxy = np.where(flipped, 1.0, np.where(active, 0.10, 0.0))
    return proxy.astype(np.float64), "inferred_proxy"


def evaluate_purged_walk_forward(
    returns: np.ndarray,
    *,
    position_series: np.ndarray | None = None,
    turnover_series: np.ndarray | None = None,
    n_folds: int = 5,
    purge_bars: int = 8,
    embargo_bars: int | None = None,
    periods_per_year: float = 252.0,
    base_slippage_bps: float = 5.0,
    min_median_fold_sharpe: float = 0.35,
    min_positive_fold_ratio: float = 0.60,
    min_stress2x_sharpe: float = 0.20,
) -> dict[str, Any]:
    """既有收益序列的分段稳定性和滑点诊断，不执行发现、拟合或选参。

    训练索引只记录隔离边界，不能把已选配方的全段收益当成独立外测。
    晋级另须通过 nested_validation.evaluate_nested_walk_forward 的逐折重训。
    """
    ppy = float(periods_per_year)
    if not math.isfinite(ppy) or ppy <= 0.0:
        raise ValueError(f"periods_per_year 必须为正有限数值，收到: {periods_per_year!r}")
    slip_bps = max(0.0, float(base_slippage_bps))
    if not math.isfinite(slip_bps):
        raise ValueError(f"base_slippage_bps 必须为有限数值，收到: {base_slippage_bps!r}")

    raw = np.asarray(returns, dtype=np.float64).reshape(-1)
    clean = np.where(np.isfinite(raw), raw, 0.0)
    t_len = clean.size
    folds_req = max(2, int(n_folds))
    purge = max(0, int(purge_bars))
    embargo = max(4, int(0.01 * t_len)) if embargo_bars is None else max(0, int(embargo_bars))
    gap = purge + embargo

    min_init_train = 10
    min_per_fold = 4
    if t_len < min_init_train + gap + folds_req * min_per_fold:
        return {
            "ok": False,
            "passed": False,
            "error": (
                f"样本长度 T={t_len} 不足，无法构建 {folds_req} 折 Purged & Embargoed 切分 "
                f"(purge={purge}, embargo={embargo}, min_required={min_init_train + gap + folds_req * min_per_fold})"
            ),
            "reason_codes": ["INSUFFICIENT_SAMPLE_FOR_PURGED_WF"],
            "n_obs": int(t_len),
            "n_folds": folds_req,
            "purge_bars": purge,
            "embargo_bars": embargo,
            "gap_bars": gap,
            "folds": [],
        }

    turnover, turnover_source = _resolve_turnover_series(
        clean,
        position_series=position_series,
        turnover_series=turnover_series,
    )
    # 传入 returns 已含 1x 基准滑点，2x 滑点压测额外再扣除 1x base_slippage_bps
    stress2x_returns = clean - turnover * (slip_bps / 10_000.0)

    avail_after_gap = t_len - gap
    init_train = max(min_init_train, avail_after_gap // (folds_req + 1))
    oos_start = init_train + gap
    if t_len - oos_start < folds_req * min_per_fold:
        oos_start = t_len - folds_req * min_per_fold
        init_train = oos_start - gap

    oos_indices = np.arange(oos_start, t_len, dtype=np.int64)
    test_splits = np.array_split(oos_indices, folds_req)

    folds: list[dict[str, Any]] = []
    fold_sharpes: list[float] = []
    fold_stress2x_sharpes: list[float] = []
    stitched_idx_parts: list[np.ndarray] = []

    for k, test_idx in enumerate(test_splits):
        t_start = int(test_idx[0])
        t_end = int(test_idx[-1]) + 1
        train_end = t_start - gap
        train_idx = np.arange(0, train_end, dtype=np.int64)

        sub_ret = clean[test_idx]
        sub_ret_2x = stress2x_returns[test_idx]
        sr_raw = _annualized_sharpe_1d(sub_ret, ppy)
        sr_2x_raw = _annualized_sharpe_1d(sub_ret_2x, ppy)
        sr_val = sr_raw if math.isfinite(sr_raw) else (100.0 if sr_raw > 0 else -100.0)
        sr_2x_val = sr_2x_raw if math.isfinite(sr_2x_raw) else (100.0 if sr_2x_raw > 0 else -100.0)

        fold_sharpes.append(sr_val)
        fold_stress2x_sharpes.append(sr_2x_val)
        stitched_idx_parts.append(test_idx)

        folds.append(
            {
                "fold": int(k),
                "train_start": int(train_idx[0]),
                "train_end": int(train_end),
                "test_start": t_start,
                "test_end": t_end,
                "train_idx": train_idx.tolist(),
                "test_idx": test_idx.tolist(),
                "purge_bars": purge,
                "embargo_bars": embargo,
                "gap_bars": t_start - int(train_end),
                "n_train": int(train_idx.size),
                "n_test": int(test_idx.size),
                "fold_sharpe": round(float(sr_val), 4),
                "fold_stress2x_sharpe": round(float(sr_2x_val), 4),
                "fold_return_pct": round(_compound_return_pct(sub_ret), 4),
                "fold_stress2x_return_pct": round(_compound_return_pct(sub_ret_2x), 4),
            }
        )

    stitched_idx = np.concatenate(stitched_idx_parts, axis=0)
    stitched_ret = clean[stitched_idx]
    stitched_ret_2x = stress2x_returns[stitched_idx]

    median_fold_sharpe = float(np.median(fold_sharpes))
    mean_fold_sharpe = float(np.mean(fold_sharpes))
    positive_fold_ratio = float(np.mean(np.asarray(fold_sharpes, dtype=np.float64) > 0.0))

    stitched_oos_sharpe = _annualized_sharpe_1d(stitched_ret, ppy)
    stitched_stress2x_sharpe = _annualized_sharpe_1d(stitched_ret_2x, ppy)
    stitched_oos_sr_safe = stitched_oos_sharpe if math.isfinite(stitched_oos_sharpe) else (100.0 if stitched_oos_sharpe > 0 else -100.0)
    stitched_2x_sr_safe = stitched_stress2x_sharpe if math.isfinite(stitched_stress2x_sharpe) else (100.0 if stitched_stress2x_sharpe > 0 else -100.0)

    reason_codes: list[str] = []
    if median_fold_sharpe < float(min_median_fold_sharpe):
        reason_codes.append("LOW_MEDIAN_FOLD_SHARPE")
    if positive_fold_ratio < float(min_positive_fold_ratio):
        reason_codes.append("LOW_POSITIVE_FOLD_RATIO")
    if stitched_2x_sr_safe < float(min_stress2x_sharpe):
        reason_codes.append("FAILED_STRESS_2X_SLIPPAGE")

    passed = len(reason_codes) == 0
    return {
        "ok": True,
        "passed": passed,
        "reason_codes": reason_codes,
        "n_obs": int(t_len),
        "n_folds": len(folds),
        "purge_bars": purge,
        "embargo_bars": embargo,
        "gap_bars": gap,
        "base_slippage_bps": slip_bps,
        "turnover_source": turnover_source,
        "median_fold_sharpe": round(median_fold_sharpe, 4),
        "mean_fold_sharpe": round(mean_fold_sharpe, 4),
        "positive_fold_ratio": round(positive_fold_ratio, 4),
        "stitched_oos_sharpe": round(float(stitched_oos_sr_safe), 4),
        "stitched_stress2x_sharpe": round(float(stitched_2x_sr_safe), 4),
        "stitched_oos_return_pct": round(_compound_return_pct(stitched_ret), 4),
        "stitched_stress2x_return_pct": round(_compound_return_pct(stitched_ret_2x), 4),
        "stitched_oos_indices": stitched_idx.tolist(),
        "folds": folds,
        "thresholds": {
            "min_median_fold_sharpe": float(min_median_fold_sharpe),
            "min_positive_fold_ratio": float(min_positive_fold_ratio),
            "min_stress2x_sharpe": float(min_stress2x_sharpe),
        },
    }


def evaluate_cpcv_pbo_with_benchmarks(
    candidate_returns: np.ndarray,
    *,
    peer_returns_list: Sequence[np.ndarray] | None = None,
    benchmark_returns_list: Sequence[np.ndarray] | None = None,
    n_blocks: int = 8,
    purge_bars: int = 8,
    embargo_bars: int = 5,
    periods_per_year: float = 252.0,
    max_pbo: float = 0.25,
) -> dict[str, Any]:
    """强制 `M >= 4` 真实竞争序列的 CSCV/PBO + CPCV 评估（复用 `institutional_math.compute_cscv_pbo_and_cpcv`）。

    Fail-Closed：拼接 `peer_returns_list` + `benchmark_returns_list` 后若真实总列数 `< 4`，
    拒绝拼入零收益/反向/降频合成伪对照，直接返回 `passed=False` 与 `INSUFFICIENT_REAL_BENCHMARKS_FOR_CPCV`。
    """
    cand_raw = np.asarray(candidate_returns, dtype=np.float64).reshape(-1)
    cand_clean = np.where(np.isfinite(cand_raw), cand_raw, 0.0)
    if cand_clean.size == 0:
        return {
            "ok": False,
            "passed": False,
            "error": "candidate_returns 为空，无法执行 CPCV/PBO 检验",
            "reason_codes": ["EMPTY_CANDIDATE_RETURNS"],
            "n_strategies": 0,
            "n_obs": 0,
            "max_pbo": float(max_pbo),
        }

    peers_clean: list[np.ndarray] = []
    for item in peer_returns_list or []:
        arr = np.asarray(item, dtype=np.float64).reshape(-1)
        if arr.size > 0:
            peers_clean.append(np.where(np.isfinite(arr), arr, 0.0))

    benchmarks_clean: list[np.ndarray] = []
    for item in benchmark_returns_list or []:
        arr = np.asarray(item, dtype=np.float64).reshape(-1)
        if arr.size > 0:
            benchmarks_clean.append(np.where(np.isfinite(arr), arr, 0.0))

    all_series = [cand_clean, *peers_clean, *benchmarks_clean]
    common_len = min(s.size for s in all_series)
    cols: list[np.ndarray] = [s[-common_len:] for s in all_series]

    # Fail-Closed：拒绝拼入合成伪对照（现金零收益/反向/降频抽样），真实竞争列 < 4 直接拦截
    if len(cols) < 4:
        return {
            "ok": False,
            "passed": False,
            "error": f"真实候选+peers+基准共 {len(cols)} 列 (< 4)，拒绝拼入合成伪对照执行 CPCV/PBO",
            "reason_codes": ["INSUFFICIENT_REAL_BENCHMARKS_FOR_CPCV"],
            "n_strategies": int(len(cols)),
            "n_obs": int(common_len),
            "n_peers": len(peers_clean),
            "n_benchmarks": len(benchmarks_clean),
            "synthetic_controls_added": [],
            "max_pbo": float(max_pbo),
        }

    synthetic_added: list[str] = []
    strategy_matrix = np.column_stack(cols)
    cscv_res = compute_cscv_pbo_and_cpcv(
        strategy_matrix,
        n_blocks=int(n_blocks),
        purge_bars=int(purge_bars),
        embargo_bars=int(embargo_bars),
        periods_per_year=float(periods_per_year),
    )

    max_pbo_val = float(max_pbo)
    if not cscv_res.get("ok"):
        return {
            "ok": False,
            "passed": False,
            "error": str(cscv_res.get("error") or "CSCV/CPCV 计算失败"),
            "reason_codes": ["CPCV_COMPUTE_FAILED"],
            "n_strategies": int(strategy_matrix.shape[1]),
            "n_obs": int(strategy_matrix.shape[0]),
            "n_peers": len(peers_clean),
            "n_benchmarks": len(benchmarks_clean),
            "synthetic_controls_added": synthetic_added,
            "max_pbo": max_pbo_val,
            "cscv_raw": cscv_res,
        }

    pbo_val = float(cscv_res["pbo"])
    passed = pbo_val <= max_pbo_val
    reason_codes = [] if passed else ["PBO_EXCEEDS_THRESHOLD"]

    return {
        "ok": True,
        "passed": passed,
        "reason_codes": reason_codes,
        "pbo": pbo_val,
        "pbo_pct": float(cscv_res["pbo_pct"]),
        "max_pbo": max_pbo_val,
        "logit_median": float(cscv_res["logit_median"]),
        "oos_sharpe_median": float(cscv_res["oos_sharpe_median"]),
        "oos_sharpe_p05": float(cscv_res["oos_sharpe_p05"]),
        "oos_positive_path_ratio": float(cscv_res["oos_positive_path_ratio"]),
        "is_vs_oos_degradation_slope": float(cscv_res["is_vs_oos_degradation_slope"]),
        "n_combinations": int(cscv_res["n_combinations"]),
        "n_blocks": int(cscv_res["n_blocks"]),
        "purge_bars": int(cscv_res["purge_bars"]),
        "embargo_bars": int(cscv_res["embargo_bars"]),
        "avg_excluded_train_bars": float(cscv_res["avg_excluded_train_bars"]),
        "verdict": str(cscv_res["verdict"]),
        "cpcv_all_paths_positive": bool(cscv_res["cpcv_all_paths_positive"]),
        "n_strategies": int(strategy_matrix.shape[1]),
        "n_obs": int(strategy_matrix.shape[0]),
        "n_peers": len(peers_clean),
        "n_benchmarks": len(benchmarks_clean),
        "synthetic_controls_added": synthetic_added,
        "cscv_raw": cscv_res,
    }


def evaluate_multiple_testing_gate(
    observed_sharpe: float,
    *,
    n_obs: int,
    effective_trials: float,
    periods_per_year: float = 252.0,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    min_dsr_prob: float = 0.50,
) -> dict[str, Any]:
    """多重检验门禁：复用 `overfit_metrics.compute_deflated_sharpe_ratio` + Harvey-Liu-Zhu (2016) t 阈值。"""
    sr = _safe_finite_float(observed_sharpe)
    n_eff_raw = _safe_finite_float(effective_trials)
    ppy = _safe_finite_float(periods_per_year)
    t_len = int(n_obs)

    if sr is None or n_eff_raw is None or ppy is None or ppy <= 0.0 or t_len < 2:
        return {
            "ok": False,
            "passed": False,
            "dsr_passed": False,
            "hlz_passed": False,
            "reason_codes": ["INVALID_MULTIPLE_TESTING_INPUT"],
            "error": (
                f"无效输入参数: observed_sharpe={observed_sharpe!r}, n_obs={n_obs!r}, "
                f"effective_trials={effective_trials!r}, periods_per_year={periods_per_year!r}"
            ),
        }

    n_eff = max(1.0, n_eff_raw)
    n_trials_int = max(1, int(math.ceil(n_eff)))

    dsr = compute_deflated_sharpe_ratio(
        sr,
        n_obs=t_len,
        n_trials=n_trials_int,
        skewness=float(skewness),
        kurtosis=float(kurtosis),
        periods_per_year=ppy,
        is_annualized=True,
    )

    # Harvey-Liu-Zhu (2016) 多重检验 t 阈值：sqrt(2 * ln(max(2, N_eff)))
    hlz_t_threshold = math.sqrt(2.0 * math.log(max(2.0, n_eff)))

    sr_per_obs = sr / math.sqrt(ppy)
    sk = float(skewness)
    ku = float(kurtosis)
    var_adj = max(1e-8, 1.0 - sk * sr_per_obs + ((ku - 1.0) / 4.0) * (sr_per_obs ** 2))
    raw_t_stat = sr_per_obs * math.sqrt(float(t_len - 1))
    observed_t_stat = raw_t_stat / math.sqrt(var_adj)

    dsr_prob = float(dsr["dsr_prob"])
    min_dsr = float(min_dsr_prob)
    dsr_passed = dsr_prob >= min_dsr
    hlz_passed = observed_t_stat >= hlz_t_threshold

    reason_codes: list[str] = []
    if not dsr_passed:
        reason_codes.append("DSR_BELOW_THRESHOLD")
    if not hlz_passed:
        reason_codes.append("HLZ_T_STAT_BELOW_THRESHOLD")

    passed = dsr_passed and hlz_passed
    return {
        "ok": True,
        "passed": passed,
        "dsr_passed": dsr_passed,
        "hlz_passed": hlz_passed,
        "reason_codes": reason_codes,
        "dsr_prob": dsr_prob,
        "dsr_z_score": float(dsr["z_score"]),
        "expected_max_null_sharpe": float(dsr["expected_max_null_sharpe"]),
        "observed_sharpe": float(dsr["observed_sharpe"]),
        "observed_t_stat": round(float(observed_t_stat), 4),
        "raw_t_stat": round(float(raw_t_stat), 4),
        "hlz_t_threshold": round(float(hlz_t_threshold), 4),
        "effective_trials": round(float(n_eff), 4),
        "n_trials_used": n_trials_int,
        "n_obs": t_len,
        "min_dsr_prob": min_dsr,
        "verdict": str(dsr["verdict"]),
        "dsr_detail": dsr,
    }


def diebold_mariano_paired_test(
    loss_baseline: np.ndarray,
    loss_model: np.ndarray,
    *,
    max_lag: int | None = None,
) -> dict[str, Any]:
    """纯 NumPy 配对 Diebold-Mariano (1995) 检验（Newey-West HAC 标准误 + 单侧正态近似 p 值）。

    配对损失差定义：`d = loss_baseline - loss_model`。
    `d > 0` 表示 `loss_model < loss_baseline`（模型损失更低、显著更优），单侧检验 `H1: E[d] > 0`。
    """
    lb = np.asarray(loss_baseline, dtype=np.float64).reshape(-1)
    lm = np.asarray(loss_model, dtype=np.float64).reshape(-1)
    if lb.size != lm.size:
        return {
            "ok": False,
            "error": f"loss_baseline 长度 {lb.size} 与 loss_model 长度 {lm.size} 不一致",
        }

    valid = np.isfinite(lb) & np.isfinite(lm)
    d = lb[valid] - lm[valid]
    n = d.size
    if n < 2:
        return {
            "ok": False,
            "error": f"有效配对样本数不足 (n={n} < 2)",
            "n_obs": int(n),
        }

    d_mean = float(np.mean(d))
    centered = d - d_mean
    lrv, eff_lag = _newey_west_long_run_variance(centered, max_lag=max_lag)
    hac_se = math.sqrt(max(0.0, lrv) / float(n))

    if hac_se <= 1e-15:
        if abs(d_mean) <= 1e-15:
            t_stat = 0.0
            p_one = 0.5
        elif d_mean > 0.0:
            t_stat = 100.0
            p_one = 0.0
        else:
            t_stat = -100.0
            p_one = 1.0
    else:
        t_stat = d_mean / hac_se
        p_one = _normal_upper_tail(t_stat)

    p_two = min(1.0, 2.0 * min(p_one, 1.0 - p_one))
    return {
        "ok": True,
        "n_obs": int(n),
        "max_lag": int(eff_lag),
        "mean_loss_diff": round(d_mean, 8),
        "hac_se": round(hac_se, 8),
        "hac_long_run_var": round(lrv, 10),
        "t_stat": round(float(t_stat), 6),
        # 下游按试验次数收紧门槛，显示精度不能改变裁决。
        "p_value": float(p_one),
        "p_value_two_sided": float(p_two),
        "model_outperforms_at_5pct": bool(t_stat > 0.0 and p_one < 0.05),
    }


def ledoit_wolf_sharpe_diff_test(
    returns_challenger: np.ndarray,
    returns_benchmark: np.ndarray,
    *,
    max_lag: int | None = None,
) -> dict[str, Any]:
    """Ledoit-Wolf (2008) 稳健夏普比率差检验（Delta Method + Newey-West HAC 方差校正）。

    检验 `H1: SR(challenger) > SR(benchmark)`；`z_score` 对年化因子严格尺度不变。
    """
    ra = np.asarray(returns_challenger, dtype=np.float64).reshape(-1)
    rb = np.asarray(returns_benchmark, dtype=np.float64).reshape(-1)
    if ra.size != rb.size:
        return {
            "ok": False,
            "error": f"收益序列长度不匹配: challenger={ra.size}, benchmark={rb.size}",
            "z_score": 0.0,
            "p_value": 0.5,
        }

    valid = np.isfinite(ra) & np.isfinite(rb)
    a = ra[valid]
    b = rb[valid]
    n = a.size
    if n < 2:
        return {
            "ok": False,
            "error": f"有效对齐步数不足 (n={n} < 2)",
            "n_obs": int(n),
            "z_score": 0.0,
            "p_value": 0.5,
            "sharpe_challenger": 0.0,
            "sharpe_benchmark": 0.0,
            "sharpe_diff": 0.0,
            "hac_se": 0.0,
        }

    mu_a = float(np.mean(a))
    mu_b = float(np.mean(b))
    gamma_a = float(np.mean(a * a))
    gamma_b = float(np.mean(b * b))
    var_a = max(0.0, gamma_a - mu_a * mu_a)
    var_b = max(0.0, gamma_b - mu_b * mu_b)

    a_active = var_a > 1e-16
    b_active = var_b > 1e-16

    sr_a = (mu_a / math.sqrt(var_a)) if a_active else 0.0
    sr_b = (mu_b / math.sqrt(var_b)) if b_active else 0.0
    sr_diff = sr_a - sr_b

    if not a_active and not b_active:
        return {
            "ok": True,
            "n_obs": int(n),
            "max_lag": 0,
            "sharpe_challenger": 0.0,
            "sharpe_benchmark": 0.0,
            "sharpe_diff": 0.0,
            "hac_se": 0.0,
            "z_score": 0.0,
            "p_value": 0.5,
        }

    # Ledoit-Wolf (2008) Eq. 8 Delta-Method 梯度；单侧零方差退化时对应梯度置零
    grad = np.zeros(4, dtype=np.float64)
    if a_active:
        denom_a = var_a ** 1.5
        grad[0] = gamma_a / denom_a
        grad[2] = -0.5 * mu_a / denom_a
    if b_active:
        denom_b = var_b ** 1.5
        grad[1] = -gamma_b / denom_b
        grad[3] = 0.5 * mu_b / denom_b

    v_centered = np.column_stack(
        (
            a - mu_a,
            b - mu_b,
            a * a - gamma_a,
            b * b - gamma_b,
        )
    )
    influence = v_centered @ grad
    lrv, eff_lag = _newey_west_long_run_variance(influence, max_lag=max_lag)
    hac_se = math.sqrt(max(0.0, lrv) / float(n))

    if hac_se <= 1e-15:
        if abs(sr_diff) <= 1e-12:
            z_score = 0.0
            p_val = 0.5
        elif sr_diff > 0.0:
            z_score = 100.0
            p_val = 0.0
        else:
            z_score = -100.0
            p_val = 1.0
    else:
        z_score = sr_diff / hac_se
        p_val = _normal_upper_tail(z_score)

    return {
        "ok": True,
        "n_obs": int(n),
        "max_lag": int(eff_lag),
        "sharpe_challenger": round(float(sr_a), 6),
        "sharpe_benchmark": round(float(sr_b), 6),
        "sharpe_diff": round(float(sr_diff), 6),
        "hac_se": round(float(hac_se), 6),
        "z_score": round(float(z_score), 6),
        "p_value": round(float(p_val), 8),
    }
