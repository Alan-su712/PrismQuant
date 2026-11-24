"""严格因果滚动岭回归（Walk-Forward Ridge）横截面选股打分器。

严格保证零未来函数：
1. 训练样本 `(X_t, y_t)` 仅从已收盘日线读取，且要求特征日 `t` 与未来标签结算日 `t + horizon_days` 均严格早于评估日；
2. 任何时候修改或追加截止时间之后的日线，不会对模型权重或预测分数产生任何比特级影响；
3. 历史样本不足时安全降级为未拟合状态 (`ml_bonus = 0.0`)，绝不阻断实盘/模拟盘运行。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime
from typing import Mapping, Sequence

import numpy as np

from quant_system.calendar import ET
from quant_system.data.bars import Bar, filter_closed_daily_bars
from quant_system.strategy.alpha_stock_swing import MarketRegime, StockSnapshot, _ema_series


@dataclass(frozen=True)
class MLModelState:
    """已训练因果岭回归模型参数快照（纯值对象，可序列化）。"""

    fitted: bool
    n_samples: int
    as_of_day: str
    ridge_alpha: float
    mean: tuple[float, ...]
    std: tuple[float, ...]
    weights: tuple[float, ...]
    train_ic: float = 0.0


def extract_feature_vector(
    snap: StockSnapshot,
    regime: MarketRegime,
    vix_term_ratio: float = 0.92,
) -> np.ndarray:
    """提取 10 维横截面与宏观状态特征（仅使用当期及此前已实现指标）。"""
    vr = float(vix_term_ratio) if (math.isfinite(vix_term_ratio) and vix_term_ratio > 0.0) else 0.92
    vec = np.asarray(
        [
            snap.rs20,
            snap.rs63,
            snap.ret5,
            snap.rsi5 / 100.0,
            snap.z20,
            snap.vol20_ann,
            snap.dist_ema20,
            snap.vol_ratio,
            vr,
            regime.ret20,
        ],
        dtype=float,
    )
    return np.where(np.isfinite(vec), vec, 0.0)


def _wilder_rsi_series(closes: np.ndarray, period: int = 5) -> np.ndarray:
    n = len(closes)
    out = np.full(n, 50.0, dtype=float)
    if n < period + 2:
        return out
    deltas = np.diff(closes)
    gains = np.where(deltas > 0.0, deltas, 0.0)
    losses = np.where(deltas < 0.0, -deltas, 0.0)
    avg_g = float(gains[:period].mean())
    avg_l = float(losses[:period].mean())
    out[period] = 100.0 if avg_l <= 1e-12 else (100.0 - 100.0 / (1.0 + avg_g / avg_l))
    for i in range(period, len(deltas)):
        avg_g = (avg_g * (period - 1) + float(gains[i])) / period
        avg_l = (avg_l * (period - 1) + float(losses[i])) / period
        out[i + 1] = 100.0 if avg_l <= 1e-12 else (100.0 - 100.0 / (1.0 + avg_g / avg_l))
    return out


def _unfitted_state(n_samples: int, as_of_day: str, ridge_alpha: float) -> MLModelState:
    return MLModelState(
        fitted=False,
        n_samples=int(n_samples),
        as_of_day=as_of_day,
        ridge_alpha=float(ridge_alpha),
        mean=(),
        std=(),
        weights=(),
        train_ic=0.0,
    )


def _rolling_mean_std(arr: np.ndarray, window: int) -> tuple[np.ndarray, np.ndarray]:
    n = len(arr)
    means = np.full(n, np.nan, dtype=float)
    stds = np.full(n, np.nan, dtype=float)
    if n < window or window <= 0:
        return means, stds
    sw = np.lib.stride_tricks.sliding_window_view(arr, window)
    means[window - 1 :] = sw.mean(axis=1)
    if window > 1:
        stds[window - 1 :] = sw.std(axis=1, ddof=1)
    else:
        stds[window - 1 :] = 0.0
    return means, stds


def fit_causal_ridge_from_bars(
    bars_map: Mapping[str, Sequence[Bar]],
    universe: Sequence[str],
    *,
    bench_symbol: str = "QQQ",
    vix_ratio_by_day: Mapping[str, float] | None = None,
    horizon_days: int = 10,
    ridge_alpha: float = 600.0,
    max_samples: int = 6000,
    min_samples: int = 300,
    as_of: datetime | None = None,
) -> MLModelState:
    """在严格因果净化窗口上拟合 10 日相对超额收益 Ridge 模型。

    仅使用 `t + horizon_days < N` 的历史已完成样本，绝不触碰评估日及未来价格。
    """
    h_days = max(1, int(horizon_days))
    lam = max(1e-6, float(ridge_alpha))

    def _clean_bars(seq: Sequence[Bar]) -> list[Bar]:
        valid = [b for b in seq if b.close > 0 and b.high >= b.low > 0]
        if as_of is not None:
            return filter_closed_daily_bars(valid, as_of)
        by_day: dict[date, Bar] = {}
        for b in sorted(valid, key=lambda item: item.timestamp):
            d = b.timestamp.astimezone(ET).date()
            by_day[d] = b
        return [by_day[d] for d in sorted(by_day)]

    bench_bars = _clean_bars(bars_map.get(bench_symbol) or ())
    n_bench = len(bench_bars)
    if n_bench < 64 + h_days + 5:
        last_d = bench_bars[-1].timestamp.astimezone(ET).date().isoformat() if bench_bars else ""
        return _unfitted_state(0, last_d, lam)

    b_dates = [b.timestamp.astimezone(ET).date() for b in bench_bars]
    b_day_strs = [d.isoformat() for d in b_dates]
    b_date_to_idx = {d: idx for idx, d in enumerate(b_dates)}
    as_of_day = b_day_strs[-1]
    qc = np.asarray([float(b.close) for b in bench_bars], dtype=float)

    q_ret20_arr = np.zeros(n_bench, dtype=float)
    q_ret63_arr = np.zeros(n_bench, dtype=float)
    q_fwd_arr = np.zeros(n_bench, dtype=float)
    q_ret20_arr[63:] = qc[63:] / qc[43:-20] - 1.0
    q_ret63_arr[63:] = qc[63:] / qc[:-63] - 1.0
    q_fwd_arr[: n_bench - h_days] = qc[h_days:] / qc[:-h_days] - 1.0

    # 严格因果前向填充 VIX/VIX3M 比率（仅使用 <= as_of_day 数据）
    v_ratio_aligned = np.full(n_bench, 0.92, dtype=float)
    if vix_ratio_by_day:
        sorted_v_days = sorted(
            (str(k), float(v))
            for k, v in vix_ratio_by_day.items()
            if str(k) <= as_of_day and math.isfinite(float(v)) and float(v) > 0
        )
        if sorted_v_days:
            v_idx = 0
            cur_vr = 0.92
            for t_i, day_s in enumerate(b_day_strs):
                while v_idx < len(sorted_v_days) and sorted_v_days[v_idx][0] <= day_s:
                    cur_vr = sorted_v_days[v_idx][1]
                    v_idx += 1
                v_ratio_aligned[t_i] = cur_vr

    t_valid = np.arange(63, n_bench - h_days, dtype=int)
    t_parts: list[np.ndarray] = []
    s_parts: list[str] = []
    x_parts: list[np.ndarray] = []
    y_parts: list[np.ndarray] = []

    for sym_i, raw_sym in enumerate(universe):
        sym = str(raw_sym).strip().upper()
        s_bars = _clean_bars(bars_map.get(sym) or ())
        if len(s_bars) < 64 + h_days:
            continue
        bench_to_sym = np.full(n_bench, -1, dtype=int)
        for bi, b in enumerate(s_bars):
            ti = b_date_to_idx.get(b.timestamp.astimezone(ET).date())
            if ti is not None:
                bench_to_sym[ti] = bi

        bi0 = bench_to_sym[t_valid]
        bi1 = bench_to_sym[t_valid + h_days]
        mask = (bi0 >= 63) & (bi1 > bi0)
        if not np.any(mask):
            continue

        ti_m = t_valid[mask]
        b0 = bi0[mask]
        b1 = bi1[mask]

        closes = np.asarray([float(b.close) for b in s_bars], dtype=float)
        vols = np.asarray([max(0.0, float(b.volume)) for b in s_bars], dtype=float)
        ema20 = _ema_series(closes, 20)
        rsi5 = _wilder_rsi_series(closes, 5)
        sma20, std20 = _rolling_mean_std(closes, 20)
        avgv20, _ = _rolling_mean_std(vols, 20)

        daily_rets = np.zeros(len(closes), dtype=float)
        daily_rets[1:] = closes[1:] / closes[:-1] - 1.0
        _, vol20_daily = _rolling_mean_std(daily_rets, 20)
        vol20_ann = np.where(np.isfinite(vol20_daily), vol20_daily * math.sqrt(252.0), 0.35)

        px = closes[b0]
        good = (px > 0.0) & (ema20[b0] > 0.0) & np.isfinite(sma20[b0])
        if not np.any(good):
            continue
        ti_m = ti_m[good]
        b0 = b0[good]
        b1 = b1[good]
        px = closes[b0]

        ret5 = px / closes[b0 - 5] - 1.0
        ret20 = px / closes[b0 - 20] - 1.0
        ret63 = px / closes[b0 - 63] - 1.0
        rs20 = ret20 - q_ret20_arr[ti_m]
        rs63 = ret63 - q_ret63_arr[ti_m]
        s20_sd = np.where(np.isfinite(std20[b0]), std20[b0], px * 0.01)
        z20 = (px - sma20[b0]) / np.maximum(s20_sd, px * 0.005)
        dist_ema20 = px / ema20[b0] - 1.0
        av20 = np.where(np.isfinite(avgv20[b0]), avgv20[b0], 0.0)
        vol_ratio = np.where(av20 > 1.0, vols[b0] / np.maximum(av20, 1.0), 1.0)

        X_sym = np.column_stack(
            [
                rs20,
                rs63,
                ret5,
                rsi5[b0] / 100.0,
                z20,
                vol20_ann[b0],
                dist_ema20,
                vol_ratio,
                v_ratio_aligned[ti_m],
                q_ret20_arr[ti_m],
            ]
        )
        X_sym = np.where(np.isfinite(X_sym), X_sym, 0.0)
        y_sym = np.clip((closes[b1] / px - 1.0) - q_fwd_arr[ti_m], -0.35, 0.35)

        t_parts.append(ti_m)
        s_parts.append(np.full(len(ti_m), sym_i, dtype=int))
        x_parts.append(X_sym)
        y_parts.append(y_sym)

    total_n = sum(len(t) for t in t_parts)
    if total_n < int(min_samples):
        return _unfitted_state(total_n, as_of_day, lam)

    t_all = np.concatenate(t_parts)
    s_all = np.concatenate(s_parts)
    X_all = np.vstack(x_parts)
    y_all = np.concatenate(y_parts)

    # 按时间顺序（同日按标的序）排序，截取最近 max_samples 条跨全股票池横截面样本
    order = np.lexsort((s_all, t_all))[-int(max_samples) :]
    Xtr = X_all[order]
    ytr = y_all[order]

    mu = Xtr.mean(axis=0)
    sd = np.maximum(Xtr.std(axis=0), 1e-6)
    Z = (Xtr - mu) / sd
    w = np.linalg.solve(Z.T @ Z + lam * np.eye(Z.shape[1]), Z.T @ ytr)

    ic = 0.0
    n_ic = min(250, len(ytr))
    if n_ic >= 20:
        preds_recent = Z[-n_ic:] @ w
        y_recent = ytr[-n_ic:]
        if float(np.std(preds_recent)) > 1e-12 and float(np.std(y_recent)) > 1e-12:
            c = float(np.corrcoef(preds_recent, y_recent)[0, 1])
            ic = round(c, 4) if math.isfinite(c) else 0.0

    return MLModelState(
        fitted=True,
        n_samples=len(ytr),
        as_of_day=as_of_day,
        ridge_alpha=lam,
        mean=tuple(round(float(x), 8) for x in mu),
        std=tuple(round(float(x), 8) for x in sd),
        weights=tuple(round(float(x), 8) for x in w),
        train_ic=ic,
    )


def predict_ml_score_bonus(
    model: MLModelState | None,
    snap: StockSnapshot,
    regime: MarketRegime,
    *,
    vix_term_ratio: float = 0.92,
    scale: float = 180.0,
    clip_pts: float = 15.0,
) -> tuple[float, float]:
    """返回 `(预测 10 日相对超额收益, 综合分加减修正分)`；未拟合时返回 `(0.0, 0.0)`。"""
    if model is None or not model.fitted or not model.weights:
        return 0.0, 0.0
    fv = extract_feature_vector(snap, regime, vix_term_ratio=vix_term_ratio)
    mu = np.asarray(model.mean, dtype=float)
    sd = np.maximum(np.asarray(model.std, dtype=float), 1e-6)
    w = np.asarray(model.weights, dtype=float)
    if fv.shape != w.shape or mu.shape != w.shape or sd.shape != w.shape:
        return 0.0, 0.0
    pred_10d = float(((fv - mu) / sd) @ w)
    if not math.isfinite(pred_10d):
        return 0.0, 0.0
    bonus = float(np.clip(pred_10d * float(scale), -float(clip_pts), float(clip_pts)))
    return round(pred_10d, 5), round(bonus, 2)
