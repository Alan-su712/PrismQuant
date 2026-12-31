"""PrismQuant 多机构融合组合回测引擎（AQR × Man AHL × Winton × Bridgewater × Two Sigma × López de Prado）。

核心设计铁律：
1. L2 纯研究层模块：仅依赖标准库、NumPy 与 `quant_system.research_os.*`，绝不 import 上层模块；
2. 全时序强因果（Strong Point-In-Time Causality）：
   - 面板严格 PIT 对齐：过滤 `c <= 0` 或非有限异常 K 线，按全池并集时间戳排序；未上市前保持 NaN 且绝不 `bfill`、绝不交易；
     已上市后的偶发缺口仅对 `close_ff` 做严格因果前向填充（`funding_rate` 与 `volume` 不前向伪造）；
   - 所有滚动收益、滚动波动率、HRP 协方差窗口 (`rets[t-60:t]`)、逐截面正交化、组合波动率目标、GP-2013 闭式平滑系数与
     Meta-Labeling 特征/训练均严格只使用 `<= t` 历史信息，篡改任意 `t >= cut` 的未来数据不会改变 `t < cut` 的任何权重或收益；
3. 真实执行与摩擦账本：
   - 严格 `t+1` 执行：时刻 `t` 构造的目标权重 `W[t]` 仅在 `[t, t+1]` 赚取 `ret[t+1]`；
   - 按逐期市值漂移后的真实权重变化 `sum(|w_t - w_drifted_{t-1}|)` 扣除双边/单边真实摩擦（TradFi 默认 1.5 bps、Crypto 默认 5.0 bps，
     乘以 `slippage_mult`）；Crypto 持仓额外计入方向敏感真实资金费率 `-w_{t-1} * funding_rate[t]`（按 bar 时长分摊）；
   - 破产即停防线：净值 `<= 0.05` 立刻清仓停机并标记 `bankrupt=True`；
4. 三重防过拟合审计内置：
   - 80/20 硬锁盲测拆分（IS / OOS / Full 完整绩效）；
   - Bailey & López de Prado (2014) 缩水夏普比率 DSR（纯 OOS 真实偏度/原始峰度与试验次数）；
   - Bailey, Borwein, López de Prado & Zhu (2017) CSCV / PBO 邻域过拟合概率（带 Purge + Embargo）；
   - 2× 摩擦压力测试（独立加倍滑点复跑主策略）。
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.research_os.availability import day_start, resolve_availability
from quant_system.research_os.cross_sectional import _can_trade_bar
from quant_system.research_os.gp_rebalancer import (
    compute_gp_trading_rate,
    derive_kappa_from_fee_bps,
)
from quant_system.research_os.hmm_regime import _bars_per_year, canonicalize_market
from quant_system.research_os.institutional_math import (
    causal_cross_sectional_orthogonalize,
    compute_cscv_pbo_and_cpcv,
    compute_hrp_weights,
    fit_predict_causal_meta_sizer,
)
from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio

SAFE_HAVEN_SYMBOLS: tuple[str, ...] = ("SHY", "IEF", "TLT", "GLD")
EXECUTION_FEE_MODES: tuple[str, ...] = ("taker", "maker_mixed")

INSTITUTIONAL_STRATEGY_PRESETS: tuple[str, ...] = (
    "aqr_man_hrp_vol_trend",
    "twosigma_ortho_multi_alpha",
    "lopez_meta_crypto_carry_trend",
    "bridgewater_antonacci_allweather",
)

_DEFAULT_FEE_BPS_TRADFI: float = 1.5
_DEFAULT_FEE_BPS_CRYPTO: float = 5.0
_MAKER_MIXED_FEE_BPS_TRADFI: float = 0.655  # 0.65 * 0.2 + 0.35 * 1.5
_MAKER_MIXED_FEE_BPS_CRYPTO: float = 3.05  # 0.65 * 2.0 + 0.35 * 5.0
_BANKRUPTCY_NAV_FLOOR: float = 0.05
_HRP_WINDOW_BARS: int = 60
_VOL_TARGET_WINDOW_BARS: int = 20
_SAFE_HAVEN_MOM_WINDOW_BARS: int = 60
_SAFE_HAVEN_VOL_WINDOW_BARS: int = 20
_SAFE_HAVEN_VOL_FLOOR: float = 1e-4
_MIN_ALIGNED_BARS: int = 60
_OI_CROWDING_WINDOW_BARS: int = 48
_OI_CROWDING_MIN_COVERAGE: float = 0.30
_MACRO_HY_WINDOW_BARS: int = 252
_MACRO_HY_MIN_PERIODS: int = 60
_MACRO_CURVE_INVERSION_THRESHOLD: float = -0.25
_MACRO_HY_OAS_FLOOR: float = 4.5
_MACRO_STRESS_RISK_CAP_RATIO: float = 0.60

_INTERVAL_SECONDS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "2h": 7200,
    "4h": 14400,
    "8h": 28800,
    "1d": 86400,
    "1w": 604800,
    "1mo": 2592000,
}


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        v = float(val)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def _bar_seconds(interval: str) -> int:
    iv = str(interval or "1d").strip().lower()
    return int(_INTERVAL_SECONDS.get(iv, 86400))


def _is_daily_or_slower(interval: str) -> bool:
    return _bar_seconds(interval) >= 86400


def _canonical_base_symbol(sym: str) -> str:
    raw = str(sym or "").strip().upper()
    if ":" in raw:
        raw = raw.rsplit(":", 1)[-1]
    if "." in raw:
        raw = raw.split(".", 1)[0]
    return raw


def resolve_execution_fee_bps(
    market: str,
    execution_fee_mode: str = "taker",
) -> float:
    """按市场域与执行摩擦口径解析单边有效费率（bps）。

    - ``"taker"``：TradFi ``1.5`` bps / Crypto ``5.0`` bps（保守市价吃单）；
    - ``"maker_mixed"``：65% Maker + 35% Taker 混合限价口径：
      TradFi ``0.655`` bps (`0.65*0.2 + 0.35*1.5`) / Crypto ``3.05`` bps (`0.65*2.0 + 0.35*5.0`)。
    """
    if not isinstance(execution_fee_mode, str):
        raise ValueError(
            f"未知执行摩擦模式: {execution_fee_mode!r}，仅允许 {EXECUTION_FEE_MODES}"
        )
    mode = execution_fee_mode.strip().lower()
    if mode not in EXECUTION_FEE_MODES:
        raise ValueError(
            f"未知执行摩擦模式: {execution_fee_mode!r}，仅允许 {EXECUTION_FEE_MODES}"
        )
    db_market = canonicalize_market(market)
    if mode == "taker":
        return _DEFAULT_FEE_BPS_TRADFI if db_market == "tradfi" else _DEFAULT_FEE_BPS_CRYPTO
    return _MAKER_MIXED_FEE_BPS_TRADFI if db_market == "tradfi" else _MAKER_MIXED_FEE_BPS_CRYPTO


def _align_institutional_panel(
    panel: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    """将多标的原始 K 线面板按严格 PIT 因果规则对齐为 `(T, N)` 张量。

    铁律：
    - 过滤非法/停牌/零价 K 线（`c <= 0` 或非有限值不参与交易）；
    - 按所有记录的时间戳升序对齐，全池缺价也保留该时点；
    - 未上市前 `close_ff` 严格保持 `NaN`（绝不做 `bfill`、绝不交易）；
    - 已上市后的偶发缺口对 `close_ff`（与 `oi_usd`）做严格因果前向填充；`volume` 与 `funding_rate` 缺口保持 `0.0`。
    """
    if not isinstance(panel, Mapping) or not panel:
        return {"ok": False, "error": "输入面板为空"}

    sym_maps: dict[str, dict[int, Mapping[str, Any]]] = {}
    all_ts_set: set[int] = set()

    for raw_sym in sorted(panel.keys()):
        bars = panel.get(raw_sym)
        if not bars:
            continue
        s_map: dict[int, Mapping[str, Any]] = {}
        for bar in bars:
            if not isinstance(bar, Mapping):
                continue
            raw_t = bar.get("t") if "t" in bar else bar.get("ts")
            if raw_t is None:
                continue
            try:
                t_int = int(float(raw_t))
            except (TypeError, ValueError, OverflowError):
                continue
            all_ts_set.add(t_int)
            raw_c = bar.get("c") if "c" in bar else bar.get("close")
            c_val = _safe_float(raw_c, math.nan)
            if not math.isfinite(c_val) or c_val <= 0.0:
                s_map.pop(t_int, None)
                continue
            s_map[t_int] = bar
        if s_map:
            sym_maps[str(raw_sym)] = s_map

    symbols = sorted(sym_maps.keys())
    if len(symbols) < 2:
        return {
            "ok": False,
            "error": f"组合回测至少需要 2 个含合法正价 K 线的标的，当前仅 {len(symbols)} 个",
        }

    common_ts = sorted(all_ts_set)
    t_len = len(common_ts)
    n_syms = len(symbols)
    if t_len < _MIN_ALIGNED_BARS:
        return {
            "ok": False,
            "error": f"对齐后时间步仅 {t_len} 根，至少需要 {_MIN_ALIGNED_BARS} 根以支持因果热身与盲测",
        }

    ts_to_idx = {ts_val: idx for idx, ts_val in enumerate(common_ts)}

    close_raw = np.full((t_len, n_syms), np.nan, dtype=np.float64)
    close_ff = np.full((t_len, n_syms), np.nan, dtype=np.float64)
    observed_mask = np.zeros((t_len, n_syms), dtype=bool)
    oi_observed_mask = np.zeros_like(observed_mask)
    listed_mask = np.zeros((t_len, n_syms), dtype=bool)
    volume = np.zeros((t_len, n_syms), dtype=np.float64)
    funding_rate = np.zeros((t_len, n_syms), dtype=np.float64)
    oi_usd = np.zeros((t_len, n_syms), dtype=np.float64)

    for j, sym in enumerate(symbols):
        s_map = sym_maps[sym]
        for t_int, bar in s_map.items():
            # 保留时间轴，停牌和显式无量按缺口处理，复牌时再结算跨缺口价差。
            if not _can_trade_bar(bar):
                continue
            i = ts_to_idx[t_int]
            raw_c = bar.get("c") if "c" in bar else bar.get("close")
            c_val = float(raw_c)
            close_raw[i, j] = c_val
            observed_mask[i, j] = True

            raw_v = bar.get("v") if "v" in bar else bar.get("volume")
            v_val = _safe_float(raw_v, 0.0)
            volume[i, j] = max(0.0, v_val)

            raw_fr = bar.get("funding_rate") if "funding_rate" in bar else bar.get("fr")
            fr_val = _safe_float(raw_fr, 0.0)
            funding_rate[i, j] = max(-0.20, min(0.20, fr_val))

            raw_oi_usd = _safe_float(bar.get("oi_usd"), 0.0)
            if raw_oi_usd <= 0.0:
                raw_oi = _safe_float(bar.get("oi"), 0.0)
                if raw_oi > 0.0:
                    raw_oi_usd = raw_oi * c_val
            oi_usd[i, j] = max(0.0, raw_oi_usd)

        # 填充值不构成持仓量观测，不能提高覆盖率或用作拥挤度差分端点。
        oi_observed_mask[:, j] = np.isfinite(oi_usd[:, j]) & (oi_usd[:, j] > 0.0)
        # 上市后偶发缺口严格因果前向填充；未上市前保持 NaN / False
        last_c = math.nan
        last_oi = 0.0
        for i in range(t_len):
            if observed_mask[i, j]:
                last_c = float(close_raw[i, j])
                close_ff[i, j] = last_c
                listed_mask[i, j] = True
                if oi_usd[i, j] > 0.0:
                    last_oi = float(oi_usd[i, j])
                elif last_oi > 0.0:
                    oi_usd[i, j] = last_oi
            elif math.isfinite(last_c):
                close_ff[i, j] = last_c
                listed_mask[i, j] = True
                if last_oi > 0.0:
                    oi_usd[i, j] = last_oi

    # 逐期简单收益率与对数收益率（未上市前保持 NaN，偶发缺口因 close_ff 相等自然为 0.0）
    ret_1 = np.full((t_len, n_syms), np.nan, dtype=np.float64)
    log_ret_1 = np.full((t_len, n_syms), np.nan, dtype=np.float64)
    valid_step = listed_mask[1:] & listed_mask[:-1]
    prev_c = np.where(valid_step, close_ff[:-1], 1.0)
    curr_c = np.where(valid_step, close_ff[1:], 1.0)
    simple_r = np.clip((curr_c - prev_c) / prev_c, -0.9999, 10.0)
    log_r = np.log(np.maximum(curr_c / prev_c, 1e-6))
    ret_1[1:] = np.where(valid_step, simple_r, np.nan)
    log_ret_1[1:] = np.where(valid_step, log_r, np.nan)

    bar_age = np.cumsum(listed_mask.astype(np.int32), axis=0)

    ts_arr = np.asarray(common_ts, dtype=np.int64)
    return {
        "ok": True,
        "ts": ts_arr,
        "timestamps": ts_arr,
        "symbols": symbols,
        "T": t_len,
        "N": n_syms,
        "close_raw": close_raw,
        "close_ff": close_ff,
        "observed_mask": observed_mask,
        "oi_observed_mask": oi_observed_mask,
        "listed_mask": listed_mask,
        "bar_age": bar_age,
        "volume": volume,
        "funding_rate": funding_rate,
        "oi_usd": oi_usd,
        "ret_1": ret_1,
        "log_ret_1": log_ret_1,
    }


def _rolling_mean_causal(
    mat: np.ndarray,
    window: int,
    *,
    min_periods: int = 1,
    valid_mask: np.ndarray | None = None,
) -> np.ndarray:
    """严格因果 2D 滚动均值（O(T*N)，单向 cumsum 零未来函数）。"""
    t_len, n_cols = mat.shape
    w = max(1, int(window))
    mp = max(1, min(w, int(min_periods)))
    fin = np.isfinite(mat) if valid_mask is None else (np.isfinite(mat) & valid_mask)
    vals = np.where(fin, mat, 0.0)
    cs_v = np.cumsum(vals, axis=0, dtype=np.float64)
    cs_c = np.cumsum(fin.astype(np.int64), axis=0)

    win_sum = cs_v.copy()
    win_cnt = cs_c.copy()
    if w < t_len:
        win_sum[w:] -= cs_v[:-w]
        win_cnt[w:] -= cs_c[:-w]

    ok = fin & (win_cnt >= mp)
    denom = np.where(ok, win_cnt.astype(np.float64), 1.0)
    return np.where(ok, win_sum / denom, np.nan)


def _rolling_std_causal(
    mat: np.ndarray,
    window: int,
    *,
    min_periods: int = 5,
    valid_mask: np.ndarray | None = None,
) -> np.ndarray:
    """严格因果 2D 滚动标准差（ddof=0，适用于小量级收益率/特征矩阵，O(T*N) 零未来函数）。"""
    t_len, n_cols = mat.shape
    w = max(2, int(window))
    mp = max(2, min(w, int(min_periods)))
    fin = np.isfinite(mat) if valid_mask is None else (np.isfinite(mat) & valid_mask)
    vals = np.where(fin, mat, 0.0)
    cs_1 = np.cumsum(vals, axis=0, dtype=np.float64)
    cs_2 = np.cumsum(vals * vals, axis=0, dtype=np.float64)
    cs_c = np.cumsum(fin.astype(np.int64), axis=0)

    sum_1 = cs_1.copy()
    sum_2 = cs_2.copy()
    cnt = cs_c.copy()
    if w < t_len:
        sum_1[w:] -= cs_1[:-w]
        sum_2[w:] -= cs_2[:-w]
        cnt[w:] -= cs_c[:-w]

    ok = fin & (cnt >= mp)
    denom = np.where(ok, cnt.astype(np.float64), 1.0)
    mean_1 = sum_1 / denom
    var = np.maximum(0.0, (sum_2 / denom) - (mean_1 * mean_1))
    return np.where(ok, np.sqrt(var), np.nan)


def _rolling_cum_log_ret(
    close_ff: np.ndarray,
    listed_mask: np.ndarray,
    lookback: int,
) -> np.ndarray:
    """严格因果 k 期对数收益：log(close_ff[t] / close_ff[t-k])，上市未满 k 期保持 NaN。"""
    t_len, n_cols = close_ff.shape
    k = max(1, int(lookback))
    out = np.full((t_len, n_cols), np.nan, dtype=np.float64)
    if k >= t_len:
        return out
    valid = listed_mask[k:] & listed_mask[:-k] & (close_ff[k:] > 0.0) & (close_ff[:-k] > 0.0)
    c_now = np.where(valid, close_ff[k:], 1.0)
    c_old = np.where(valid, close_ff[:-k], 1.0)
    out[k:] = np.where(valid, np.log(c_now / c_old), np.nan)
    return out


def _man_ahl_bell_response(z: np.ndarray, *, scale: float = 0.89) -> np.ndarray:
    """Man AHL (Baz et al., 2015) 钟形防过热响应函数：u(z) = z * exp(-z^2 / 4) / 0.89。"""
    fin = np.isfinite(z)
    z_safe = np.where(fin, np.clip(z, -6.0, 6.0), 0.0)
    u = (z_safe * np.exp(-0.25 * (z_safe * z_safe))) / max(1e-6, float(scale))
    return np.where(fin, u, np.nan)


def _cs_zscore_matrix(mat: np.ndarray, *, clip_val: float = 3.5) -> np.ndarray:
    """严格逐截面零均值单位方差标准化（绝不跨时间步借用信息）。"""
    t_len, n_cols = mat.shape
    out = np.full((t_len, n_cols), np.nan, dtype=np.float64)
    for t in range(t_len):
        row = mat[t]
        fin = np.isfinite(row)
        cnt = int(np.sum(fin))
        if cnt < 2:
            if cnt == 1:
                out[t, fin] = 0.0
            continue
        vals = row[fin]
        mu = float(np.mean(vals))
        sd = float(np.std(vals, ddof=0))
        if sd > max(1e-10, abs(mu) * 1e-7):
            out[t, fin] = np.clip((vals - mu) / sd, -clip_val, clip_val)
        else:
            out[t, fin] = 0.0
    return out


def _compute_multi_speed_trend(
    close_ff: np.ndarray,
    log_ret_1: np.ndarray,
    listed_mask: np.ndarray,
    horizons: tuple[int, ...],
) -> np.ndarray:
    """多速波动率归一化趋势集成（Man AHL 钟形响应等权平均，严格因果）。"""
    t_len, n_cols = close_ff.shape
    acc = np.zeros((t_len, n_cols), dtype=np.float64)
    cnt = np.zeros((t_len, n_cols), dtype=np.int32)
    eps = 1e-6

    for k in horizons:
        r_k = _rolling_cum_log_ret(close_ff, listed_mask, k)
        sd_1 = _rolling_std_causal(
            log_ret_1,
            k,
            min_periods=max(5, min(k, k // 2)),
            valid_mask=listed_mask,
        )
        sigma_k = sd_1 * math.sqrt(float(k))
        valid = np.isfinite(r_k) & np.isfinite(sigma_k)
        z_k = np.where(valid, r_k / (np.where(valid, sigma_k, 1.0) + eps), np.nan)
        u_k = _man_ahl_bell_response(z_k, scale=0.89)
        fin_u = np.isfinite(u_k)
        acc += np.where(fin_u, u_k, 0.0)
        cnt += fin_u.astype(np.int32)

    return np.where(cnt > 0, acc / np.maximum(cnt, 1), np.nan)


def _compute_hrp_schedule(
    ret_1: np.ndarray,
    listed_mask: np.ndarray,
    observed_mask: np.ndarray,
    *,
    rebalance_bars: int,
    use_hrp: bool,
    window: int = _HRP_WINDOW_BARS,
    asset_mask: np.ndarray | None = None,
) -> tuple[np.ndarray, float]:
    """在调仓日每 `rebalance_bars` 步用严格历史窗口 `rets[t-window:t]` 预计算 HRP 风险预算权重。

    返回:
        hrp_weights: `(T, N)` 矩阵（非调仓日沿用最近调仓日权重，未上市置 0）
        avg_effective_n: 调仓日有效持仓分散度均值（`1 / sum(w^2)`）
    """
    t_len, n_cols = ret_1.shape
    rebal = max(1, int(rebalance_bars))
    w_len = max(15, int(window))
    col_mask = (
        np.ones(n_cols, dtype=bool)
        if asset_mask is None
        else np.asarray(asset_mask, dtype=bool)
    )

    hrp_sched = np.zeros((t_len, n_cols), dtype=np.float64)
    hrp_eff_ns: list[float] = []
    fallback_eff_ns: list[float] = []
    last_w = np.zeros(n_cols, dtype=np.float64)

    for t in range(t_len):
        is_rebal = (t % rebal == 0)
        if is_rebal:
            active_mask = listed_mask[t] & observed_mask[t] & col_mask
            active_idx = np.flatnonzero(active_mask)
            w_t = np.zeros(n_cols, dtype=np.float64)

            if active_idx.size == 1:
                w_t[active_idx[0]] = 1.0
                fallback_eff_ns.append(1.0)
            elif active_idx.size >= 2:
                if use_hrp and t >= w_len:
                    # 严格只取历史窗口 rets[t-window:t]（不含 t 本身与任何未来期）
                    win_raw = ret_1[t - w_len : t][:, active_idx]
                    valid_counts = np.sum(np.isfinite(win_raw), axis=0)
                    hrp_ok_local = valid_counts >= min(15, w_len // 3)
                    if int(np.sum(hrp_ok_local)) >= 2:
                        sub_idx = active_idx[hrp_ok_local]
                        sub_win = np.nan_to_num(
                            ret_1[t - w_len : t][:, sub_idx],
                            nan=0.0,
                            posinf=0.0,
                            neginf=0.0,
                        )
                        hrp_res = compute_hrp_weights(
                            sub_win,
                            linkage_method="ward",
                            min_weight=0.0,
                            max_weight=0.35,
                        )
                        w_sub = np.asarray(hrp_res["weights"], dtype=np.float64)
                        w_sub = np.nan_to_num(w_sub, nan=0.0, posinf=0.0, neginf=0.0)
                        w_sub = np.maximum(0.0, w_sub)
                        s_sub = float(np.sum(w_sub))
                        if s_sub > 1e-12:
                            w_sub /= s_sub
                            w_t[sub_idx] = w_sub
                            hrp_eff_ns.append(float(hrp_res.get("effective_n", 1.0 / float(np.sum(w_sub * w_sub)))))
                        else:
                            w_t[active_idx] = 1.0 / float(active_idx.size)
                            fallback_eff_ns.append(float(active_idx.size))
                    else:
                        w_t[active_idx] = 1.0 / float(active_idx.size)
                        fallback_eff_ns.append(float(active_idx.size))
                else:
                    w_t[active_idx] = 1.0 / float(active_idx.size)
                    fallback_eff_ns.append(float(active_idx.size))

            last_w = w_t
            hrp_sched[t] = w_t
        else:
            # 非调仓日沿用最近一次 HRP 底座，对未上市位置严格置 0
            hrp_sched[t] = np.where(listed_mask[t] & col_mask, last_w, 0.0)

    eff_ns = hrp_eff_ns if hrp_eff_ns else fallback_eff_ns
    avg_eff_n = float(np.mean(eff_ns)) if eff_ns else 0.0
    return hrp_sched, avg_eff_n


def _compute_meta_regime_features(
    ret_1: np.ndarray,
    listed_mask: np.ndarray,
    primary_score: np.ndarray,
) -> np.ndarray:
    """构造 3 个严格因果市场状态特征 `(T, 3)` 供 López de Prado Meta-Labeling 使用：
    0: `market_rv_pct_rank` —— 等权市场 20 期已实现波动率在严格历史过去 120 期内的滚动百分位排名
    1: `cross_asset_abs_corr` —— 过去 20 期活跃资产收益相关矩阵的平均非对角绝对相关性
    2: `signal_dispersion_z` —— 当期截面一阶信号离散度相对其过去 60 期严格历史滚动均值/标准差的 Z 分
    """
    t_len, n_cols = ret_1.shape
    ret_clean = np.nan_to_num(ret_1, nan=0.0, posinf=0.0, neginf=0.0)

    # 1) 市场等权日/小时收益 -> 20 期已实现波动率 -> 过去 120 期滚动因果百分位排名
    fin_r = np.isfinite(ret_1) & listed_mask
    r_cnt = np.sum(fin_r, axis=1)
    mkt_ret = np.where(r_cnt > 0, np.sum(np.where(fin_r, ret_1, 0.0), axis=1) / np.maximum(r_cnt, 1), 0.0)
    mkt_rv_2d = _rolling_std_causal(mkt_ret[:, None], 20, min_periods=5)
    mkt_rv = np.nan_to_num(mkt_rv_2d[:, 0], nan=0.0)

    rv_pct_rank = np.full(t_len, 0.5, dtype=np.float64)
    rank_win = 120
    for t in range(5, t_len):
        lo = max(0, t - rank_win + 1)
        hist = mkt_rv[lo : t + 1]
        cur = mkt_rv[t]
        rv_pct_rank[t] = float(np.mean(hist <= cur))

    # 2) 过去 20 期活跃资产收益率相关系数矩阵非对角平均绝对相关性（严格因果 [t-19, t]）
    cross_corr = np.full(t_len, 0.0, dtype=np.float64)
    corr_win = 20
    for t in range(corr_win - 1, t_len):
        seg = ret_clean[t - corr_win + 1 : t + 1]
        active_col = np.all(listed_mask[t - corr_win + 1 : t + 1], axis=0)
        if int(np.sum(active_col)) < 2:
            active_col = listed_mask[t]
        idx = np.flatnonzero(active_col)
        if idx.size < 2:
            continue
        sub = seg[:, idx]
        sub_c = sub - np.mean(sub, axis=0, keepdims=True)
        norms = np.linalg.norm(sub_c, axis=0)
        valid_c = norms > 1e-10
        k = int(np.sum(valid_c))
        if k < 2:
            continue
        z_mat = sub_c[:, valid_c] / norms[valid_c]
        c_mat = np.clip(z_mat.T @ z_mat, -1.0, 1.0)
        off_diag_abs = (float(np.sum(np.abs(c_mat))) - float(k)) / float(k * (k - 1))
        cross_corr[t] = max(0.0, min(1.0, off_diag_abs))

    # 3) 当期截面一阶信号离散度及其 60 期严格因果 Z-Score
    sig_disp = np.zeros(t_len, dtype=np.float64)
    for t in range(t_len):
        row = primary_score[t]
        fin = np.isfinite(row) & listed_mask[t]
        if int(np.sum(fin)) >= 2:
            sig_disp[t] = float(np.std(row[fin], ddof=0))

    disp_mu = _rolling_mean_causal(sig_disp[:, None], 60, min_periods=10)[:, 0]
    disp_sd = _rolling_std_causal(sig_disp[:, None], 60, min_periods=10)[:, 0]
    disp_z = np.where(
        np.isfinite(disp_mu) & np.isfinite(disp_sd) & (disp_sd > 1e-9),
        np.clip((sig_disp - np.nan_to_num(disp_mu, nan=0.0)) / np.where(np.isfinite(disp_sd) & (disp_sd > 1e-9), disp_sd, 1.0), -4.0, 4.0),
        0.0,
    )

    feats = np.column_stack([rv_pct_rank, cross_corr, disp_z]).astype(np.float64)
    return np.nan_to_num(feats, nan=0.0, posinf=0.0, neginf=0.0)


def _compute_causal_oi_crowding_feature(
    oi_usd: np.ndarray,
    listed_mask: np.ndarray,
    primary_score: np.ndarray,
    *,
    window_bars: int = _OI_CROWDING_WINDOW_BARS,
) -> np.ndarray:
    """构造严格因果 48 期对数 OI 变化截面 Z-Score 组合拥挤度特征 `(T,)`（仅使用 `<= t` 数据，0 新增超参）。"""
    t_len, n_cols = oi_usd.shape
    oi_pos = listed_mask & np.isfinite(oi_usd) & (oi_usd > 0.0)
    log_oi = np.where(oi_pos, np.log(np.where(oi_pos, oi_usd, 1.0)), np.nan)
    oi_chg = np.full((t_len, n_cols), np.nan, dtype=np.float64)
    w = max(1, int(window_bars))
    if t_len > w:
        valid_pair = oi_pos[w:] & oi_pos[:-w]
        oi_chg[w:] = np.where(valid_pair, log_oi[w:] - log_oi[:-w], np.nan)
    oi_cs_z = _cs_zscore_matrix(oi_chg)

    oi_crowding_z = np.zeros(t_len, dtype=np.float64)
    for t in range(t_len):
        z_row = oi_cs_z[t]
        s_row = primary_score[t]
        both = listed_mask[t] & np.isfinite(z_row) & np.isfinite(s_row)
        if int(np.sum(both)) >= 2:
            s_v = s_row[both]
            z_v = z_row[both]
            denom = float(np.sum(np.abs(s_v)))
            if denom > 1e-12:
                oi_crowding_z[t] = float(np.clip(float(np.dot(s_v, z_v)) / denom, -4.0, 4.0))
    return np.nan_to_num(oi_crowding_z, nan=0.0, posinf=0.0, neginf=0.0)


def _parse_macro_pit_points(
    records: Sequence[Mapping[str, Any]] | None,
) -> list[tuple[int, float]]:
    """解析宏观 PIT 观测序列为按 `available_ts` 升序排列的 `(available_ts, value)` 列表（防同日盘中前视）。"""
    if not records or isinstance(records, (str, bytes)):
        return []
    vintages = {}
    for rec in records:
        if not isinstance(rec, Mapping):
            continue
        val = _safe_float(rec.get("value"), math.nan)
        if not math.isfinite(val):
            continue
        times = resolve_availability(rec, rec.get("obs_date"))
        if times is None:
            continue
        observed = day_start(str(rec["obs_date"]).strip()) if rec.get("obs_date") else times[0]
        key = (times[0], observed)
        if key in vintages and vintages[key] != val:
            raise ValueError("同一时刻存在冲突的宏观修订值")
        vintages[key] = float(val)
    # 仅允许最新观测的修订刷新当前水平，旧观测的迟到修订不改变当前值。
    by_ts: dict[int, float] = {}
    latest = -1
    for (available, observed), value in sorted(vintages.items()):
        if observed >= latest:
            by_ts[available] = value
            latest = observed
    return list(by_ts.items())


def _forward_align_macro_pit_series(
    bar_timestamps: np.ndarray,
    points: Sequence[tuple[int, float]],
) -> np.ndarray:
    """按严格因果 `available_ts <= bar_ts` 前向对齐宏观观测序列至面板时间轴 `(T,)`。"""
    t_len = int(bar_timestamps.shape[0])
    out = np.full(t_len, np.nan, dtype=np.float64)
    if not points or t_len == 0:
        return out
    ptr = 0
    n_pts = len(points)
    last_val = math.nan
    for i in range(t_len):
        bar_ts = int(bar_timestamps[i])
        while ptr < n_pts and points[ptr][0] <= bar_ts:
            last_val = float(points[ptr][1])
            ptr += 1
        out[i] = last_val
    return out


def _compute_macro_pit_stress_schedule(
    bar_timestamps: np.ndarray,
    macro_pit_series: Mapping[str, Sequence[Mapping[str, Any]]] | None,
) -> dict[str, Any]:
    """计算严格因果 PIT 宏观风险平价压力掩码（仅使用 `available_ts <= bar_ts` 与历史滚动窗口）。

    触发条件（0 新增可调超参）：
    - 收益率曲线深度倒挂：`DGS10 - DGS2 < -0.25`（百分点）；或
    - 高收益债信用利差压力：`BAMLH0A0HYM2` 突破其过去 252 期（`min_periods=60`）严格因果 90 分位且 `> 4.5%`。
    """
    t_len = int(bar_timestamps.shape[0])
    if not isinstance(macro_pit_series, Mapping) or not macro_pit_series or t_len == 0:
        return {
            "macro_pit_active": False,
            "macro_stress_mask": None,
            "macro_stress_bar_ratio": 0.0,
        }

    norm_map: dict[str, Sequence[Mapping[str, Any]]] = {
        str(k).strip().upper(): v
        for k, v in macro_pit_series.items()
        if isinstance(v, Sequence) and not isinstance(v, (str, bytes))
    }

    dgs2_pts = _parse_macro_pit_points(norm_map.get("DGS2"))
    dgs10_pts = _parse_macro_pit_points(norm_map.get("DGS10"))
    hy_pts = _parse_macro_pit_points(norm_map.get("BAMLH0A0HYM2"))

    dgs2 = _forward_align_macro_pit_series(bar_timestamps, dgs2_pts)
    dgs10 = _forward_align_macro_pit_series(bar_timestamps, dgs10_pts)
    hy = _forward_align_macro_pit_series(bar_timestamps, hy_pts)

    curve_valid = np.isfinite(dgs2) & np.isfinite(dgs10)
    hy_valid = np.isfinite(hy)
    has_any_valid = bool(np.any(curve_valid) or np.any(hy_valid))
    if not has_any_valid:
        return {
            "macro_pit_active": False,
            "macro_stress_mask": None,
            "macro_stress_bar_ratio": 0.0,
        }

    stress_mask = np.zeros(t_len, dtype=bool)
    # 1) 2Y-10Y 利差深度倒挂 (< -0.25%)
    curve_stress = curve_valid & ((dgs10 - dgs2) < _MACRO_CURVE_INVERSION_THRESHOLD)
    stress_mask |= curve_stress

    # 2) HY OAS 突破严格因果 252 期（min_periods=60）90 分位且 > 4.5%
    if np.any(hy_valid):
        for t in range(t_len):
            hy_t = float(hy[t])
            if not math.isfinite(hy_t) or hy_t <= _MACRO_HY_OAS_FLOOR:
                continue
            lo = max(0, t - _MACRO_HY_WINDOW_BARS + 1)
            hist_slice = hy[lo : t + 1]
            fin_hist = hist_slice[np.isfinite(hist_slice)]
            if fin_hist.size >= _MACRO_HY_MIN_PERIODS:
                q90 = float(np.quantile(fin_hist, 0.90))
                if hy_t >= q90:
                    stress_mask[t] = True

    return {
        "macro_pit_active": True,
        "macro_stress_mask": stress_mask,
        "macro_stress_bar_ratio": round(float(np.mean(stress_mask)), 4),
    }


def _prepare_preset_signals(
    aligned: Mapping[str, Any],
    *,
    strategy_preset: str,
    db_market: str,
    interval: str,
    macro_pit_series: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    use_oi_crowding: bool = False,
) -> dict[str, Any]:
    """预计算指定策略预设的全部严格因果因子/信号矩阵（可在 PBO 邻域间零开销复用）。"""
    close_ff: np.ndarray = aligned["close_ff"]
    log_ret_1: np.ndarray = aligned["log_ret_1"]
    ret_1: np.ndarray = aligned["ret_1"]
    listed_mask: np.ndarray = aligned["listed_mask"]
    funding_rate: np.ndarray = aligned["funding_rate"]
    oi_usd: np.ndarray = aligned["oi_usd"]
    t_len, n_cols = close_ff.shape

    oi_observed = aligned["oi_observed_mask"]
    listed_count = np.cumsum(np.sum(listed_mask, axis=1))
    oi_coverage = np.cumsum(np.sum(oi_observed, axis=1)) / np.maximum(listed_count, 1)
    oi_coverage_pct = round(float(oi_coverage[-1]) * 100.0, 2)

    if strategy_preset == "aqr_man_hrp_vol_trend":
        horizons = (20, 60, 120, 252) if _is_daily_or_slower(interval) else (24, 72, 168, 336)
        u_avg = _compute_multi_speed_trend(close_ff, log_ret_1, listed_mask, horizons)
        # 纯多头门控：仅取正向趋势（趋势为负归零退守现金/防御资产，绝不裸空）
        trend_pos = np.where(np.isfinite(u_avg), np.maximum(0.0, u_avg), 0.0)
        return {
            "mode": "long_only_trend",
            "long_only": True,
            "primary_score": trend_pos,
            "ortho_corr_before": None,
            "ortho_corr_after": None,
            "meta_features": None,
            "allweather_ctx": None,
            "oi_coverage_pct": oi_coverage_pct,
            "oi_crowding_enabled": False,
            "macro_pit_active": False,
            "macro_stress_bar_ratio": 0.0,
        }

    if strategy_preset == "bridgewater_antonacci_allweather":
        horizons = (20, 60, 120, 252) if _is_daily_or_slower(interval) else (24, 72, 168, 336)
        u_avg = _compute_multi_speed_trend(close_ff, log_ret_1, listed_mask, horizons)
        trend_pos = np.where(np.isfinite(u_avg), np.maximum(0.0, u_avg), 0.0)

        symbols = aligned["symbols"]
        safe_col_mask = np.asarray(
            [_canonical_base_symbol(sym) in SAFE_HAVEN_SYMBOLS for sym in symbols],
            dtype=bool,
        )
        shy_col_mask = np.asarray(
            [_canonical_base_symbol(sym) == "SHY" for sym in symbols],
            dtype=bool,
        )
        risk_col_mask = ~safe_col_mask

        # 严格因果 60 期绝对动量与 20 期历史波动率（仅使用 <= t 数据，PBO 邻域零开销复用）
        safe_mom60 = _rolling_cum_log_ret(close_ff, listed_mask, _SAFE_HAVEN_MOM_WINDOW_BARS)
        safe_vol20 = _rolling_std_causal(
            log_ret_1,
            _SAFE_HAVEN_VOL_WINDOW_BARS,
            min_periods=5,
            valid_mask=listed_mask,
        )
        macro_info = _compute_macro_pit_stress_schedule(aligned["ts"], macro_pit_series)
        return {
            "mode": "allweather_safe_haven",
            "long_only": True,
            "primary_score": trend_pos,
            "ortho_corr_before": None,
            "ortho_corr_after": None,
            "meta_features": None,
            "allweather_ctx": {
                "safe_col_mask": safe_col_mask,
                "risk_col_mask": risk_col_mask,
                "shy_col_mask": shy_col_mask,
                "safe_mom60": safe_mom60,
                "safe_vol20": safe_vol20,
                "macro_stress_mask": macro_info["macro_stress_mask"],
            },
            "oi_coverage_pct": oi_coverage_pct,
            "oi_crowding_enabled": False,
            "macro_pit_active": bool(macro_info["macro_pit_active"]),
            "macro_stress_bar_ratio": float(macro_info["macro_stress_bar_ratio"]),
        }

    if strategy_preset == "twosigma_ortho_multi_alpha":
        if db_market == "tradfi":
            # 3 个严格因果低频基础因子：[vol_adj_mom_60, low_vol_defensive (-rv_20), intermediate_reversion (-ret_5)]
            r60 = _rolling_cum_log_ret(close_ff, listed_mask, 60)
            sd60 = _rolling_std_causal(log_ret_1, 60, min_periods=20, valid_mask=listed_mask) * math.sqrt(60.0)
            f1 = np.where(
                np.isfinite(r60) & np.isfinite(sd60),
                r60 / (np.where(np.isfinite(sd60), sd60, 1.0) + 1e-6),
                np.nan,
            )
            rv20 = _rolling_std_causal(log_ret_1, 20, min_periods=10, valid_mask=listed_mask)
            f2 = np.where(np.isfinite(rv20), -rv20, np.nan)
            r5 = _rolling_cum_log_ret(close_ff, listed_mask, 5)
            f3 = np.where(np.isfinite(r5), -r5, np.nan)
            long_only = True
        else:
            # Crypto 3 个严格因果低频基础因子：[slow_funding_carry (-rolling_48_fr), slow_oi_price_div, multi_speed_tsmom]
            fr_48 = _rolling_mean_causal(funding_rate, 48, min_periods=12, valid_mask=listed_mask)
            f1 = np.where(np.isfinite(fr_48) & listed_mask, -fr_48, np.nan)

            # 慢周期 OI 与价格背离：48 期风险调节趋势减去 48 期对数 OI 变化（截面标准化相减）
            r48 = _rolling_cum_log_ret(close_ff, listed_mask, 48)
            sd48 = _rolling_std_causal(log_ret_1, 48, min_periods=16, valid_mask=listed_mask) * math.sqrt(48.0)
            trend_48 = np.where(
                np.isfinite(r48) & np.isfinite(sd48),
                r48 / (np.where(np.isfinite(sd48), sd48, 1.0) + 1e-6),
                np.nan,
            )
            log_oi = np.where(listed_mask, np.log1p(np.maximum(oi_usd, 0.0)), np.nan)
            oi_chg_48 = np.full((t_len, n_cols), np.nan, dtype=np.float64)
            if t_len > 48:
                valid_oi = listed_mask[48:] & listed_mask[:-48]
                oi_chg_48[48:] = np.where(valid_oi, log_oi[48:] - log_oi[:-48], np.nan)
            f2 = _cs_zscore_matrix(trend_48) - 0.65 * np.nan_to_num(_cs_zscore_matrix(oi_chg_48), nan=0.0)
            f2 = np.where(listed_mask & np.isfinite(trend_48), f2, np.nan)

            horizons = (20, 60, 120) if _is_daily_or_slower(interval) else (24, 72, 168)
            f3 = _compute_multi_speed_trend(close_ff, log_ret_1, listed_mask, horizons)
            long_only = False

        # 逐期截面因果正交化（绝不跨时借用信息）
        ortho = causal_cross_sectional_orthogonalize([f1, f2, f3], standardize=True)
        q_list = ortho["factors"]
        acc = np.zeros((t_len, n_cols), dtype=np.float64)
        cnt = np.zeros((t_len, n_cols), dtype=np.int32)
        for q in q_list:
            q_arr = np.asarray(q, dtype=np.float64)
            fin = np.isfinite(q_arr) & listed_mask
            acc += np.where(fin, q_arr, 0.0)
            cnt += fin.astype(np.int32)
        alpha_score = np.where(cnt > 0, acc / np.maximum(cnt, 1), np.nan)

        return {
            "mode": "ortho_long_only" if long_only else "ortho_long_short",
            "long_only": long_only,
            "primary_score": alpha_score,
            "ortho_corr_before": float(ortho.get("mean_abs_corr_before", 0.0)),
            "ortho_corr_after": float(ortho.get("mean_abs_corr_after", 0.0)),
            "meta_features": None,
            "allweather_ctx": None,
            "oi_coverage_pct": oi_coverage_pct,
            "oi_crowding_enabled": False,
            "macro_pit_active": False,
            "macro_stress_bar_ratio": 0.0,
        }

    # strategy_preset == "lopez_meta_crypto_carry_trend"
    fr_48 = _rolling_mean_causal(funding_rate, 48, min_periods=12, valid_mask=listed_mask)
    carry_raw = np.where(np.isfinite(fr_48) & listed_mask, -fr_48, np.nan)
    z_carry = _cs_zscore_matrix(carry_raw)

    horizons = (20, 60, 120) if _is_daily_or_slower(interval) else (24, 72, 168)
    trend_raw = _compute_multi_speed_trend(close_ff, log_ret_1, listed_mask, horizons)
    z_trend = _cs_zscore_matrix(trend_raw)

    # 等波动率复合一阶信号（严格逐期截面判断：若当期存在非零资金费率离散度则等权融合 Carry + Trend，否则安全使用 Trend）
    primary_score = np.full((t_len, n_cols), np.nan, dtype=np.float64)
    for t in range(t_len):
        zc = z_carry[t]
        zt = z_trend[t]
        has_carry = bool(np.any(np.isfinite(zc) & (np.abs(zc) > 1e-8)))
        has_trend = bool(np.any(np.isfinite(zt)))
        if has_carry and has_trend:
            both = np.isfinite(zc) & np.isfinite(zt)
            row = np.where(both, 0.5 * zc + 0.5 * zt, np.where(np.isfinite(zt), zt, zc))
            primary_score[t] = row
        elif has_trend:
            primary_score[t] = zt
        elif has_carry:
            primary_score[t] = zc

    meta_features = _compute_meta_regime_features(ret_1, listed_mask, primary_score)
    fit_features = meta_features
    oi_crowding_enabled = bool(use_oi_crowding and oi_coverage[-1] >= _OI_CROWDING_MIN_COVERAGE)
    if use_oi_crowding:
        oi_crowding_z = _compute_causal_oi_crowding_feature(
            oi_usd,
            oi_observed,
            primary_score,
            window_bars=_OI_CROWDING_WINDOW_BARS,
        )
        # 拟合始终保留同一列，只按当时可见的累计覆盖率启用，期末口径仅供报告。
        oi_crowding_z[oi_coverage < _OI_CROWDING_MIN_COVERAGE] = 0.0
        fit_features = np.column_stack([meta_features, oi_crowding_z])

    return {
        "mode": "meta_carry_trend",
        "long_only": False,
        "primary_score": primary_score,
        "ortho_corr_before": None,
        "ortho_corr_after": None,
        "meta_features": fit_features if oi_crowding_enabled else meta_features,
        "fit_features": fit_features,
        "allweather_ctx": None,
        "oi_coverage_pct": oi_coverage_pct,
        "oi_crowding_enabled": oi_crowding_enabled,
        "macro_pit_active": False,
        "macro_stress_bar_ratio": 0.0,
    }


def _compute_aim_weights_at_bar(
    t: int,
    *,
    mode: str,
    primary_score_t: np.ndarray,
    hrp_w_t: np.ndarray,
    listed_t: np.ndarray,
    observed_t: np.ndarray,
    ret_hist_clean: np.ndarray,
    vol_target_ann: float,
    sqrt_ppy: float,
    max_gross: float = 1.0,
    allweather_ctx: Mapping[str, Any] | None = None,
) -> np.ndarray:
    """在时刻 `t` 仅利用 `<= t` 信息构造单期目标瞄准权重 `w_aim[t]`（含 HRP 耦合与 Moreira-Muir 波动率目标缩放）。"""
    n_cols = primary_score_t.size
    tradable = listed_t & observed_t
    if not np.any(tradable):
        return np.zeros(n_cols, dtype=np.float64)

    if mode == "allweather_safe_haven" and allweather_ctx is not None:
        safe_col_mask: np.ndarray = allweather_ctx["safe_col_mask"]
        risk_col_mask: np.ndarray = allweather_ctx["risk_col_mask"]
        shy_col_mask: np.ndarray = allweather_ctx["shy_col_mask"]
        safe_mom60_t: np.ndarray = allweather_ctx["safe_mom60"][t]
        safe_vol20_t: np.ndarray = allweather_ctx["safe_vol20"][t]
        macro_stress_mask = allweather_ctx.get("macro_stress_mask")
        is_macro_stress = bool(macro_stress_mask is not None and macro_stress_mask[t])
        risk_budget_cap = (_MACRO_STRESS_RISK_CAP_RATIO * max_gross) if is_macro_stress else max_gross

        # 1) 风险资产篮子：跨速钟形趋势 × 风险资产 HRP × Moreira-Muir 20 期组合波动率目标缩放（纯多头 <= risk_budget_cap）
        w_risk = np.zeros(n_cols, dtype=np.float64)
        risk_tradable = risk_col_mask & tradable
        if np.any(risk_tradable):
            score_risk = np.where(risk_tradable & np.isfinite(primary_score_t), primary_score_t, 0.0)
            hrp_risk = np.where(risk_tradable & np.isfinite(hrp_w_t), np.maximum(0.0, hrp_w_t), 0.0)
            hrp_risk_sum = float(np.sum(hrp_risk))
            if hrp_risk_sum > 1e-12:
                hrp_risk = hrp_risk / hrp_risk_sum
            else:
                cnt_r = int(np.sum(risk_tradable))
                hrp_risk = np.where(risk_tradable, 1.0 / float(max(1, cnt_r)), 0.0)

            pos_strength = np.clip(np.maximum(0.0, score_risk) / 0.65, 0.0, 1.0)
            w_risk_base = hrp_risk * pos_strength
            gross_risk_base = float(np.sum(w_risk_base))

            if gross_risk_base > 1e-12:
                vol_scale = 1.0
                if t >= _VOL_TARGET_WINDOW_BARS and vol_target_ann > 0.0:
                    w_unit = w_risk_base / gross_risk_base
                    hist_win = ret_hist_clean[t - _VOL_TARGET_WINDOW_BARS : t]
                    port_hist = hist_win @ w_unit
                    if port_hist.size >= 5:
                        sigma_unit_ann = float(np.std(port_hist, ddof=1)) * sqrt_ppy
                        if math.isfinite(sigma_unit_ann) and sigma_unit_ann > 1e-5:
                            vol_scale = max(0.05, min(1.5, float(vol_target_ann) / sigma_unit_ann))
                w_risk = np.maximum(0.0, w_risk_base * vol_scale)
                gross_risk = float(np.sum(w_risk))
                if gross_risk > risk_budget_cap and gross_risk > 1e-12:
                    w_risk *= risk_budget_cap / gross_risk

        gross_risk = float(np.sum(w_risk))
        idle = max(0.0, max_gross - gross_risk)

        # 2) Antonacci 安全港泊车：将闲置预算严格因果分配给已上市避风港资产（无避风港时优雅退守现金）
        w_safe = np.zeros(n_cols, dtype=np.float64)
        safe_tradable = safe_col_mask & tradable
        if idle > 1e-12 and np.any(safe_tradable):
            pos_safe = safe_tradable & np.isfinite(safe_mom60_t) & (safe_mom60_t > 0.0)
            if np.any(pos_safe):
                pos_idx = np.flatnonzero(pos_safe)
                vols = np.array(
                    [
                        max(_SAFE_HAVEN_VOL_FLOOR, float(safe_vol20_t[j]))
                        if np.isfinite(safe_vol20_t[j])
                        else 1e-2
                        for j in pos_idx
                    ],
                    dtype=np.float64,
                )
                inv_v = 1.0 / vols
                inv_sum = float(np.sum(inv_v))
                if inv_sum > 1e-12:
                    w_safe[pos_idx] = idle * (inv_v / inv_sum)
                else:
                    w_safe[pos_idx] = idle / float(pos_idx.size)
            else:
                shy_tradable = safe_tradable & shy_col_mask
                if np.any(shy_tradable):
                    shy_idx = np.flatnonzero(shy_tradable)
                    w_safe[shy_idx] = idle / float(shy_idx.size)
                else:
                    fin_vol_safe = safe_tradable & np.isfinite(safe_vol20_t)
                    if np.any(fin_vol_safe):
                        cand_idx = np.flatnonzero(fin_vol_safe)
                        best_local = int(np.argmin(safe_vol20_t[cand_idx]))
                        w_safe[cand_idx[best_local]] = idle

        w_out = np.maximum(0.0, w_risk + w_safe)
        gross_out = float(np.sum(w_out))
        if gross_out > max_gross and gross_out > 1e-12:
            w_out *= max_gross / gross_out
        return w_out

    score = np.where(tradable & np.isfinite(primary_score_t), primary_score_t, 0.0)
    hrp = np.where(tradable & np.isfinite(hrp_w_t), np.maximum(0.0, hrp_w_t), 0.0)
    hrp_sum = float(np.sum(hrp))
    if hrp_sum > 1e-12:
        hrp = hrp / hrp_sum
    else:
        cnt = int(np.sum(tradable))
        hrp = np.where(tradable, 1.0 / float(max(1, cnt)), 0.0)

    if mode == "long_only_trend":
        # AQR × Man AHL × HRP 纯多头：将正向钟形趋势强度与 HRP 风险预算相乘，负趋势自动归零退守现金
        pos_strength = np.clip(np.maximum(0.0, score) / 0.65, 0.0, 1.0)
        w_base = hrp * pos_strength
        long_only = True
    elif mode == "ortho_long_only":
        # Two Sigma TradFi 纯多头：Top 分位（正交 Alpha > 0）× HRP 风险预算倾斜
        pos_mask = tradable & np.isfinite(primary_score_t) & (primary_score_t > 0.0)
        if not np.any(pos_mask):
            return np.zeros(n_cols, dtype=np.float64)
        tilt = np.where(pos_mask, np.clip(0.5 + 0.5 * score, 0.0, 1.5), 0.0)
        w_raw = hrp * tilt
        # 按正分资产原始 HRP 占比确定自然参与度，避免仅 1 只微正资产被放大至 100%
        raw_sum = float(np.sum(w_raw))
        natural_cap = min(max_gross, float(np.sum(hrp[pos_mask])) * 1.5)
        if raw_sum > natural_cap and raw_sum > 1e-12:
            w_base = w_raw * (natural_cap / raw_sum)
        else:
            w_base = w_raw
        long_only = True
    else:
        # 多空 CTA / 市场中性（Crypto Ortho 或 Lopez Meta Carry+Trend）：HRP 波动率归一 × 信号方向强度
        sig_clip = np.clip(score, -2.0, 2.0)
        w_raw = hrp * sig_clip
        # 温和截面去均值降低净单边漂移，同时保留强全市场趋势信号
        if mode == "ortho_long_short":
            active = tradable & np.isfinite(primary_score_t)
            if int(np.sum(active)) >= 4:
                w_raw = np.where(active, w_raw - float(np.mean(w_raw[active])), 0.0)
        gross_raw = float(np.sum(np.abs(w_raw)))
        if gross_raw > 1e-12:
            # 自然敞口随截面信号均值强度变化，不超过 max_gross
            sig_active = np.abs(sig_clip[tradable])
            avg_strength = float(np.mean(sig_active)) if sig_active.size > 0 else 0.0
            target_gross = min(max_gross, max(0.0, avg_strength))
            w_base = w_raw * (target_gross / gross_raw)
        else:
            return np.zeros(n_cols, dtype=np.float64)
        long_only = False

    gross_base = float(np.sum(np.abs(w_base)))
    if gross_base <= 1e-12:
        return np.zeros(n_cols, dtype=np.float64)

    # Moreira-Muir 组合波动率目标缩放：用滚动 20 期严格历史收益 ret_hist_clean[t-20:t] 估计单位敞口组合波动率
    vol_scale = 1.0
    if t >= _VOL_TARGET_WINDOW_BARS and vol_target_ann > 0.0:
        w_unit = w_base / gross_base
        hist_win = ret_hist_clean[t - _VOL_TARGET_WINDOW_BARS : t]
        port_hist = hist_win @ w_unit
        if port_hist.size >= 5:
            sigma_unit_ann = float(np.std(port_hist, ddof=1)) * sqrt_ppy
            if math.isfinite(sigma_unit_ann) and sigma_unit_ann > 1e-5:
                # 仅向上有限微调（<= 1.5x 并受硬封顶 max_gross 约束），高波期大幅缩仓；熊市 w_base=0 绝不放大
                vol_scale = max(0.05, min(1.5, float(vol_target_ann) / sigma_unit_ann))

    w_out = w_base * vol_scale
    if long_only:
        w_out = np.maximum(0.0, w_out)
    gross_out = float(np.sum(np.abs(w_out)))
    if gross_out > max_gross and gross_out > 1e-12:
        w_out = w_out * (max_gross / gross_out)
    return w_out


def _simulate_portfolio_ledger(
    aligned: Mapping[str, Any],
    *,
    mode: str,
    long_only: bool,
    primary_score: np.ndarray,
    hrp_sched: np.ndarray,
    db_market: str,
    interval: str,
    ppy: float,
    rebalance_bars: int,
    vol_target_ann: float,
    gp_alpha: float,
    exec_fee_rate: float,
    max_gross: float = 1.0,
    bet_sizes: np.ndarray | None = None,
    allweather_ctx: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """执行严格 `t+1`、漂移权重换手扣费、加密真实资金费率与破产即停防线的完整逐期回测账本。"""
    ret_1: np.ndarray = aligned["ret_1"]
    listed_mask: np.ndarray = aligned["listed_mask"]
    observed_mask: np.ndarray = aligned["observed_mask"]
    funding_rate: np.ndarray = aligned["funding_rate"]
    t_len, n_cols = ret_1.shape

    ret_clean = np.nan_to_num(ret_1, nan=0.0, posinf=0.0, neginf=0.0)
    fr_scale = (float(_bar_seconds(interval)) / 28800.0) if db_market == "crypto" else 0.0
    fr_bar = funding_rate * fr_scale

    sqrt_ppy = math.sqrt(max(1.0, float(ppy)))
    rebal = max(1, int(rebalance_bars))
    alpha = max(0.0, min(1.0, float(gp_alpha)))
    fee_rate = max(0.0, float(exec_fee_rate))
    max_gross = max(0.05, float(max_gross))

    weights_hist = np.zeros((t_len, n_cols), dtype=np.float64)
    net_returns = np.zeros(t_len, dtype=np.float64)
    gross_returns = np.zeros(t_len, dtype=np.float64)
    turnovers = np.zeros(t_len, dtype=np.float64)
    fee_drags = np.zeros(t_len, dtype=np.float64)
    funding_pnls = np.zeros(t_len, dtype=np.float64)
    equity_curve = np.ones(t_len, dtype=np.float64)

    nav = 1.0
    w_prev = np.zeros(n_cols, dtype=np.float64)
    bankrupt = False

    for t in range(t_len):
        if bankrupt:
            weights_hist[t] = 0.0
            net_returns[t] = 0.0
            equity_curve[t] = nav
            continue

        # 1) 结算 [t-1, t] 的持仓价格收益、加密资金费率与真实市值漂移权重（t=0 时无前期持仓）
        if t > 0:
            r_t = ret_clean[t]
            gross_ret_t = float(np.dot(w_prev, r_t))
            funding_pnl_t = float(-np.dot(w_prev, fr_bar[t])) if db_market == "crypto" else 0.0
            gross_end = 1.0 + gross_ret_t + funding_pnl_t

            if (not math.isfinite(gross_end)) or gross_end <= 1e-6 or (nav * gross_end) <= _BANKRUPTCY_NAV_FLOOR:
                # 触发破产即停防线：净值跌穿 0.05 或单期爆仓（gross_end <= 0）立刻清仓停机
                if (not math.isfinite(gross_end)) or gross_end <= 1e-6:
                    realized_ret = -1.0
                    nav = 0.0
                else:
                    realized_ret = max(-0.999999, gross_ret_t + funding_pnl_t)
                    nav = max(0.0, nav * (1.0 + realized_ret))
                bankrupt = True
                net_returns[t] = realized_ret
                gross_returns[t] = gross_ret_t
                funding_pnls[t] = funding_pnl_t
                equity_curve[t] = nav
                w_prev = np.zeros(n_cols, dtype=np.float64)
                weights_hist[t] = 0.0
                continue

            # 严格按价格收益漂移后的真实权重（独立于手续费/slippage_mult，确保 2x 滑点压力单调性）
            w_drifted = (w_prev * (1.0 + r_t)) / gross_end
            if not np.all(np.isfinite(w_drifted)):
                bankrupt = True
                w_prev = np.zeros(n_cols, dtype=np.float64)
                equity_curve[t] = nav
                continue
        else:
            gross_ret_t = 0.0
            funding_pnl_t = 0.0
            w_drifted = np.zeros(n_cols, dtype=np.float64)

        # 2) 在时刻 t 收盘执行策略决策与调仓（严格仅使用 <= t 信息，用于赚取 t -> t+1 收益）
        is_rebal = (t % rebal == 0)
        tradable_t = listed_mask[t] & observed_mask[t]
        halted_t = listed_mask[t] & (~observed_mask[t])
        if is_rebal:
            w_aim = _compute_aim_weights_at_bar(
                t,
                mode=mode,
                primary_score_t=primary_score[t],
                hrp_w_t=hrp_sched[t],
                listed_t=listed_mask[t],
                observed_t=observed_mask[t],
                ret_hist_clean=ret_clean,
                vol_target_ann=vol_target_ann,
                sqrt_ppy=sqrt_ppy,
                max_gross=max_gross,
                allweather_ctx=allweather_ctx,
            )
            if bet_sizes is not None:
                bs_t = max(0.0, min(1.0, float(bet_sizes[t])))
                w_aim = w_aim * bs_t

            # GP-2013 闭式平滑降换手：x_t = (1 - alpha) * w_drifted + alpha * w_aim
            # 停牌/缺口资产不交易（保持漂移权重不变），未上市资产严格为 0.0
            w_new = np.zeros(n_cols, dtype=np.float64)
            w_new[halted_t] = w_drifted[halted_t]
            w_new[tradable_t] = (1.0 - alpha) * w_drifted[tradable_t] + alpha * w_aim[tradable_t]
        else:
            w_new = w_drifted.copy()
            w_new[~listed_mask[t]] = 0.0

        if long_only:
            w_new = np.maximum(0.0, w_new)

        # 纯多头在非调仓日也受敞口上限约束，任何时候都只能压缩可交易部分。
        if is_rebal or long_only:
            halted_gross = float(np.sum(np.abs(w_new[halted_t])))
            trad_gross = float(np.sum(np.abs(w_new[tradable_t])))
            avail_gross = max(0.0, max_gross - halted_gross)
            if trad_gross > avail_gross and trad_gross > 1e-12:
                w_new[tradable_t] *= avail_gross / trad_gross

        # 3) 按漂移后实际权重变化扣费
        turnover_t = float(np.sum(np.abs(w_new - w_drifted)))
        fee_cost_t = turnover_t * fee_rate
        if fee_cost_t > 0.0 and np.any(w_drifted[halted_t]):
            # 以上期净值为单位，冻结仓市值固定。可交易仓的成交额决定费用，费用又影响剩余预算。
            frozen = w_drifted[halted_t] * gross_end
            frozen_gross = float(np.sum(np.abs(frozen)))
            before = w_drifted[tradable_t] * gross_end
            target = w_new[tradable_t]
            target_gross = float(np.sum(np.abs(target)))
            lo, hi = 0.0, gross_end
            # 二分求扣费后的净值，交易部分优先满足总敞口上限。
            for _ in range(54):
                net = (lo + hi) * 0.5
                budget = max(0.0, max_gross * net - frozen_gross)
                scale = min(net, budget / target_gross) if target_gross else 0.0
                turnover_t = float(np.sum(np.abs(target * scale - before)))
                fee_cost_t = turnover_t * fee_rate
                after = gross_end - fee_cost_t
                if not target_gross or after == net:
                    break
                if after > net:
                    lo = net
                else:
                    hi = net
            if after > 0.0:
                w_new[halted_t] = frozen / after
                w_new[tradable_t] = target * (scale / after)
        net_ret_t = gross_ret_t + funding_pnl_t - fee_cost_t

        next_nav = nav * (1.0 + net_ret_t)
        if (not math.isfinite(next_nav)) or next_nav <= _BANKRUPTCY_NAV_FLOOR:
            nav = max(0.0, next_nav) if math.isfinite(next_nav) else 0.0
            bankrupt = True
            w_new = np.zeros(n_cols, dtype=np.float64)
        else:
            nav = float(next_nav)

        w_prev = w_new
        weights_hist[t] = w_new
        net_returns[t] = net_ret_t
        gross_returns[t] = gross_ret_t
        turnovers[t] = turnover_t
        fee_drags[t] = fee_cost_t
        funding_pnls[t] = funding_pnl_t
        equity_curve[t] = nav

    return {
        "weights_hist": weights_hist,
        "net_returns": net_returns,
        "gross_returns": gross_returns,
        "turnovers": turnovers,
        "fee_drags": fee_drags,
        "funding_pnls": funding_pnls,
        "equity_curve": equity_curve,
        "bankrupt": bankrupt,
        "final_nav": float(nav),
    }


def _compute_segment_metrics(
    rets: np.ndarray,
    turnovers: np.ndarray,
    ppy: float,
) -> dict[str, float]:
    """计算单段真实年化 Sharpe、净收益、CAGR、最大回撤、Calmar、年化换手与偏度/原始峰度。"""
    r = np.nan_to_num(np.asarray(rets, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    tv = np.nan_to_num(np.asarray(turnovers, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    n = int(r.size)
    if n == 0:
        return {
            "sharpe": 0.0,
            "net_return_pct": 0.0,
            "cagr_pct": 0.0,
            "max_dd_pct": 0.0,
            "calmar": 0.0,
            "annual_turnover": 0.0,
            "skewness": 0.0,
            "kurtosis": 3.0,
            "n_obs": 0,
        }

    r_clip = np.clip(r, -0.999999, 10.0)
    eq = np.cumprod(1.0 + r_clip)
    end_eq = float(eq[-1])
    net_ret_pct = (end_eq - 1.0) * 100.0

    years = float(n) / max(1.0, float(ppy))
    if end_eq > 1e-9 and years > 1e-6:
        cagr_pct = (math.pow(end_eq, 1.0 / years) - 1.0) * 100.0
    else:
        cagr_pct = -100.0

    peak = np.maximum.accumulate(np.concatenate(([1.0], eq)))[1:]
    dd = (eq / np.maximum(peak, 1e-12)) - 1.0
    max_dd_pct = float(abs(np.min(dd)) * 100.0)

    mu = float(np.mean(r))
    sd = float(np.std(r, ddof=1)) if n >= 2 else 0.0
    sharpe = (mu / sd) * math.sqrt(max(1.0, float(ppy))) if sd > 1e-12 else 0.0
    calmar = (cagr_pct / max_dd_pct) if max_dd_pct > 1e-6 else 0.0
    ann_turnover = float(np.sum(tv)) * (float(ppy) / float(max(1, n)))

    sd0 = float(np.std(r, ddof=0))
    if n >= 4 and sd0 > 1e-12:
        z = (r - mu) / sd0
        skew = float(np.clip(np.mean(z ** 3), -10.0, 10.0))
        kurt = float(np.clip(np.mean(z ** 4), 1.0, 50.0))
    else:
        skew = 0.0
        kurt = 3.0

    return {
        "sharpe": float(sharpe),
        "net_return_pct": float(net_ret_pct),
        "cagr_pct": float(cagr_pct),
        "max_dd_pct": float(max_dd_pct),
        "calmar": float(calmar),
        "annual_turnover": float(ann_turnover),
        "skewness": float(skew),
        "kurtosis": float(kurt),
        "n_obs": n,
    }


def _run_meta_sizer_for_variant(
    aligned: Mapping[str, Any],
    *,
    mode: str,
    long_only: bool,
    primary_score: np.ndarray,
    meta_features: np.ndarray,
    hrp_sched: np.ndarray,
    db_market: str,
    interval: str,
    ppy: float,
    rebalance_bars: int,
    vol_target_ann: float,
    gp_alpha: float,
    exec_fee_rate: float,
    max_gross: float = 1.0,
    allweather_ctx: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """基于一阶策略组合收益执行严格因果 López de Prado Meta-Labeling 下注缩放。"""
    primary_ledger = _simulate_portfolio_ledger(
        aligned,
        mode=mode,
        long_only=long_only,
        primary_score=primary_score,
        hrp_sched=hrp_sched,
        db_market=db_market,
        interval=interval,
        ppy=ppy,
        rebalance_bars=rebalance_bars,
        vol_target_ann=vol_target_ann,
        gp_alpha=gp_alpha,
        exec_fee_rate=exec_fee_rate,
        max_gross=max_gross,
        bet_sizes=None,
        allweather_ctx=allweather_ctx,
    )
    w_primary = primary_ledger["weights_hist"]
    ret_1: np.ndarray = aligned["ret_1"]
    funding_rate: np.ndarray = aligned["funding_rate"]
    t_len = int(ret_1.shape[0])

    ret_clean = np.nan_to_num(ret_1, nan=0.0, posinf=0.0, neginf=0.0)
    fr_scale = (float(_bar_seconds(interval)) / 28800.0) if db_market == "crypto" else 0.0
    fr_bar = funding_rate * fr_scale

    # 一阶活性信号：非零仓位时置 1.0（bet_size >= 0 永不翻转一阶组合方向）
    gross_primary = np.sum(np.abs(w_primary), axis=1)
    primary_signals = np.where(gross_primary > 1e-6, 1.0, 0.0)

    # 严格对齐前向 h 期一阶组合收益（覆盖 s+1..s+h；拟合时刻 t 只使用 s <= t - h - embargo，最远只触及 t - embargo < t）
    h = max(1, int(rebalance_bars))
    embargo = max(5, int(rebalance_bars))
    fwd_returns = np.full(t_len, np.nan, dtype=np.float64)
    valid_end = t_len - h
    if valid_end > 0:
        acc = np.zeros(valid_end, dtype=np.float64)
        w_sub = w_primary[:valid_end]
        for lag in range(1, h + 1):
            r_lag = ret_clean[lag : lag + valid_end]
            acc += np.sum(w_sub * r_lag, axis=1)
            if db_market == "crypto":
                acc -= np.sum(w_sub * fr_bar[lag : lag + valid_end], axis=1)
        fwd_returns[:valid_end] = acc

    meta_res = fit_predict_causal_meta_sizer(
        primary_signals,
        meta_features,
        fwd_returns,
        horizon_bars=h,
        embargo_bars=embargo,
        min_train_obs=80,
        refit_step=20,
        c_reg=0.5,
        min_bet_size=0.15,
    )
    return meta_res


def _build_neighborhood_grid(
    rebalance_bars: int,
    vol_target_ann: float,
) -> list[tuple[int, float]]:
    """构造围绕当前配置的 9 个低自由度结构邻域 `(rebalance_bars, vol_target_ann)` 网格。"""
    r0 = max(1, int(rebalance_bars))
    if r0 <= 1:
        r_grid = [1, 2, 4]
    elif r0 == 2:
        r_grid = [1, 2, 4]
    else:
        r_lo = max(1, int(round(r0 * 0.6)))
        r_hi = max(r0 + 1, int(round(r0 * 1.6)))
        if r_lo == r0:
            r_lo = max(1, r0 - 1)
        r_grid = sorted({r_lo, r0, r_hi})
        while len(r_grid) < 3:
            r_grid.append(r_grid[-1] + 2)

    v0 = max(0.03, float(vol_target_ann))
    v_lo = round(max(0.03, v0 * 0.75), 4)
    v_mid = round(v0, 4)
    v_hi = round(min(0.45, v0 * 1.25), 4)
    v_grid = [v_lo, v_mid, v_hi]

    grid: list[tuple[int, float]] = []
    for r_val in r_grid:
        for v_val in v_grid:
            grid.append((int(r_val), float(v_val)))
    return grid


def run_institutional_portfolio_backtest(
    panel: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    strategy_preset: str = "aqr_man_hrp_vol_trend",
    market: str = "tradfi_50",
    interval: str = "1d",
    oos_ratio: float = 0.20,
    fee_bps_one_way: float | None = None,
    execution_fee_mode: str = "taker",
    slippage_mult: float = 1.0,
    rebalance_bars: int = 5,
    vol_target_ann: float = 0.12,
    use_hrp: bool = True,
    use_meta_labeling: bool = False,
    run_pbo_audit: bool = True,
    run_stress_2x: bool = True,
    n_trials_audit: int = 12,
    macro_pit_series: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    use_oi_crowding: bool = False,
    gp_alpha: float | None = None,
    max_gross: float = 1.0,
) -> dict[str, Any]:
    """执行多机构融合组合回测与三重防过拟合审计（80/20 OOS + DSR + CSCV/PBO + 2× 摩擦压测）。

    返回契约严格包含：
        `ok`, `strategy_preset`, `market`, `db_market`, `interval`, `universe_size`,
        `aligned_bars`, `oos_split_idx`, `oos_bars`, `fee_bps_one_way`, `execution_fee_mode`,
        `slippage_mult`, `summary`, `dsr`, `cscv_pbo`, `stress_2x`,
        `net_returns_series`, `timestamps_series`, `target_weights_history`。
    注意：`target_weights_history` 为 `(T, N)` `np.ndarray`（供离线审计与因果测试使用，HTTP 响应层应剥离）。
    """
    preset = str(strategy_preset or "").strip()
    if preset not in INSTITUTIONAL_STRATEGY_PRESETS:
        raise ValueError(
            f"未知机构策略预设: {strategy_preset!r}，允许: {INSTITUTIONAL_STRATEGY_PRESETS}"
        )

    db_market = canonicalize_market(market)
    resolved_mode_fee_bps = resolve_execution_fee_bps(db_market, execution_fee_mode)
    eff_fee_mode = str(execution_fee_mode).strip().lower()

    aligned = _align_institutional_panel(panel)
    if not aligned.get("ok"):
        return {
            "ok": False,
            "error": str(aligned.get("error", "面板对齐失败")),
            "strategy_preset": preset,
            "market": str(market),
            "db_market": db_market,
            "interval": str(interval or "1d").strip().lower(),
            "execution_fee_mode": eff_fee_mode,
        }

    eff_interval = str(interval or "1d").strip().lower()
    ppy = float(_bars_per_year(eff_interval, market=db_market))

    eff_fee_bps = (
        resolved_mode_fee_bps
        if fee_bps_one_way is None
        else max(0.0, float(fee_bps_one_way))
    )
    eff_slippage_mult = max(0.0, float(slippage_mult))
    eff_rebal = max(1, int(rebalance_bars))
    eff_vol_target = max(0.02, float(vol_target_ann))
    eff_oos_ratio = max(0.05, min(0.50, float(oos_ratio)))
    effective_meta = bool(use_meta_labeling or (preset == "lopez_meta_crypto_carry_trend"))

    t_len = int(aligned["T"])
    n_syms = int(aligned["N"])
    oos_split_idx = max(1, min(t_len - 1, int(t_len * (1.0 - eff_oos_ratio))))
    oos_bars = t_len - oos_split_idx

    # GP-2013 闭式平滑系数仅由名义单边费率确定（零未来函数且独立于 slippage_mult，确保 2x 滑点单调性）
    gp_kappa = float(derive_kappa_from_fee_bps(eff_fee_bps))
    derived_gp_alpha, _gp_a = compute_gp_trading_rate(gp_kappa)
    eff_gp_alpha = (
        max(0.0, min(1.0, float(gp_alpha)))
        if gp_alpha is not None and math.isfinite(float(gp_alpha))
        else float(derived_gp_alpha)
    )
    eff_max_gross = max(0.05, float(max_gross))
    nominal_fee_rate = eff_fee_bps * 1e-4
    exec_fee_rate = nominal_fee_rate * eff_slippage_mult

    # 1) 预计算严格因果信号与状态特征（PBO 邻域完全复用）
    sig_bundle = _prepare_preset_signals(
        aligned,
        strategy_preset=preset,
        db_market=db_market,
        interval=eff_interval,
        macro_pit_series=macro_pit_series,
        use_oi_crowding=bool(use_oi_crowding),
    )
    mode = str(sig_bundle["mode"])
    long_only = bool(sig_bundle["long_only"])
    primary_score: np.ndarray = sig_bundle["primary_score"]
    meta_features: np.ndarray | None = sig_bundle.get("fit_features", sig_bundle["meta_features"])
    allweather_ctx: Mapping[str, Any] | None = sig_bundle.get("allweather_ctx")
    oi_coverage_pct = float(sig_bundle.get("oi_coverage_pct", 0.0))
    oi_crowding_enabled = bool(sig_bundle.get("oi_crowding_enabled", False))
    macro_pit_active = bool(sig_bundle.get("macro_pit_active", False))
    macro_stress_bar_ratio = float(sig_bundle.get("macro_stress_bar_ratio", 0.0))
    if effective_meta and meta_features is None:
        meta_features = _compute_meta_regime_features(
            aligned["ret_1"],
            aligned["listed_mask"],
            primary_score,
        )

    # 2) 预计算主策略 HRP 风险预算底座（每 rebalance_bars 步更新一次；PBO 邻域直接复用该严格因果底座提速）
    hrp_asset_mask: np.ndarray | None = None
    if allweather_ctx is not None and np.any(allweather_ctx["risk_col_mask"]):
        hrp_asset_mask = allweather_ctx["risk_col_mask"]

    main_hrp_sched, main_hrp_eff_n = _compute_hrp_schedule(
        aligned["ret_1"],
        aligned["listed_mask"],
        aligned["observed_mask"],
        rebalance_bars=eff_rebal,
        use_hrp=bool(use_hrp),
        asset_mask=hrp_asset_mask,
    )

    # 3) 若启用 Meta-Labeling，运行严格因果二阶下注缩放（bet_sizes ∈ [0.15, 1.0]，绝不翻转方向）
    main_meta_res: dict[str, Any] | None = None
    main_bet_sizes: np.ndarray | None = None
    if effective_meta and meta_features is not None:
        main_meta_res = _run_meta_sizer_for_variant(
            aligned,
            mode=mode,
            long_only=long_only,
            primary_score=primary_score,
            meta_features=meta_features,
            hrp_sched=main_hrp_sched,
            db_market=db_market,
            interval=eff_interval,
            ppy=ppy,
            rebalance_bars=eff_rebal,
            vol_target_ann=eff_vol_target,
            gp_alpha=eff_gp_alpha,
            exec_fee_rate=nominal_fee_rate,
            max_gross=eff_max_gross,
            allweather_ctx=allweather_ctx,
        )
        main_bet_sizes = np.asarray(main_meta_res["bet_sizes"], dtype=np.float64)

    # 4) 执行主策略完整逐期账本
    main_ledger = _simulate_portfolio_ledger(
        aligned,
        mode=mode,
        long_only=long_only,
        primary_score=primary_score,
        hrp_sched=main_hrp_sched,
        db_market=db_market,
        interval=eff_interval,
        ppy=ppy,
        rebalance_bars=eff_rebal,
        vol_target_ann=eff_vol_target,
        gp_alpha=eff_gp_alpha,
        exec_fee_rate=exec_fee_rate,
        max_gross=eff_max_gross,
        bet_sizes=main_bet_sizes,
        allweather_ctx=allweather_ctx,
    )

    net_rets: np.ndarray = main_ledger["net_returns"]
    turnovers: np.ndarray = main_ledger["turnovers"]
    weights_hist: np.ndarray = main_ledger["weights_hist"]

    is_stats = _compute_segment_metrics(net_rets[:oos_split_idx], turnovers[:oos_split_idx], ppy)
    oos_stats = _compute_segment_metrics(net_rets[oos_split_idx:], turnovers[oos_split_idx:], ppy)
    full_stats = _compute_segment_metrics(net_rets, turnovers, ppy)

    # 5) CSCV / PBO 邻域过拟合概率审计（9 个低自由度结构邻域，复用因子与按 rebalance_bars 缓存的 HRP）
    variant_grid = _build_neighborhood_grid(eff_rebal, eff_vol_target)
    if run_pbo_audit:
        variant_returns: list[np.ndarray] = []
        meta_cache_by_rebal: dict[int, np.ndarray] = {}
        if main_bet_sizes is not None:
            meta_cache_by_rebal[eff_rebal] = main_bet_sizes

        for r_v, v_v in variant_grid:
            if r_v == eff_rebal and abs(v_v - eff_vol_target) <= 1e-9:
                variant_returns.append(net_rets)
                continue
            bet_v: np.ndarray | None = None
            if effective_meta and meta_features is not None:
                if r_v not in meta_cache_by_rebal:
                    m_res = _run_meta_sizer_for_variant(
                        aligned,
                        mode=mode,
                        long_only=long_only,
                        primary_score=primary_score,
                        meta_features=meta_features,
                        hrp_sched=main_hrp_sched,
                        db_market=db_market,
                        interval=eff_interval,
                        ppy=ppy,
                        rebalance_bars=r_v,
                        vol_target_ann=eff_vol_target,
                        gp_alpha=eff_gp_alpha,
                        exec_fee_rate=nominal_fee_rate,
                        max_gross=eff_max_gross,
                        allweather_ctx=allweather_ctx,
                    )
                    meta_cache_by_rebal[r_v] = np.asarray(m_res["bet_sizes"], dtype=np.float64)
                bet_v = meta_cache_by_rebal[r_v]

            led_v = _simulate_portfolio_ledger(
                aligned,
                mode=mode,
                long_only=long_only,
                primary_score=primary_score,
                hrp_sched=main_hrp_sched,
                db_market=db_market,
                interval=eff_interval,
                ppy=ppy,
                rebalance_bars=r_v,
                vol_target_ann=v_v,
                gp_alpha=eff_gp_alpha,
                exec_fee_rate=exec_fee_rate,
                max_gross=eff_max_gross,
                bet_sizes=bet_v,
                allweather_ctx=allweather_ctx,
            )
            variant_returns.append(led_v["net_returns"])

        ret_matrix = np.column_stack(variant_returns)
        cscv_raw = compute_cscv_pbo_and_cpcv(
            ret_matrix,
            n_blocks=8,
            purge_bars=max(5, eff_rebal),
            embargo_bars=max(5, eff_rebal),
            periods_per_year=ppy,
        )
        cscv_pbo = {k: (float(v) if isinstance(v, np.floating) else (int(v) if isinstance(v, np.integer) else v)) for k, v in cscv_raw.items()}
        cscv_pbo["n_variants"] = len(variant_returns)
    else:
        cscv_pbo = {
            "ok": False,
            "skipped": True,
            "pbo": None,
            "pbo_pct": None,
            "verdict": "SKIPPED",
            "n_variants": 0,
        }

    # 6) Deflated Sharpe Ratio（严格基于纯 OOS 逐期净收益的真实偏度、原始峰度与样本数）
    eff_n_trials = max(1, int(n_trials_audit), len(variant_grid) if run_pbo_audit else 1)
    if oos_stats["n_obs"] >= 2:
        dsr_res = compute_deflated_sharpe_ratio(
            oos_stats["sharpe"],
            n_obs=int(oos_stats["n_obs"]),
            n_trials=eff_n_trials,
            skewness=oos_stats["skewness"],
            kurtosis=oos_stats["kurtosis"],
            periods_per_year=ppy,
            is_annualized=True,
        )
    else:
        dsr_res = {
            "dsr_prob": 0.0,
            "dsr_pct": 0.0,
            "z_score": 0.0,
            "observed_sharpe": 0.0,
            "n_trials": eff_n_trials,
            "n_obs": int(oos_stats["n_obs"]),
            "verdict": "INSUFFICIENT_OOS",
        }

    # 7) 2× 摩擦压力测试（以 2.0 * slippage_mult 独立复跑主策略；保证同一交易路径下严格加倍摩擦）
    if run_stress_2x:
        exec_fee_rate_2x = eff_fee_bps * 1e-4 * (2.0 * eff_slippage_mult)
        s2_ledger = _simulate_portfolio_ledger(
            aligned,
            mode=mode,
            long_only=long_only,
            primary_score=primary_score,
            hrp_sched=main_hrp_sched,
            db_market=db_market,
            interval=eff_interval,
            ppy=ppy,
            rebalance_bars=eff_rebal,
            vol_target_ann=eff_vol_target,
            gp_alpha=eff_gp_alpha,
            exec_fee_rate=exec_fee_rate_2x,
            max_gross=eff_max_gross,
            bet_sizes=main_bet_sizes,
            allweather_ctx=allweather_ctx,
        )
        s2_net = s2_ledger["net_returns"]
        s2_tv = s2_ledger["turnovers"]
        s2_oos = _compute_segment_metrics(s2_net[oos_split_idx:], s2_tv[oos_split_idx:], ppy)
        s2_full = _compute_segment_metrics(s2_net, s2_tv, ppy)
        stress_2x: dict[str, Any] = {
            "slippage_mult": round(2.0 * eff_slippage_mult, 4),
            "effective_fee_bps": round(eff_fee_bps * 2.0 * eff_slippage_mult, 4),
            "oos_net_return_pct": round(s2_oos["net_return_pct"], 2),
            "oos_sharpe": round(s2_oos["sharpe"], 3),
            "oos_max_dd_pct": round(s2_oos["max_dd_pct"], 2),
            "full_net_return_pct": round(s2_full["net_return_pct"], 2),
            "full_sharpe": round(s2_full["sharpe"], 3),
            "bankrupt": bool(s2_ledger["bankrupt"]),
            "passed": bool(
                (not bool(s2_ledger["bankrupt"]))
                and s2_oos["net_return_pct"] > 0.0
                and s2_oos["sharpe"] > 0.0
            ),
        }
    else:
        stress_2x = {
            "skipped": True,
            "slippage_mult": round(2.0 * eff_slippage_mult, 4),
            "effective_fee_bps": round(eff_fee_bps * 2.0 * eff_slippage_mult, 4),
            "oos_net_return_pct": None,
            "oos_sharpe": None,
            "oos_max_dd_pct": None,
            "full_net_return_pct": None,
            "full_sharpe": None,
            "bankrupt": False,
            "passed": None,
        }

    gross_series = np.sum(np.abs(weights_hist), axis=1)
    safe_col_mask = (
        allweather_ctx["safe_col_mask"]
        if allweather_ctx is not None
        else np.asarray(
            [_canonical_base_symbol(sym) in SAFE_HAVEN_SYMBOLS for sym in aligned["symbols"]],
            dtype=bool,
        )
    )
    avg_safe_haven_weight = (
        float(np.mean(np.sum(np.abs(weights_hist[:, safe_col_mask]), axis=1)))
        if np.any(safe_col_mask)
        else 0.0
    )

    summary: dict[str, Any] = {
        "is_sharpe": round(is_stats["sharpe"], 3),
        "is_net_return_pct": round(is_stats["net_return_pct"], 2),
        "is_cagr_pct": round(is_stats["cagr_pct"], 2),
        "is_max_dd_pct": round(is_stats["max_dd_pct"], 2),
        "is_calmar": round(is_stats["calmar"], 3),
        "is_annual_turnover": round(is_stats["annual_turnover"], 2),
        "oos_sharpe": round(oos_stats["sharpe"], 3),
        "oos_net_return_pct": round(oos_stats["net_return_pct"], 2),
        "oos_cagr_pct": round(oos_stats["cagr_pct"], 2),
        "oos_max_dd_pct": round(oos_stats["max_dd_pct"], 2),
        "oos_calmar": round(oos_stats["calmar"], 3),
        "oos_annual_turnover": round(oos_stats["annual_turnover"], 2),
        "oos_skewness": round(oos_stats["skewness"], 3),
        "oos_kurtosis": round(oos_stats["kurtosis"], 3),
        "full_sharpe": round(full_stats["sharpe"], 3),
        "full_net_return_pct": round(full_stats["net_return_pct"], 2),
        "full_cagr_pct": round(full_stats["cagr_pct"], 2),
        "full_max_dd_pct": round(full_stats["max_dd_pct"], 2),
        "full_calmar": round(full_stats["calmar"], 3),
        "full_annual_turnover": round(full_stats["annual_turnover"], 2),
        "total_turnover": round(float(np.sum(turnovers)), 3),
        "total_fee_drag_pct": round(float(np.sum(main_ledger["fee_drags"])) * 100.0, 2),
        "total_funding_pnl_pct": round(float(np.sum(main_ledger["funding_pnls"])) * 100.0, 2),
        "avg_gross_exposure": round(float(np.mean(gross_series)), 4),
        "max_gross_exposure": round(float(np.max(gross_series)), 4),
        "avg_safe_haven_weight": round(avg_safe_haven_weight, 4),
        "min_weight_actual": round(float(np.min(weights_hist)), 6),
        "max_weight_actual": round(float(np.max(weights_hist)), 6),
        "hrp_avg_effective_n": round(float(main_hrp_eff_n), 3),
        "gp_alpha": round(float(eff_gp_alpha), 4),
        "gp_kappa": round(float(gp_kappa), 4),
        "oi_coverage_pct": round(oi_coverage_pct, 2),
        "oi_crowding_enabled": oi_crowding_enabled,
        "macro_pit_active": macro_pit_active,
        "macro_stress_bar_ratio": round(macro_stress_bar_ratio, 4),
        "ortho_corr_before": (
            round(float(sig_bundle["ortho_corr_before"]), 4)
            if sig_bundle["ortho_corr_before"] is not None
            else None
        ),
        "ortho_corr_after": (
            round(float(sig_bundle["ortho_corr_after"]), 4)
            if sig_bundle["ortho_corr_after"] is not None
            else None
        ),
        "meta_avg_bet_size": (
            round(float(main_meta_res["avg_bet_size"]), 4)
            if main_meta_res is not None
            else None
        ),
        "meta_n_refits": (
            int(main_meta_res["n_refits"])
            if main_meta_res is not None
            else None
        ),
        "meta_active_ratio": (
            round(float(main_meta_res["active_ratio"]), 4)
            if main_meta_res is not None
            else None
        ),
        "bankrupt": bool(main_ledger["bankrupt"]),
    }

    net_returns_list = [float(x) for x in net_rets]
    timestamps_list = [int(x) for x in aligned["timestamps"]]

    return {
        "ok": True,
        "strategy_preset": preset,
        "market": str(market),
        "db_market": db_market,
        "interval": eff_interval,
        "periods_per_year": round(ppy, 2),
        "universe_size": n_syms,
        "symbols": list(aligned["symbols"]),
        "aligned_bars": t_len,
        "oos_split_idx": oos_split_idx,
        "oos_bars": oos_bars,
        "fee_bps_one_way": round(eff_fee_bps, 4),
        "execution_fee_mode": eff_fee_mode,
        "slippage_mult": round(eff_slippage_mult, 4),
        "rebalance_bars": eff_rebal,
        "vol_target_ann": round(eff_vol_target, 4),
        "use_hrp": bool(use_hrp),
        "use_meta_labeling": effective_meta,
        "oi_coverage_pct": round(oi_coverage_pct, 2),
        "oi_crowding_enabled": oi_crowding_enabled,
        "macro_pit_active": macro_pit_active,
        "macro_stress_bar_ratio": round(macro_stress_bar_ratio, 4),
        "bankrupt": bool(main_ledger["bankrupt"]),
        "summary": summary,
        "dsr": dsr_res,
        "cscv_pbo": cscv_pbo,
        "stress_2x": stress_2x,
        "net_returns": net_returns_list,
        "net_returns_series": list(net_returns_list),
        "timestamps_series": timestamps_list,
        "equity_curve": [float(x) for x in main_ledger["equity_curve"]],
        "target_weights_history": weights_hist,
    }


def _align_multi_pod_returns(
    pod_returns_map: Mapping[str, Sequence[float]],
    pod_timestamps_map: Mapping[str, Sequence[int]] | None,
) -> dict[str, Any]:
    """将多条 Pod 逐期收益按 UTC 日频复利聚合或等长索引对齐为 `(T, K)` 矩阵（严格因果零前视）。"""
    if not isinstance(pod_returns_map, Mapping) or len(pod_returns_map) < 2:
        return {"ok": False, "error": "Multi-Pod 母组合至少需要 2 条 Pod 收益序列"}

    pod_ids = sorted(str(k) for k in pod_returns_map.keys())
    raw_by_id: dict[str, Sequence[float]] = {str(k): v for k, v in pod_returns_map.items()}

    if pod_timestamps_map is None:
        lengths: set[int] = set()
        cols: list[np.ndarray] = []
        for pid in pod_ids:
            seq = raw_by_id[pid]
            if seq is None or len(seq) == 0:
                return {"ok": False, "error": f"Pod {pid!r} 收益序列为空"}
            arr = np.asarray([_safe_float(x, 0.0) for x in seq], dtype=np.float64)
            arr = np.clip(arr, -0.999999, 10.0)
            lengths.add(int(arr.size))
            cols.append(arr)
        if len(lengths) != 1:
            return {
                "ok": False,
                "error": f"未提供 pod_timestamps_map 时各 Pod 收益序列必须等长，当前长度集合: {sorted(lengths)}",
            }
        t_len = next(iter(lengths))
        if t_len < 10:
            return {"ok": False, "error": f"Pod 序列长度仅 {t_len}，至少需要 10 期"}
        pod_mat = np.column_stack(cols)
        listed_mask = np.ones((t_len, len(pod_ids)), dtype=bool)
        return {
            "ok": True,
            "pod_ids": pod_ids,
            "pod_mat": pod_mat,
            "listed_mask": listed_mask,
            "alignment_mode": "index_aligned",
            "aligned_timestamps": None,
        }

    if not isinstance(pod_timestamps_map, Mapping):
        return {"ok": False, "error": "pod_timestamps_map 必须为映射类型或 None"}

    ts_by_id: dict[str, Sequence[int]] = {str(k): v for k, v in pod_timestamps_map.items()}
    daily_maps: dict[str, dict[int, float]] = {}
    first_days: dict[str, int] = {}
    last_days: dict[str, int] = {}

    for pid in pod_ids:
        rets = raw_by_id[pid]
        tss = ts_by_id.get(pid)
        if rets is None or tss is None:
            return {"ok": False, "error": f"Pod {pid!r} 缺少收益或时间戳序列"}
        if len(rets) != len(tss) or len(rets) == 0:
            return {
                "ok": False,
                "error": f"Pod {pid!r} 收益长度 ({len(rets)}) 与时间戳长度 ({len(tss)}) 不匹配或为空",
            }
        pairs: list[tuple[int, float]] = []
        for raw_ts, raw_r in zip(tss, rets):
            try:
                ts_int = int(float(raw_ts))
            except (TypeError, ValueError):
                continue
            if abs(ts_int) >= 1_000_000_000_000:
                ts_int = ts_int // 1000
            r_val = max(-0.999999, min(10.0, _safe_float(raw_r, 0.0)))
            pairs.append((ts_int, r_val))
        if not pairs:
            return {"ok": False, "error": f"Pod {pid!r} 无有效时间戳数据"}

        pairs.sort(key=lambda item: item[0])
        day_comp: dict[int, float] = {}
        for ts_sec, r_val in pairs:
            day_id = ts_sec // 86400
            prev_eq = day_comp.get(day_id, 1.0)
            day_comp[day_id] = prev_eq * (1.0 + r_val)
        daily_ret_map = {d: max(-0.999999, eq - 1.0) for d, eq in day_comp.items()}
        daily_maps[pid] = daily_ret_map
        first_days[pid] = min(daily_ret_map.keys())
        last_days[pid] = max(daily_ret_map.keys())

    # 取至少 2 条 Pod 同时已启动的公共重叠区间并集日历（缺失休市日收益填 0.0，零丢失加密周末收益）
    sorted_starts = sorted(first_days.values())
    sorted_ends = sorted(last_days.values())
    start_day = sorted_starts[1]
    end_day = sorted_ends[-2]
    if start_day > end_day:
        return {"ok": False, "error": "各 Pod 有效 UTC 日期区间无公共重叠"}

    aligned_days = sorted(
        {
            d
            for dm in daily_maps.values()
            for d in dm.keys()
            if start_day <= d <= end_day
        }
    )
    t_len = len(aligned_days)
    if t_len < 10:
        return {"ok": False, "error": f"UTC 日频对齐后仅 {t_len} 天，至少需要 10 天"}

    n_pods = len(pod_ids)
    pod_mat = np.zeros((t_len, n_pods), dtype=np.float64)
    listed_mask = np.zeros((t_len, n_pods), dtype=bool)
    for j, pid in enumerate(pod_ids):
        dm = daily_maps[pid]
        f_day = first_days[pid]
        l_day = last_days[pid]
        for i, day_id in enumerate(aligned_days):
            if f_day <= day_id <= l_day:
                listed_mask[i, j] = True
            if day_id in dm:
                pod_mat[i, j] = dm[day_id]

    return {
        "ok": True,
        "pod_ids": pod_ids,
        "pod_mat": pod_mat,
        "listed_mask": listed_mask,
        "alignment_mode": "utc_daily_union_overlap",
        "aligned_timestamps": [int(d * 86400) for d in aligned_days],
    }


def _simulate_multi_pod_hrp(
    pod_mat: np.ndarray,
    listed_mask: np.ndarray,
    *,
    rebalance_bars: int,
    vol_window: int,
    max_weight: float = 0.80,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """严格因果 Multi-Pod HRP 权重调度与 `t+1` 执行账本（零协方差求逆、零前视）。"""
    t_len, n_pods = pod_mat.shape
    rebal = max(1, int(rebalance_bars))
    v_win = max(5, int(vol_window))
    min_hist_obs = min(10, max(5, v_win // 2))

    weights_hist = np.zeros((t_len, n_pods), dtype=np.float64)
    port_rets = np.zeros(t_len, dtype=np.float64)
    turnovers = np.zeros(t_len, dtype=np.float64)
    last_w = np.zeros(n_pods, dtype=np.float64)

    for t in range(t_len):
        # 1) 严格 t+1 执行：时刻 t 的组合收益由上一期权重 w[t-1] 乘以当期各 Pod 收益得到
        if t > 0:
            port_rets[t] = float(np.dot(last_w, pod_mat[t]))

        # 2) 在时刻 t 收盘更新目标权重 w[t]（仅读取 pod_mat[t - vol_window : t]，严格不含 t 与未来）
        active_mask = listed_mask[t]
        active_idx = np.flatnonzero(active_mask)
        w_t = np.zeros(n_pods, dtype=np.float64)

        if active_idx.size == 1:
            w_t[active_idx[0]] = 1.0
        elif active_idx.size >= 2:
            if t < v_win:
                w_t[active_idx] = 1.0 / float(active_idx.size)
            elif ((t - v_win) % rebal == 0) or float(np.sum(last_w)) <= 1e-12:
                hist_listed = np.sum(listed_mask[t - v_win : t][:, active_idx], axis=0)
                ok_local = hist_listed >= min_hist_obs
                if int(np.sum(ok_local)) >= 2:
                    sub_idx = active_idx[ok_local]
                    win = np.nan_to_num(
                        pod_mat[t - v_win : t][:, sub_idx],
                        nan=0.0,
                        posinf=0.0,
                        neginf=0.0,
                    )
                    hrp_res = compute_hrp_weights(
                        win,
                        linkage_method="ward",
                        min_weight=0.0,
                        max_weight=max_weight,
                    )
                    w_sub = np.asarray(hrp_res["weights"], dtype=np.float64)
                    w_sub = np.maximum(0.0, np.nan_to_num(w_sub, nan=0.0, posinf=0.0, neginf=0.0))
                    s_sub = float(np.sum(w_sub))
                    if s_sub > 1e-12:
                        w_t[sub_idx] = w_sub / s_sub
                    else:
                        w_t[active_idx] = 1.0 / float(active_idx.size)
                else:
                    w_t[active_idx] = 1.0 / float(active_idx.size)
            else:
                w_hold = np.where(active_mask, last_w, 0.0)
                s_hold = float(np.sum(w_hold))
                if s_hold > 1e-12:
                    w_t = w_hold / s_hold
                else:
                    w_t[active_idx] = 1.0 / float(active_idx.size)

        turnovers[t] = float(np.sum(np.abs(w_t - last_w)))
        weights_hist[t] = w_t
        last_w = w_t

    return weights_hist, port_rets, turnovers


def _build_multi_pod_neighborhood_grid(
    vol_window: int,
    rebalance_bars: int,
) -> list[tuple[int, int]]:
    """构造 Multi-Pod 9 邻域 `(vol_window, rebalance_bars)` 网格供 CSCV/PBO 审计。"""
    v0 = max(5, int(vol_window))
    v_lo = max(5, int(round(v0 * 0.67)))
    if v_lo == v0:
        v_lo = max(5, v0 - 5)
    v_hi = max(v0 + 5, int(round(v0 * 1.5)))
    v_grid = sorted({v_lo, v0, v_hi})
    while len(v_grid) < 3:
        v_grid.append(v_grid[-1] + 10)

    r0 = max(1, int(rebalance_bars))
    if r0 <= 2:
        r_grid = [1, 2, 4]
    else:
        r_lo = max(1, int(round(r0 * 0.6)))
        if r_lo == r0:
            r_lo = max(1, r0 - 1)
        r_hi = max(r0 + 1, int(round(r0 * 1.6)))
        r_grid = sorted({r_lo, r0, r_hi})
        while len(r_grid) < 3:
            r_grid.append(r_grid[-1] + 2)

    return [(int(vw), int(rb)) for vw in v_grid[:3] for rb in r_grid[:3]]


def _compute_pod_correlation_array(pod_mat: np.ndarray) -> np.ndarray:
    """计算稳健的 Pod 间相关性二维数组（对角线严格 1.0，零方差列非对角安全归零）。"""
    n_pods = int(pod_mat.shape[1]) if pod_mat.ndim == 2 else 0
    corr = np.eye(n_pods, dtype=np.float64)
    if pod_mat.ndim == 2 and pod_mat.shape[0] >= 2 and n_pods >= 2:
        clean = np.nan_to_num(np.asarray(pod_mat, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
        centered = clean - np.mean(clean, axis=0, keepdims=True)
        norms = np.linalg.norm(centered, axis=0)
        for i in range(n_pods):
            for j in range(i + 1, n_pods):
                if norms[i] > 1e-12 and norms[j] > 1e-12:
                    c_ij = float(np.dot(centered[:, i], centered[:, j]) / (norms[i] * norms[j]))
                    c_ij = max(-1.0, min(1.0, c_ij))
                else:
                    c_ij = 0.0
                corr[i, j] = c_ij
                corr[j, i] = c_ij
    return corr


def _compute_pod_correlation_matrix(
    pod_mat: np.ndarray,
    pod_ids: Sequence[str],
) -> dict[str, dict[str, float]]:
    """计算稳健的 Pod 间相关性矩阵（纯 JSON dict[str, dict[str, float]]，零方差列安全归零）。"""
    n_pods = len(pod_ids)
    corr = _compute_pod_correlation_array(pod_mat)
    return {
        pod_ids[i]: {pod_ids[j]: round(float(corr[i, j]), 4) for j in range(n_pods)}
        for i in range(n_pods)
    }


def _compute_choueifaty_coignard_dr(
    ret_mat: np.ndarray,
    weights: np.ndarray,
    ppy: float,
) -> tuple[float, float, float]:
    """基于精确半正定样本协方差矩阵计算正统 Choueifaty-Coignard Diversification Ratio。

    公式：
        DR = (sum_i w_i * sigma_i) / sqrt(max(w^T Sigma w, 1e-18))
    当 w >= 0 且 Sigma 由同一批样本精确估计（对角方差 sigma_i^2 = Sigma_ii）时，
    由 Cauchy-Schwarz 不等式数学上恒满足 DR >= 1.0。

    返回:
        (dr, weighted_single_pod_vol_ann, portfolio_vol_ann)
    """
    mat = np.nan_to_num(np.asarray(ret_mat, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    if mat.ndim == 1:
        mat = mat[:, None]
    n_obs, n_pods = mat.shape
    if n_obs < 2 or n_pods == 0:
        return 1.0, 0.0, 0.0

    w = np.maximum(0.0, np.nan_to_num(np.asarray(weights, dtype=np.float64).reshape(-1), nan=0.0, posinf=0.0, neginf=0.0))
    if w.size != n_pods:
        w = np.full(n_pods, 1.0 / float(n_pods), dtype=np.float64)
    w_sum = float(np.sum(w))
    if w_sum > 1e-12:
        w = w / w_sum
    else:
        w = np.full(n_pods, 1.0 / float(n_pods), dtype=np.float64)

    cov = np.cov(mat, rowvar=False, ddof=1)
    cov = np.atleast_2d(np.asarray(cov, dtype=np.float64))
    cov = np.nan_to_num(cov, nan=0.0, posinf=0.0, neginf=0.0)
    cov = 0.5 * (cov + cov.T)

    diag_var = np.maximum(0.0, np.diag(cov))
    zero_diag = diag_var <= 1e-18
    if np.any(zero_diag):
        cov[zero_diag, :] = 0.0
        cov[:, zero_diag] = 0.0
    sigmas = np.sqrt(diag_var)

    sqrt_ppy = math.sqrt(max(1.0, float(ppy)))
    numer_bar = float(np.dot(w, sigmas))
    port_var_bar = float(w @ cov @ w)
    if not math.isfinite(port_var_bar) or port_var_bar < 0.0:
        port_var_bar = 0.0

    weighted_single_vol_ann = numer_bar * sqrt_ppy
    if numer_bar <= 1e-12:
        return 1.0, 0.0, 0.0

    if 0.0 < port_var_bar < 1e-18:
        denom_bar = math.sqrt(port_var_bar)
    else:
        denom_bar = math.sqrt(max(port_var_bar, 1e-18))

    port_vol_ann = denom_bar * sqrt_ppy
    dr = numer_bar / denom_bar
    # 仅修正 w >= 0 同源半正定矩阵下的极微小浮点舍入误差（如 1.0 - 1e-15），绝不掩盖真错误
    if 1.0 - 1e-9 <= dr < 1.0:
        dr = 1.0
    return float(dr), float(weighted_single_vol_ann), float(port_vol_ann)


def _run_multi_pod_cscv_and_dsr(
    pod_mat: np.ndarray,
    listed_mask: np.ndarray,
    port_rets: np.ndarray,
    oos_stats: Mapping[str, float],
    *,
    eff_rebal: int,
    eff_vol_win: int,
    eff_ppy: float,
    n_trials_audit: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """在指定 Multi-Pod 收益区间上独立运行 9 邻域 CSCV/PBO 与纯 OOS DSR 审计。"""
    nb_grid = _build_multi_pod_neighborhood_grid(eff_vol_win, eff_rebal)
    variant_rets: list[np.ndarray] = []
    for vw_v, rb_v in nb_grid:
        if vw_v == eff_vol_win and rb_v == eff_rebal:
            variant_rets.append(port_rets)
        else:
            _w_v, r_v, _tv_v = _simulate_multi_pod_hrp(
                pod_mat,
                listed_mask,
                rebalance_bars=rb_v,
                vol_window=vw_v,
                max_weight=0.80,
            )
            variant_rets.append(r_v)

    cscv_raw = compute_cscv_pbo_and_cpcv(
        np.column_stack(variant_rets),
        n_blocks=8,
        purge_bars=max(3, eff_rebal),
        embargo_bars=max(3, eff_rebal),
        periods_per_year=eff_ppy,
    )
    cscv_pbo: dict[str, Any] = {
        str(k): (
            bool(v)
            if isinstance(v, (bool, np.bool_))
            else (float(v) if isinstance(v, np.floating) else (int(v) if isinstance(v, np.integer) else v))
        )
        for k, v in cscv_raw.items()
    }
    cscv_pbo["n_variants"] = len(variant_rets)
    if not cscv_pbo.get("ok"):
        cscv_pbo.setdefault("pbo", None)
        cscv_pbo.setdefault("pbo_pct", None)
        cscv_pbo.setdefault("verdict", "INSUFFICIENT_SAMPLE")

    eff_n_trials = max(1, int(n_trials_audit), len(nb_grid))
    if int(oos_stats["n_obs"]) >= 2:
        dsr_raw = compute_deflated_sharpe_ratio(
            oos_stats["sharpe"],
            n_obs=int(oos_stats["n_obs"]),
            n_trials=eff_n_trials,
            skewness=oos_stats["skewness"],
            kurtosis=oos_stats["kurtosis"],
            periods_per_year=eff_ppy,
            is_annualized=True,
        )
        dsr_res: dict[str, Any] = {
            str(k): (
                bool(v)
                if isinstance(v, (bool, np.bool_))
                else (float(v) if isinstance(v, np.floating) else (int(v) if isinstance(v, np.integer) else v))
            )
            for k, v in dsr_raw.items()
        }
    else:
        dsr_res = {
            "dsr_prob": 0.0,
            "dsr_pct": 0.0,
            "z_score": 0.0,
            "observed_sharpe": 0.0,
            "n_trials": eff_n_trials,
            "n_obs": int(oos_stats["n_obs"]),
            "verdict": "INSUFFICIENT_OOS",
        }
    return cscv_pbo, dsr_res


def run_multi_pod_risk_parity_allocator(
    pod_returns_map: Mapping[str, Sequence[float]],
    *,
    pod_timestamps_map: Mapping[str, Sequence[int]] | None = None,
    rebalance_bars: int = 5,
    vol_window: int = 30,
    oos_ratio: float = 0.20,
    periods_per_year: float = 252.0,
    n_trials_audit: int = 12,
) -> dict[str, Any]:
    """Millennium / Citadel 风格 Multi-Pod 层次风险平价（HRP）母组合分配器。

    特点：
    - 支持跨市场/跨周期 Pod（如美股 5 天日频 + 加密 7 天 4h）按 UTC 日频复利对齐，休市日填 `0.0`；
    - 严格因果：从 `t = vol_window` 起每隔 `rebalance_bars` 步仅用 `pod_mat[t-vol_window:t]`
      调用 `compute_hrp_weights(..., max_weight=0.80)` 分配权重（零协方差求逆、零前视），
      `t < vol_window` 等权预热，严格 `t+1` 执行 `port_ret[t] = sum(w[t-1] * pod_mat[t])`；
    - 正统共同重叠期 Choueifaty-Coignard 分散度比率 `diversification_ratio >= 1.0`、
      独立共同重叠期全量审计 `overlap_only_audit`、`current_causal_pod_weights`、
      80/20 OOS 绩效、纯 OOS DSR 与 9 邻域 CSCV/PBO（全部为纯 JSON 原生类型，零 ndarray 泄漏）。
    """
    eff_ppy = float(periods_per_year)
    if not math.isfinite(eff_ppy) or eff_ppy <= 0.0:
        raise ValueError(f"periods_per_year 必须为正有限数值，收到 {periods_per_year!r}")

    eff_rebal = max(1, int(rebalance_bars))
    eff_vol_win = max(5, int(vol_window))
    eff_oos_ratio = max(0.05, min(0.50, float(oos_ratio)))

    aligned = _align_multi_pod_returns(pod_returns_map, pod_timestamps_map)
    if not aligned.get("ok"):
        return {
            "ok": False,
            "error": str(aligned.get("error", "Multi-Pod 对齐失败")),
            "pod_ids": [],
        }

    pod_ids: list[str] = aligned["pod_ids"]
    pod_mat: np.ndarray = aligned["pod_mat"]
    listed_mask: np.ndarray = aligned["listed_mask"]
    alignment_mode: str = str(aligned["alignment_mode"])
    aligned_timestamps: list[int] | None = aligned["aligned_timestamps"]
    t_len, n_pods = pod_mat.shape

    weights_hist, port_rets, turnovers = _simulate_multi_pod_hrp(
        pod_mat,
        listed_mask,
        rebalance_bars=eff_rebal,
        vol_window=eff_vol_win,
        max_weight=0.80,
    )

    oos_split_idx = max(1, min(t_len - 1, int(t_len * (1.0 - eff_oos_ratio))))
    oos_bars = t_len - oos_split_idx

    is_stats = _compute_segment_metrics(port_rets[:oos_split_idx], turnovers[:oos_split_idx], eff_ppy)
    oos_stats = _compute_segment_metrics(port_rets[oos_split_idx:], turnovers[oos_split_idx:], eff_ppy)
    full_stats = _compute_segment_metrics(port_rets, turnovers, eff_ppy)

    # 全期平均活跃权重（保持向后兼容）
    active_weights = weights_hist[:-1] if t_len > 1 else weights_hist
    avg_w = np.mean(active_weights, axis=0)
    avg_w_sum = float(np.sum(avg_w))
    if avg_w_sum > 1e-12:
        avg_w = avg_w / avg_w_sum
    avg_pod_weights = {pod_ids[j]: round(float(avg_w[j]), 4) for j in range(n_pods)}

    # 最新严格因果 HRP 权重（取 weights_hist[-1]）
    w_latest = np.maximum(0.0, np.nan_to_num(weights_hist[-1], nan=0.0, posinf=0.0, neginf=0.0))
    w_latest_sum = float(np.sum(w_latest))
    if w_latest_sum > 1e-12:
        w_latest = w_latest / w_latest_sum
    current_causal_pod_weights = {pod_ids[j]: round(float(w_latest[j]), 6) for j in range(n_pods)}

    # 定位全 Pod 均在线的共同重叠期（若 < 3 天则 DR 口径安全退化为全有效行）
    raw_common_mask = np.all(listed_mask, axis=1)
    raw_common_days = int(np.sum(raw_common_mask))
    has_true_overlap = raw_common_days >= 3
    eff_common_mask = raw_common_mask if has_true_overlap else np.ones(t_len, dtype=bool)
    overlap_indices = np.flatnonzero(eff_common_mask)
    overlap_mat_full = pod_mat[overlap_indices]

    # 共同重叠期精确 Choueifaty-Coignard Diversification Ratio（恒 >= 1.0）
    if overlap_indices.size >= 3:
        dr_ret_mat = overlap_mat_full[1:]
        w_active_ov = weights_hist[overlap_indices[:-1]]
    else:
        dr_ret_mat = overlap_mat_full
        w_active_ov = weights_hist[overlap_indices]

    w_ov = np.maximum(0.0, np.mean(w_active_ov, axis=0))
    w_ov_sum = float(np.sum(w_ov))
    if w_ov_sum > 1e-12:
        w_ov = w_ov / w_ov_sum
    else:
        w_ov = np.full(n_pods, 1.0 / float(n_pods), dtype=np.float64)

    div_ratio, weighted_single_pod_vol_ann, portfolio_vol_ann = _compute_choueifaty_coignard_dr(
        dr_ret_mat,
        w_ov,
        eff_ppy,
    )
    corr_matrix = _compute_pod_correlation_matrix(dr_ret_mat, pod_ids)

    # 全期 9 邻域 CSCV/PBO 与纯 OOS DSR
    cscv_pbo, dsr_res = _run_multi_pod_cscv_and_dsr(
        pod_mat,
        listed_mask,
        port_rets,
        oos_stats,
        eff_rebal=eff_rebal,
        eff_vol_win=eff_vol_win,
        eff_ppy=eff_ppy,
        n_trials_audit=n_trials_audit,
    )

    # 独立共同重叠期全量审计（overlap_only_audit）
    if raw_common_days == t_len:
        overlap_only_audit: dict[str, Any] = {
            "ok": True,
            "overlap_days": int(t_len),
            "overlap_oos_bars": int(oos_bars),
            "oos_sharpe": round(oos_stats["sharpe"], 3),
            "is_sharpe": round(is_stats["sharpe"], 3),
            "oos_net_return_pct": round(oos_stats["net_return_pct"], 2),
            "oos_max_dd_pct": round(oos_stats["max_dd_pct"], 2),
            "full_sharpe": round(full_stats["sharpe"], 3),
            "full_net_return_pct": round(full_stats["net_return_pct"], 2),
            "diversification_ratio": round(div_ratio, 4),
            "avg_pod_weights": dict(avg_pod_weights),
            "pod_correlation_matrix": {k: dict(v) for k, v in corr_matrix.items()},
            "dsr": dict(dsr_res),
            "cscv_pbo": dict(cscv_pbo),
        }
    elif has_true_overlap:
        ov_pod_mat = pod_mat[raw_common_mask]
        ov_len = int(ov_pod_mat.shape[0])
        ov_listed = np.ones((ov_len, n_pods), dtype=bool)

        ov_weights_hist, ov_port_rets, ov_turnovers = _simulate_multi_pod_hrp(
            ov_pod_mat,
            ov_listed,
            rebalance_bars=eff_rebal,
            vol_window=eff_vol_win,
            max_weight=0.80,
        )
        ov_oos_split_idx = max(1, min(ov_len - 1, int(ov_len * (1.0 - eff_oos_ratio))))
        ov_oos_bars = ov_len - ov_oos_split_idx

        ov_is_stats = _compute_segment_metrics(
            ov_port_rets[:ov_oos_split_idx], ov_turnovers[:ov_oos_split_idx], eff_ppy
        )
        ov_oos_stats = _compute_segment_metrics(
            ov_port_rets[ov_oos_split_idx:], ov_turnovers[ov_oos_split_idx:], eff_ppy
        )
        ov_full_stats = _compute_segment_metrics(ov_port_rets, ov_turnovers, eff_ppy)

        ov_active_w = ov_weights_hist[:-1] if ov_len > 1 else ov_weights_hist
        ov_avg_w = np.maximum(0.0, np.mean(ov_active_w, axis=0))
        ov_avg_w_sum = float(np.sum(ov_avg_w))
        if ov_avg_w_sum > 1e-12:
            ov_avg_w = ov_avg_w / ov_avg_w_sum
        else:
            ov_avg_w = np.full(n_pods, 1.0 / float(n_pods), dtype=np.float64)

        ov_dr_mat = ov_pod_mat[1:] if ov_len >= 3 else ov_pod_mat
        ov_dr, _ov_single_vol, _ov_port_vol = _compute_choueifaty_coignard_dr(
            ov_dr_mat,
            ov_avg_w,
            eff_ppy,
        )
        ov_corr = _compute_pod_correlation_matrix(ov_dr_mat, pod_ids)
        ov_cscv_pbo, ov_dsr = _run_multi_pod_cscv_and_dsr(
            ov_pod_mat,
            ov_listed,
            ov_port_rets,
            ov_oos_stats,
            eff_rebal=eff_rebal,
            eff_vol_win=eff_vol_win,
            eff_ppy=eff_ppy,
            n_trials_audit=n_trials_audit,
        )

        overlap_only_audit = {
            "ok": True,
            "overlap_days": int(ov_len),
            "overlap_oos_bars": int(ov_oos_bars),
            "oos_sharpe": round(ov_oos_stats["sharpe"], 3),
            "is_sharpe": round(ov_is_stats["sharpe"], 3),
            "oos_net_return_pct": round(ov_oos_stats["net_return_pct"], 2),
            "oos_max_dd_pct": round(ov_oos_stats["max_dd_pct"], 2),
            "full_sharpe": round(ov_full_stats["sharpe"], 3),
            "full_net_return_pct": round(ov_full_stats["net_return_pct"], 2),
            "diversification_ratio": round(ov_dr, 4),
            "avg_pod_weights": {pod_ids[j]: round(float(ov_avg_w[j]), 4) for j in range(n_pods)},
            "pod_correlation_matrix": ov_corr,
            "dsr": ov_dsr,
            "cscv_pbo": ov_cscv_pbo,
        }
    else:
        overlap_only_audit = {
            "ok": False,
            "error": f"全 Pod 共同重叠期仅 {raw_common_days} 天（至少需要 3 天）",
            "overlap_days": int(raw_common_days),
            "overlap_oos_bars": 0,
            "oos_sharpe": None,
            "is_sharpe": None,
            "oos_net_return_pct": None,
            "oos_max_dd_pct": None,
            "full_sharpe": None,
            "full_net_return_pct": None,
            "diversification_ratio": None,
            "avg_pod_weights": {},
            "pod_correlation_matrix": {},
            "dsr": {
                "dsr_prob": 0.0,
                "dsr_pct": 0.0,
                "z_score": 0.0,
                "observed_sharpe": 0.0,
                "n_trials": max(1, int(n_trials_audit)),
                "n_obs": 0,
                "verdict": "INSUFFICIENT_OVERLAP",
            },
            "cscv_pbo": {
                "ok": False,
                "pbo": None,
                "pbo_pct": None,
                "verdict": "INSUFFICIENT_OVERLAP",
                "n_variants": 0,
            },
        }

    eq_curve = np.cumprod(1.0 + np.clip(port_rets, -0.999999, 10.0))

    summary: dict[str, Any] = {
        "is_sharpe": round(is_stats["sharpe"], 3),
        "is_net_return_pct": round(is_stats["net_return_pct"], 2),
        "is_max_dd_pct": round(is_stats["max_dd_pct"], 2),
        "oos_sharpe": round(oos_stats["sharpe"], 3),
        "oos_net_return_pct": round(oos_stats["net_return_pct"], 2),
        "oos_cagr_pct": round(oos_stats["cagr_pct"], 2),
        "oos_max_dd_pct": round(oos_stats["max_dd_pct"], 2),
        "oos_calmar": round(oos_stats["calmar"], 3),
        "oos_skewness": round(oos_stats["skewness"], 3),
        "oos_kurtosis": round(oos_stats["kurtosis"], 3),
        "full_sharpe": round(full_stats["sharpe"], 3),
        "full_net_return_pct": round(full_stats["net_return_pct"], 2),
        "full_cagr_pct": round(full_stats["cagr_pct"], 2),
        "full_max_dd_pct": round(full_stats["max_dd_pct"], 2),
        "full_calmar": round(full_stats["calmar"], 3),
        "portfolio_vol_ann_pct": round(portfolio_vol_ann * 100.0, 3),
        "weighted_single_pod_vol_ann_pct": round(weighted_single_pod_vol_ann * 100.0, 3),
        "diversification_ratio": round(div_ratio, 4),
        "overlap_days": int(overlap_only_audit["overlap_days"]),
        "overlap_oos_sharpe": overlap_only_audit["oos_sharpe"],
        "overlap_diversification_ratio": overlap_only_audit["diversification_ratio"],
        "avg_pod_weights": avg_pod_weights,
        "pod_correlation_matrix": corr_matrix,
        "alignment_mode": alignment_mode,
        "aligned_bars": int(t_len),
        "oos_bars": int(oos_bars),
    }

    return {
        "ok": True,
        "pod_ids": list(pod_ids),
        "n_pods": int(n_pods),
        "alignment_mode": alignment_mode,
        "aligned_bars": int(t_len),
        "oos_split_idx": int(oos_split_idx),
        "oos_bars": int(oos_bars),
        "rebalance_bars": int(eff_rebal),
        "vol_window": int(eff_vol_win),
        "periods_per_year": round(eff_ppy, 2),
        "diversification_ratio": round(div_ratio, 4),
        "avg_pod_weights": avg_pod_weights,
        "current_causal_pod_weights": current_causal_pod_weights,
        "pod_correlation_matrix": corr_matrix,
        "overlap_only_audit": overlap_only_audit,
        "summary": summary,
        "dsr": dsr_res,
        "cscv_pbo": cscv_pbo,
        "portfolio_returns": [float(x) for x in port_rets],
        "equity_curve": [float(x) for x in eq_curve],
        "pod_weights_history": [[float(v) for v in row] for row in weights_hist],
        "aligned_timestamps": aligned_timestamps,
    }


def select_orthogonal_pods(
    pod_returns_map: Mapping[str, Sequence[float]],
    *,
    pod_timestamps_map: Mapping[str, Sequence[int]] | None = None,
    pod_scores: Mapping[str, float] | None = None,
    max_corr: float = 0.55,
) -> dict[str, Any]:
    """贪心去共线精选正交核心 Pod 集合（基于共同重叠期相关矩阵，纯 JSON 输出）。

    流程：
    1. 调用 `_align_multi_pod_returns` 对齐所有候选 Pod，在共同重叠期（若 >= 10 天，否则全有效期）
       计算相关性矩阵；
    2. 按 `pod_scores` 降序（缺省按有效上线期全期年化 Sharpe 降序，同分按 `pod_id` 字典序）确定性排序；
    3. 贪心遍历：若当前 Pod 与任一已选 Pod 的 `abs(corr) > max_corr` 则归入 `dropped_collinear_pods`，
       否则纳入 `selected_pod_ids`。
    """
    raw_thr = _safe_float(max_corr, math.nan)
    if not math.isfinite(raw_thr):
        return {
            "ok": False,
            "error": f"max_corr 必须为有限数值，收到 {max_corr!r}",
            "selected_pod_ids": [],
            "dropped_collinear_pods": [],
            "max_corr_threshold": 0.55,
            "selected_correlation_matrix": {},
            "full_correlation_matrix": {},
        }
    threshold = max(0.0, min(1.0, float(raw_thr)))

    aligned = _align_multi_pod_returns(pod_returns_map, pod_timestamps_map)
    if not aligned.get("ok"):
        return {
            "ok": False,
            "error": str(aligned.get("error", "Multi-Pod 对齐失败")),
            "selected_pod_ids": [],
            "dropped_collinear_pods": [],
            "max_corr_threshold": round(threshold, 4),
            "selected_correlation_matrix": {},
            "full_correlation_matrix": {},
        }

    pod_ids: list[str] = aligned["pod_ids"]
    pod_mat: np.ndarray = aligned["pod_mat"]
    listed_mask: np.ndarray = aligned["listed_mask"]

    common_mask = np.all(listed_mask, axis=1)
    corr_source = pod_mat[common_mask] if int(np.sum(common_mask)) >= 10 else pod_mat
    raw_corr = _compute_pod_correlation_array(corr_source)
    full_corr_matrix = {
        pod_ids[i]: {pod_ids[j]: round(float(raw_corr[i, j]), 4) for j in range(len(pod_ids))}
        for i in range(len(pod_ids))
    }

    # 确定性排序分：优先使用调用方传入的 pod_scores，缺省回退全期年化 Sharpe
    score_lookup = {str(k): v for k, v in pod_scores.items()} if isinstance(pod_scores, Mapping) else {}
    sqrt_252 = math.sqrt(252.0)
    resolved_scores: dict[str, float] = {}
    for j, pid in enumerate(pod_ids):
        if pid in score_lookup:
            sv = _safe_float(score_lookup[pid], math.nan)
            if math.isfinite(sv):
                resolved_scores[pid] = float(sv)
                continue
        col_mask = listed_mask[:, j]
        col = pod_mat[col_mask, j] if int(np.sum(col_mask)) >= 2 else pod_mat[:, j]
        if col.size >= 2:
            sd = float(np.std(col, ddof=1))
            mu = float(np.mean(col))
            resolved_scores[pid] = (mu / sd) * sqrt_252 if sd > 1e-12 else 0.0
        else:
            resolved_scores[pid] = 0.0

    ordered_ids = sorted(pod_ids, key=lambda pid: (-resolved_scores[pid], pid))
    id_to_idx = {pid: idx for idx, pid in enumerate(pod_ids)}

    selected_pod_ids: list[str] = []
    dropped_collinear_pods: list[dict[str, Any]] = []
    for pid in ordered_ids:
        cur_idx = id_to_idx[pid]
        conflict_with: str | None = None
        conflict_corr = 0.0
        best_abs = -1.0
        for sel_id in selected_pod_ids:
            sel_idx = id_to_idx[sel_id]
            c_val = float(raw_corr[cur_idx, sel_idx])
            if abs(c_val) > threshold and abs(c_val) > best_abs:
                best_abs = abs(c_val)
                conflict_with = sel_id
                conflict_corr = c_val
        if conflict_with is not None:
            dropped_collinear_pods.append(
                {
                    "pod_id": pid,
                    "conflicted_with": conflict_with,
                    "corr": round(float(conflict_corr), 4),
                }
            )
        else:
            selected_pod_ids.append(pid)

    selected_corr_matrix = {
        pid_i: {pid_j: full_corr_matrix[pid_i][pid_j] for pid_j in selected_pod_ids}
        for pid_i in selected_pod_ids
    }

    return {
        "ok": True,
        "selected_pod_ids": selected_pod_ids,
        "dropped_collinear_pods": dropped_collinear_pods,
        "max_corr_threshold": float(threshold),
        "selected_correlation_matrix": selected_corr_matrix,
        "full_correlation_matrix": full_corr_matrix,
    }


def _parse_bar_timestamp_utc(raw_val: Any) -> int | None:
    """将 Bar/dict 中的时间戳或日期字段统一解析为 UTC 秒级整数时间戳。"""
    if raw_val is None:
        return None
    if isinstance(raw_val, dt.datetime):
        val_utc = raw_val.replace(tzinfo=dt.timezone.utc) if raw_val.tzinfo is None else raw_val.astimezone(dt.timezone.utc)
        return int(val_utc.timestamp())
    if isinstance(raw_val, dt.date):
        return int(dt.datetime(raw_val.year, raw_val.month, raw_val.day, tzinfo=dt.timezone.utc).timestamp())
    if isinstance(raw_val, bool):
        return None
    if isinstance(raw_val, (int, float, np.integer, np.floating)):
        fval = float(raw_val)
        if not math.isfinite(fval):
            return None
        ival = int(fval)
        if abs(ival) >= 10_000_000_000_000_000:
            return ival // 1_000_000_000
        if abs(ival) >= 10_000_000_000_000:
            return ival // 1_000_000
        if abs(ival) >= 1_000_000_000_000:
            return ival // 1_000
        return ival
    if isinstance(raw_val, str):
        text = raw_val.strip()
        if not text:
            return None
        try:
            fval = float(text)
            if math.isfinite(fval):
                return _parse_bar_timestamp_utc(fval)
        except ValueError:
            pass
        iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            parsed_dt = dt.datetime.fromisoformat(iso)
            return _parse_bar_timestamp_utc(parsed_dt)
        except ValueError:
            pass
        date_head = text[:10].replace("/", "-")
        try:
            parsed_d = dt.date.fromisoformat(date_head)
            return _parse_bar_timestamp_utc(parsed_d)
        except ValueError:
            return None
    return None


def _extract_live_bar_field(bar: Any, names: tuple[str, ...]) -> Any:
    """同时兼容 dict/Mapping 与 dataclass/普通对象，按字段优先级提取首个非空值。"""
    if isinstance(bar, Mapping):
        for key in names:
            if key in bar:
                val = bar[key]
                if val is not None and val != "":
                    return val
        return None
    for attr in names:
        val = getattr(bar, attr, None)
        if val is not None and val != "":
            return val
    return None


def _normalize_live_bars_map(
    bars_map: Mapping[str, Sequence[Any]],
) -> dict[str, list[dict[str, Any]]]:
    """将美股执行器传入的 `bars_map`（兼容 dict 与 Bar dataclass）标准化为机构回测面板格式。"""
    if not isinstance(bars_map, Mapping) or not bars_map:
        return {}

    panel: dict[str, list[dict[str, Any]]] = {}
    for raw_sym, seq in bars_map.items():
        sym = str(raw_sym or "").strip()
        if not sym or not seq:
            continue
        rows: list[dict[str, Any]] = []
        for bar in seq:
            raw_t = _extract_live_bar_field(bar, ("t", "ts", "timestamp", "time", "date", "dt"))
            t_sec = _parse_bar_timestamp_utc(raw_t)
            if t_sec is None:
                continue
            # 保留成交限制和原始量价别名，兼容未提供成交量的旧行情。
            row: dict[str, Any] = {"t": int(t_sec)}
            for key in ("c", "close", "v", "volume", "halted", "suspended", "tradable"):
                if isinstance(bar, Mapping):
                    if key in bar:
                        row[key] = bar[key]
                elif hasattr(bar, key):
                    row[key] = getattr(bar, key)

            raw_fr = _extract_live_bar_field(bar, ("funding_rate", "fr", "fundingRate"))
            if raw_fr is not None:
                fr_val = _safe_float(raw_fr, math.nan)
                if math.isfinite(fr_val):
                    row["funding_rate"] = float(fr_val)

            raw_oi_usd = _extract_live_bar_field(bar, ("oi_usd", "open_interest_usd", "openInterestUsd"))
            if raw_oi_usd is not None:
                oi_usd_val = _safe_float(raw_oi_usd, math.nan)
                if math.isfinite(oi_usd_val) and oi_usd_val >= 0.0:
                    row["oi_usd"] = float(oi_usd_val)

            raw_oi = _extract_live_bar_field(bar, ("oi", "open_interest", "openInterest"))
            if raw_oi is not None:
                oi_val = _safe_float(raw_oi, math.nan)
                if math.isfinite(oi_val) and oi_val >= 0.0:
                    row["oi"] = float(oi_val)

            rows.append(row)
        if rows:
            panel[sym] = rows
    return panel


def compute_live_allweather_hrp_target_weights(
    bars_map: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    vol_target_ann: float = 0.10,
    max_positions: int = 12,
    rebalance_bars: int = 10,
    macro_pit_series: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, float]:
    """同源实时计算 Bridgewater × Antonacci All-Weather 避风港 HRP 目标权重（纯多头、零未来函数）。

    特点：
    - 同时兼容美股执行器传入的 `dict` K 线与 `Bar` dataclass 对象（自动解析 `date`/`timestamp`/`t`/`ts`）；
    - 100% 复用 `bridgewater_antonacci_allweather` 的严格因果信号、风险篮子 HRP、波动率目标与
      `SHY/IEF/TLT/GLD` 避风港泊车（以及可选 PIT 宏观信用曲线滤网），提取最后一期 `weights_hist[-1]`；
    - 仅保留 `w > 1e-4` 的正多头标的；若超 `max_positions` 则取权重最大的 `max_positions` 只并维持
      原目标总敞口不变且硬封顶 `<= 1.0`（低敞口防御权重绝不强行拉回 1.0）。
    """
    panel = _normalize_live_bars_map(bars_map)
    if len(panel) < 2 or len(panel) != len(bars_map):
        return {}
    latest = [max(rows, key=lambda row: row["t"]) for rows in panel.values()]
    if len({row["t"] for row in latest}) != 1 or any(
        ("c" not in row and "close" not in row) or not _can_trade_bar(row) for row in latest
    ):
        return {}

    eff_vol = max(0.02, _safe_float(vol_target_ann, 0.10))
    eff_rebal = max(1, int(rebalance_bars))
    cap_positions = max(1, int(max_positions))

    res = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="bridgewater_antonacci_allweather",
        market="tradfi_50",
        interval="1d",
        execution_fee_mode="taker",
        rebalance_bars=eff_rebal,
        vol_target_ann=eff_vol,
        use_hrp=True,
        use_meta_labeling=False,
        run_pbo_audit=False,
        run_stress_2x=False,
        macro_pit_series=macro_pit_series,
    )
    if not res.get("ok"):
        return {}

    weights_hist = res.get("target_weights_history")
    symbols: list[str] = list(res.get("symbols") or [])
    if weights_hist is None or len(symbols) == 0:
        return {}

    w_arr = np.asarray(weights_hist, dtype=np.float64)
    if w_arr.ndim != 2 or w_arr.shape[0] == 0 or w_arr.shape[1] != len(symbols):
        return {}

    w_last = w_arr[-1]
    pos_items: list[tuple[str, float]] = [
        (symbols[j], float(w_last[j]))
        for j in range(len(symbols))
        if math.isfinite(float(w_last[j])) and float(w_last[j]) > 1e-4
    ]
    if not pos_items:
        return {}

    orig_gross = min(1.0, sum(w for _, w in pos_items))
    pos_items.sort(key=lambda kv: (-kv[1], kv[0]))

    if len(pos_items) > cap_positions:
        kept = pos_items[:cap_positions]
        kept_sum = sum(w for _, w in kept)
        if kept_sum > 1e-12:
            # 维持原目标总敞口 orig_gross（绝不将低敞口防御权重拉回 1.0），且硬封顶 <= 1.0
            scale = orig_gross / kept_sum
            pos_items = [(sym, w * scale) for sym, w in kept]
        else:
            pos_items = []
    else:
        cur_sum = sum(w for _, w in pos_items)
        if cur_sum > 1.0 and cur_sum > 1e-12:
            scale = 1.0 / cur_sum
            pos_items = [(sym, w * scale) for sym, w in pos_items]

    out: dict[str, float] = {}
    for sym, w in pos_items:
        rw = round(float(w), 6)
        if rw > 1e-4:
            out[sym] = rw

    if not out:
        return {}

    # 防四舍五入产生 1.000002 等极微小浮点溢出，确保精确满足 sum(out.values()) <= min(1.0, orig_gross + 1e-6)
    max_allowed = min(1.0, orig_gross)
    tot = sum(out.values())
    if tot > max_allowed + 1e-9:
        excess = tot - max_allowed
        top_sym = max(out.keys(), key=lambda s: (out[s], s))
        adj = round(max(0.0, out[top_sym] - excess), 6)
        if adj > 1e-4:
            out[top_sym] = adj
        else:
            out.pop(top_sym, None)
    while sum(out.values()) > 1.0:
        top_sym = max(out.keys(), key=lambda s: (out[s], s))
        out[top_sym] = round(max(0.0, out[top_sym] - 1e-6), 6)
        if out[top_sym] <= 1e-4:
            out.pop(top_sym, None)
            if not out:
                break

    return out


def _empty_live_crypto_meta_carry_result(
    error: str,
    *,
    bars_used: int = 0,
    symbols_evaluated: int = 0,
    as_of_ts: int | None = None,
    oi_coverage_pct: float = 0.0,
    oi_crowding_enabled: bool = False,
) -> dict[str, Any]:
    return {
        "ok": False,
        "target_weights": {},
        "long_weights": {},
        "short_weights": {},
        "gross_exposure": 0.0,
        "net_exposure": 0.0,
        "effective_n": 0.0,
        "oi_coverage_pct": round(float(oi_coverage_pct), 2),
        "oi_crowding_enabled": bool(oi_crowding_enabled),
        "meta_active": False,
        "bars_used": int(bars_used),
        "symbols_evaluated": int(symbols_evaluated),
        "as_of_ts": int(as_of_ts) if as_of_ts is not None else None,
        "preset": "lopez_meta_crypto_carry_trend",
        "error": str(error),
    }


def compute_live_crypto_meta_carry_weights(
    bars_map: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    interval: str = "4h",
    rebalance_bars: int = 4,
    vol_target_ann: float = 0.15,
    max_gross: float = 1.0,
    gp_alpha: float | None = 0.35,
    use_meta_sizer: bool = True,
    use_oi_crowding: bool = False,
) -> dict[str, Any]:
    """加密 H_MS04 (`lopez_meta_crypto_carry_trend`) 100% 同源实时权重出口函数（零未来函数）。

    100% 复用回测主引擎流水线：
    `_normalize_live_bars_map -> _align_institutional_panel -> _prepare_preset_signals("lopez_meta_crypto_carry_trend") ->`
    `_compute_hrp_schedule -> (_run_meta_sizer_for_variant) -> _simulate_portfolio_ledger`，
    确保末期权重与 `run_institutional_portfolio_backtest` 在同等参数下逐位严格一致。
    """
    try:
        panel = _normalize_live_bars_map(bars_map)
        if len(panel) < 2:
            return _empty_live_crypto_meta_carry_result(
                f"有效加密标的仅 {len(panel)} 个，至少需要 2 个",
                symbols_evaluated=len(panel),
            )

        aligned = _align_institutional_panel(panel)
        if not aligned.get("ok"):
            return _empty_live_crypto_meta_carry_result(
                str(aligned.get("error") or "面板对齐失败"),
                symbols_evaluated=len(panel),
            )

        eff_interval = str(interval or "4h").strip().lower()
        eff_rebal = max(1, int(rebalance_bars))
        eff_vol_target = max(0.02, _safe_float(vol_target_ann, 0.15))
        raw_max_gross = _safe_float(max_gross, math.nan)
        if not math.isfinite(raw_max_gross) or raw_max_gross <= 0.0:
            return _empty_live_crypto_meta_carry_result(
                f"无效 max_gross={max_gross!r}，必须为正有限数值",
                bars_used=int(aligned["T"]),
                symbols_evaluated=int(aligned["N"]),
                as_of_ts=int(aligned["ts"][-1]) if int(aligned["T"]) > 0 else None,
            )
        eff_max_gross = max(0.05, float(raw_max_gross))

        db_market = "crypto"
        ppy = float(_bars_per_year(eff_interval, market=db_market))
        eff_fee_bps = resolve_execution_fee_bps(db_market, "maker_mixed")
        nominal_fee_rate = eff_fee_bps * 1e-4

        if gp_alpha is None:
            gp_kappa = float(derive_kappa_from_fee_bps(eff_fee_bps))
            eff_gp_alpha, _ = compute_gp_trading_rate(gp_kappa)
        else:
            raw_alpha = _safe_float(gp_alpha, math.nan)
            if not math.isfinite(raw_alpha):
                return _empty_live_crypto_meta_carry_result(
                    f"无效 gp_alpha={gp_alpha!r}",
                    bars_used=int(aligned["T"]),
                    symbols_evaluated=int(aligned["N"]),
                    as_of_ts=int(aligned["ts"][-1]) if int(aligned["T"]) > 0 else None,
                )
            eff_gp_alpha = max(0.0, min(1.0, float(raw_alpha)))

        sig_bundle = _prepare_preset_signals(
            aligned,
            strategy_preset="lopez_meta_crypto_carry_trend",
            db_market=db_market,
            interval=eff_interval,
            use_oi_crowding=bool(use_oi_crowding),
        )
        mode = str(sig_bundle["mode"])
        long_only = bool(sig_bundle["long_only"])
        primary_score: np.ndarray = sig_bundle["primary_score"]
        meta_features: np.ndarray | None = sig_bundle["fit_features"]
        oi_coverage_pct = float(sig_bundle.get("oi_coverage_pct", 0.0))
        oi_crowding_enabled = bool(sig_bundle.get("oi_crowding_enabled", False))

        hrp_sched, _hrp_eff_n = _compute_hrp_schedule(
            aligned["ret_1"],
            aligned["listed_mask"],
            aligned["observed_mask"],
            rebalance_bars=eff_rebal,
            use_hrp=True,
            asset_mask=None,
        )

        meta_res: dict[str, Any] | None = None
        bet_sizes: np.ndarray | None = None
        if bool(use_meta_sizer) and meta_features is not None:
            meta_res = _run_meta_sizer_for_variant(
                aligned,
                mode=mode,
                long_only=long_only,
                primary_score=primary_score,
                meta_features=meta_features,
                hrp_sched=hrp_sched,
                db_market=db_market,
                interval=eff_interval,
                ppy=ppy,
                rebalance_bars=eff_rebal,
                vol_target_ann=eff_vol_target,
                gp_alpha=eff_gp_alpha,
                exec_fee_rate=nominal_fee_rate,
                max_gross=eff_max_gross,
                allweather_ctx=None,
            )
            bet_sizes = np.asarray(meta_res["bet_sizes"], dtype=np.float64)

        ledger = _simulate_portfolio_ledger(
            aligned,
            mode=mode,
            long_only=long_only,
            primary_score=primary_score,
            hrp_sched=hrp_sched,
            db_market=db_market,
            interval=eff_interval,
            ppy=ppy,
            rebalance_bars=eff_rebal,
            vol_target_ann=eff_vol_target,
            gp_alpha=eff_gp_alpha,
            exec_fee_rate=nominal_fee_rate,
            max_gross=eff_max_gross,
            bet_sizes=bet_sizes,
            allweather_ctx=None,
        )

        symbols: list[str] = list(aligned["symbols"])
        t_len = int(aligned["T"])
        as_of_ts = int(aligned["ts"][-1]) if t_len > 0 else None
        if ledger.get("bankrupt"):
            return _empty_live_crypto_meta_carry_result(
                "模拟账本触发破产保护防线，目标权重已安全归零",
                bars_used=t_len,
                symbols_evaluated=len(symbols),
                as_of_ts=as_of_ts,
                oi_coverage_pct=oi_coverage_pct,
                oi_crowding_enabled=oi_crowding_enabled,
            )

        w_last = np.asarray(ledger["weights_hist"][-1], dtype=np.float64)
        tradable = {s for j, s in enumerate(symbols) if aligned["observed_mask"][-1, j]}
        blocked = sorted({str(s).strip() for s in bars_map} - tradable)
        if blocked:
            # 调度器会把缺少目标的持仓当作清仓指令，故暂停整轮，只保留研究账本的冻结估值。
            result = _empty_live_crypto_meta_carry_result(
                "末根行情缺失或不可交易，暂停本轮调仓",
                bars_used=t_len, symbols_evaluated=len(symbols), as_of_ts=as_of_ts,
                oi_coverage_pct=oi_coverage_pct, oi_crowding_enabled=oi_crowding_enabled,
            )
            result["blocked_symbols"] = blocked
            result["frozen_weights"] = {s: float(w_last[j]) for j, s in enumerate(symbols) if s not in tradable and w_last[j] != 0.0}
            return result
        target_weights: dict[str, float] = {}
        long_weights: dict[str, float] = {}
        short_weights: dict[str, float] = {}
        for j, sym in enumerate(symbols):
            w_val = float(w_last[j])
            if not math.isfinite(w_val) or abs(w_val) <= 1e-9:
                continue
            target_weights[sym] = w_val
            if w_val > 0.0:
                long_weights[sym] = w_val
            else:
                short_weights[sym] = w_val

        gross_exposure = float(sum(abs(w) for w in target_weights.values()))
        net_exposure = float(sum(target_weights.values()))
        if gross_exposure > 1e-12:
            hhi = float(sum((abs(w) / gross_exposure) ** 2 for w in target_weights.values()))
            effective_n = (1.0 / hhi) if hhi > 1e-12 else 0.0
        else:
            effective_n = 0.0

        meta_active = bool(meta_res is not None and int(meta_res.get("n_refits", 0)) > 0)
        return {
            "ok": True,
            "target_weights": target_weights,
            "long_weights": long_weights,
            "short_weights": short_weights,
            "gross_exposure": round(gross_exposure, 6),
            "net_exposure": round(net_exposure, 6),
            "effective_n": round(effective_n, 4),
            "oi_coverage_pct": round(oi_coverage_pct, 2),
            "oi_crowding_enabled": oi_crowding_enabled,
            "meta_active": meta_active,
            "bars_used": t_len,
            "symbols_evaluated": len(symbols),
            "as_of_ts": as_of_ts,
            "preset": "lopez_meta_crypto_carry_trend",
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        return _empty_live_crypto_meta_carry_result(f"{type(exc).__name__}: {exc}")
