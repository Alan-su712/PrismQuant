"""4-State Gaussian HMM 市场体制识别与分体制收益拆账引擎（零外部 HMM 依赖，纯 NumPy/SciPy 对数域数值稳定实现）。

状态语义固定映射为 4 类：
- trend_up:   多头趋势
- trend_down: 空头趋势
- range:      低波震荡
- high_vol:   高波剧震 / 风险状态
"""

from __future__ import annotations

import hashlib
import math
import os
import struct
from typing import Any, Mapping, Sequence

import numpy as np

REGIME_LABELS: tuple[str, ...] = ("trend_up", "trend_down", "range", "high_vol")
CAUSAL_HMM_VERSION = "prefix24-v1"

REGIME_META: dict[str, dict[str, str]] = {
    "trend_up": {
        "label_cn": "上升趋势",
        "label_en": "Trend Up",
        "color": "#10b981",
        "bg_light": "rgba(16, 185, 129, 0.12)",
        "bg_dark": "rgba(16, 185, 129, 0.16)",
    },
    "trend_down": {
        "label_cn": "下跌趋势",
        "label_en": "Trend Down",
        "color": "#ef4444",
        "bg_light": "rgba(239, 68, 68, 0.11)",
        "bg_dark": "rgba(244, 63, 94, 0.15)",
    },
    "range": {
        "label_cn": "窄幅震荡",
        "label_en": "Range",
        "color": "#64748b",
        "bg_light": "rgba(100, 116, 139, 0.09)",
        "bg_dark": "rgba(148, 163, 184, 0.10)",
    },
    "high_vol": {
        "label_cn": "高波剧震",
        "label_en": "High Vol",
        "color": "#f59e0b",
        "bg_light": "rgba(245, 158, 11, 0.14)",
        "bg_dark": "rgba(245, 158, 11, 0.17)",
    },
}


_TRADFI_MARKET_PREFIXES: tuple[str, ...] = (
    "tradfi",
    "us",
    "stock",
    "equity",
    "equities",
    "schwab",
    "ibkr",
    "alpaca",
    "tradier",
    "broad_50",
)


def canonicalize_market(market: str | None) -> str:
    """将所有市场别名（tradfi / tradfi_50 / us / us_equity / stock / equity / crypto / crypto_broad 等）统一归一为 'tradfi' 或 'crypto'。"""
    mkt = str(market or "crypto").strip().lower()
    if mkt.startswith(_TRADFI_MARKET_PREFIXES):
        return "tradfi"
    return "crypto"


def annual_trading_days(market: str | None) -> float:
    """返回规范化市场对应的年化日历天数（tradfi=252.0，crypto=365.0）。"""
    return 252.0 if canonicalize_market(market) == "tradfi" else 365.0


def compute_candles_fingerprint(candles: Sequence[Mapping[str, Any]]) -> str:
    """计算 K 线序列的确定性 SHA-256 指纹（覆盖全部 bar 的 t/o/h/l/c），用于预计算 HMM 因果来源校验。"""
    h = hashlib.sha256()
    n = len(candles)
    h.update(f"n={n}|".encode("ascii"))
    for bar in candles:
        t_val = int(float(bar.get("t") or 0))
        o_val = _safe_pos_price(bar.get("o"), 0.0)
        h_val = _safe_pos_price(bar.get("h"), 0.0)
        l_val = _safe_pos_price(bar.get("l"), 0.0)
        c_val = _safe_pos_price(bar.get("c"), 0.0)
        # 八位有效数字会吞掉小价差，折内缓存须与实际送入模型的双精度价格一致。
        h.update(str(t_val).encode("ascii") + b":" + struct.pack(">dddd", o_val, h_val, l_val, c_val))
    return h.hexdigest()[:24]


def compute_regimes_fingerprint(
    regimes: Sequence[str],
    *,
    candles_fingerprint: str,
    market: str,
    interval: str,
    train_end_idx: int,
    causal_mode: bool,
) -> str:
    """将状态序列与拟合口径、市场、训练边界及行情输入绑定，供旧结果失效重算。"""
    h = hashlib.sha256()
    if causal_mode:
        h.update(CAUSAL_HMM_VERSION.encode("ascii"))
    header = (
        f"m={canonicalize_market(market)}|iv={str(interval or '').strip().lower()}|"
        f"te={int(train_end_idx)}|c={int(bool(causal_mode))}|cfp={candles_fingerprint}|n={len(regimes)}|"
    )
    h.update(header.encode("ascii"))
    h.update(",".join(str(r) for r in regimes).encode("ascii"))
    return h.hexdigest()[:24]


def _bars_per_year(interval: str, market: str = "crypto") -> float:
    iv = str(interval or "15m").strip().lower()
    canon_mkt = canonicalize_market(market)
    if canon_mkt == "tradfi":
        # 美股常规交易日历：252 交易日 × 6.5 小时 = 1638 小时/年（每日 26 根 15m）
        tradfi_mapping = {
            "1m": 252.0 * 390.0,
            "5m": 252.0 * 78.0,
            "15m": 252.0 * 26.0,
            "30m": 252.0 * 13.0,
            "1h": 252.0 * 6.5,
            "2h": 252.0 * 3.25,
            "4h": 252.0 * 1.625,
            "1d": 252.0,
            "1w": 52.0,
            "1mo": 12.0,
        }
        return float(tradfi_mapping.get(iv, 252.0 * 26.0))
    # 加密 7×24 全年 365 日历（1d=365.0，1w=365/7 与 365 日历严格一致）
    mapping = {
        "1m": 365.0 * 24.0 * 60.0,
        "5m": 365.0 * 24.0 * 12.0,
        "15m": 365.0 * 24.0 * 4.0,
        "30m": 365.0 * 24.0 * 2.0,
        "1h": 365.0 * 24.0,
        "2h": 365.0 * 12.0,
        "4h": 365.0 * 6.0,
        "1d": 365.0,
        "1w": 365.0 / 7.0,
        "1mo": 12.0,
    }
    return float(mapping.get(iv, 365.0 * 24.0 * 4.0))


def _logsumexp_1d(arr: np.ndarray) -> float:
    m = float(np.max(arr))
    if not math.isfinite(m):
        return -1e9
    return m + float(np.log(np.sum(np.exp(arr - m))))


def _ema(arr: np.ndarray, span: int) -> np.ndarray:
    out = np.empty_like(arr, dtype=np.float64)
    if arr.size == 0:
        return out
    alpha = 2.0 / (max(1, int(span)) + 1.0)
    out[0] = float(arr[0])
    for i in range(1, arr.size):
        out[i] = alpha * float(arr[i]) + (1.0 - alpha) * out[i - 1]
    return out


def _safe_pos_price(val: Any, fallback: float) -> float:
    try:
        v = float(val)
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(v) or v <= 0.0:
        return fallback
    return v


def _rolling_std(arr: np.ndarray, window: int, *, fit_end: int | None = None) -> np.ndarray:
    n = arr.size
    out = np.zeros(n, dtype=np.float64)
    w = max(2, int(window))
    clean = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    for i in range(n):
        lo = max(0, i - w + 1)
        seg = clean[lo : i + 1]
        out[i] = float(np.std(seg)) if seg.size > 1 else 0.0
    ref = out[:fit_end] if (fit_end is not None and 2 <= fit_end < n) else out
    pos = ref[ref > 0]
    med = float(np.median(pos)) if pos.size > 0 else 1e-4
    out[out <= 1e-12] = med
    return out


def _build_hmm_observations(
    candles: Sequence[dict[str, Any]],
    *,
    fit_end: int | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """从 K 线序列提取 3 维无前视观测向量：[滚动趋势收益, 滚动已实现波动, 高低振幅比]。

    当传入 fit_end 时，所有标准化统计量（median / MAD / 初始 rv 填充中位数）严格仅使用 [:fit_end]
    样本内区间计算，彻底阻断后段 OOS 数据分布泄漏。
    """
    n = len(candles)
    closes = np.empty(n, dtype=np.float64)
    highs = np.empty(n, dtype=np.float64)
    lows = np.empty(n, dtype=np.float64)
    last_close = 1.0
    for i, bar in enumerate(candles):
        c_val = _safe_pos_price(bar.get("c"), last_close)
        h_val = _safe_pos_price(bar.get("h"), c_val)
        l_val = _safe_pos_price(bar.get("l"), c_val)
        closes[i] = max(c_val, 1e-12)
        highs[i] = max(h_val, c_val, 1e-12)
        lows[i] = max(min(l_val, c_val), 1e-12)
        last_close = c_val

    log_ret = np.zeros(n, dtype=np.float64)
    if n > 1:
        log_ret[1:] = np.log(closes[1:] / closes[:-1])
    log_ret = np.nan_to_num(log_ret, nan=0.0, posinf=0.0, neginf=0.0)

    # 趋势特征：快慢 EMA 差归一化 + 短周期平滑收益，抑制单根毛刺噪声
    ema_fast = _ema(closes, 6)
    ema_slow = _ema(closes, 20)
    trend_raw = (ema_fast - ema_slow) / np.maximum(ema_slow, 1e-12)
    ret_smooth = _ema(log_ret, 5)
    rv = _rolling_std(log_ret, 14, fit_end=fit_end)
    hl_range = np.log(np.maximum(highs, lows) / np.maximum(np.minimum(highs, lows), 1e-12))
    hl_range = np.nan_to_num(hl_range, nan=0.0, posinf=0.0, neginf=0.0)
    hl_smooth = _ema(hl_range, 6)

    obs = np.column_stack([
        0.5 * _robust_z_causal(ret_smooth, fit_end) + 0.5 * _robust_z_causal(trend_raw, fit_end),
        _robust_z_causal(rv, fit_end),
        _robust_z_causal(hl_smooth, fit_end),
    ])
    obs = np.nan_to_num(obs, nan=0.0, posinf=0.0, neginf=0.0)
    obs = np.clip(obs, -4.5, 4.5)
    return obs, log_ret, rv


def _robust_z(arr: np.ndarray) -> np.ndarray:
    med = float(np.median(arr))
    mad = float(np.median(np.abs(arr - med))) * 1.4826
    std = float(np.std(arr))
    scale = mad if mad > 1e-9 else (std if std > 1e-9 else 1.0)
    return (arr - med) / scale


def _robust_z_causal(arr: np.ndarray, fit_end: int | None) -> np.ndarray:
    """严格样本内标准化：若提供 fit_end，则仅用 arr[:fit_end] 估计中心与尺度。"""
    if fit_end is None or fit_end >= arr.size or fit_end < 16:
        return _robust_z(arr)
    ref = arr[:fit_end]
    med = float(np.median(ref))
    mad = float(np.median(np.abs(ref - med))) * 1.4826
    std = float(np.std(ref))
    scale = mad if mad > 1e-9 else (std if std > 1e-9 else 1.0)
    return (arr - med) / scale


def _diag_gaussian_logpdf(X: np.ndarray, means: np.ndarray, vars_: np.ndarray) -> np.ndarray:
    """计算对角协方差多元高斯对数似然矩阵 (T, K)。"""
    T, D = X.shape
    K = means.shape[0]
    safe_var = np.maximum(vars_, 1e-3)
    log_det = np.sum(np.log(2.0 * math.pi * safe_var), axis=1)  # (K,)
    out = np.empty((T, K), dtype=np.float64)
    for k in range(K):
        diff = X - means[k]
        quad = np.sum((diff * diff) / safe_var[k], axis=1)
        out[:, k] = -0.5 * (log_det[k] + quad)
    return out



_NUMBA_KERNELS: dict | None = None
_NUMBA_TRIED = False


def _get_numba_kernels() -> dict | None:
    """惰性加载 numba 加速核（可选依赖 accel-cpu）。不可用时返回 None，走纯 NumPy 兜底。"""
    global _NUMBA_KERNELS, _NUMBA_TRIED
    # 隔离进程禁用即时编译时直接走现有数组实现，避免载入不工作的编译器。
    if os.environ.get("NUMBA_DISABLE_JIT") == "1":
        return None
    if _NUMBA_TRIED:
        return _NUMBA_KERNELS
    _NUMBA_TRIED = True
    try:
        from numba import njit  # type: ignore[import-not-found]
    except Exception:  # pragma: no cover - 环境无 numba 时走纯 NumPy
        return None
    try:
        _NUMBA_KERNELS = _build_numba_kernels(njit)
    except (OSError, RuntimeError) as exc:
        # 只读环境可能在注册加速函数时就拒绝缓存。首次也要走同一条备用计算路径。
        if isinstance(exc, RuntimeError) and "cache" not in str(exc).lower():
            raise
        return None
    return _NUMBA_KERNELS


def _build_numba_kernels(njit) -> dict:
    @njit(cache=True, fastmath=False)
    def _forward_kernel(log_pi, log_A, log_B):  # pragma: no cover - 由 numba 编译
        T, K = log_B.shape
        la = np.empty((T, K), dtype=np.float64)
        for k in range(K):
            la[0, k] = log_pi[k] + log_B[0, k]
        for t in range(1, T):
            for j in range(K):
                m = -1e300
                for i in range(K):
                    v = la[t - 1, i] + log_A[i, j]
                    if v > m:
                        m = v
                s = 0.0
                for i in range(K):
                    s += math.exp(la[t - 1, i] + log_A[i, j] - m)
                la[t, j] = m + math.log(s) + log_B[t, j]
        m0 = -1e300
        for k in range(K):
            if la[T - 1, k] > m0:
                m0 = la[T - 1, k]
        s0 = 0.0
        for k in range(K):
            s0 += math.exp(la[T - 1, k] - m0)
        return la, m0 + math.log(s0)

    @njit(cache=True, fastmath=False)
    def _backward_kernel(log_A, log_B):  # pragma: no cover - 由 numba 编译
        T, K = log_B.shape
        lb = np.zeros((T, K), dtype=np.float64)
        for t in range(T - 2, -1, -1):
            for i in range(K):
                m = -1e300
                for j in range(K):
                    v = log_A[i, j] + log_B[t + 1, j] + lb[t + 1, j]
                    if v > m:
                        m = v
                s = 0.0
                for j in range(K):
                    s += math.exp(log_A[i, j] + log_B[t + 1, j] + lb[t + 1, j] - m)
                lb[t, i] = m + math.log(s)
        return lb

    @njit(cache=True, fastmath=False)
    def _xi_sum_kernel(log_alpha, log_A, log_B, log_beta):  # pragma: no cover - 由 numba 编译
        T, K = log_B.shape
        acc = np.zeros((K, K), dtype=np.float64)
        for t in range(T - 1):
            m = -1e300
            for i in range(K):
                for j in range(K):
                    v = log_alpha[t, i] + log_A[i, j] + log_B[t + 1, j] + log_beta[t + 1, j]
                    if v > m:
                        m = v
            norm = 0.0
            for i in range(K):
                for j in range(K):
                    norm += math.exp(
                        log_alpha[t, i] + log_A[i, j] + log_B[t + 1, j] + log_beta[t + 1, j] - m
                    )
            norm = m + math.log(norm)
            for i in range(K):
                for j in range(K):
                    acc[i, j] += math.exp(
                        log_alpha[t, i] + log_A[i, j] + log_B[t + 1, j] + log_beta[t + 1, j] - norm
                    )
        return acc

    @njit(cache=True, fastmath=False)
    def _viterbi_kernel(log_pi, log_A, log_B):  # pragma: no cover - 由 numba 编译
        T, K = log_B.shape
        dp = np.empty((T, K), dtype=np.float64)
        ptr = np.zeros((T, K), dtype=np.int32)
        for k in range(K):
            dp[0, k] = log_pi[k] + log_B[0, k]
        for t in range(1, T):
            for j in range(K):
                best = -1e300
                bi = 0
                for i in range(K):
                    v = dp[t - 1, i] + log_A[i, j]
                    if v > best:
                        best = v
                        bi = i
                dp[t, j] = best + log_B[t, j]
                ptr[t, j] = bi
        states = np.zeros(T, dtype=np.int32)
        best = -1e300
        bi = 0
        for k in range(K):
            if dp[T - 1, k] > best:
                best = dp[T - 1, k]
                bi = k
        states[T - 1] = bi
        for t in range(T - 2, -1, -1):
            states[t] = ptr[t + 1, states[t + 1]]
        return states

    return {
        "forward": _forward_kernel,
        "backward": _backward_kernel,
        "xi_sum": _xi_sum_kernel,
        "viterbi": _viterbi_kernel,
    }


def _init_deterministic_centers(obs: np.ndarray, n_states: int = 4) -> tuple[np.ndarray, np.ndarray]:
    """按趋势与波动分位数构造确定性 4 态初始质心（完全可复现，避免随机初始化标签漂移）。"""
    trend = obs[:, 0]
    vol = obs[:, 1]
    q_vol_hi = float(np.quantile(vol, 0.80))
    q_tr_hi = float(np.quantile(trend, 0.72))
    q_tr_lo = float(np.quantile(trend, 0.28))

    # 初始分配对应语义种子：0=trend_up, 1=trend_down, 2=range, 3=high_vol
    masks = [
        (vol < q_vol_hi) & (trend >= q_tr_hi),
        (vol < q_vol_hi) & (trend <= q_tr_lo),
        (vol < q_vol_hi) & (trend > q_tr_lo) & (trend < q_tr_hi),
        vol >= q_vol_hi,
    ]
    means = np.zeros((n_states, obs.shape[1]), dtype=np.float64)
    vars_ = np.ones((n_states, obs.shape[1]), dtype=np.float64)
    g_mean = np.mean(obs, axis=0)
    g_var = np.maximum(np.var(obs, axis=0), 0.15)
    fallback_offsets = np.array([
        [0.9, -0.2, -0.1],
        [-0.9, -0.1, 0.0],
        [0.0, -0.5, -0.4],
        [0.0, 1.4, 1.2],
    ])
    for k in range(n_states):
        sub = obs[masks[k]]
        if sub.shape[0] >= 5:
            means[k] = np.mean(sub, axis=0)
            vars_[k] = np.maximum(np.var(sub, axis=0), 0.12)
        else:
            means[k] = g_mean + fallback_offsets[k]
            vars_[k] = g_var
    return means, vars_


def _baum_welch_diag(
    obs: np.ndarray,
    *,
    n_states: int = 4,
    n_iter: int = 24,
    sticky_prior: float = 0.88,
    min_var: float = 0.08,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]:
    """对数域对角高斯 HMM Baum-Welch + Viterbi 解码（带粘性转移先验减少高频噪点跳变）。"""
    T, D = obs.shape
    K = n_states
    kernels = _get_numba_kernels()
    means, vars_ = _init_deterministic_centers(obs, n_states=K)

    pi = np.full(K, 1.0 / K, dtype=np.float64)
    off_diag = (1.0 - sticky_prior) / max(1, K - 1)
    A = np.full((K, K), off_diag, dtype=np.float64)
    np.fill_diagonal(A, sticky_prior)

    prev_ll = -1e18
    gamma = np.full((T, K), 1.0 / K, dtype=np.float64)

    for _ in range(max(4, n_iter)):
        log_B = _diag_gaussian_logpdf(obs, means, vars_)
        log_A = np.log(np.maximum(A, 1e-12))
        log_pi = np.log(np.maximum(pi, 1e-12))

        # Forward (log domain)
        if kernels is not None:
            log_alpha, ll = kernels["forward"](log_pi, log_A, log_B)
        else:
            log_alpha = np.empty((T, K), dtype=np.float64)
            log_alpha[0] = log_pi + log_B[0]
            for t in range(1, T):
                # (K, K): prev_i -> curr_j
                scores = log_alpha[t - 1][:, None] + log_A
                m = np.max(scores, axis=0)
                log_alpha[t] = m + np.log(np.sum(np.exp(scores - m), axis=0)) + log_B[t]
            ll = _logsumexp_1d(log_alpha[T - 1])

        # Backward (log domain)
        if kernels is not None:
            log_beta = kernels["backward"](log_A, log_B)
        else:
            log_beta = np.zeros((T, K), dtype=np.float64)
            for t in range(T - 2, -1, -1):
                scores = log_A + (log_B[t + 1] + log_beta[t + 1])[None, :]
                m = np.max(scores, axis=1, keepdims=True)
                log_beta[t] = (m[:, 0] + np.log(np.sum(np.exp(scores - m), axis=1)))

        # Posteriors gamma (T, K)
        log_gamma = log_alpha + log_beta
        m_g = np.max(log_gamma, axis=1, keepdims=True)
        log_gamma -= m_g + np.log(np.sum(np.exp(log_gamma - m_g), axis=1, keepdims=True))
        gamma = np.exp(log_gamma)

        # Expected transition counts xi_sum (K, K)
        if kernels is not None:
            xi_sum = kernels["xi_sum"](log_alpha, log_A, log_B, log_beta)
        else:
            xi_sum = np.zeros((K, K), dtype=np.float64)
            for t in range(T - 1):
                log_xi = log_alpha[t][:, None] + log_A + (log_B[t + 1] + log_beta[t + 1])[None, :]
                m_x = float(np.max(log_xi))
                norm_x = m_x + float(np.log(np.sum(np.exp(log_xi - m_x))))
                xi_sum += np.exp(log_xi - norm_x)

        # M-step with Dirichlet / ridge smoothing to keep states sticky and non-singular
        pi = np.maximum(gamma[0] + 1e-3, 1e-6)
        pi /= np.sum(pi)

        prior_A = np.full((K, K), 0.15, dtype=np.float64)
        np.fill_diagonal(prior_A, 2.5)
        A_num = xi_sum + prior_A
        A = A_num / np.sum(A_num, axis=1, keepdims=True)

        nk = np.sum(gamma, axis=0)  # (K,)
        for k in range(K):
            if nk[k] < 1.5:
                continue
            w = gamma[:, k : k + 1]
            mu = np.sum(w * obs, axis=0) / nk[k]
            diff = obs - mu
            var = np.sum(w * (diff * diff), axis=0) / nk[k]
            means[k] = mu
            vars_[k] = np.maximum(var, min_var)

        if abs(ll - prev_ll) < 1e-3:
            prev_ll = ll
            break
        prev_ll = ll

    # Viterbi decoding for clean contiguous regime paths
    log_B = _diag_gaussian_logpdf(obs, means, vars_)
    log_A = np.log(np.maximum(A, 1e-12))
    log_pi = np.log(np.maximum(pi, 1e-12))

    if kernels is not None:
        states = kernels["viterbi"](log_pi, log_A, log_B)
    else:
        dp = np.empty((T, K), dtype=np.float64)
        ptr = np.zeros((T, K), dtype=np.int32)
        dp[0] = log_pi + log_B[0]
        for t in range(1, T):
            scores = dp[t - 1][:, None] + log_A
            ptr[t] = np.argmax(scores, axis=0)
            dp[t] = scores[ptr[t], np.arange(K)] + log_B[t]

        states = np.zeros(T, dtype=np.int32)
        states[T - 1] = int(np.argmax(dp[T - 1]))
        for t in range(T - 2, -1, -1):
            states[t] = ptr[t + 1, states[t + 1]]

    return states, gamma, A, means, vars_, float(prev_ll)


def _forward_filter_causal(
    obs: np.ndarray,
    A: np.ndarray,
    means: np.ndarray,
    vars_: np.ndarray,
    pi: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """严格因果前向滤波 P(S_t | X_{1:t})：仅使用当前及历史观测，杜绝任何后向平滑/Viterbi 前视泄漏。"""
    T = obs.shape[0]
    K = means.shape[0]
    log_B = _diag_gaussian_logpdf(obs, means, vars_)
    log_A = np.log(np.maximum(A, 1e-12))
    init_pi = pi if pi is not None else np.full(K, 1.0 / K, dtype=np.float64)
    log_pi = np.log(np.maximum(init_pi, 1e-12))

    filt_post = np.empty((T, K), dtype=np.float64)
    log_a = log_pi + log_B[0]
    m0 = _logsumexp_1d(log_a)
    log_a = log_a - m0
    filt_post[0] = np.exp(log_a)

    for t in range(1, T):
        scores = log_a[:, None] + log_A
        m = np.max(scores, axis=0)
        log_pred = m + np.log(np.sum(np.exp(scores - m), axis=0))
        log_a = log_pred + log_B[t]
        mt = _logsumexp_1d(log_a)
        log_a = log_a - mt
        filt_post[t] = np.exp(log_a)

    states = np.argmax(filt_post, axis=1).astype(np.int32)
    return states, filt_post


def _map_states_to_semantics(
    states: np.ndarray,
    log_ret: np.ndarray,
    rv: np.ndarray,
    means: np.ndarray,
    n_states: int = 4,
) -> dict[int, str]:
    """将隐状态 ID 确定性映射到 4 个金融语义标签（trend_up / trend_down / range / high_vol）。"""
    vol_scores: list[tuple[float, int]] = []
    active_vol_scores: list[tuple[float, int]] = []
    trend_scores: dict[int, float] = {}
    for k in range(n_states):
        idx = np.where(states == k)[0]
        if idx.size >= 2:
            v_score = float(np.mean(rv[idx])) + 0.35 * max(0.0, float(means[k, 1]))
            t_score = float(np.mean(log_ret[idx])) * 1e3 + 0.5 * float(means[k, 0])
            active_vol_scores.append((v_score, k))
        else:
            v_score = float(means[k, 1]) + float(means[k, 2])
            t_score = float(means[k, 0])
        vol_scores.append((v_score, k))
        trend_scores[k] = t_score

    # 1. 仅从真实激活状态（idx.size >= 2）中挑选波动最高者标定为 high_vol，杜绝空状态抢占
    candidates = active_vol_scores if active_vol_scores else vol_scores
    candidates.sort(key=lambda item: item[0], reverse=True)
    high_vol_k = candidates[0][1]
    remaining = [k for k in range(n_states) if k != high_vol_k]

    # 2. 剩余 3 个状态按趋势得分排序：最高 -> trend_up，最低 -> trend_down，中间 -> range
    remaining.sort(key=lambda k: trend_scores[k])
    mapping = {
        remaining[0]: "trend_down",
        remaining[1]: "range",
        remaining[2]: "trend_up",
        high_vol_k: "high_vol",
    }
    return mapping


def _smooth_micro_flips(labels: list[str], min_run: int = 3) -> list[str]:
    """消除仅持续 1~2 根 K 线的孤立毛刺翻转，使 K 线背景带清晰可读。"""
    n = len(labels)
    if n <= min_run * 2:
        return list(labels)
    out = list(labels)
    i = 0
    while i < n:
        j = i
        while j < n and out[j] == out[i]:
            j += 1
        run_len = j - i
        if run_len < min_run:
            left_lbl = out[i - 1] if i > 0 else None
            right_lbl = out[j] if j < n else None
            if left_lbl is not None and left_lbl == right_lbl:
                for p in range(i, j):
                    out[p] = left_lbl
            elif left_lbl is not None and i > 0 and run_len == 1:
                out[i] = left_lbl
        i = j
    return out


def fit_hmm_regimes(
    candles: Sequence[dict[str, Any]],
    *,
    interval: str = "15m",
    market: str = "crypto",
    n_iter: int = 24,
    smooth_min_run: int = 3,
    train_end: int | None = None,
    causal_only: bool = False,
) -> dict[str, Any]:
    """对输入 OHLCV K 线序列拟合 4-State Gaussian HMM 并返回完整体制诊断与区间带。

    当传入 train_end（例如 80/20 切分点）或 causal_only=True 时：
    - 前 24 根中性预热，此后每次可用历史翻倍才重估，绝不重写已经发出的标签；
    - 显式训练截止时按该边界重估一次，样本外冻结模型，仅做前向滤波。
    """
    canon_mkt = canonicalize_market(market)
    n = len(candles)
    if n < 24:
        labels = ["range"] * n
        return {
            "ok": False,
            "error": f"HMM 体制识别至少需要 24 根 K 线，当前仅 {n} 根",
            "count": n,
            "market": canon_mkt,
            "interval": str(interval or "15m").strip().lower(),
            "current_regime": "range",
            "current_prob": 1.0,
            "regimes": labels,
            "posteriors": [],
            "segments": [],
            "transition_matrix": {"labels": list(REGIME_LABELS), "matrix": []},
            "regime_stats": [],
            "regime_meta": REGIME_META,
            "causal_mode": bool(causal_only or train_end is not None),
        }

    if train_end is not None and not (24 <= int(train_end) < n):
        labels = ["range"] * n
        return {
            "ok": False,
            "error": (
                f"指定训练截止或 causal_only=True 要求 24 <= train_end < len(candles)"
                f"（当前 train_end={int(train_end)}, n={n}），禁止静默退化为全样本非因果 HMM"
            ),
            "count": n,
            "market": canon_mkt,
            "interval": str(interval or "15m").strip().lower(),
            "current_regime": "range",
            "current_prob": 1.0,
            "regimes": labels,
            "posteriors": [],
            "segments": [],
            "transition_matrix": {"labels": list(REGIME_LABELS), "matrix": []},
            "regime_stats": [],
            "regime_meta": REGIME_META,
            "causal_mode": False,
            "train_end_idx": int(train_end),
        }

    if causal_only and train_end is None and n <= 24:
        labels = ["range"] * n
        return {
            "ok": False,
            "error": f"causal_only=True 至少需要 25 根 K 线以切分严格样本内窗口，当前仅 {n} 根",
            "count": n,
            "market": canon_mkt,
            "interval": str(interval or "15m").strip().lower(),
            "current_regime": "range",
            "current_prob": 1.0,
            "regimes": labels,
            "posteriors": [],
            "segments": [],
            "transition_matrix": {"labels": list(REGIME_LABELS), "matrix": []},
            "regime_stats": [],
            "regime_meta": REGIME_META,
            "causal_mode": False,
            "train_end_idx": n,
        }

    use_causal = causal_only or train_end is not None
    warmup = 24 if use_causal else 0
    posteriors: list[dict[str, float]] = []
    if use_causal:
        # 无显式切点时也使用固定历史长度，追加行情不能移动过去的重估日。
        last_fit = int(train_end) if train_end is not None else n - 1
        cuts = [warmup]
        while 2 * cuts[-1] <= last_fit:
            cuts.append(2 * cuts[-1])
        if train_end is not None and cuts[-1] != last_fit:
            cuts.append(last_fit)
        fit_end = cuts[-1]
        labels = ["range"] * warmup
        posteriors = [dict.fromkeys(REGIME_LABELS, 0.25) for _ in range(warmup)]
        for start, stop in zip(cuts, cuts[1:] + [n]):
            # 标准化、初始波动率填充和状态含义也只能使用本段开始前的观测。
            obs, log_ret, rv = _build_hmm_observations(candles[:stop], fit_end=start)
            train_states, train_gamma, A, means, vars_, log_likelihood = _baum_welch_diag(
                obs[:start], n_states=4, n_iter=n_iter
            )
            sem_map = _map_states_to_semantics(train_states, log_ret[:start], rv[:start], means, n_states=4)
            inv_map = {lbl: k for k, lbl in sem_map.items()}
            pi_est = np.maximum(np.mean(train_gamma, axis=0), 1e-4)
            pi_est /= np.sum(pi_est)
            states, gamma = _forward_filter_causal(obs, A, means, vars_, pi=pi_est)
            labels.extend(sem_map[int(s)] for s in states[start:])
            posteriors.extend(
                {lbl: round(float(row[inv_map[lbl]]), 4) for lbl in REGIME_LABELS}
                for row in gamma[start:]
            )
    else:
        fit_end = n
        obs, log_ret, rv = _build_hmm_observations(candles)
        states, gamma, A, means, _vars, log_likelihood = _baum_welch_diag(obs, n_states=4, n_iter=n_iter)
        sem_map = _map_states_to_semantics(states, log_ret, rv, means, n_states=4)
        inv_map = {lbl: k for k, lbl in sem_map.items()}
        raw_labels = [sem_map[int(s)] for s in states]
        labels = _smooth_micro_flips(raw_labels, min_run=max(1, int(smooth_min_run)))
        posteriors = [{lbl: round(float(row[inv_map[lbl]]), 4) for lbl in REGIME_LABELS} for row in gamma]

    # 构造与 REGIME_LABELS 顺序对齐的 4x4 转移矩阵
    tm: list[list[float]] = []
    for row_lbl in REGIME_LABELS:
        rk = inv_map[row_lbl]
        tm.append([round(float(A[rk, inv_map[col_lbl]]), 4) for col_lbl in REGIME_LABELS])

    # 合并连续体制区间带（供前端 K 线直接叠绘背景）
    segments: list[dict[str, Any]] = []
    i = 0
    while i < n:
        j = i
        reg = labels[i]
        while j < n and labels[j] == reg and (i >= warmup or j < warmup):
            j += 1
        c_start = _safe_pos_price(candles[i].get("o"), _safe_pos_price(candles[i].get("c"), 0.0))
        c_end = _safe_pos_price(candles[j - 1].get("c"), c_start)
        seg_ret = ((c_end - c_start) / c_start * 100.0) if c_start > 0 else 0.0
        avg_prob = float(np.mean([posteriors[p][reg] for p in range(i, j)]))
        segments.append({
            "start_idx": i,
            "end_idx": j - 1,
            "start_ts": int(candles[i].get("t") or 0),
            "end_ts": int(candles[j - 1].get("t") or 0),
            "regime": reg,
            **({"warmup": i < warmup} if use_causal else {}),
            "bar_count": j - i,
            "avg_prob": round(avg_prob, 4),
            "return_pct": round(seg_ret, 3),
        })
        i = j

    # 各体制统计画像（严格按规范化市场口径年化）
    bpy = _bars_per_year(interval, market=canon_mkt)
    regime_stats: list[dict[str, Any]] = []
    for reg in REGIME_LABELS:
        idxs = [t for t, r in enumerate(labels) if r == reg]
        cnt = len(idxs)
        pct = (cnt / n * 100.0) if n > 0 else 0.0
        reg_segs = [s for s in segments if s["regime"] == reg]
        avg_dur = float(np.mean([s["bar_count"] for s in reg_segs])) if reg_segs else 0.0
        if cnt > 1:
            r_arr = log_ret[idxs]
            mean_bps = float(np.mean(r_arr) * 1e4)
            ann_ret_pct = float((math.exp(np.mean(r_arr) * bpy) - 1.0) * 100.0) if abs(np.mean(r_arr) * bpy) < 6 else float(np.mean(r_arr) * bpy * 100.0)
            ann_vol_pct = float(np.std(r_arr) * math.sqrt(bpy) * 100.0)
            win_rate = float(np.mean(r_arr > 0) * 100.0)
            avg_rv_bps = float(np.mean(rv[idxs]) * 1e4)
        else:
            mean_bps = 0.0
            ann_ret_pct = 0.0
            ann_vol_pct = 0.0
            win_rate = 0.0
            avg_rv_bps = 0.0
        regime_stats.append({
            "regime": reg,
            "label_cn": REGIME_META[reg]["label_cn"],
            "label_en": REGIME_META[reg]["label_en"],
            "color": REGIME_META[reg]["color"],
            "bar_count": cnt,
            "share_pct": round(pct, 2),
            "segment_count": len(reg_segs),
            "avg_duration_bars": round(avg_dur, 1),
            "mean_bar_ret_bps": round(mean_bps, 2),
            "ann_ret_pct": round(max(-99.9, min(999.0, ann_ret_pct)), 2),
            "ann_vol_pct": round(min(999.0, ann_vol_pct), 2),
            "avg_rv_bps": round(avg_rv_bps, 2),
            "bar_win_rate_pct": round(win_rate, 1),
        })

    cur_reg = labels[-1]
    cur_prob = float(posteriors[-1][cur_reg]) if posteriors else 0.0
    norm_iv = str(interval or "15m").strip().lower()
    candles_fp = compute_candles_fingerprint(candles)
    prov_hash = compute_regimes_fingerprint(
        labels,
        candles_fingerprint=candles_fp,
        market=canon_mkt,
        interval=norm_iv,
        train_end_idx=fit_end,
        causal_mode=use_causal,
    )
    return {
        "ok": True,
        "count": n,
        "market": canon_mkt,
        "interval": norm_iv,
        "bars_per_year": bpy,
        "causal_mode": use_causal,
        **({"warmup_bars": warmup} if use_causal else {}),
        "train_end_idx": fit_end,
        "candles_fingerprint": candles_fp,
        "provenance_hash": prov_hash,
        "log_likelihood": round(log_likelihood, 2),
        "current_regime": cur_reg,
        "current_regime_cn": REGIME_META[cur_reg]["label_cn"],
        "current_regime_en": REGIME_META[cur_reg]["label_en"],
        "current_prob": round(cur_prob, 4),
        "regimes": labels,
        "posteriors": posteriors,
        "segments": segments,
        "transition_matrix": {
            "labels": list(REGIME_LABELS),
            "matrix": tm,
        },
        "regime_stats": regime_stats,
        "regime_meta": REGIME_META,
    }


def _lag_one_correlation(values: np.ndarray) -> float:
    """任一侧为常量时相关性无定义，沿用原来的零修正。"""
    if values.size < 5 or np.ptp(values[:-1]) == 0 or np.ptp(values[1:]) == 0:
        return 0.0
    rho = float(np.corrcoef(values[:-1], values[1:])[0, 1])
    return rho if math.isfinite(rho) else 0.0


def decompose_strategy_by_regime(
    bar_returns: Sequence[float] | np.ndarray,
    regimes: Sequence[str],
    *,
    interval: str = "15m",
    market: str = "crypto",
    positions: Sequence[float] | np.ndarray | None = None,
    timestamps: Sequence[int] | np.ndarray | None = None,
) -> list[dict[str, Any]]:
    """按 4 种 HMM 市场体制独立拆账策略/因子的累计收益、夏普、最大回撤、胜率与活跃占比。

    年化口径（修复 P1-4 / Round-2 问题 4）：
    - 优先在提供有效 `timestamps` 且周期 <= 1d 时按真实交易日/自然日聚合日收益，再乘 `sqrt(ann_days)`；
    - 无时间戳时，仅当 `bpy / ann_days` 为精确大于 1 的整数（如 crypto 15m/1h/4h、tradfi 15m/30m）
      才按精确整数分块聚合；对 `tradfi 1h (6.5)`、`tradfi 4h (1.625)` 等非整数每交易日 bar 数以及日频/低频，
      直接按 bar 级 `sqrt(bpy)` 计算并施加 Lo(2002) 修正与短样本收缩，绝不用 `round(bars_per_day)` 伪造自然日。
    """
    rets = np.asarray(bar_returns, dtype=np.float64)
    n = min(rets.size, len(regimes))
    if n == 0:
        return []
    rets = np.nan_to_num(rets[:n], nan=0.0, posinf=0.0, neginf=0.0)
    pos = np.asarray(positions[:n], dtype=np.float64) if positions is not None else None
    ts_sec: np.ndarray | None = None
    if timestamps is not None and len(timestamps) >= n:
        ts_arr = np.asarray(timestamps[:n], dtype=np.int64)
        if ts_arr.size > 0 and int(np.max(ts_arr)) > 10_000_000_000:
            ts_arr = ts_arr // 1000
        if ts_arr.size > 0 and int(np.max(ts_arr)) > 86400:
            ts_sec = ts_arr

    canon_mkt = canonicalize_market(market)
    bpy = _bars_per_year(interval, market=canon_mkt)
    ann_days = annual_trading_days(canon_mkt)
    exact_bpd = bpy / max(ann_days, 1.0)
    is_exact_int_bpd = exact_bpd >= 1.0 and abs(exact_bpd - round(exact_bpd)) < 1e-6
    int_bpd = int(round(exact_bpd)) if is_exact_int_bpd else 0
    reported_bpd: int | float = int_bpd if is_exact_int_bpd else round(exact_bpd, 4)

    out: list[dict[str, Any]] = []
    for reg in REGIME_LABELS:
        mask = np.array([regimes[i] == reg for i in range(n)], dtype=bool)
        cnt = int(np.sum(mask))
        sub = rets[mask]
        if cnt == 0:
            out.append({
                "regime": reg,
                "label_cn": REGIME_META[reg]["label_cn"],
                "label_en": REGIME_META[reg]["label_en"],
                "color": REGIME_META[reg]["color"],
                "market": canon_mkt,
                "bars_per_day": reported_bpd,
                "annual_days": ann_days,
                "bars": 0,
                "active_bars": 0,
                "cum_return_pct": 0.0,
                "mean_bar_bps": 0.0,
                "sharpe": 0.0,
                "max_drawdown_pct": 0.0,
                "win_rate_pct": 0.0,
            })
            continue

        eq = np.cumprod(1.0 + np.clip(sub, -0.95, 5.0))
        cum_ret = float((eq[-1] - 1.0) * 100.0)
        peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
        dd = (eq / np.maximum(peak, 1e-12)) - 1.0
        max_dd = float(abs(np.min(dd)) * 100.0) if dd.size else 0.0

        mean_r = float(np.mean(sub))
        std_bar = float(np.std(sub, ddof=1)) if cnt > 1 else 0.0
        # 频率校正后的该体制年化等价 bar 数：bpy * (cnt / n)，避免稀疏体制被固定 sqrt(bpy) 虚增
        eff_bpy = bpy * (float(cnt) / float(n))
        total_sample_days = float(n) / max(exact_bpd, 1e-6)
        eff_days = (
            min(float(cnt), total_sample_days)
            if exact_bpd >= 1.0 - 1e-6
            else (float(cnt) / max(exact_bpd, 1e-6))
        )

        daily_r: np.ndarray | None = None
        if ts_sec is not None and exact_bpd >= 1.0 - 1e-6:
            sub_ts = ts_sec[mask]
            day_ids = sub_ts // 86400
            uniq_days, inv_idx = np.unique(day_ids, return_inverse=True)
            if uniq_days.size >= 3:
                clipped = np.clip(sub, -0.85, 3.0)
                d_list = np.empty(uniq_days.size, dtype=np.float64)
                for di in range(uniq_days.size):
                    d_list[di] = float(np.prod(1.0 + clipped[inv_idx == di]) - 1.0)
                daily_r = d_list
        elif is_exact_int_bpd and int_bpd > 1 and n >= int_bpd * 3:
            # 仅当 regime 掩码连续覆盖完整交易日（无跨日碎片拼接）时，才允许按整日块聚合成日收益
            total_full_days = n // int_bpd
            mask_blocks = mask[: total_full_days * int_bpd].reshape(total_full_days, int_bpd)
            full_day_flags = np.all(mask_blocks, axis=1)
            n_full_days = int(np.sum(full_day_flags))
            if n_full_days >= 3 and (bool(np.all(mask)) or (n_full_days * int_bpd == cnt)):
                ret_blocks = rets[: total_full_days * int_bpd].reshape(total_full_days, int_bpd)
                daily_r = np.prod(1.0 + np.clip(ret_blocks[full_day_flags], -0.85, 3.0), axis=1) - 1.0

        if daily_r is not None and daily_r.size >= 3:
            n_days = float(daily_r.size)
            d_sd = float(np.std(daily_r, ddof=1)) if daily_r.size > 1 else 0.0
            d_mu = float(np.mean(daily_r))
            if d_sd > 1e-12:
                rho1 = _lag_one_correlation(daily_r)
                lo_adj = math.sqrt(max(0.5, 1.0 + 2.0 * max(-0.25, min(0.65, rho1))))
                shrink = math.sqrt(min(1.0, n_days / 14.0))
                sharpe = float(((d_mu / d_sd) * math.sqrt(ann_days) / lo_adj) * shrink)
            else:
                sharpe = 0.0
        elif std_bar > 1e-12 and cnt >= 3 and eff_days >= 3.0:
            # 无时间戳稀疏体制 / 非整数 bars_per_day / 日频及低频：按实际出现频率 sqrt(bpy * cnt / n) 年化
            rho1 = _lag_one_correlation(sub)
            lo_adj = math.sqrt(max(0.5, 1.0 + 2.0 * max(-0.25, min(0.65, rho1))))
            shrink = math.sqrt(min(1.0, eff_days / 14.0))
            sharpe = float(((mean_r / std_bar) * math.sqrt(max(eff_bpy, 1e-6)) / lo_adj) * shrink)
        elif std_bar > 1e-12 and cnt >= 4:
            # 真正不足 3 天的超短片段：按频率校正后的 eff_bpy 施加小样本阻尼避免虚高
            shrink = math.sqrt(min(1.0, max(0.25, eff_days) / 14.0))
            sharpe = float(((mean_r / std_bar) * math.sqrt(max(eff_bpy, 1e-6))) * shrink * 0.5)
        else:
            sharpe = 0.0

        if pos is not None:
            sub_pos = pos[mask]
            active_mask = np.abs(sub_pos) > 1e-9
            active_bars = int(np.sum(active_mask))
            active_rets = sub[active_mask]
            win_rate = float(np.mean(active_rets > 0) * 100.0) if active_rets.size else 0.0
        else:
            nz = sub[np.abs(sub) > 1e-12]
            active_bars = int(nz.size)
            win_rate = float(np.mean(nz > 0) * 100.0) if nz.size else 0.0

        out.append({
            "regime": reg,
            "label_cn": REGIME_META[reg]["label_cn"],
            "label_en": REGIME_META[reg]["label_en"],
            "color": REGIME_META[reg]["color"],
            "market": canon_mkt,
            "bars_per_day": reported_bpd,
            "annual_days": ann_days,
            "bars": cnt,
            "active_bars": active_bars,
            "cum_return_pct": round(cum_ret, 3),
            "mean_bar_bps": round(mean_r * 1e4, 2),
            "sharpe": round(max(-8.0, min(8.0, sharpe)), 2),
            "max_drawdown_pct": round(max_dd, 2),
            "win_rate_pct": round(win_rate, 1),
        })
    return out
