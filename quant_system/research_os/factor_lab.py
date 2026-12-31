"""PrismQuant Research OS — Factor Lab 单因子体检罗盘、滚动 IC、分位单调性、多因子相关性热力矩阵与 Saved Runs 档案库。

支持安全 AST 时间序列公式（严禁 eval/exec），覆盖微结构与订单流研究算子：
ts_zscore, ts_mean, ts_std, ts_sum, ts_rank, ts_max, ts_min, ts_delta, ts_ret, ts_ema,
ts_corr, ts_slope, ts_skew, s_log1p, log, abs, sign, clip, winsorize, rsi, kaufman_er, delay
"""

from __future__ import annotations

import ast
import hashlib
import math
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from quant_system.io_utils import FileLock, atomic_write_json, safe_read_json
from quant_system.paths import RUNTIME
from quant_system.research_os.hmm_regime import canonicalize_market, fit_hmm_regimes
from quant_system.research_os.orderflow_features import extract_microstructure_features
from quant_system.research_os.panel_alpha_algebra import (
    CRYPTO_FORBIDDEN_FIELD_NAMES,
    PanelFeatureBundle,
    cs_demean_masked,
    cs_neutralize_masked,
    cs_rank_masked,
    cs_winsorize_masked,
    cs_zscore_masked,
    is_crypto_market,
)

SAVED_RUNS_PATH = RUNTIME / "research_os" / "saved_factor_runs.json"
SAVED_RUNS_LOCK = RUNTIME / "research_os" / "saved_factor_runs.lock"

PRESET_FACTORS: list[dict[str, str]] = [
    {
        "id": "ofi_momentum",
        "name_cn": "订单流净失衡动量 (OFI Z20)",
        "name_en": "Order-Flow Imbalance Z20",
        "formula": "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
        "category": "orderflow",
    },
    {
        "id": "trade_count_surge",
        "name_cn": "成交笔数对数脉冲 (Trade Surge)",
        "name_en": "Trade Count Log-Z20",
        "formula": "ts_zscore(s_log1p(trade_count), 20)",
        "category": "microstructure",
    },
    {
        "id": "entropy_compression",
        "name_cn": "收益香农熵压缩反转",
        "name_en": "Entropy Compression",
        "formula": "-ts_zscore(np_entropy, 20)",
        "category": "microstructure",
    },
    {
        "id": "buy_duration_pressure",
        "name_cn": "主动买额驻留压力",
        "name_en": "Buy Notional Duration",
        "formula": "winsorize(ts_ema(buy_notional_duration, 5), 3.0)",
        "category": "orderflow",
    },
    {
        "id": "vwap_mean_reversion",
        "name_cn": "VWAP 偏离均值回归",
        "name_en": "VWAP Mean Reversion",
        "formula": "-ts_zscore(vwap_dist, 24) * (1.0 - kaufman_er)",
        "category": "mean_reversion",
    },
    {
        "id": "vol_adjusted_momentum",
        "name_cn": "波动率调节动量 (Sharpe-Mom)",
        "name_en": "Vol-Adjusted Momentum",
        "formula": "clip(ts_ret(close, 12) / (rv_14 + 0.0005), -4.0, 4.0)",
        "category": "momentum",
    },
    {
        "id": "rsi_orderflow_combo",
        "name_cn": "RSI 极值 × 主动买盘共振",
        "name_en": "RSI × Buy Ratio Resonance",
        "formula": "ts_zscore((50.0 - rsi(close, 14)) * (buy_ratio - 0.5), 20)",
        "category": "hybrid",
    },
    {
        "id": "amihud_reversal",
        "name_cn": "低流动性冲击反转",
        "name_en": "Amihud Illiquidity Reversal",
        "formula": "-ts_zscore(ret_5 * (1.0 + abs(amihud_illiq)), 20)",
        "category": "microstructure",
    },
    {
        "id": "volume_recency_5",
        "name_cn": "成交量近期度 (sig_0522 泛化)",
        "name_en": "Volume Temporal Recency (5-bar)",
        "formula": "ts_recency(volume, 5) - 2.0",
        "category": "recency",
    },
    {
        "id": "price_recency_5",
        "name_cn": "价格波动近期度 (sig_0525 泛化)",
        "name_en": "Price Move Recency (5-bar)",
        "formula": "ts_recency(abs(ret_1), 5) - 2.0",
        "category": "recency",
    },
    {
        "id": "recency_ignition",
        "name_cn": "量价近期度共振启动 (Ignition)",
        "name_en": "Vol-Price Recency Ignition",
        "formula": "ts_zscore(sign(ret_5) * (ts_recency(volume, 5) - 2.0) * (ts_recency(abs(ret_1), 5) - 1.5), 24)",
        "category": "recency",
    },
    {
        "id": "recency_absorption",
        "name_cn": "量近价不近筹码吸收背离",
        "name_en": "Recency Absorption Divergence",
        "formula": "ts_zscore(-sign(ret_5) * ((ts_recency(volume, 5) - 2.0) - (ts_recency(abs(ret_1), 5) - 2.0)), 24)",
        "category": "recency",
    },
    {
        "id": "recency_weighted_trend",
        "name_cn": "近期度加权真趋势动量 (CTA)",
        "name_en": "Recency-Weighted True Trend (CTA)",
        "formula": "clip((ts_ret(close, 16) / (rv_14 + 0.0005)) * (0.5 + 0.25 * ts_recency(volume, 8)), -4.0, 4.0)",
        "category": "momentum",
    },
]


# ---------------------------------------------------------------------------
# 1. 安全时间序列与横截面算子库（全部严格因果，支持 1D (T,) 与 2D (T, N) axis=0）
# ---------------------------------------------------------------------------
def _to_arr(x: Any, target_shape: int | tuple[int, ...]) -> np.ndarray:
    shape = (target_shape,) if isinstance(target_shape, int) else tuple(target_shape)
    if isinstance(x, np.ndarray):
        arr = x.astype(np.float64, copy=False)
        if arr.shape == shape:
            return arr
        return np.broadcast_to(arr, shape).astype(np.float64, copy=True)
    return np.full(shape, float(x), dtype=np.float64)


def _apply_colwise_2d(fn: Callable[..., np.ndarray], x: np.ndarray, *args: Any) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    t_len, n_cols = arr.shape
    out = np.full((t_len, n_cols), np.nan, dtype=np.float64)
    for j in range(n_cols):
        out[:, j] = fn(arr[:, j], *args)
    return out


def _op_delay(x: np.ndarray, d: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    step = max(0, int(d))
    if step == 0:
        return arr.copy()
    out = np.full(arr.shape, np.nan, dtype=np.float64)
    if step < arr.shape[0]:
        out[step:] = arr[:-step]
    return out


def _op_ts_delta(x: np.ndarray, d: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    return arr - _op_delay(arr, d)


def _op_ts_ret(x: np.ndarray, d: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    prev = _op_delay(arr, d)
    valid = np.isfinite(arr) & np.isfinite(prev) & (np.abs(prev) > 1e-12)
    safe_prev = np.where(valid, prev, 1.0)
    return np.where(valid, (arr - prev) / safe_prev, np.nan)


def _op_ts_mean(x: np.ndarray, w: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    w = max(1, int(w))
    t_len = arr.shape[0]
    if t_len == 0:
        return np.zeros(arr.shape, dtype=np.float64)
    min_cnt = max(1, min(w, 2))
    if w <= 256:
        pad_shape = (w - 1,) + arr.shape[1:]
        padded = np.concatenate([np.full(pad_shape, np.nan, dtype=np.float64), arr], axis=0)
        win = np.lib.stride_tricks.sliding_window_view(padded, w, axis=0)
        fin = np.isfinite(win)
        cnt = np.sum(fin, axis=-1)
        safe = np.where(fin, win, 0.0)
        out = np.full(arr.shape, np.nan, dtype=np.float64)
        ok = cnt >= min_cnt
        out[ok] = np.sum(safe, axis=-1)[ok] / cnt[ok]
        return out
    if arr.ndim == 2:
        return _apply_colwise_2d(_op_ts_mean, arr, w)
    out = np.full(t_len, np.nan, dtype=np.float64)
    for i in range(t_len):
        lo = max(0, i - w + 1)
        seg = arr[lo : i + 1]
        fin = seg[np.isfinite(seg)]
        if fin.size >= min_cnt:
            out[i] = float(np.mean(fin))
    return out


def _op_ts_sum(x: np.ndarray, w: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    w = max(1, int(w))
    t_len = arr.shape[0]
    if t_len == 0:
        return np.zeros(arr.shape, dtype=np.float64)
    if w <= 256:
        pad_shape = (w - 1,) + arr.shape[1:]
        padded = np.concatenate([np.full(pad_shape, np.nan, dtype=np.float64), arr], axis=0)
        win = np.lib.stride_tricks.sliding_window_view(padded, w, axis=0)
        fin = np.isfinite(win)
        cnt = np.sum(fin, axis=-1)
        safe = np.where(fin, win, 0.0)
        out = np.full(arr.shape, np.nan, dtype=np.float64)
        ok = cnt >= 1
        out[ok] = np.sum(safe, axis=-1)[ok]
        return out
    if arr.ndim == 2:
        return _apply_colwise_2d(_op_ts_sum, arr, w)
    out = np.full(t_len, np.nan, dtype=np.float64)
    for i in range(t_len):
        lo = max(0, i - w + 1)
        seg = arr[lo : i + 1]
        fin = seg[np.isfinite(seg)]
        if fin.size >= 1:
            out[i] = float(np.sum(fin))
    return out


def _op_ts_std(x: np.ndarray, w: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    w = max(2, int(w))
    t_len = arr.shape[0]
    if t_len == 0:
        return np.zeros(arr.shape, dtype=np.float64)
    if w <= 256:
        pad_shape = (w - 1,) + arr.shape[1:]
        padded = np.concatenate([np.full(pad_shape, np.nan, dtype=np.float64), arr], axis=0)
        win = np.lib.stride_tricks.sliding_window_view(padded, w, axis=0)
        fin = np.isfinite(win)
        cnt = np.sum(fin, axis=-1)
        safe = np.where(fin, win, 0.0)
        mu = np.divide(np.sum(safe, axis=-1), np.maximum(cnt, 1), dtype=np.float64)
        diff = np.where(fin, win - mu[..., None], 0.0)
        out = np.full(arr.shape, np.nan, dtype=np.float64)
        ok = cnt >= 2
        out[ok] = np.sqrt(np.sum(diff * diff, axis=-1)[ok] / cnt[ok])
        return out
    if arr.ndim == 2:
        return _apply_colwise_2d(_op_ts_std, arr, w)
    out = np.full(t_len, np.nan, dtype=np.float64)
    for i in range(t_len):
        lo = max(0, i - w + 1)
        seg = arr[lo : i + 1]
        fin = seg[np.isfinite(seg)]
        if fin.size >= 2:
            out[i] = float(np.std(fin))
    return out


def _op_ts_zscore(x: np.ndarray, w: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    mu = _op_ts_mean(arr, w)
    sd = _op_ts_std(arr, w)
    out = np.full_like(arr, np.nan, dtype=np.float64)
    finite_obs = np.isfinite(arr) & np.isfinite(mu) & np.isfinite(sd)
    valid_var = finite_obs & (sd > 1e-12)
    out[finite_obs] = 0.0
    np.divide(arr - mu, sd, out=out, where=valid_var)
    return np.clip(out, -6.0, 6.0)


def _op_ts_rank(x: np.ndarray, w: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    w = max(2, int(w))
    t_len = arr.shape[0]
    if t_len == 0:
        return np.zeros(arr.shape, dtype=np.float64)
    if w <= 256:
        pad_shape = (w - 1,) + arr.shape[1:]
        padded = np.concatenate([np.full(pad_shape, np.nan, dtype=np.float64), arr], axis=0)
        win = np.lib.stride_tricks.sliding_window_view(padded, w, axis=0)
        fin = np.isfinite(win)
        cnt = np.sum(fin, axis=-1)
        cur = arr[..., None]
        le = fin & (win <= cur)
        out = np.full(arr.shape, np.nan, dtype=np.float64)
        ok = np.isfinite(arr) & (cnt >= 2)
        out[ok] = np.sum(le, axis=-1)[ok] / cnt[ok]
        return out
    if arr.ndim == 2:
        return _apply_colwise_2d(_op_ts_rank, arr, w)
    out = np.full(t_len, np.nan, dtype=np.float64)
    for i in range(t_len):
        if not math.isfinite(arr[i]):
            continue
        lo = max(0, i - w + 1)
        seg = arr[lo : i + 1]
        fin = seg[np.isfinite(seg)]
        if fin.size >= 2:
            out[i] = float(np.mean(fin <= arr[i]))
    return out


def _op_ts_max(x: np.ndarray, w: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    w = max(1, int(w))
    t_len = arr.shape[0]
    if t_len == 0:
        return np.zeros(arr.shape, dtype=np.float64)
    if w <= 256:
        pad_shape = (w - 1,) + arr.shape[1:]
        padded = np.concatenate([np.full(pad_shape, np.nan, dtype=np.float64), arr], axis=0)
        win = np.lib.stride_tricks.sliding_window_view(padded, w, axis=0)
        fin = np.isfinite(win)
        cnt = np.sum(fin, axis=-1)
        safe = np.where(fin, win, -np.inf)
        out = np.full(arr.shape, np.nan, dtype=np.float64)
        ok = cnt >= 1
        out[ok] = np.max(safe, axis=-1)[ok]
        return out
    if arr.ndim == 2:
        return _apply_colwise_2d(_op_ts_max, arr, w)
    out = np.full(t_len, np.nan, dtype=np.float64)
    for i in range(t_len):
        seg = arr[max(0, i - w + 1) : i + 1]
        fin = seg[np.isfinite(seg)]
        if fin.size:
            out[i] = float(np.max(fin))
    return out


def _op_ts_min(x: np.ndarray, w: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    w = max(1, int(w))
    t_len = arr.shape[0]
    if t_len == 0:
        return np.zeros(arr.shape, dtype=np.float64)
    if w <= 256:
        pad_shape = (w - 1,) + arr.shape[1:]
        padded = np.concatenate([np.full(pad_shape, np.nan, dtype=np.float64), arr], axis=0)
        win = np.lib.stride_tricks.sliding_window_view(padded, w, axis=0)
        fin = np.isfinite(win)
        cnt = np.sum(fin, axis=-1)
        safe = np.where(fin, win, np.inf)
        out = np.full(arr.shape, np.nan, dtype=np.float64)
        ok = cnt >= 1
        out[ok] = np.min(safe, axis=-1)[ok]
        return out
    if arr.ndim == 2:
        return _apply_colwise_2d(_op_ts_min, arr, w)
    out = np.full(t_len, np.nan, dtype=np.float64)
    for i in range(t_len):
        seg = arr[max(0, i - w + 1) : i + 1]
        fin = seg[np.isfinite(seg)]
        if fin.size:
            out[i] = float(np.min(fin))
    return out


def _op_ts_ema(x: np.ndarray, span: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    w = max(1, int(span))
    alpha = 2.0 / (w + 1.0)
    if arr.ndim == 1:
        out = np.full(arr.size, np.nan, dtype=np.float64)
        prev = math.nan
        for i in range(arr.size):
            val = float(arr[i])
            if not math.isfinite(val):
                out[i] = prev
                continue
            prev = val if not math.isfinite(prev) else (alpha * val + (1.0 - alpha) * prev)
            out[i] = prev
        return out

    t_len, n_cols = arr.shape
    out = np.full((t_len, n_cols), np.nan, dtype=np.float64)
    if t_len == 0 or n_cols == 0:
        return out
    prev_vec = np.full(n_cols, np.nan, dtype=np.float64)
    for t in range(t_len):
        val = arr[t]
        fin_v = np.isfinite(val)
        fin_p = np.isfinite(prev_vec)
        upd = np.where(fin_p, alpha * val + (1.0 - alpha) * prev_vec, val)
        prev_vec = np.where(fin_v, upd, prev_vec)
        out[t] = prev_vec
    return out


def _op_ts_corr(x: np.ndarray, y: np.ndarray, w: int) -> np.ndarray:
    ax, ay = np.broadcast_arrays(np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64))
    w = max(3, int(w))
    t_len = ax.shape[0]
    if t_len == 0:
        return np.zeros(ax.shape, dtype=np.float64)
    if w <= 256:
        pad_shape = (w - 1,) + ax.shape[1:]
        pad_x = np.concatenate([np.full(pad_shape, np.nan, dtype=np.float64), ax], axis=0)
        pad_y = np.concatenate([np.full(pad_shape, np.nan, dtype=np.float64), ay], axis=0)
        wx = np.lib.stride_tricks.sliding_window_view(pad_x, w, axis=0)
        wy = np.lib.stride_tricks.sliding_window_view(pad_y, w, axis=0)
        m = np.isfinite(wx) & np.isfinite(wy)
        cnt = np.sum(m, axis=-1)
        safe_cnt = np.maximum(cnt, 1)
        mx = np.sum(np.where(m, wx, 0.0), axis=-1) / safe_cnt
        my = np.sum(np.where(m, wy, 0.0), axis=-1) / safe_cnt
        dx = np.where(m, wx - mx[..., None], 0.0)
        dy = np.where(m, wy - my[..., None], 0.0)
        sx = np.sqrt(np.sum(dx * dx, axis=-1) / safe_cnt)
        sy = np.sqrt(np.sum(dy * dy, axis=-1) / safe_cnt)
        cov = np.sum(dx * dy, axis=-1) / safe_cnt
        out = np.full(ax.shape, np.nan, dtype=np.float64)
        ok = cnt >= 3
        nonzero = ok & (sx > 1e-12) & (sy > 1e-12)
        out[ok] = 0.0
        out[nonzero] = np.clip(cov[nonzero] / (sx[nonzero] * sy[nonzero]), -1.0, 1.0)
        return out
    if ax.ndim == 2:
        out = np.full(ax.shape, np.nan, dtype=np.float64)
        for j in range(ax.shape[1]):
            out[:, j] = _op_ts_corr(ax[:, j], ay[:, j], w)
        return out
    out = np.full(t_len, np.nan, dtype=np.float64)
    for i in range(t_len):
        lo = max(0, i - w + 1)
        sx = ax[lo : i + 1]
        sy = ay[lo : i + 1]
        m = np.isfinite(sx) & np.isfinite(sy)
        if int(np.sum(m)) >= 3:
            vx, vy = sx[m], sy[m]
            if float(np.std(vx)) > 1e-12 and float(np.std(vy)) > 1e-12:
                out[i] = float(np.corrcoef(vx, vy)[0, 1])
            else:
                out[i] = 0.0
    return out


def _op_ts_slope(x: np.ndarray, w: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    w = max(3, int(w))
    if arr.ndim == 2:
        return _apply_colwise_2d(_op_ts_slope, arr, w)
    n = arr.size
    out = np.full(n, np.nan, dtype=np.float64)
    for i in range(n):
        lo = max(0, i - w + 1)
        seg = arr[lo : i + 1]
        m = np.isfinite(seg)
        k = int(np.sum(m))
        if k >= 3:
            idx = np.arange(k, dtype=np.float64)
            idx -= np.mean(idx)
            y = seg[m] - np.mean(seg[m])
            denom = float(np.sum(idx * idx))
            out[i] = float(np.sum(idx * y) / denom) if denom > 1e-12 else 0.0
    return out


def _op_ts_skew(x: np.ndarray, w: int) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    w = max(4, int(w))
    if arr.ndim == 2:
        return _apply_colwise_2d(_op_ts_skew, arr, w)
    n = arr.size
    out = np.full(n, np.nan, dtype=np.float64)
    for i in range(n):
        lo = max(0, i - w + 1)
        seg = arr[lo : i + 1]
        fin = seg[np.isfinite(seg)]
        if fin.size >= 4:
            mu = float(np.mean(fin))
            sd = float(np.std(fin))
            if sd > 1e-12:
                out[i] = float(np.mean(((fin - mu) / sd) ** 3))
            else:
                out[i] = 0.0
    return out


def _op_s_log1p(x: np.ndarray) -> np.ndarray:
    return np.sign(x) * np.log1p(np.abs(x))


def _op_winsorize(x: np.ndarray, limit: float = 3.0) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    lim = max(0.5, float(limit))
    if arr.ndim == 2:
        return _apply_colwise_2d(_op_winsorize, arr, lim)
    n = arr.size
    out = np.full(n, np.nan, dtype=np.float64)
    # 严格因果滚动截尾，避免全样本泄漏
    for i in range(n):
        if not math.isfinite(arr[i]):
            continue
        seg = arr[max(0, i - 59) : i + 1]
        fin = seg[np.isfinite(seg)]
        if fin.size < 5:
            out[i] = arr[i]
            continue
        mu = float(np.median(fin))
        mad = float(np.median(np.abs(fin - mu))) * 1.4826
        sd = mad if mad > 1e-12 else float(np.std(fin))
        if sd <= 1e-12:
            out[i] = arr[i]
        else:
            out[i] = float(np.clip(arr[i], mu - lim * sd, mu + lim * sd))
    return out


def _op_rsi(x: np.ndarray, w: int = 14) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    w = max(2, int(w))
    if arr.ndim == 2:
        return _apply_colwise_2d(_op_rsi, arr, w)
    n = arr.size
    out = np.full(n, np.nan, dtype=np.float64)
    if n <= w:
        return out
    if bool(np.all(np.isfinite(arr))):
        diff = np.diff(arr, prepend=arr[0])
        gains = np.where(diff > 0, diff, 0.0)
        losses = np.where(diff < 0, -diff, 0.0)
        avg_g = float(np.mean(gains[1 : w + 1]))
        avg_l = float(np.mean(losses[1 : w + 1]))
        out[w] = 100.0 if avg_l <= 1e-12 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
        for i in range(w + 1, n):
            avg_g = (avg_g * (w - 1) + float(gains[i])) / w
            avg_l = (avg_l * (w - 1) + float(losses[i])) / w
            out[i] = 100.0 if avg_l <= 1e-12 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
        return out

    # 含 NaN（晚上市或停牌缺口）严格因果 Wilder RSI：NaN 处输出 NaN，绝不把缺口误判为 100.0
    prev_val = math.nan
    init_gains: list[float] = []
    init_losses: list[float] = []
    avg_g = math.nan
    avg_l = math.nan
    for i in range(n):
        v = float(arr[i])
        if not math.isfinite(v):
            continue
        if not math.isfinite(prev_val):
            prev_val = v
            continue
        d = v - prev_val
        prev_val = v
        g = d if d > 0.0 else 0.0
        l_val = -d if d < 0.0 else 0.0
        if not math.isfinite(avg_g):
            init_gains.append(g)
            init_losses.append(l_val)
            if len(init_gains) == w:
                avg_g = float(sum(init_gains) / w)
                avg_l = float(sum(init_losses) / w)
                out[i] = 100.0 if avg_l <= 1e-12 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
        else:
            avg_g = (avg_g * (w - 1) + g) / w
            avg_l = (avg_l * (w - 1) + l_val) / w
            out[i] = 100.0 if avg_l <= 1e-12 else 100.0 - 100.0 / (1.0 + avg_g / avg_l)
    return out


def _op_kaufman_er(x: np.ndarray, w: int = 10) -> np.ndarray:
    arr = np.asarray(x, dtype=np.float64)
    w = max(2, int(w))
    if arr.ndim == 2:
        return _apply_colwise_2d(_op_kaufman_er, arr, w)
    n = arr.size
    out = np.full(n, np.nan, dtype=np.float64)
    if n <= w:
        return out
    abs_d = np.abs(np.diff(arr, prepend=arr[0]))
    for i in range(w, n):
        if not (math.isfinite(float(arr[i])) and math.isfinite(float(arr[i - w]))):
            continue
        seg_d = abs_d[i - w + 1 : i + 1]
        if not np.all(np.isfinite(seg_d)):
            continue
        denom = float(np.sum(seg_d))
        out[i] = abs(float(arr[i]) - float(arr[i - w])) / denom if denom > 1e-12 else 0.0
    return out


def _op_ts_recency(x: np.ndarray, w: int = 5) -> np.ndarray:
    """严格因果时间近期度/重心算子（当 w=5, x=volume 时与 sig_0522=(V1+V2+V3+V4)/V5 逐位等价）。"""
    arr = np.asarray(x, dtype=np.float64)
    w = max(2, min(120, int(w)))
    t_len = arr.shape[0]
    out = np.full(arr.shape, np.nan, dtype=np.float64)
    if t_len < w:
        return out
    ax = np.abs(arr)
    weights = np.arange(w, dtype=np.float64)  # 最早 bar 权重 0，最新 bar 权重 w-1
    win = np.lib.stride_tricks.sliding_window_view(ax, w, axis=0)
    all_fin = np.all(np.isfinite(win), axis=-1)
    safe = np.where(all_fin[..., None], win, 0.0)
    denom = np.sum(safe, axis=-1)
    ok = all_fin & (denom > 1e-12)
    num = np.sum(safe * weights, axis=-1)
    tail = out[w - 1 :]
    tail[ok] = num[ok] / denom[ok]
    return out


def _op_ts_concentration(x: np.ndarray, w: int = 5) -> np.ndarray:
    """严格因果时间集中度 HHI 算子（对应 sig_0524），值域 [1/w, 1]。"""
    arr = np.asarray(x, dtype=np.float64)
    w = max(2, min(120, int(w)))
    t_len = arr.shape[0]
    out = np.full(arr.shape, np.nan, dtype=np.float64)
    if t_len < w:
        return out
    ax = np.abs(arr)
    win = np.lib.stride_tricks.sliding_window_view(ax, w, axis=0)
    all_fin = np.all(np.isfinite(win), axis=-1)
    safe = np.where(all_fin[..., None], win, 0.0)
    denom = np.sum(safe, axis=-1)
    ok = all_fin & (denom > 1e-12)
    safe_denom = np.where(ok, denom, 1.0)[..., None]
    shares = np.where(ok[..., None], safe / safe_denom, 0.0)
    hhi = np.sum(shares * shares, axis=-1)
    tail = out[w - 1 :]
    tail[ok] = hhi[ok]
    return out


def _op_cs_neutralize_1d(y: np.ndarray, x: np.ndarray, w: int = 60) -> np.ndarray:
    """1D 单标的上下文的严格因果滚动 60 期 OLS 中性化退化实现。"""
    ay = np.asarray(y, dtype=np.float64)
    ax = np.asarray(x, dtype=np.float64)
    n = ay.size
    out = np.full(n, np.nan, dtype=np.float64)
    win = max(4, int(w))
    for i in range(n):
        if not (math.isfinite(float(ay[i])) and math.isfinite(float(ax[i]))):
            continue
        lo = max(0, i - win + 1)
        sy = ay[lo : i + 1]
        sx = ax[lo : i + 1]
        m = np.isfinite(sy) & np.isfinite(sx)
        if int(np.sum(m)) < 4:
            continue
        yv = sy[m]
        xv = sx[m]
        mx = float(np.mean(xv))
        my = float(np.mean(yv))
        dx = xv - mx
        denom = float(np.dot(dx, dx))
        beta = float(np.dot(dx, yv - my) / denom) if denom > 1e-12 else 0.0
        out[i] = (float(ay[i]) - my) - beta * (float(ax[i]) - mx)
    return out


def _op_cs_rank(a: np.ndarray, *, tradable_mask: np.ndarray | None = None) -> np.ndarray:
    arr = np.asarray(a, dtype=np.float64)
    if arr.ndim == 2:
        return cs_rank_masked(arr, tradable_mask=tradable_mask)
    return 2.0 * _op_ts_rank(arr, 60) - 1.0


def _op_cs_zscore(a: np.ndarray, *, tradable_mask: np.ndarray | None = None) -> np.ndarray:
    arr = np.asarray(a, dtype=np.float64)
    if arr.ndim == 2:
        return cs_zscore_masked(arr, tradable_mask=tradable_mask)
    return _op_ts_zscore(arr, 60)


def _op_cs_demean(a: np.ndarray, *, tradable_mask: np.ndarray | None = None) -> np.ndarray:
    arr = np.asarray(a, dtype=np.float64)
    if arr.ndim == 2:
        return cs_demean_masked(arr, tradable_mask=tradable_mask)
    return arr - _op_ts_mean(arr, 60)


def _op_cs_winsorize(a: np.ndarray, limit: float = 3.0, *, tradable_mask: np.ndarray | None = None) -> np.ndarray:
    arr = np.asarray(a, dtype=np.float64)
    if arr.ndim == 2:
        return cs_winsorize_masked(arr, limit=float(limit), tradable_mask=tradable_mask)
    return _op_winsorize(arr, float(limit))


def _op_cs_neutralize(a: np.ndarray, b: np.ndarray, *, tradable_mask: np.ndarray | None = None) -> np.ndarray:
    ay, ax = np.broadcast_arrays(np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64))
    if ay.ndim == 2:
        return cs_neutralize_masked(ay, ax, tradable_mask=tradable_mask)
    return _op_cs_neutralize_1d(ay, ax, 60)


_CS_MASKED_OPS: frozenset[str] = frozenset({
    "cs_rank",
    "cs_zscore",
    "cs_demean",
    "cs_winsorize",
    "cs_neutralize",
})


_SAFE_OPS: dict[str, Callable[..., np.ndarray]] = {
    "delay": lambda a, d: _op_delay(a, int(d)),
    "ref": lambda a, d: _op_delay(a, int(d)),
    "ts_delta": lambda a, d: _op_ts_delta(a, int(d)),
    "delta": lambda a, d: _op_ts_delta(a, int(d)),
    "ts_ret": lambda a, d: _op_ts_ret(a, int(d)),
    "ret": lambda a, d: _op_ts_ret(a, int(d)),
    "ts_mean": lambda a, w: _op_ts_mean(a, int(w)),
    "mean": lambda a, w: _op_ts_mean(a, int(w)),
    "ts_sum": lambda a, w: _op_ts_sum(a, int(w)),
    "ts_std": lambda a, w: _op_ts_std(a, int(w)),
    "std": lambda a, w: _op_ts_std(a, int(w)),
    "ts_zscore": lambda a, w: _op_ts_zscore(a, int(w)),
    "zscore": lambda a, w: _op_ts_zscore(a, int(w)),
    "ts_rank": lambda a, w: _op_ts_rank(a, int(w)),
    "ts_max": lambda a, w: _op_ts_max(a, int(w)),
    "ts_min": lambda a, w: _op_ts_min(a, int(w)),
    "ts_ema": lambda a, w: _op_ts_ema(a, int(w)),
    "ema": lambda a, w: _op_ts_ema(a, int(w)),
    "ts_corr": lambda a, b, w: _op_ts_corr(a, b, int(w)),
    "ts_slope": lambda a, w: _op_ts_slope(a, int(w)),
    "ts_skew": lambda a, w: _op_ts_skew(a, int(w)),
    "ts_recency": lambda a, w=5: _op_ts_recency(a, int(w)),
    "recency": lambda a, w=5: _op_ts_recency(a, int(w)),
    "ts_concentration": lambda a, w=5: _op_ts_concentration(a, int(w)),
    "hhi": lambda a, w=5: _op_ts_concentration(a, int(w)),
    "cs_rank": lambda a, *, tradable_mask=None: _op_cs_rank(a, tradable_mask=tradable_mask),
    "cs_zscore": lambda a, *, tradable_mask=None: _op_cs_zscore(a, tradable_mask=tradable_mask),
    "cs_demean": lambda a, *, tradable_mask=None: _op_cs_demean(a, tradable_mask=tradable_mask),
    "cs_winsorize": lambda a, k=3.0, *, tradable_mask=None: _op_cs_winsorize(a, float(k), tradable_mask=tradable_mask),
    "cs_neutralize": lambda a, b, *, tradable_mask=None: _op_cs_neutralize(a, b, tradable_mask=tradable_mask),
    "s_log1p": lambda a: _op_s_log1p(a),
    "log1p": lambda a: np.log1p(np.maximum(a, 0.0)),
    "log": lambda a: np.log(np.maximum(a, 1e-12)),
    "abs": lambda a: np.abs(a),
    "sign": lambda a: np.sign(a),
    "clip": lambda a, lo, hi: np.clip(a, float(lo), float(hi)),
    "winsorize": lambda a, k=3.0: _op_winsorize(a, float(k)),
    "rsi": lambda a, w=14: _op_rsi(a, int(w)),
    "kaufman_er": lambda a, w=10: _op_kaufman_er(a, int(w)),
}


# 与各算子实际支持的范围一致。禁止把非法周期静默改写成另一条公式。
_MIN_PERIOD = {
    "delay": 0, "ref": 0, "ts_delta": 0, "delta": 0, "ts_ret": 0, "ret": 0,
    "ts_mean": 1, "mean": 1, "ts_sum": 1, "ts_max": 1, "ts_min": 1, "ts_ema": 1, "ema": 1,
    "ts_std": 2, "std": 2, "ts_zscore": 2, "zscore": 2, "ts_rank": 2, "rsi": 2, "kaufman_er": 2,
    "ts_recency": 2, "recency": 2, "ts_concentration": 2, "hhi": 2,
    "ts_corr": 3, "ts_slope": 3, "ts_skew": 4,
}
_CAPPED_PERIOD = {"ts_recency", "recency", "ts_concentration", "hhi"}


def _eval_factor_ast(
    formula: str,
    fields: Mapping[str, np.ndarray],
    *,
    target_shape: tuple[int, ...],
    tradable_mask: np.ndarray | None = None,
    forbid_crypto_fields: bool = False,
    market_label: str | None = None,
    max_formula_len: int = 400,
) -> np.ndarray:
    """内部统一 AST 安全求值核（支持 1D 单资产与 2D 面板上下文，无状态可重入）。"""
    clean = str(formula or "").strip()
    if not clean or len(clean) > max_formula_len:
        raise ValueError(f"因子公式为空或超过 {max_formula_len} 字符上限")
    try:
        tree = ast.parse(clean, mode="eval")
    except SyntaxError as err:
        raise ValueError(f"因子公式语法错误: {err.msg}") from err

    def _eval(node: ast.AST) -> np.ndarray | float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            val = float(node.value)
            if not math.isfinite(val):
                raise ValueError("公式包含非有限常量")
            return val
        if isinstance(node, ast.Name):
            key = node.id.strip().lower()
            if forbid_crypto_fields and key in CRYPTO_FORBIDDEN_FIELD_NAMES:
                ctx = market_label or "non-crypto"
                raise ValueError(f"非加密市场上下文 ({ctx}) 禁止引用加密专属字段 '{node.id}'")
            if key in fields:
                return _to_arr(fields[key], target_shape)
            if key in CRYPTO_FORBIDDEN_FIELD_NAMES:
                raise ValueError(f"当前非加密上下文未开放加密专属字段 '{node.id}'")
            raise ValueError(f"未知字段 '{node.id}'，可用字段: {', '.join(sorted(fields.keys()))}")
        if isinstance(node, ast.UnaryOp):
            operand = _eval(node.operand)
            if isinstance(node.op, ast.USub):
                return -operand
            if isinstance(node.op, ast.UAdd):
                return +operand
            raise ValueError("不支持的一元运算符")
        if isinstance(node, ast.BinOp):
            lhs = _eval(node.left)
            rhs = _eval(node.right)
            if isinstance(node.op, ast.Add):
                return lhs + rhs
            if isinstance(node.op, ast.Sub):
                return lhs - rhs
            if isinstance(node.op, ast.Mult):
                return lhs * rhs
            if isinstance(node.op, ast.Div):
                if isinstance(lhs, np.ndarray) or isinstance(rhs, np.ndarray):
                    lhs_arr = _to_arr(lhs, target_shape)
                    rhs_arr = _to_arr(rhs, target_shape)
                    valid = np.isfinite(lhs_arr) & np.isfinite(rhs_arr) & (np.abs(rhs_arr) > 1e-12)
                    safe_rhs = np.where(valid, rhs_arr, 1.0)
                    return np.where(valid, lhs_arr / safe_rhs, np.nan)
                return float(lhs) / float(rhs) if abs(float(rhs)) > 1e-12 else math.nan
            if isinstance(node.op, ast.Pow):
                if isinstance(rhs, (int, float)) and abs(float(rhs)) <= 4.0:
                    exp_v = float(rhs)
                    is_int_exp = abs(exp_v - round(exp_v)) <= 1e-9
                    is_odd_int = is_int_exp and (int(round(exp_v)) % 2 != 0)
                    if isinstance(lhs, np.ndarray):
                        valid = np.isfinite(lhs) & ((np.abs(lhs) > 1e-12) | (exp_v >= 0.0))
                        if not is_int_exp:
                            valid = valid & (lhs >= 0.0)
                        safe_lhs = np.where(valid, np.abs(lhs), 1.0)
                        sign_part = np.where(lhs < 0.0, -1.0, 1.0) if is_odd_int else 1.0
                        return np.where(valid, np.power(safe_lhs, exp_v) * sign_part, np.nan)
                    lhs_f = float(lhs)
                    if (
                        not math.isfinite(lhs_f)
                        or (abs(lhs_f) <= 1e-12 and exp_v < 0.0)
                        or ((not is_int_exp) and lhs_f < 0.0)
                    ):
                        return math.nan
                    sign_f = -1.0 if (is_odd_int and lhs_f < 0.0) else 1.0
                    return float(math.pow(abs(lhs_f), exp_v) * sign_f)
                raise ValueError("幂运算仅支持 [-4, 4] 常量指数")
            raise ValueError("不支持的二元运算符")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.keywords:
                raise ValueError("仅支持位置参数调用白名单算子")
            fn_name = node.func.id.strip().lower()
            if fn_name not in _SAFE_OPS:
                raise ValueError(f"不支持的算子 '{node.func.id}'，可用算子: {', '.join(sorted(_SAFE_OPS.keys()))}")
            args_eval = [_eval(arg) for arg in node.args]
            if fn_name in _MIN_PERIOD and len(args_eval) == (3 if fn_name == "ts_corr" else 2):
                period = args_eval[-1]
                if (not isinstance(period, float) or not period.is_integer()
                        or period < _MIN_PERIOD[fn_name] or (fn_name in _CAPPED_PERIOD and period > 120)):
                    raise ValueError(f"算子 '{fn_name}' 的周期必须是支持范围内的整数")
            # 第一个参数若为标量先广播成目标张量
            if args_eval and not isinstance(args_eval[0], np.ndarray):
                args_eval[0] = _to_arr(args_eval[0], target_shape)
            # 双输入数组算子第二个参数也广播成数组
            if fn_name in {"ts_corr", "cs_neutralize"} and len(args_eval) >= 2 and not isinstance(args_eval[1], np.ndarray):
                args_eval[1] = _to_arr(args_eval[1], target_shape)
            try:
                if fn_name in _CS_MASKED_OPS:
                    return _SAFE_OPS[fn_name](*args_eval, tradable_mask=tradable_mask)
                return _SAFE_OPS[fn_name](*args_eval)
            except TypeError as exc:
                raise ValueError(f"算子 '{fn_name}' 参数数量不正确: {exc}") from exc
        raise ValueError(f"不允许的表达式语法节点: {type(node).__name__}")

    result = _eval(tree)
    arr = _to_arr(result, target_shape)
    if tradable_mask is not None and arr.ndim == 2:
        arr = arr.copy()
        arr[~tradable_mask] = np.nan
    arr[~np.isfinite(arr)] = np.nan
    return arr


def compile_and_eval_factor(formula: str, fields: dict[str, np.ndarray]) -> np.ndarray:
    """安全编译并求值单资产因子 AST 表达式（拒绝任意属性访问、下标、导入与非白名单函数）。"""
    if not fields:
        raise ValueError("fields 不能为空")
    first_arr = np.asarray(next(iter(fields.values())), dtype=np.float64)
    norm_fields = {str(k).strip().lower(): np.asarray(v, dtype=np.float64) for k, v in fields.items()}
    return _eval_factor_ast(
        formula,
        norm_fields,
        target_shape=first_arr.shape,
        tradable_mask=None,
        forbid_crypto_fields=False,
        max_formula_len=400,
    )


def compile_and_eval_panel_factor(
    formula: str,
    panel_fields: Mapping[str, np.ndarray] | PanelFeatureBundle,
    *,
    tradable_mask: np.ndarray | None = None,
    active_mask: np.ndarray | None = None,
    market: str | None = None,
) -> np.ndarray:
    """安全编译并求值 2D `(T, N)` 面板因子 AST 表达式（支持横截面与时序算子嵌套、停牌屏蔽与美股跨域硬锁）。"""
    eff_market = market
    if isinstance(panel_fields, PanelFeatureBundle):
        raw_fields: Mapping[str, np.ndarray] = panel_fields.fields
        if eff_market is None:
            eff_market = panel_fields.market
        if tradable_mask is None and active_mask is None:
            tradable_mask = panel_fields.tradable_mask
    else:
        raw_fields = panel_fields

    if not isinstance(raw_fields, Mapping) or not raw_fields:
        raise ValueError("panel_fields 不能为空")

    norm_fields: dict[str, np.ndarray] = {}
    ref_shape: tuple[int, int] | None = None
    for raw_key, raw_val in raw_fields.items():
        key = str(raw_key).strip().lower()
        arr = np.asarray(raw_val, dtype=np.float64)
        if arr.ndim != 2:
            raise ValueError(f"面板字段 '{raw_key}' 必须为 2D (T, N) 张量，收到 shape={arr.shape}")
        if ref_shape is None:
            ref_shape = (int(arr.shape[0]), int(arr.shape[1]))
        elif arr.shape != ref_shape:
            if arr.shape[0] == ref_shape[0] and arr.shape[1] == 1:
                arr = np.broadcast_to(arr, ref_shape).astype(np.float64, copy=True)
            elif ref_shape[1] == 1 and arr.shape[0] == ref_shape[0]:
                ref_shape = (int(arr.shape[0]), int(arr.shape[1]))
            else:
                raise ValueError(f"面板字段 '{raw_key}' 形状 {arr.shape} 与基准形状 {ref_shape} 不一致")
        norm_fields[key] = arr

    assert ref_shape is not None
    # 若首个字段为 (T, 1) 后续扩展为 (T, N)，统一广播回 ref_shape
    for key, arr in list(norm_fields.items()):
        if arr.shape != ref_shape:
            norm_fields[key] = np.broadcast_to(arr, ref_shape).astype(np.float64, copy=True)

    eff_mask: np.ndarray | None = None
    if tradable_mask is not None:
        tmask = np.asarray(tradable_mask, dtype=bool)
        if tmask.shape != ref_shape:
            raise ValueError(f"tradable_mask 形状 {tmask.shape} 与面板形状 {ref_shape} 不匹配")
        eff_mask = tmask
    if active_mask is not None:
        amask = np.asarray(active_mask, dtype=bool)
        if amask.shape != ref_shape:
            raise ValueError(f"active_mask 形状 {amask.shape} 与面板形状 {ref_shape} 不匹配")
        eff_mask = amask if eff_mask is None else (eff_mask & amask)

    forbid_crypto = eff_market is not None and not is_crypto_market(eff_market)
    return _eval_factor_ast(
        formula,
        norm_fields,
        target_shape=ref_shape,
        tradable_mask=eff_mask,
        forbid_crypto_fields=forbid_crypto,
        market_label=eff_market,
        max_formula_len=600,
    )


# ---------------------------------------------------------------------------
# 2. 统计体检与 Result Compass 6 维综合罗盘
# ---------------------------------------------------------------------------
def _rankdata(arr: np.ndarray) -> np.ndarray:
    """标准平局中位秩（average/midrank，1-based），防止全零或大量截断平局值凭空造出假单调序列。"""
    a = np.asarray(arr, dtype=np.float64)
    n = a.size
    if n == 0:
        return np.empty(0, dtype=np.float64)
    order = np.argsort(a, kind="mergesort")
    sorted_a = a[order]
    diff = np.empty(n + 1, dtype=bool)
    diff[0] = True
    diff[1:n] = sorted_a[1:] != sorted_a[:-1]
    diff[n] = True
    idx = np.flatnonzero(diff)
    ranks_sorted = np.empty(n, dtype=np.float64)
    for k in range(idx.size - 1):
        s, e = int(idx[k]), int(idx[k + 1])
        ranks_sorted[s:e] = 0.5 * (s + 1 + e)
    ranks = np.empty(n, dtype=np.float64)
    ranks[order] = ranks_sorted
    return ranks


def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    m = np.isfinite(a) & np.isfinite(b)
    if int(np.sum(m)) < 6:
        return 0.0
    x, y = a[m], b[m]
    sx, sy = float(np.std(x)), float(np.std(y))
    if sx <= 1e-12 or sy <= 1e-12:
        return 0.0
    return float(np.corrcoef(x, y)[0, 1])


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    m = np.isfinite(a) & np.isfinite(b)
    if int(np.sum(m)) < 6:
        return 0.0
    xa, xb = a[m], b[m]
    if float(np.std(xa)) <= 1e-12 or float(np.std(xb)) <= 1e-12:
        return 0.0
    rx = _rankdata(xa)
    ry = _rankdata(xb)
    sx, sy = float(np.std(rx)), float(np.std(ry))
    if sx <= 1e-12 or sy <= 1e-12:
        return 0.0
    return float(np.corrcoef(rx, ry)[0, 1])


def _spearman_newey_west_hac(a: np.ndarray, b: np.ndarray, horizon: int) -> tuple[float, float]:
    """全样本标准化秩乘积 Newey-West HAC 有效样本量与 t-stat（替代双重压缩的 (N/h)*(1-ac)/(1+ac)）。"""
    m = np.isfinite(a) & np.isfinite(b)
    n = int(np.sum(m))
    if n < 8:
        return max(6.0, float(n)), 0.0
    xa, xb = a[m], b[m]
    if float(np.std(xa)) <= 1e-12 or float(np.std(xb)) <= 1e-12:
        return max(6.0, float(n)), 0.0
    rx = _rankdata(xa)
    ry = _rankdata(xb)
    sx, sy = float(np.std(rx)), float(np.std(ry))
    if sx <= 1e-12 or sy <= 1e-12:
        return max(6.0, float(n)), 0.0
    zx = (rx - float(np.mean(rx))) / sx
    zy = (ry - float(np.mean(ry))) / sy
    prod = zx * zy
    mean_ic = float(np.mean(prod))
    u = prod - mean_ic
    gamma0 = float(np.dot(u, u) / float(n))
    if gamma0 <= 1e-12:
        return max(6.0, float(n)), 0.0
    auto_lag = int(math.floor(4.0 * ((float(n) / 100.0) ** (2.0 / 9.0))))
    max_lag = min(n - 2, max(1, int(horizon) - 1, auto_lag))
    omega = gamma0
    for lag in range(1, max_lag + 1):
        w = 1.0 - float(lag) / float(max_lag + 1)
        cov_l = float(np.dot(u[lag:], u[:-lag]) / float(n))
        omega += 2.0 * w * cov_l
    # 方差下界保护：防止极短样本负自相关导致 HAC 方差塌缩虚高 t 值
    eff_omega = max(omega, gamma0 * 0.25, 1e-12)
    se = math.sqrt(eff_omega / float(n))
    t_nw = mean_ic / se if se > 1e-12 else 0.0
    neff = max(6.0, min(float(n), float(n) * (gamma0 / eff_omega)))
    return neff, t_nw


def _compute_factor_risk_layer(
    f_val: np.ndarray,
    autocorr: float,
    spread_bps: float,
    dom_sign: float,
    rolling_series: Sequence[dict[str, Any]],
    regime_ic_breakdown: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Compute factor turnover, break-even friction, kurtosis tail risk, and IC drawdown."""
    ac_clamped = max(-0.95, min(0.99, float(autocorr)))
    est_turnover_pct = round(max(2.0, min(100.0, (1.0 - ac_clamped) * 50.0)), 1)
    break_even_cost_bps = round(max(0.0, abs(float(spread_bps)) / max(est_turnover_pct / 25.0, 0.5)), 2)

    sd = max(float(np.std(f_val)), 1e-12)
    z = (f_val - float(np.mean(f_val))) / sd
    tail_kurtosis = round(float(np.mean(z**4) - 3.0), 2)

    cum_val = 0.0
    peak_val = 0.0
    max_ic_dd = 0.0
    for row in rolling_series:
        cum_val += dom_sign * float(row.get("rank_ic") or 0.0)
        if cum_val > peak_val:
            peak_val = cum_val
        dd = peak_val - cum_val
        if dd > max_ic_dd:
            max_ic_dd = dd
    max_ic_drawdown = round(max_ic_dd, 3)

    valid_regs = [r for r in regime_ic_breakdown if int(r.get("count") or 0) >= 8]
    worst_reg = min(valid_regs, key=lambda r: dom_sign * float(r.get("rank_ic") or 0.0)) if valid_regs else None
    worst_regime = str(worst_reg["regime"]) if worst_reg else "range"
    worst_regime_ic = round(float(worst_reg["rank_ic"]), 4) if worst_reg else 0.0

    if est_turnover_pct >= 55.0 or tail_kurtosis >= 6.0 or max_ic_drawdown >= 1.5:
        risk_grade = "high"
    elif est_turnover_pct >= 30.0 or tail_kurtosis >= 3.0 or max_ic_drawdown >= 0.6:
        risk_grade = "medium"
    else:
        risk_grade = "low"

    notes_cn: list[str] = []
    notes_en: list[str] = []
    if est_turnover_pct >= 55.0:
        notes_cn.append(f"换手偏高 (~{est_turnover_pct}%)，需防高频滑点侵蚀")
        notes_en.append(f"Elevated turnover (~{est_turnover_pct}%); guard against execution slippage")
    if tail_kurtosis >= 6.0:
        notes_cn.append(f"超额峰度 {tail_kurtosis}，存在极端尖峰肥尾")
        notes_en.append(f"High excess kurtosis ({tail_kurtosis}); consider stronger winsorization")
    if max_ic_drawdown >= 1.0:
        notes_cn.append(f"累计 RankIC 最大回撤 {max_ic_drawdown}")
        notes_en.append(f"Rolling IC drawdown reached {max_ic_drawdown}")
    if not notes_cn:
        notes_cn.append("换手摩擦与尾部分布受控，具备因果实盘风控耐受度")
        notes_en.append("Turnover friction and tail kurtosis are well within institutional risk tolerances")

    return {
        "risk_grade": risk_grade,
        "estimated_turnover_pct": est_turnover_pct,
        "break_even_cost_bps": break_even_cost_bps,
        "max_ic_drawdown": max_ic_drawdown,
        "tail_kurtosis": tail_kurtosis,
        "worst_regime": worst_regime,
        "worst_regime_ic": worst_regime_ic,
        "risk_note_cn": "；".join(notes_cn),
        "risk_note_en": "; ".join(notes_en),
    }


def _compute_factor_lifecycle(
    f_val: np.ndarray,
    r_val: np.ndarray,
    valid_idx: np.ndarray,
    ts: np.ndarray,
    horizon: int,
    rank_ic_full: float,
    autocorr: float,
    neff_t_stat: float,
    hit_mono_corr: float,
    compass_score: float,
    rolling_series: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate factor lifecycle stage, half-life, and early-vs-recent decay."""
    # 用原时间轴切分，后段缺值不得移动切点。跨越切点才结算的标签不属于任何一段。
    mid = len(ts) // 2
    early = valid_idx + horizon < mid
    recent = valid_idx >= mid
    early_n, recent_n = int(early.sum()), int(recent.sum())
    early_ic = _spearman(f_val[early], r_val[early]) if early_n >= 12 else 0.0
    recent_ic = _spearman(f_val[recent], r_val[recent]) if recent_n >= 12 else 0.0
    tail_n = max(12, recent_n // 2)
    tail_recent_ic = _spearman(f_val[-tail_n:], r_val[-tail_n:]) if recent_n >= 24 else recent_ic

    # 早段定向，后段只验收。旧界面无基线时仍显示中性值，不能据此加分或晋级。
    sign = math.copysign(1.0, early_ic) if abs(early_ic) >= 0.01 else 0.0
    verified = bool(sign and recent_n >= 12 and np.all(ts[1:] > ts[:-1]))
    ratio = recent_ic / early_ic if verified else 0.0
    decay_ratio = round(max(-2.0, min(2.5, ratio)), 2) if verified else 0.50
    _, recent_t = _spearman_newey_west_hac(f_val[recent], r_val[recent], horizon)
    # 全期统计仅可额外否决，不能弥补后段证据或反转方向。
    aligned_ic = min(sign * recent_ic, sign * rank_ic_full)
    t_pass = verified and min(sign * recent_t, sign * neff_t_stat) >= 1.6

    abs_ac = abs(float(autocorr))
    if 0.05 < abs_ac < 0.995:
        half_life_bars = round(math.log(0.5) / math.log(abs_ac), 1)
    elif abs_ac <= 0.05:
        half_life_bars = 0.5
    else:
        half_life_bars = 120.0

    windows = [row for row in rolling_series if row["window_start_idx"] >= mid] if verified else []
    pos_cnt = sum(1 for row in windows if sign * row["rank_ic"] > 0.0)
    pos_rolling_pct = round(pos_cnt / len(windows) * 100.0, 1) if windows else 0.0

    if compass_score < 34.0 or (abs(early_ic) >= 0.03 and sign * recent_ic < -0.01):
        stage = "retired"
    elif verified and ratio < 0.45 and abs(early_ic) >= 0.025:
        stage = "decaying"
    elif compass_score >= 65.0 and aligned_ic >= 0.04 and t_pass and ratio >= 0.60:
        stage = "promoted"
    elif compass_score >= 50.0 and 0.45 <= ratio < 0.70:
        stage = "crowded"
    else:
        stage = "incubating"

    stage_labels = {
        "incubating": ("孵化观察", "Incubating"),
        "crowded": ("拥挤预警", "Crowded"),
        "promoted": ("核心晋升", "Promoted"),
        "decaying": ("显著衰减", "Decaying"),
        "retired": ("淘汰下线", "Retired"),
    }
    lbl_cn, lbl_en = stage_labels[stage]

    return {
        "stage": stage,
        "stage_label_cn": lbl_cn,
        "stage_label_en": lbl_en,
        "reference_direction": "positive" if sign > 0 else "negative" if sign < 0 else "unavailable",
        "early_count": early_n,
        "recent_count": recent_n,
        "recent_neff_t_stat": round(recent_t, 2),
        "is_oos_retention_pct": round(max(0.0, min(150.0, ratio * 100.0)), 1),
        "early_rank_ic": round(float(early_ic), 4),
        "recent_rank_ic": round(float(recent_ic), 4),
        "tail_recent_rank_ic": round(float(tail_recent_ic), 4),
        "decay_ratio": decay_ratio,
        "half_life_bars": half_life_bars,
        "positive_rolling_pct": pos_rolling_pct,
        "gates": {
            "abs_ic_pass": bool(verified and aligned_ic >= 0.03),
            "neff_t_pass": t_pass,
            "decay_pass": ratio >= 0.60,
            "mono_pass": bool(abs(hit_mono_corr) >= 0.60),
        },
    }


def _compute_factor_correlation_profile(
    formula: str,
    raw_factor: np.ndarray,
    fields: dict[str, np.ndarray],
) -> dict[str, Any]:
    """Compute Spearman correlation profile against preset library factors for instant deduplication."""
    clean_formula = str(formula).strip()
    peers: list[dict[str, Any]] = []
    for preset in PRESET_FACTORS:
        p_expr = str(preset.get("formula") or "").strip()
        if not p_expr or p_expr == clean_formula:
            continue
        try:
            p_vals = compile_and_eval_factor(p_expr, fields)
        except ValueError:
            continue
        mask = np.isfinite(raw_factor) & np.isfinite(p_vals)
        if int(np.sum(mask)) < 20:
            continue
        c_val = _spearman(raw_factor[mask], p_vals[mask])
        peers.append({
            "id": str(preset.get("id") or ""),
            "name_cn": str(preset.get("name_cn") or p_expr[:30]),
            "name_en": str(preset.get("name_en") or p_expr[:30]),
            "formula": p_expr,
            "corr": round(float(c_val), 3),
        })

    peers.sort(key=lambda x: abs(float(x["corr"])), reverse=True)
    max_abs_corr = round(max((abs(float(x["corr"])) for x in peers), default=0.0), 3)
    orthogonality_score = round(max(0.0, min(100.0, (1.0 - max_abs_corr) * 100.0)), 1)
    is_redundant = bool(max_abs_corr >= 0.70)

    return {
        "max_abs_corr": max_abs_corr,
        "orthogonality_score": orthogonality_score,
        "is_redundant": is_redundant,
        "most_similar": peers[0] if peers else None,
        "peers": peers[:6],
    }


def _compute_distribution_audit(f_val: np.ndarray) -> dict[str, Any]:
    """单因子入库前分布体检三件套：24 柱直方图与分位统计 + 跨期 PSI 漂移 + 多滞后自相关半衰期曲线。"""
    arr = np.asarray(f_val, dtype=np.float64)
    arr = arr[np.isfinite(arr)]
    n = int(arr.size)
    if n < 20:
        return {
            "histogram": {"edges": [], "counts": []},
            "stats": {
                "count": n, "mean": 0.0, "std": 0.0, "skewness": 0.0, "excess_kurtosis": 0.0,
                "p01": 0.0, "p05": 0.0, "p25": 0.0, "p50": 0.0, "p75": 0.0, "p95": 0.0, "p99": 0.0,
            },
            "psi": {"psi_median": 0.0, "psi_max": 0.0, "series": [], "status": "insufficient", "label_cn": "样本不足", "label_en": "Insufficient"},
            "persistence": {"lags": [], "acf": [], "half_life_bars": 0.0, "cadence_cn": "样本不足", "cadence_en": "Insufficient"},
        }

    mean_v = float(np.mean(arr))
    std_v = float(np.std(arr))
    if std_v > 1e-12:
        z = (arr - mean_v) / std_v
        skew_v = float(np.mean(z ** 3))
        kurt_v = float(np.mean(z ** 4) - 3.0)
    else:
        skew_v = 0.0
        kurt_v = 0.0

    qs = np.percentile(arr, [1, 5, 25, 50, 75, 95, 99])
    lo_clip, hi_clip = float(qs[0]), float(qs[6])
    if hi_clip <= lo_clip + 1e-12:
        lo_clip = float(np.min(arr))
        hi_clip = float(np.max(arr))
    if hi_clip <= lo_clip + 1e-12:
        lo_clip -= 0.5
        hi_clip += 0.5
    clipped = np.clip(arr, lo_clip, hi_clip)
    counts, edges = np.histogram(clipped, bins=24, range=(lo_clip, hi_clip))

    # 跨期分布漂移 PSI（以首 20% 切片为基准，比较后续 4 个滚动切片的 10 等频分箱漂移）
    n_blocks = 5 if n >= 100 else 3
    block_size = n // n_blocks
    psi_series: list[dict[str, Any]] = []
    if block_size >= 15:
        base_seg = arr[:block_size]
        q_edges = np.unique(np.percentile(base_seg, np.linspace(0, 100, 11)))
        if q_edges.size >= 3:
            q_edges[0] = -np.inf
            q_edges[-1] = np.inf
            base_cnt, _ = np.histogram(base_seg, bins=q_edges)
            base_p = np.maximum(base_cnt / max(1.0, float(base_seg.size)), 1e-4)
            base_p = base_p / float(np.sum(base_p))
            for b_idx in range(1, n_blocks):
                cur_seg = arr[b_idx * block_size : (b_idx + 1) * block_size if b_idx < n_blocks - 1 else n]
                cur_cnt, _ = np.histogram(cur_seg, bins=q_edges)
                cur_p = np.maximum(cur_cnt / max(1.0, float(cur_seg.size)), 1e-4)
                cur_p = cur_p / float(np.sum(cur_p))
                psi_val = float(np.sum((cur_p - base_p) * np.log(cur_p / base_p)))
                psi_series.append({"segment": f"S{b_idx + 1}", "psi": round(max(0.0, psi_val), 4)})

    psi_vals = [x["psi"] for x in psi_series]
    psi_med = round(float(np.median(psi_vals)), 4) if psi_vals else 0.0
    psi_max = round(float(np.max(psi_vals)), 4) if psi_vals else 0.0
    if psi_med < 0.10:
        psi_status, psi_cn, psi_en = "stable", "分布极稳健 (PSI < 0.10)", "Very Stable (PSI < 0.10)"
    elif psi_med < 0.25:
        psi_status, psi_cn, psi_en = "moderate_drift", "轻度漂移 (0.10–0.25)", "Mild Drift (0.10–0.25)"
    else:
        psi_status, psi_cn, psi_en = "severe_drift", "严重漂移 · 建议剔除 (PSI ≥ 0.25)", "Severe Drift · Prune (PSI ≥ 0.25)"

    # 多滞后自相关持续性与 0.5 半衰期曲线
    candidate_lags = [1, 2, 3, 5, 10, 20, 40]
    lags_out: list[int] = []
    acf_out: list[float] = []
    for lg in candidate_lags:
        if n > lg + 15:
            lags_out.append(lg)
            acf_out.append(round(_pearson(arr[:-lg], arr[lg:]), 4))

    half_life = 0.0
    if lags_out:
        prev_l, prev_a = 0.0, 1.0
        found = False
        for lg, ac in zip(lags_out, acf_out):
            if ac <= 0.5:
                denom = max(1e-6, prev_a - ac)
                half_life = prev_l + (prev_a - 0.5) / denom * (lg - prev_l)
                found = True
                break
            prev_l, prev_a = float(lg), float(ac)
        if not found:
            half_life = float(lags_out[-1])
    half_life = round(max(0.0, half_life), 2)

    if half_life <= 2.0:
        cad_cn = f"半衰期 {half_life:.1f} 根（超短信号 · 仅适合高频门控/交互，忌中低频单用）"
        cad_en = f"Half-life {half_life:.1f} bars (Ultra-short · Use as gate/interaction only)"
    elif half_life <= 8.0:
        cad_cn = f"半衰期 {half_life:.1f} 根（短波段 · 推荐调仓步长 {max(2, int(round(half_life)))}–{max(4, int(round(half_life * 1.5)))} 根）"
        cad_en = f"Half-life {half_life:.1f} bars (Short-swing · Rec rebalance {max(2, int(round(half_life)))}–{max(4, int(round(half_life * 1.5)))} bars)"
    else:
        cad_cn = f"半衰期 {half_life:.1f} 根（稳健持续 · 非常适合中低频 CTA 低换手调仓）"
        cad_en = f"Half-life {half_life:.1f} bars (Persistent · Ideal for low-turnover CTA)"

    return {
        "histogram": {
            "edges": [round(float(e), 4) for e in edges.tolist()],
            "counts": [int(c) for c in counts.tolist()],
        },
        "stats": {
            "count": n,
            "mean": round(mean_v, 5),
            "std": round(std_v, 5),
            "skewness": round(skew_v, 4),
            "excess_kurtosis": round(kurt_v, 4),
            "p01": round(float(qs[0]), 5),
            "p05": round(float(qs[1]), 5),
            "p25": round(float(qs[2]), 5),
            "p50": round(float(qs[3]), 5),
            "p75": round(float(qs[4]), 5),
            "p95": round(float(qs[5]), 5),
            "p99": round(float(qs[6]), 5),
        },
        "psi": {
            "psi_median": psi_med,
            "psi_max": psi_max,
            "series": psi_series,
            "status": psi_status,
            "label_cn": psi_cn,
            "label_en": psi_en,
        },
        "persistence": {
            "lags": lags_out,
            "acf": acf_out,
            "half_life_bars": half_life,
            "cadence_cn": cad_cn,
            "cadence_en": cad_en,
        },
    }


compute_distribution_audit = _compute_distribution_audit


def _compute_factor_recommendation(
    compass_score: float,
    neff_t_stat: float,
    rank_icir: float,
    lifecycle: dict[str, Any],
    correlation_profile: dict[str, Any],
    *,
    n_trials: int | None = None,
) -> dict[str, Any]:
    """Compute statistical recommendation tier (S/A/B/C/D) with multiple-testing DSR adjustment."""
    abs_t = abs(float(neff_t_stat))
    single_raw = math.erf(abs_t / math.sqrt(2.0)) * 100.0 if math.isfinite(abs_t) else 0.0
    single_test_conf_pct = round(max(0.0, min(99.9, single_raw)), 1)

    n_tr = max(1, int(n_trials if n_trials is not None else len(PRESET_FACTORS)))
    std_norm = statistics.NormalDist(0.0, 1.0)
    if n_tr >= 2:
        euler_gamma = 0.5772156649015329
        p1 = min(1.0 - 1e-12, max(1e-12, 1.0 - 1.0 / n_tr))
        p2 = min(1.0 - 1e-12, max(1e-12, 1.0 - 1.0 / (n_tr * math.e)))
        expected_max_null_t = float(
            (1.0 - euler_gamma) * std_norm.inv_cdf(p1)
            + euler_gamma * std_norm.inv_cdf(p2)
        )
    else:
        expected_max_null_t = 0.0

    if not math.isfinite(abs_t) or abs_t <= 1e-12:
        dsr_raw = 0.0
    elif n_tr >= 2:
        # Bailey & López de Prado 极值零假设多重试验校正：绝不把单次未校正 1-p 直接冒充 DSR
        dsr_raw = min(single_raw, float(std_norm.cdf(abs_t - expected_max_null_t)) * 100.0)
    else:
        dsr_raw = single_raw
    if abs(float(rank_icir)) < 0.3:
        dsr_raw *= 0.85
    dsr_proxy_pct = round(max(0.0, min(99.9, dsr_raw)), 1)

    is_oos_retention_pct = float(lifecycle.get("is_oos_retention_pct") or 0.0)
    has_peers = bool(correlation_profile.get("peers"))
    ortho_score = float(correlation_profile.get("orthogonality_score") or 0.0) if has_peers else 0.0
    is_redundant = bool(correlation_profile.get("is_redundant"))
    stage = str(lifecycle.get("stage") or "incubating")
    eligible = (
        stage == "promoted" and has_peers and not is_redundant
        and (lifecycle.get("gates") or {}).get("decay_pass") is True
    )

    quality_score = round(
        max(
            0.0,
            min(
                100.0,
                0.40 * float(compass_score)
                + 0.25 * dsr_proxy_pct
                + 0.20 * min(100.0, is_oos_retention_pct)
                + 0.15 * ortho_score,
            ),
        ),
        1,
    )

    if quality_score >= 80.0 and eligible:
        tier = "S"
    elif quality_score >= 68.0:
        tier = "A"
    elif quality_score >= 54.0:
        tier = "B"
    elif quality_score >= 40.0:
        tier = "C"
    else:
        tier = "D"

    if tier in ("S", "A") and eligible:
        action_code = "deploy_candidate"
        action_cn = "推荐纳入模拟验证池"
        action_en = "Deploy Candidate"
        sum_cn = f"综合质量 {quality_score}/100（{tier} 级），多重试验校正 DSR 置信度 {dsr_proxy_pct}%（单次 t 显著性 {single_test_conf_pct}%）且正交度达 {ortho_score}%，建议纳入模拟验证池。"
        sum_en = f"Quality {quality_score}/100 (Tier {tier}) with {dsr_proxy_pct}% multi-trial adjusted DSR ({single_test_conf_pct}% single-test) & {ortho_score}% orthogonality — ready for paper promotion."
    elif is_redundant and compass_score >= 52.0:
        action_code = "orthogonalize_first"
        action_cn = "先正交去重后入池"
        action_en = "Orthogonalize First"
        sim = correlation_profile.get("most_similar") or {}
        sim_name_cn = sim.get("name_cn") or "现有因子"
        sim_name_en = sim.get("name_en") or "preset factor"
        sum_cn = f"有效预测信号存在，但与「{sim_name_cn}」高度共线 (|r|={correlation_profile.get('max_abs_corr')})，需回归正交后入池。"
        sum_en = f"Valid predictive power, but collinear with {sim_name_en} (|r|={correlation_profile.get('max_abs_corr')}); orthogonalize before combining."
    elif tier in ("B", "C") or stage in ("incubating", "crowded", "promoted"):
        action_code = "shadow_watch"
        action_cn = "纳入影子观察期"
        action_en = "Shadow Watch"
        sum_cn = f"综合推荐 {quality_score}/100（{tier} 级，周期阶段：{lifecycle.get('stage_label_cn')}），建议在多体制下继续累积样本观察。"
        sum_en = f"Quality {quality_score}/100 (Tier {tier}, Stage: {lifecycle.get('stage_label_en')}); retain in shadow observation across regimes."
    else:
        action_code = "reject_noise"
        action_cn = "建议作为噪声剔除"
        action_en = "Reject as Noise"
        sum_cn = f"综合推荐仅 {quality_score}/100（多重试验校正 DSR {dsr_proxy_pct}% / 单次 {single_test_conf_pct}%），样本外与近端保持度不足，不建议接入组合。"
        sum_en = f"Quality {quality_score}/100 ({dsr_proxy_pct}% adjusted DSR / {single_test_conf_pct}% single-test); insufficient out-of-sample persistence — reject from production."

    return {
        "quality_score": quality_score,
        "tier": tier,
        "dsr_proxy_pct": dsr_proxy_pct,
        "single_test_confidence_pct": single_test_conf_pct,
        "multiple_testing_trials": n_tr,
        "expected_max_null_t": round(expected_max_null_t, 3),
        "is_oos_retention_pct": is_oos_retention_pct,
        "action_code": action_code,
        "action_label_cn": action_cn,
        "action_label_en": action_en,
        "summary_cn": sum_cn,
        "summary_en": sum_en,
    }


def evaluate_factor_expression(
    candles: Sequence[dict[str, Any]],
    formula: str,
    *,
    forward_horizon: int = 4,
    rolling_window: int = 40,
    quantiles: int = 5,
    interval: str = "15m",
    market: str = "crypto",
    n_trials: int | None = None,
    include_hmm: bool = True,
    include_correlation_profile: bool = True,
) -> dict[str, Any]:
    """完整评估单条因子公式，输出 Result Compass、Rolling IC、5 分位单调性、三图联动诊断序列与分体制 IC。"""
    n = len(candles)
    horizon = max(1, min(48, int(forward_horizon)))
    win = max(16, min(120, int(rolling_window)))
    q_cnt = max(3, min(10, int(quantiles)))

    if n < 50 + horizon:
        return {"ok": False, "error": f"因子检验至少需要 {50 + horizon} 根 K 线，当前仅 {n} 根"}

    extracted = extract_microstructure_features(candles)
    fields = extracted["fields"]
    ts = extracted["ts"]
    closes = fields["close"]

    try:
        raw_factor = compile_and_eval_factor(formula, fields)
    except ValueError as err:
        return {"ok": False, "error": str(err)}

    # 未来收益标签（严格只用于评估，绝不回馈给因子公式）
    fwd_ret = np.full(n, np.nan, dtype=np.float64)
    fwd_ret[:-horizon] = np.log(closes[horizon:] / closes[:-horizon])

    valid_mask = np.isfinite(raw_factor) & np.isfinite(fwd_ret)
    valid_idx = np.where(valid_mask)[0]
    if valid_idx.size < 30:
        return {"ok": False, "error": f"因子有效非空样本过少（仅 {valid_idx.size} 根），请缩短滚动窗口或检查公式"}

    f_val = raw_factor[valid_idx]
    r_val = fwd_ret[valid_idx]
    coverage_pct = float(valid_idx.size / max(1, n - horizon) * 100.0)

    # 核心相关性与自相关
    ic_full = _pearson(f_val, r_val)
    rank_ic_full = _spearman(f_val, r_val)
    autocorr = _pearson(f_val[:-1], f_val[1:]) if f_val.size > 10 else 0.0

    # Rolling IC / RankIC 序列（用于观察衰减与稳定性）
    rolling_series: list[dict[str, Any]] = []
    roll_ics: list[float] = []
    roll_rics: list[float] = []
    cum_ric = 0.0
    for idx_pos in range(win - 1, valid_idx.size):
        bar_i = int(valid_idx[idx_pos])
        seg_f = f_val[idx_pos - win + 1 : idx_pos + 1]
        seg_r = r_val[idx_pos - win + 1 : idx_pos + 1]
        ic_w = _pearson(seg_f, seg_r)
        ric_w = _spearman(seg_f, seg_r)
        roll_ics.append(ic_w)
        roll_rics.append(ric_w)
        cum_ric += ric_w
        # 最后一笔标签在预测期结束后才可见，滚动统计按其结算柱标时。
        rolling_series.append({
            "idx": bar_i + horizon,
            "t": int(ts[bar_i + horizon]),
            "window_start_idx": int(valid_idx[idx_pos - win + 1]),
            "ic": round(ic_w, 4),
            "rank_ic": round(ric_w, 4),
            "cum_rank_ic": round(cum_ric, 4),
        })

    ic_mean = float(np.mean(roll_ics)) if roll_ics else ic_full
    ic_std = float(np.std(roll_ics)) if len(roll_ics) > 2 else 1.0
    ric_mean = float(np.mean(roll_rics)) if roll_rics else rank_ic_full
    ric_std = float(np.std(roll_rics)) if len(roll_rics) > 2 else 1.0

    icir = ic_mean / max(ic_std, 1e-6)
    rank_icir = ric_mean / max(ric_std, 1e-6)
    dom_sign = 1.0 if rank_ic_full >= 0 else -1.0
    sign_agreement_pct = float(np.mean([(x * dom_sign) > 0 for x in roll_rics]) * 100.0) if roll_rics else 50.0

    # 5 分位分组单调性统计
    edges = np.quantile(f_val, np.linspace(0.0, 1.0, q_cnt + 1))
    quantile_bars: list[dict[str, Any]] = []
    q_means: list[float] = []
    for q in range(q_cnt):
        lo_e, hi_e = float(edges[q]), float(edges[q + 1])
        if q == q_cnt - 1:
            q_mask = (f_val >= lo_e) & (f_val <= hi_e)
        else:
            q_mask = (f_val >= lo_e) & (f_val < hi_e)
        sub_r = r_val[q_mask]
        mean_bps = float(np.mean(sub_r) * 1e4) if sub_r.size else 0.0
        win_r = float(np.mean(sub_r > 0) * 100.0) if sub_r.size else 0.0
        q_means.append(mean_bps)
        quantile_bars.append({
            "bucket": f"Q{q + 1}",
            "count": int(sub_r.size),
            "mean_ret_bps": round(mean_bps, 2),
            "win_rate_pct": round(win_r, 1),
            "range_low": round(lo_e, 4),
            "range_high": round(hi_e, 4),
        })

    q_hits = [float(qb["win_rate_pct"]) for qb in quantile_bars]
    mono_corr = _spearman(np.arange(q_cnt, dtype=np.float64), np.array(q_means, dtype=np.float64))
    hit_mono_corr = _spearman(np.arange(q_cnt, dtype=np.float64), np.array(q_hits, dtype=np.float64))
    # 旧样本内评分使用回顾方向调整后的价差。展示高低组差时保留原始符号。
    raw_spread_bps = q_means[-1] - q_means[0] if len(q_means) >= 2 else 0.0
    spread_bps = raw_spread_bps * dom_sign
    hit_spread_pct = (q_hits[-1] - q_hits[0]) * dom_sign if len(q_hits) >= 2 else 0.0

    # 全样本秩乘积 Newey-West HAC 有效样本量 Neff 与无偏 t-stat（消除重叠期与自相关双重压扁）
    neff, neff_t_stat = _spearman_newey_west_hac(f_val, r_val, horizon=horizon)

    # 尾部稳健性：去极值前后 RankIC 保持率
    f_clip = np.clip(f_val, np.quantile(f_val, 0.05), np.quantile(f_val, 0.95))
    ric_trim = _spearman(f_clip, r_val)
    tail_ratio = min(1.0, abs(ric_trim) / max(abs(rank_ic_full), 1e-4)) if abs(rank_ic_full) > 0.005 else 0.4

    # Result Compass 6 维评分（0~100，融合收益单调性与上涨概率单调性，按时序更严标尺）
    score_pred = min(100.0, abs(rank_ic_full) / 0.10 * 100.0)
    score_stab = min(100.0, abs(rank_icir) / 1.3 * 100.0)
    score_sign = max(0.0, min(100.0, (sign_agreement_pct - 45.0) / 45.0 * 100.0))
    score_mono = min(100.0, (0.55 * abs(mono_corr) + 0.45 * abs(hit_mono_corr)) * 100.0)
    score_turn = max(0.0, min(100.0, (autocorr + 0.1) / 0.95 * 100.0))
    score_tail = max(0.0, min(100.0, tail_ratio * 100.0))

    compass_score = round(
        0.25 * score_pred
        + 0.21 * score_stab
        + 0.16 * score_sign
        + 0.18 * score_mono
        + 0.10 * score_turn
        + 0.10 * score_tail,
        1,
    )
    if compass_score >= 70.0 and abs(rank_ic_full) >= 0.05 and abs(neff_t_stat) >= 1.6:
        verdict = "strong"
        verdict_cn = "强信号候选 (过时序严标)"
    elif compass_score >= 52.0 and abs(rank_ic_full) >= 0.03:
        verdict = "moderate"
        verdict_cn = "中等有效"
    elif compass_score >= 34.0:
        verdict = "weak"
        verdict_cn = "偏弱待改进"
    else:
        verdict = "noise"
        verdict_cn = "统计噪声"

    compass_axes = [
        {"key": "predictability", "label_cn": "预测力", "label_en": "Predictability", "score": round(score_pred, 1)},
        {"key": "stability", "label_cn": "稳定性", "label_en": "Stability (IR)", "score": round(score_stab, 1)},
        {"key": "sign_consistency", "label_cn": "胜率一致", "label_en": "Sign Agreement", "score": round(score_sign, 1)},
        {"key": "monotonicity", "label_cn": "分层单调", "label_en": "Monotonicity", "score": round(score_mono, 1)},
        {"key": "persistence", "label_cn": "低换手度", "label_en": "Persistence", "score": round(score_turn, 1)},
        {"key": "tail_robust", "label_cn": "抗极值性", "label_en": "Tail Robust", "score": round(score_tail, 1)},
    ]

    # 对齐严格因果 HMM 体制并计算分体制 RankIC（透传规范化 market 与 causal_only=True，零前视泄漏）
    if include_hmm:
        hmm_res = fit_hmm_regimes(
            candles,
            interval=interval,
            market=canonicalize_market(market),
            causal_only=True,
        )
        regimes = hmm_res.get("regimes") or ["range"] * n
        regime_ic_breakdown: list[dict[str, Any]] = []
        for reg_key in ("trend_up", "trend_down", "range", "high_vol"):
            sub_mask = valid_mask & np.array([regimes[i] == reg_key for i in range(n)], dtype=bool)
            cnt_r = int(np.sum(sub_mask))
            ric_r = _spearman(raw_factor[sub_mask], fwd_ret[sub_mask]) if cnt_r >= 8 else 0.0
            ic_r = _pearson(raw_factor[sub_mask], fwd_ret[sub_mask]) if cnt_r >= 8 else 0.0
            regime_ic_breakdown.append({
                "regime": reg_key,
                "count": cnt_r,
                "ic": round(ic_r, 4),
                "rank_ic": round(ric_r, 4),
            })
    else:
        regimes = ["range"] * n
        regime_ic_breakdown = []

    # 因果滚动标准化因子值，用于三图联动诊断（抽样上限 320 点保持响应轻快）
    f_z = _op_ts_zscore(raw_factor, 24)
    stride = max(1, int(math.ceil(n / 320)))
    diagnostic_series: list[dict[str, Any]] = []
    for i in range(0, n, stride):
        diagnostic_series.append({
            "idx": i,
            "t": int(ts[i]),
            "c": round(float(closes[i]), 5),
            "factor_raw": round(float(raw_factor[i]), 5) if math.isfinite(raw_factor[i]) else None,
            "factor_z": round(float(f_z[i]), 3) if math.isfinite(f_z[i]) else None,
            "fwd_ret_bps": round(float(fwd_ret[i] * 1e4), 2) if math.isfinite(fwd_ret[i]) else None,
            "fwd_ret_available_t": int(ts[i + horizon]) if i + horizon < n else None,
            "regime": regimes[i],
        })

    risk_layer = _compute_factor_risk_layer(
        f_val=f_val,
        autocorr=autocorr,
        spread_bps=spread_bps,
        dom_sign=dom_sign,
        rolling_series=rolling_series,
        regime_ic_breakdown=regime_ic_breakdown,
    )
    lifecycle = _compute_factor_lifecycle(
        f_val=f_val,
        r_val=r_val,
        valid_idx=valid_idx,
        ts=ts,
        horizon=horizon,
        rank_ic_full=rank_ic_full,
        autocorr=autocorr,
        neff_t_stat=neff_t_stat,
        hit_mono_corr=hit_mono_corr,
        compass_score=compass_score,
        rolling_series=rolling_series,
    )
    if include_correlation_profile:
        correlation_profile = _compute_factor_correlation_profile(
            formula=formula,
            raw_factor=raw_factor,
            fields=fields,
        )
    else:
        correlation_profile = {
            "max_abs_corr": 0.0,
            "orthogonality_score": 0.0,
            "is_redundant": False,
            "most_similar": None,
            "peers": [],
        }
    distribution_audit = _compute_distribution_audit(f_val)
    recommendation = _compute_factor_recommendation(
        compass_score=compass_score,
        neff_t_stat=neff_t_stat,
        rank_icir=rank_icir,
        lifecycle=lifecycle,
        correlation_profile=correlation_profile,
        n_trials=n_trials,
    )

    return {
        "ok": True,
        "formula": str(formula).strip(),
        "forward_horizon": horizon,
        "rolling_window": win,
        "sample_count": int(valid_idx.size),
        "coverage_pct": round(coverage_pct, 1),
        "direction": "positive" if dom_sign > 0 else "negative",
        "direction_scope": "full_sample_diagnostic",
        "disclaimer": "Research outputs are not trading signals",
        "metrics": {
            "ic": round(ic_full, 4),
            "rank_ic": round(rank_ic_full, 4),
            "icir": round(icir, 3),
            "rank_icir": round(rank_icir, 3),
            "autocorr": round(autocorr, 4),
            "neff_samples": round(neff, 1),
            "neff_t_stat": round(max(-20.0, min(20.0, neff_t_stat)), 2),
            "sign_agreement_pct": round(sign_agreement_pct, 1),
            "monotonicity": round(mono_corr, 3),
            "hit_rate_monotonicity": round(hit_mono_corr, 3),
            "q5_q1_hit_spread_pct": round(hit_spread_pct, 1),
            "direction_scope": "full_sample_diagnostic",
            "raw_top_bottom_spread_bps": round(raw_spread_bps, 2),
            "top_bottom_spread_bps": round(spread_bps, 2),
            "psi_median": distribution_audit["psi"]["psi_median"],
            "half_life_bars": distribution_audit["persistence"]["half_life_bars"],
            "benchmark_standard": "time_series_strict",
            "benchmark_note_cn": "时序因子 IC 与自相关天生高于截面因子：须结合自相关修正独立 t 值 (Neff t ≥ 1.6)、跨期 PSI 漂移 (< 0.15) 与半衰期联合判断。",
        },
        "compass": {
            "score": compass_score,
            "verdict": verdict,
            "verdict_cn": verdict_cn,
            "axes": compass_axes,
        },
        "risk_layer": risk_layer,
        "lifecycle": lifecycle,
        "correlation_profile": correlation_profile,
        "distribution_audit": distribution_audit,
        "recommendation": recommendation,
        "rolling_ic": rolling_series,
        "quantiles": quantile_bars,
        "regime_ic": regime_ic_breakdown,
        "diagnostic_series": diagnostic_series,
    }


def compute_factor_correlation_matrix(
    candles: Sequence[dict[str, Any]],
    formulas: Sequence[dict[str, str] | str],
    *,
    redundancy_threshold: float = 0.70,
) -> dict[str, Any]:
    """计算多因子 N×N Spearman 相关性热力矩阵，并自动标记高相关冗余对与正交候选对。"""
    if len(candles) < 35:
        return {"ok": False, "error": "K 线数量不足，无法计算多因子相关性矩阵"}

    extracted = extract_microstructure_features(candles)
    fields = extracted["fields"]

    items: list[tuple[str, str, np.ndarray]] = []
    errors: list[dict[str, str]] = []
    for idx, entry in enumerate(formulas[:12]):
        if isinstance(entry, dict):
            name = str(entry.get("name") or entry.get("label") or f"F{idx + 1}").strip()[:42]
            expr = str(entry.get("formula") or "").strip()
        else:
            expr = str(entry).strip()
            name = expr[:36]
        if not expr:
            continue
        try:
            vals = compile_and_eval_factor(expr, fields)
            if int(np.sum(np.isfinite(vals))) >= 20:
                items.append((name, expr, vals))
            else:
                errors.append({"formula": expr, "error": "有效值不足 20 根"})
        except ValueError as err:
            errors.append({"formula": expr, "error": str(err)})

    k = len(items)
    if k < 2:
        return {"ok": False, "error": "至少需要 2 条有效因子公式才能计算相关性矩阵", "errors": errors}

    matrix: list[list[float]] = []
    redundant_pairs: list[dict[str, Any]] = []
    orthogonal_pairs: list[dict[str, Any]] = []
    for i in range(k):
        row: list[float] = []
        for j in range(k):
            if i == j:
                c_val = 1.0
            else:
                c_val = _spearman(items[i][2], items[j][2])
            row.append(round(c_val, 3))
            if j > i:
                pair_info = {
                    "a_name": items[i][0],
                    "a_formula": items[i][1],
                    "b_name": items[j][0],
                    "b_formula": items[j][1],
                    "corr": round(c_val, 3),
                }
                if abs(c_val) >= redundancy_threshold:
                    redundant_pairs.append(pair_info)
                elif abs(c_val) <= 0.30:
                    orthogonal_pairs.append(pair_info)
        matrix.append(row)

    redundant_pairs.sort(key=lambda x: abs(x["corr"]), reverse=True)
    orthogonal_pairs.sort(key=lambda x: abs(x["corr"]))

    return {
        "ok": True,
        "count": k,
        "redundancy_threshold": float(redundancy_threshold),
        "factors": [{"name": it[0], "formula": it[1]} for it in items],
        "matrix": matrix,
        "redundant_pairs": redundant_pairs,
        "orthogonal_pairs": orthogonal_pairs[:8],
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# 3. Saved Runs 因子体检存档管理
# ---------------------------------------------------------------------------
def list_saved_factor_runs(path: Path = SAVED_RUNS_PATH) -> list[dict[str, Any]]:
    raw = safe_read_json(path, default={"runs": []})
    runs = raw.get("runs") if isinstance(raw, dict) else []
    if not isinstance(runs, list):
        return []
    return runs


def save_factor_run(
    record: dict[str, Any],
    *,
    path: Path = SAVED_RUNS_PATH,
    lock_path: Path = SAVED_RUNS_LOCK,
    max_items: int = 80,
    commit_guard: Callable[[], None] | None = None,
) -> dict[str, Any]:
    formula = str(record.get("formula") or "").strip()[:2000]
    if not formula:
        raise ValueError("缺少 formula 字段，无法存档")

    def _num(raw: Any, lo: float, hi: float, default: float = 0.0) -> float:
        try:
            val = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            val = default
        if not math.isfinite(val):
            return default
        return round(max(lo, min(hi, val)), 6)

    # 服务端无法在此复算全部指标（依赖调用方传回的 K 线快照），因此绝不把客户端提交的
    # 指标当成已核验结论：只做范围钳制 + 白名单过滤，并显式标注 integrity=unverified。
    metric_ranges: dict[str, tuple[float, float]] = {
        "ic": (-1.0, 1.0),
        "rank_ic": (-1.0, 1.0),
        "icir": (-100.0, 100.0),
        "rank_icir": (-100.0, 100.0),
        "autocorr": (-1.0, 1.0),
        "neff_samples": (0.0, 1e7),
        "neff_t_stat": (-100.0, 100.0),
        "sign_agreement_pct": (0.0, 100.0),
        "monotonicity": (-1.0, 1.0),
        "hit_rate_monotonicity": (-1.0, 1.0),
        "q5_q1_hit_spread_pct": (-100.0, 100.0),
        "top_bottom_spread_bps": (-1e7, 1e7),
    }
    raw_metrics = record.get("metrics") if isinstance(record.get("metrics"), dict) else {}
    metrics: dict[str, Any] = {}
    for key, (lo, hi) in metric_ranges.items():
        if key in raw_metrics:
            metrics[key] = _num(raw_metrics.get(key), lo, hi)
    for key in ("benchmark_standard", "benchmark_note_cn"):
        if key in raw_metrics:
            metrics[key] = str(raw_metrics.get(key) or "")[:240]

    market = canonicalize_market(str(record.get("market") or "crypto"))
    symbol = str(record.get("symbol") or "BTCUSDT").strip().upper()[:24]
    interval = str(record.get("interval") or "15m").strip()[:12]

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    run_id = hashlib.sha1(f"{formula}|{symbol}|{now_iso}".encode("utf-8")).hexdigest()[:12]
    entry = {
        "run_id": run_id,
        "saved_utc": now_iso,
        "name": str(record.get("name") or formula[:38]).strip()[:80],
        "formula": formula,
        "market": market,
        "symbol": symbol,
        "interval": interval,
        "forward_horizon": int(_num(record.get("forward_horizon"), 1, 48, 4)),
        "compass_score": _num(record.get("compass_score"), 0.0, 100.0),
        "verdict": str(record.get("verdict") or "weak").strip()[:24],
        "verdict_cn": str(record.get("verdict_cn") or "待观察").strip()[:48],
        "metrics": metrics,
        "metrics_source": "client_reported",
        "integrity": "unverified",
        "integrity_note": "客户端提交的指标未经服务端复算，仅作研究记录，不得作为实盘开仓依据",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(lock_path, timeout_s=5.0):
        runs = list_saved_factor_runs(path)
        runs.insert(0, entry)
        runs = runs[:max_items]
        atomic_write_json(path, {"updated_utc": now_iso, "runs": runs}, before_replace=commit_guard)
    return entry


def delete_saved_factor_run(
    run_id: str,
    *,
    path: Path = SAVED_RUNS_PATH,
    lock_path: Path = SAVED_RUNS_LOCK,
) -> bool:
    clean_id = str(run_id or "").strip()
    if not clean_id:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(lock_path, timeout_s=5.0):
        runs = list_saved_factor_runs(path)
        next_runs = [r for r in runs if str(r.get("run_id") or "") != clean_id]
        if len(next_runs) == len(runs):
            return False
        atomic_write_json(
            path,
            {"updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"), "runs": next_runs},
        )
    return True


# ---------------------------------------------------------------------------
# 4. 防泄漏树模型评估「候选因子库」（量化多因子非线性协同与边际贡献）
# ---------------------------------------------------------------------------
def evaluate_factor_library_with_tree(
    candles: Sequence[dict[str, Any]],
    formulas: Sequence[dict[str, str] | str] | None = None,
    *,
    forward_horizon: int = 4,
    n_splits: int = 5,
    embargo_bars: int | None = None,
) -> dict[str, Any]:
    """在严格 TimeSeriesSplit + Embargo 防泄漏契约下，用树模型评估整组候选因子的非线性边际贡献与组合增益。"""
    from sklearn.ensemble import HistGradientBoostingRegressor

    from quant_system.research_os.cross_sectional import _can_trade_bar

    n = len(candles)
    horizon = max(1, min(48, int(forward_horizon)))
    embargo = max(horizon, int(embargo_bars)) if embargo_bars is not None else max(horizon, 6)
    if n < 100 + horizon + embargo:
        return {"ok": False, "error": f"因子库树模型评估至少需要 {100 + horizon + embargo} 根 K 线，当前仅 {n} 根"}

    # 微结构特征允许前值估算，训练或验证的收益标签不能用估算价格替代。
    last = -1
    for bar in candles:
        if not isinstance(bar, Mapping) or "c" not in bar or not _can_trade_bar(bar):
            return {"ok": False, "error": "树模型行情缺少可交易的收盘价"}
        try:
            stamp = float(bar.get("t"))
        except (TypeError, ValueError, OverflowError):
            stamp = math.nan
        if (isinstance(bar.get("t"), (bool, np.bool_)) or not stamp.is_integer()
                or stamp <= last or stamp >= 2**63):
            return {"ok": False, "error": "树模型行情时间无效、重复或逆序"}
        last = stamp
    extracted = extract_microstructure_features(candles)
    fields = extracted["fields"]
    warmup = 26
    valid_end = n - horizon
    log_close = np.log(np.asarray([float(bar["c"]) for bar in candles]))
    y = log_close[warmup + horizon:] - log_close[warmup:valid_end]
    m = len(y)

    splits = max(3, min(5, int(n_splits)))
    val_size = max(20, int((m - embargo * splits) // (splits + 2)))
    folds: list[tuple[int, int, int]] = []
    for s in range(splits):
        ve = m - (splits - 1 - s) * val_size
        vs = ve - val_size
        te = vs - embargo
        if te >= 40 and ve > vs + 10:
            folds.append((te, vs, ve))
    if not folds:
        return {"ok": False, "error": "样本不足以切分带 Embargo 的多折因子库验证"}

    # 扩张训练窗共用首折已成熟的候选集，后续折不能补选列或删掉早期表现。
    first_train_end = warmup + folds[0][0]
    raw_list = list(formulas) if formulas else [{"name": p["name_cn"], "formula": p["formula"]} for p in PRESET_FACTORS]
    compiled: list[tuple[str, str, np.ndarray]] = []
    for idx, item in enumerate(raw_list[:14]):
        if isinstance(item, dict):
            name = str(item.get("name") or item.get("name_cn") or f"F{idx + 1}")
            expr = str(item.get("formula") or "").strip()
        else:
            expr = str(item).strip()
            name = expr[:34]
        if not expr:
            continue
        try:
            vals = compile_and_eval_factor(expr, fields)
            if np.count_nonzero(np.isfinite(vals[warmup:first_train_end])) >= 40:
                compiled.append((name, expr, vals))
        except ValueError:
            continue

    if len(compiled) < 2:
        return {"ok": False, "error": "首折训练段至少需要 2 条各有 40 个有效观测的因子公式"}

    X = np.column_stack([c[2][warmup:valid_end] for c in compiled])
    k = len(compiled)
    rng = np.random.default_rng(20260405)
    perm_mat = np.zeros((len(folds), k), dtype=np.float64)
    single_oos_mat = np.zeros((len(folds), k), dtype=np.float64)
    combo_ics: list[float] = []

    for fi, (te, vs, ve) in enumerate(folds):
        Xtr_raw, ytr = X[:te], y[:te]
        Xva_raw, yva = X[vs:ve], y[vs:ve]
        med = np.nanmedian(Xtr_raw, axis=0)
        sd = np.maximum(np.nanstd(Xtr_raw, axis=0), 1e-8)
        # 缺失特征只用本折训练中位数填补，保留真实零值及完整验证期。
        Xtr = np.clip((np.where(np.isfinite(Xtr_raw), Xtr_raw, med) - med) / sd, -5.0, 5.0)
        Xva = np.clip((np.where(np.isfinite(Xva_raw), Xva_raw, med) - med) / sd, -5.0, 5.0)

        model = HistGradientBoostingRegressor(
            max_iter=45,
            max_depth=3,
            min_samples_leaf=max(10, int(te * 0.06)),
            learning_rate=0.055,
            l2_regularization=3.0,
            random_state=100 + fi,
        )
        model.fit(Xtr, ytr)
        pred = model.predict(Xva)
        base_ic = _spearman(pred, yva)
        combo_ics.append(base_ic)

        for j in range(k):
            single_oos_mat[fi, j] = _spearman(Xva[:, j], yva)
            drops = []
            for _ in range(5):
                Xp = Xva.copy()
                Xp[:, j] = rng.permutation(Xp[:, j])
                drops.append(base_ic - _spearman(model.predict(Xp), yva))
            perm_mat[fi, j] = float(np.mean(drops))

    mean_combo_ic = float(np.mean(combo_ics))
    ranking = []
    for j, (name, expr, _) in enumerate(compiled):
        mean_imp = float(np.mean(perm_mat[:, j]))
        mean_single = float(np.mean(single_oos_mat[:, j]))
        pos_f = int(np.sum(perm_mat[:, j] > 0))
        ranking.append({
            "name": name,
            "formula": expr,
            "tree_perm_importance": round(mean_imp, 4),
            "single_oos_rank_ic": round(mean_single, 4),
            "positive_folds": pos_f,
            "total_folds": len(folds),
        })
    ranking.sort(key=lambda r: r["tree_perm_importance"], reverse=True)
    best_single = max([abs(r["single_oos_rank_ic"]) for r in ranking], default=0.0)

    return {
        "ok": True,
        "factor_count": k,
        "folds": len(folds),
        "embargo_bars": embargo,
        "tree_combo_oos_rank_ic": round(mean_combo_ic, 4),
        "best_single_factor_abs_ic": round(best_single, 4),
        "nonlinear_gain": round(abs(mean_combo_ic) - best_single, 4),
        "note_cn": "防泄漏时序树模型评估（TimeSeriesSplit + Embargo）：通过置换重要度 ΔRankIC 量化各候选因子在非线性多因子融合中的样本外边际贡献。",
        "note_en": "Walk-forward TimeSeriesSplit + Embargo tree evaluator: permutation ΔRankIC measures each factor's out-of-sample marginal contribution.",
        "ranking": ranking,
    }
