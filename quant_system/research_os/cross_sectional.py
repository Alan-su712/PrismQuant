"""PrismQuant Research OS 2.0 — 多标的横截面（Cross-Sectional）与动量（TSMOM / CSMOM）双轨因子引擎。

核心能力：
1. 将多标的富数据（含真实主动买卖额、逐笔笔数、持仓量 OI、资金费率）按共同时间戳对齐为 (T × N) 面板张量；
2. 完整截面算子：cs_rank / cs_zscore / cs_demean / cs_neutralize（波动率/成交额中性化）；
3. 6 大核心截面与动量因子族：
   - csmom_vol_adj: 波动率归一化横截面动量 (CSMOM)
   - tsmom_multi: 多周期共振时序动量 (TSMOM)
   - orderflow_momentum: 真实主动买压驱动动量（拒绝裸 K 假突破）
   - oi_funding_momentum: 持仓量增仓 + 资金费率未过热动量
   - residual_momentum: 剔除市场基准 Beta 后的残差动量
   - micro_entropy_pulse: 成交笔数脉冲 × 香农熵压缩微结构因子
4. 严格截面统计检验：每期 t 横跨 N 个标的算 CS-RankIC_t -> Mean CS-IC / CS-ICIR / t-stat / 5 档分组净值 (Q1~Q5) /
   多空对冲净值 (Long Q5 - Short Q1) / 纯多头 CTA 优选组，并显式区分 80% 样本内 vs 20% 硬锁样本外盲测（OOS）。
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.research_os.hmm_regime import _bars_per_year
from quant_system.research_os.orderflow_features import extract_microstructure_features

CS_FACTOR_SPECS: list[dict[str, str]] = [
    {
        "id": "csmom_vol_adj",
        "name_cn": "波动率调节截面动量 (CSMOM)",
        "name_en": "Vol-Adjusted Cross-Sectional Momentum",
        "family": "cross_sectional",
        "desc_cn": "横跨全标的池比较 24 期风险调整动量排名，做多领涨强者、避开弱势拖油瓶。",
    },
    {
        "id": "tsmom_multi",
        "name_cn": "多周期共振时序动量 (TSMOM)",
        "name_en": "Multi-Horizon Time-Series Momentum",
        "family": "momentum",
        "desc_cn": "融合 8 / 24 / 72 三周期波动率归一化趋势动量，经典纯数学 CTA 核心引擎。",
    },
    {
        "id": "orderflow_momentum",
        "name_cn": "真实订单流驱动动量 (OFI-Mom)",
        "name_en": "Order-Flow Confirmed Momentum",
        "family": "orderflow",
        "desc_cn": "用真实主动买卖失衡与净买额确认趋势动量，过滤裸 K 假突破诱多。",
    },
    {
        "id": "oi_funding_momentum",
        "name_cn": "持仓量 + 资金费率健康动量 (OI-FR)",
        "name_en": "OI-Expansion & Healthy Funding Momentum",
        "family": "derivatives",
        "desc_cn": "奖励“价格走强 + 真实持仓量增仓 + 资金费率未过度拥挤”的持续性趋势。",
    },
    {
        "id": "residual_momentum",
        "name_cn": "剔除大盘 Beta 残差动量 (Resid-Mom)",
        "name_en": "Market-Neutral Residual Momentum",
        "family": "cross_sectional",
        "desc_cn": "剥离市场整体涨跌（Beta）后的特质 Alpha 动量，显著降低大盘系统性回撤。",
    },
    {
        "id": "micro_entropy_pulse",
        "name_cn": "成交笔数脉冲 × 熵压缩 (Micro-Pulse)",
        "name_en": "Trade-Count Surge × Entropy Compression",
        "family": "microstructure",
        "desc_cn": "结合逐笔活跃度脉冲与收益香农熵压缩，捕捉主力吸筹后的方向爆发。",
    },
]


def _rank_1d(arr: np.ndarray) -> np.ndarray:
    order = np.argsort(arr, kind="mergesort")
    ranks = np.empty_like(order, dtype=np.float64)
    ranks[order] = np.arange(1, arr.size + 1, dtype=np.float64)
    return ranks


def _spearman_1d(a: np.ndarray, b: np.ndarray) -> float:
    m = np.isfinite(a) & np.isfinite(b)
    if int(np.sum(m)) < 4:
        return math.nan
    rx = _rank_1d(a[m])
    ry = _rank_1d(b[m])
    sx, sy = float(np.std(rx)), float(np.std(ry))
    if sx <= 1e-12 or sy <= 1e-12:
        return 0.0
    return float(np.corrcoef(rx, ry)[0, 1])


def cs_rank(mat: np.ndarray) -> np.ndarray:
    """横截面百分位排名 [-1, +1]（严格按每期 t 独立计算，零前视泄漏）。"""
    T, N = mat.shape
    out = np.full((T, N), np.nan, dtype=np.float64)
    for t in range(T):
        row = mat[t]
        m = np.isfinite(row)
        k = int(np.sum(m))
        if k < 3:
            continue
        r = _rank_1d(row[m])
        out[t, m] = (2.0 * (r - 1.0) / max(1.0, k - 1.0)) - 1.0
    return out


def cs_zscore(mat: np.ndarray) -> np.ndarray:
    """横截面稳健 Z-Score（每期去均值除以标准差，截尾 [-3.5, 3.5]）。"""
    T, N = mat.shape
    out = np.full((T, N), np.nan, dtype=np.float64)
    for t in range(T):
        row = mat[t]
        m = np.isfinite(row)
        if int(np.sum(m)) < 3:
            continue
        vals = row[m]
        mu = float(np.mean(vals))
        sd = float(np.std(vals))
        if sd > 1e-12:
            out[t, m] = np.clip((vals - mu) / sd, -3.5, 3.5)
        else:
            out[t, m] = 0.0
    return out


def cs_neutralize(mat: np.ndarray, risk_exposure: np.ndarray) -> np.ndarray:
    """横截面线性中性化：每期将因子对风险暴露（如滚动波动率/成交额）做 OLS 回归取残差。"""
    T, N = mat.shape
    out = np.full((T, N), np.nan, dtype=np.float64)
    for t in range(T):
        y = mat[t]
        x = risk_exposure[t]
        m = np.isfinite(y) & np.isfinite(x)
        if int(np.sum(m)) < 4:
            out[t, np.isfinite(y)] = y[np.isfinite(y)]
            continue
        xm = x[m] - np.mean(x[m])
        ym = y[m] - np.mean(y[m])
        denom = float(np.sum(xm * xm))
        beta = float(np.sum(xm * ym) / denom) if denom > 1e-12 else 0.0
        out[t, m] = ym - beta * xm
    return out


def _align_universe_panel(panel_by_sym: Mapping[str, Sequence[dict[str, Any]]]) -> dict[str, Any]:
    """将多标的富数据按共同时间戳对齐成规则 (T × N) 面板张量。"""
    clean_syms = [s for s, bars in panel_by_sym.items() if bars and len(bars) >= 80]
    if len(clean_syms) < 4:
        return {"ok": False, "error": f"横截面分析至少需要 4 个有效标的，当前仅 {len(clean_syms)} 个"}

    # 取至少覆盖 75% 标的的时间戳，避免单个新上线币种把全池截短
    ts_counts: dict[int, int] = {}
    sym_maps: dict[str, dict[int, dict[str, Any]]] = {}
    for sym in clean_syms:
        m = {int(b["t"]): b for b in panel_by_sym[sym]}
        sym_maps[sym] = m
        for t in m:
            ts_counts[t] = ts_counts.get(t, 0) + 1

    min_cov = max(4, int(math.ceil(len(clean_syms) * 0.75)))
    common_ts = sorted([t for t, c in ts_counts.items() if c >= min_cov])
    if len(common_ts) < 80:
        return {"ok": False, "error": f"标的池共同对齐时间点仅 {len(common_ts)} 根，不足以进行截面分析"}

    T = len(common_ts)
    N = len(clean_syms)
    aligned_bars: dict[str, list[dict[str, Any]]] = {}
    feat_tensors: dict[str, np.ndarray] = {}

    field_names = [
        "close", "volume", "quote_vol", "ret_1", "ret_5", "ret_20", "rv_14",
        "orderflow_imbalance", "buy_ratio", "trade_count_z", "np_entropy",
        "buy_notional_duration", "oi", "oi_change_z", "funding_pressure", "taker_ls_z", "kaufman_er",
    ]
    for fn in field_names:
        feat_tensors[fn] = np.full((T, N), np.nan, dtype=np.float64)

    for j, sym in enumerate(clean_syms):
        s_map = sym_maps[sym]
        filled: list[dict[str, Any]] = []
        last_b: dict[str, Any] | None = None
        for t in common_ts:
            b = s_map.get(t)
            if b is not None:
                last_b = b
                filled.append(b)
            elif last_b is not None:
                # 缺口前向平推收盘价（成交量归零，防止虚构价格变动）
                filled.append({
                    **last_b,
                    "t": t,
                    "o": last_b["c"],
                    "h": last_b["c"],
                    "l": last_b["c"],
                    "v": 0.0,
                    "qv": 0.0,
                    "n": 0,
                    "tbv": 0.0,
                    "tbqv": 0.0,
                })
            else:
                first_any = panel_by_sym[sym][0]
                filled.append({**first_any, "t": t, "v": 0.0, "qv": 0.0, "n": 0, "tbv": 0.0, "tbqv": 0.0})
        aligned_bars[sym] = filled
        ex = extract_microstructure_features(filled)
        f = ex["fields"]
        for fn in field_names:
            if fn in f:
                feat_tensors[fn][:, j] = f[fn]

    return {
        "ok": True,
        "ts": np.array(common_ts, dtype=np.int64),
        "symbols": clean_syms,
        "T": T,
        "N": N,
        "tensors": feat_tensors,
        "aligned_bars": aligned_bars,
    }


def _rolling_log_ret(close_mat: np.ndarray, step: int) -> np.ndarray:
    T, N = close_mat.shape
    out = np.full((T, N), np.nan, dtype=np.float64)
    if step < T:
        out[step:] = np.log(np.maximum(close_mat[step:], 1e-12) / np.maximum(close_mat[:-step], 1e-12))
    return out


def _ema_2d(mat: np.ndarray, span: int) -> np.ndarray:
    T, N = mat.shape
    alpha = 2.0 / (max(1, int(span)) + 1.0)
    out = np.copy(np.nan_to_num(mat, nan=0.0))
    for t in range(1, T):
        out[t] = alpha * out[t] + (1.0 - alpha) * out[t - 1]
    return out


_TRADFI_ETF_SET: frozenset[str] = frozenset({
    "SPY", "QQQ", "IWM", "DIA", "TLT", "IEF", "SHY", "AGG", "BND", "LQD", "HYG",
    "GLD", "SLV", "IAU", "USO", "UNG", "VNQ", "EEM", "EFA", "FXI", "SOXX", "SMH",
    "ARKK", "XLK", "XLF", "XLE", "XLV", "XLI", "XLP", "XLY", "XLU", "XLB", "XLRE", "XLC",
})


def compute_cs_momentum_factors(panel: dict[str, Any], *, oos_split: int | None = None) -> dict[str, np.ndarray]:
    """在 (T × N) 富数据面板上计算 6 大核心截面与动量因子张量（严格因果，零前视，含 OI IS/OOS 一致性门控）。"""
    ten = panel["tensors"]
    close = ten["close"]
    ret_1 = np.nan_to_num(ten["ret_1"], nan=0.0)
    rv = np.maximum(np.nan_to_num(ten["rv_14"], nan=0.002), 0.0008)
    ofi = np.nan_to_num(ten["orderflow_imbalance"], nan=0.0)
    buy_dur = np.nan_to_num(ten["buy_notional_duration"], nan=0.0)
    oi_raw = np.nan_to_num(ten.get("oi", np.zeros_like(close)), nan=0.0)
    oi_z = np.nan_to_num(ten["oi_change_z"], nan=0.0)
    fr_bps = np.nan_to_num(ten["funding_pressure"], nan=0.0)
    trd_z = np.nan_to_num(ten["trade_count_z"], nan=0.0)
    ent = np.nan_to_num(ten["np_entropy"], nan=0.5)
    log_qv = np.log1p(np.maximum(np.nan_to_num(ten["quote_vol"], nan=0.0), 0.0))

    r8 = _rolling_log_ret(close, 8)
    r24 = _rolling_log_ret(close, 24)
    r72 = _rolling_log_ret(close, 72)

    # 1) 波动率调节横截面动量（对流动性中性化）
    csmom_raw = r24 / (rv * math.sqrt(24.0))
    csmom_vol_adj = cs_zscore(cs_neutralize(csmom_raw, log_qv))

    # 2) 多周期共振时序动量 (TSMOM)
    tsmom_raw = (
        0.30 * np.tanh(np.nan_to_num(r8, nan=0.0) / (rv * math.sqrt(8.0)))
        + 0.45 * np.tanh(np.nan_to_num(r24, nan=0.0) / (rv * math.sqrt(24.0)))
        + 0.25 * np.tanh(np.nan_to_num(r72, nan=0.0) / (rv * math.sqrt(72.0)))
    )
    tsmom_raw[:24] = np.nan

    # 3) 真实订单流驱动动量（主动买卖失衡平滑 × 风险调节动量）
    ofi_ema = _ema_2d(ofi, 8)
    of_mom_raw = 0.55 * cs_zscore(ofi_ema) + 0.25 * cs_zscore(_ema_2d(buy_dur, 6)) + 0.20 * cs_zscore(r8 / (rv * math.sqrt(8.0)))

    # 4) 持仓量增仓 + 费率未过热动量（若 80% 样本内真实 OI 覆盖 <25%，退化为全段一致的资金费率动量以防 OOS 特征漂移）
    T, N = close.shape
    eff_split = max(1, min(T, int(oos_split) if oos_split is not None else int(T * 0.80)))
    is_oi_cov = float(np.mean(oi_raw[:eff_split] > 1e-9))
    fr_penalty = np.maximum(0.0, fr_bps - 2.5) * 0.25
    mom_norm = np.nan_to_num(r24 / (rv * math.sqrt(24.0)), nan=0.0)
    if is_oi_cov >= 0.25:
        oi_fr_raw = cs_zscore(0.50 * _ema_2d(oi_z, 6) + 0.50 * mom_norm - fr_penalty)
    else:
        oi_fr_raw = cs_zscore(mom_norm - fr_penalty)

    # 5) 剔除等权大盘 Beta 后的残差动量
    mkt_ret = np.mean(ret_1, axis=1, keepdims=True)  # (T, 1)
    resid_ret = ret_1 - mkt_ret
    resid_cum = np.full((T, N), np.nan, dtype=np.float64)
    for t in range(24, T):
        seg = resid_ret[t - 23 : t + 1]
        sd = np.maximum(np.std(seg, axis=0), 0.0008)
        resid_cum[t] = np.sum(seg, axis=0) / (sd * math.sqrt(24.0))
    residual_momentum = cs_zscore(resid_cum)

    # 6) 逐笔脉冲 × 香农熵压缩
    micro_raw = cs_zscore(_ema_2d(trd_z, 5) * (1.0 - ent) * np.sign(ofi_ema + 1e-6))

    return {
        "csmom_vol_adj": csmom_vol_adj,
        "tsmom_multi": tsmom_raw,
        "orderflow_momentum": of_mom_raw,
        "oi_funding_momentum": oi_fr_raw,
        "residual_momentum": residual_momentum,
        "micro_entropy_pulse": micro_raw,
    }


def run_cross_sectional_momentum_analysis(
    panel_by_sym: Mapping[str, Sequence[dict[str, Any]]],
    *,
    factor_id: str = "csmom_vol_adj",
    forward_horizon: int = 8,
    interval: str = "15m",
    market: str = "crypto",
    oos_ratio: float = 0.20,
    fee_bps_one_way: float = 4.0,
) -> dict[str, Any]:
    """执行完整多标的截面 + 动量因子评估（含 80%/20% 样本内外对比、5 档分组净值曲线与全部 6 因子横向赛马榜）。"""
    panel = _align_universe_panel(panel_by_sym)
    if not panel.get("ok"):
        return panel

    T = panel["T"]
    N = panel["N"]
    ts = panel["ts"]
    syms = panel["symbols"]
    close = panel["tensors"]["close"]
    h = max(1, min(48, int(forward_horizon)))
    is_tradfi = str(market or "crypto").strip().lower().startswith(("tradfi", "us", "stock", "equity"))
    bpy = _bars_per_year(interval, market=market)
    horizon_warning = (
        "forward_horizon < 4 换手极高，仅供微结构自相关诊断，不可直接交易"
        if h < 4
        else None
    )

    if T < 100 + h:
        return {"ok": False, "error": f"多标的对齐后仅 {T} 根，至少需要 {100 + h} 根"}

    # 未来 h 期简单收益率矩阵（仅作评估目标，绝不泄漏进因子）
    fwd_ret = np.full((T, N), np.nan, dtype=np.float64)
    fwd_ret[:-h] = (close[h:] - close[:-h]) / np.maximum(close[:-h], 1e-12)

    oos_split = int(T * (1.0 - max(0.10, min(0.35, float(oos_ratio)))))
    all_factors = compute_cs_momentum_factors(panel, oos_split=oos_split)
    oi_mat_raw = np.nan_to_num(panel["tensors"].get("oi", np.zeros((T, N), dtype=np.float64)), nan=0.0)
    is_oi_cov_pct = round(float(np.mean(oi_mat_raw[:max(1, oos_split)] > 1e-9)) * 100.0, 1)
    oi_covariate_shift_guarded = bool((not is_tradfi) and is_oi_cov_pct < 25.0)

    # 美股资产分层去均值（ETF 与个股组内各自中性化，消除债券/大盘指数与个股混排偏移）
    etf_mask = np.array([str(s).upper() in _TRADFI_ETF_SET for s in syms], dtype=bool)
    eq_mask = ~etf_mask
    asset_group_neutralized = False
    if is_tradfi and int(np.sum(etf_mask)) >= 2 and int(np.sum(eq_mask)) >= 3:
        asset_group_neutralized = True
        for fid, fraw in list(all_factors.items()):
            f_adj = np.copy(fraw)
            for t in range(T):
                for grp_mask in (etf_mask, eq_mask):
                    vals = f_adj[t, grp_mask]
                    fin = np.isfinite(vals)
                    if int(np.sum(fin)) >= 2:
                        vals_c = np.copy(vals)
                        vals_c[fin] = vals_c[fin] - float(np.mean(vals_c[fin]))
                        f_adj[t, grp_mask] = vals_c
            all_factors[fid] = f_adj

    target_fid = factor_id if factor_id in all_factors else "csmom_vol_adj"

    def _score_factor(fmat: np.ndarray, start_t: int, end_t: int) -> dict[str, Any]:
        ics: list[float] = []
        ic_ts: list[int] = []
        for t in range(start_t, max(start_t, end_t - h)):
            ic_t = _spearman_1d(fmat[t], fwd_ret[t])
            if math.isfinite(ic_t):
                ics.append(ic_t)
                ic_ts.append(int(ts[t]))
        if len(ics) < 10:
            return {"mean_ic": 0.0, "icir": 0.0, "t_stat": 0.0, "pos_rate": 50.0, "ics": [], "ts": []}
        arr = np.array(ics, dtype=np.float64)
        mu = float(np.mean(arr))
        sd = float(np.std(arr))
        icir = mu / max(sd, 1e-6)
        if h > 1 and arr.size >= 6:
            u = arr - mu
            gamma0 = float(np.dot(u, u)) / arr.size
            nw_var = gamma0
            max_lag = min(h - 1, arr.size // 3)
            for lag in range(1, max_lag + 1):
                w_k = 1.0 - lag / (max_lag + 1.0)
                gamma_k = float(np.dot(u[lag:], u[:-lag])) / arr.size
                nw_var += 2.0 * w_k * gamma_k
            eff_var = max(nw_var, 0.5 * gamma0, 1e-12)
            se = math.sqrt(eff_var / arr.size)
            t_stat = mu / max(se, 1e-6)
        else:
            t_stat = mu / max(sd / math.sqrt(arr.size), 1e-6)
        pos_rate = float(np.mean(arr > 0) * 100.0)
        return {
            "mean_ic": round(mu, 4),
            "icir": round(icir, 3),
            "t_stat": round(max(-30.0, min(30.0, t_stat)), 2),
            "pos_rate": round(pos_rate, 1),
            "ics": ics,
            "ts": ic_ts,
        }

    # 1) 6 大截面/动量因子横向赛马榜（严格仅依 80% 样本内符号定向与排序，绝不偷看 20% OOS）
    def _infer_is_direction(is_stats: dict[str, Any]) -> tuple[int, str]:
        if float(is_stats.get("mean_ic", 0.0)) <= -0.008 and float(is_stats.get("t_stat", 0.0)) <= -1.0:
            return -1, "reversal"
        return 1, "momentum"

    def _orient_stats(stats: dict[str, Any], sign: int) -> dict[str, Any]:
        if sign >= 0:
            return dict(stats)
        return {
            "mean_ic": round(-float(stats["mean_ic"]), 4),
            "icir": round(-float(stats["icir"]), 3),
            "t_stat": round(-float(stats["t_stat"]), 2),
            "pos_rate": round(100.0 - float(stats["pos_rate"]), 1),
            "ics": [-float(x) for x in (stats.get("ics") or [])],
            "ts": list(stats.get("ts") or []),
        }

    leaderboard: list[dict[str, Any]] = []
    direction_by_fid: dict[str, tuple[int, str]] = {}
    for spec in CS_FACTOR_SPECS:
        fid = spec["id"]
        fm = all_factors[fid]
        raw_is = _score_factor(fm, 24, oos_split)
        raw_oos = _score_factor(fm, oos_split, T)
        sign, dir_label = _infer_is_direction(raw_is)
        direction_by_fid[fid] = (sign, dir_label)
        is_s = _orient_stats(raw_is, sign)
        oos_s = _orient_stats(raw_oos, sign)
        applicable = not (is_tradfi and fid == "oi_funding_momentum")
        leaderboard.append({
            "id": fid,
            "name_cn": spec["name_cn"],
            "name_en": spec["name_en"],
            "family": spec["family"],
            "desc_cn": spec["desc_cn"],
            "applicable": applicable,
            "direction": dir_label,
            "direction_sign": sign,
            "raw_is_mean_ic": raw_is["mean_ic"],
            "raw_oos_mean_ic": raw_oos["mean_ic"],
            "is_mean_ic": is_s["mean_ic"],
            "is_icir": is_s["icir"],
            "is_t_stat": is_s["t_stat"],
            "is_pos_rate_pct": is_s["pos_rate"],
            "oos_mean_ic": oos_s["mean_ic"],
            "oos_icir": oos_s["icir"],
            "oos_t_stat": oos_s["t_stat"],
            "oos_pos_rate_pct": oos_s["pos_rate"],
        })
    leaderboard.sort(key=lambda r: (bool(r.get("applicable", True)), r["is_icir"], r["is_t_stat"]), reverse=True)

    # 2) 针对当前选定因子（按 80% 样本内已锁定的方向定向）计算按实际换手计费的 5 档与多空/CTA 毛净值与净净值
    target_sign, target_direction = direction_by_fid.get(target_fid, (1, "momentum"))
    fmat = all_factors[target_fid] * float(target_sign)
    q_cnt = min(5, max(3, N // 2))
    rebal_indices = list(range(24, T - h, h))
    q_eq = np.ones((len(rebal_indices) + 1, q_cnt), dtype=np.float64)
    q_gross_eq = np.ones((len(rebal_indices) + 1, q_cnt), dtype=np.float64)
    ls_eq = np.ones(len(rebal_indices) + 1, dtype=np.float64)
    ls_gross_eq = np.ones(len(rebal_indices) + 1, dtype=np.float64)
    gp_ls_eq = np.ones(len(rebal_indices) + 1, dtype=np.float64)
    gp_ls_gross_eq = np.ones(len(rebal_indices) + 1, dtype=np.float64)
    cta_top_eq = np.ones(len(rebal_indices) + 1, dtype=np.float64)
    cta_top_gross_eq = np.ones(len(rebal_indices) + 1, dtype=np.float64)
    bench_eq = np.ones(len(rebal_indices) + 1, dtype=np.float64)
    curve_ts = [int(ts[24])]
    curve_is_oos = [False]
    ls_rets_is: list[float] = []
    ls_rets_oos: list[float] = []
    gp_ls_rets_is: list[float] = []
    gp_ls_rets_oos: list[float] = []
    ls_turnovers: list[float] = []
    gp_ls_turnovers: list[float] = []
    cta_turnovers: list[float] = []
    fee_one_way = max(0.0, float(fee_bps_one_way)) * 1e-4
    short_borrow_per_step = (
        (0.5 * 0.015 / max(1.0, bpy / max(1, h)))
        if (is_tradfi and fee_one_way > 0.0)
        else 0.0
    )
    prev_q_w = np.zeros((q_cnt, N), dtype=np.float64)
    prev_ls_w = np.zeros(N, dtype=np.float64)
    prev_gp_ls_w = np.zeros(N, dtype=np.float64)
    prev_cta_w = np.zeros(N, dtype=np.float64)

    # Gârleanu & Pedersen (2013) 样本内衰减率估计 + 最优部分调仓对照参数（零 OOS 泄漏）
    from quant_system.research_os.gp_rebalancer import build_gp_schedule_params, step_gp_weights

    gp_params = build_gp_schedule_params(
        fmat,
        oos_split,
        fee_bps_one_way=fee_bps_one_way,
        step=h,
    )
    gp_alpha = float(gp_params["alpha"])
    gp_aim_disc = float(gp_params["aim_discount"])

    tsmom_mat = all_factors["tsmom_multi"]
    for step_i, t in enumerate(rebal_indices):
        row = fmat[t]
        ret_row = fwd_ret[t]
        m = np.isfinite(row) & np.isfinite(ret_row)
        idx_valid = np.where(m)[0]
        if idx_valid.size < q_cnt:
            q_eq[step_i + 1] = q_eq[step_i]
            q_gross_eq[step_i + 1] = q_gross_eq[step_i]
            ls_eq[step_i + 1] = ls_eq[step_i]
            ls_gross_eq[step_i + 1] = ls_gross_eq[step_i]
            gp_ls_eq[step_i + 1] = gp_ls_eq[step_i]
            gp_ls_gross_eq[step_i + 1] = gp_ls_gross_eq[step_i]
            cta_top_eq[step_i + 1] = cta_top_eq[step_i]
            cta_top_gross_eq[step_i + 1] = cta_top_gross_eq[step_i]
            bench_eq[step_i + 1] = bench_eq[step_i]
            curve_ts.append(int(ts[min(T - 1, t + h)]))
            curve_is_oos.append(t >= oos_split)
            continue

        bench_eq[step_i + 1] = bench_eq[step_i] * max(1e-6, 1.0 + float(np.mean(ret_row[idx_valid])))

        order = idx_valid[np.argsort(row[idx_valid])]
        chunks = np.array_split(order, q_cnt)
        q_rets = [float(np.mean(ret_row[ch])) for ch in chunks]
        for q in range(q_cnt):
            ch = chunks[q]
            w_q = np.zeros(N, dtype=np.float64)
            if ch.size > 0:
                w_q[ch] = 1.0 / float(ch.size)
            turn_q = float(np.sum(np.abs(w_q - prev_q_w[q])))
            prev_q_w[q] = w_q
            q_g = q_rets[q]
            q_n = q_g - turn_q * fee_one_way
            q_gross_eq[step_i + 1, q] = q_gross_eq[step_i, q] * max(1e-6, 1.0 + q_g)
            q_eq[step_i + 1, q] = q_eq[step_i, q] * max(1e-6, 1.0 + q_n)

        # 市场中性多空（做多 Top Q5 + 做空 Bottom Q1，半仓对冲；严格按实际双腿权重变动计费）
        w_ls = np.zeros(N, dtype=np.float64)
        top_ch = chunks[-1]
        bot_ch = chunks[0]
        if top_ch.size > 0:
            w_ls[top_ch] += 0.5 / float(top_ch.size)
        if bot_ch.size > 0:
            w_ls[bot_ch] -= 0.5 / float(bot_ch.size)
        turn_ls = float(np.sum(np.abs(w_ls - prev_ls_w)))
        prev_ls_w = w_ls
        ls_turnovers.append(turn_ls)
        ls_g = 0.5 * (q_rets[-1] - q_rets[0])
        ls_r = ls_g - turn_ls * fee_one_way - short_borrow_per_step
        ls_gross_eq[step_i + 1] = ls_gross_eq[step_i] * max(1e-6, 1.0 + ls_g)
        ls_eq[step_i + 1] = ls_eq[step_i] * max(1e-6, 1.0 + ls_r)

        # 同窗配对 Gârleanu & Pedersen (2013) 动态平滑调仓多空对照（部分向衰减瞄准点平滑移动）
        w_gp_ls = step_gp_weights(
            prev_gp_ls_w,
            w_ls,
            alpha=gp_alpha,
            aim_discount=gp_aim_disc,
            max_gross=1.0,
        )
        turn_gp_ls = float(np.sum(np.abs(w_gp_ls - prev_gp_ls_w)))
        prev_gp_ls_w = w_gp_ls
        gp_ls_turnovers.append(turn_gp_ls)
        ret_clean = np.nan_to_num(ret_row, nan=0.0)
        gp_ls_g = float(np.dot(w_gp_ls, ret_clean))
        gp_short_scale = float(np.sum(np.maximum(0.0, -w_gp_ls))) / 0.5
        gp_ls_r = gp_ls_g - turn_gp_ls * fee_one_way - short_borrow_per_step * gp_short_scale
        gp_ls_gross_eq[step_i + 1] = gp_ls_gross_eq[step_i] * max(1e-6, 1.0 + gp_ls_g)
        gp_ls_eq[step_i + 1] = gp_ls_eq[step_i] * max(1e-6, 1.0 + gp_ls_r)

        # 个人小资金更适合的「截面优选 Top + TSMOM 趋势过滤」纯多头 CTA
        top_syms = chunks[-1]
        ts_scores = np.nan_to_num(tsmom_mat[t, top_syms], nan=0.0)
        long_mask = ts_scores > 0.05
        w_cta = np.zeros(N, dtype=np.float64)
        if np.any(long_mask):
            sel = top_syms[long_mask]
            w_cta[sel] = 1.0 / float(sel.size)
            cta_g = float(np.mean(ret_row[sel]))
        else:
            cta_g = 0.0
        turn_cta = float(np.sum(np.abs(w_cta - prev_cta_w)))
        prev_cta_w = w_cta
        cta_turnovers.append(turn_cta)
        cta_r = cta_g - turn_cta * fee_one_way
        cta_top_gross_eq[step_i + 1] = cta_top_gross_eq[step_i] * max(1e-6, 1.0 + cta_g)
        cta_top_eq[step_i + 1] = cta_top_eq[step_i] * max(1e-6, 1.0 + cta_r)

        if t < oos_split:
            ls_rets_is.append(ls_r)
            gp_ls_rets_is.append(gp_ls_r)
        else:
            ls_rets_oos.append(ls_r)
            gp_ls_rets_oos.append(gp_ls_r)

        curve_ts.append(int(ts[min(T - 1, t + h)]))
        curve_is_oos.append(t >= oos_split)

    # 3) 最新一期横截面实时排名前后榜（直观看出当前哪个标的强、哪个标的弱）
    latest_row = fmat[-1]
    latest_ts = tsmom_mat[-1]
    latest_ofi = panel["tensors"]["orderflow_imbalance"][-1]
    latest_ranking: list[dict[str, Any]] = []
    for j, sym in enumerate(syms):
        latest_ranking.append({
            "symbol": sym,
            "factor_score": round(float(latest_row[j]), 3) if math.isfinite(latest_row[j]) else 0.0,
            "tsmom": round(float(latest_ts[j]), 3) if math.isfinite(latest_ts[j]) else 0.0,
            "ofi": round(float(latest_ofi[j]), 3) if math.isfinite(latest_ofi[j]) else 0.0,
            "last_price": round(float(close[-1, j]), 4),
        })
    latest_ranking.sort(key=lambda r: r["factor_score"], reverse=True)

    # 降采样曲线至 <= 260 点
    stride = max(1, int(math.ceil(len(curve_ts) / 260)))
    curves = []
    for i in range(0, len(curve_ts), stride):
        curves.append({
            "t": curve_ts[i],
            "is_oos": curve_is_oos[i],
            "q1": round(float(q_eq[i, 0]), 5),
            "q_mid": round(float(q_eq[i, q_cnt // 2]), 5),
            "q_top": round(float(q_eq[i, -1]), 5),
            "ls_eq": round(float(ls_eq[i]), 5),
            "gp_ls_eq": round(float(gp_ls_eq[i]), 5),
            "cta_top_eq": round(float(cta_top_eq[i]), 5),
        })

    # 计算多空组合样本内 / 样本外夏普
    rebal_per_year = bpy / max(1, h)
    def _sharpe(arr_list: list[float]) -> float:
        if len(arr_list) < 5:
            return 0.0
        a = np.array(arr_list, dtype=np.float64)
        sd = float(np.std(a))
        return round(float((np.mean(a) / sd) * math.sqrt(rebal_per_year)) if sd > 1e-12 else 0.0, 2)

    full_is = _score_factor(fmat, 24, oos_split)
    full_oos = _score_factor(fmat, oos_split, T)

    # 滚动截面 IC（最近 200 点）
    all_ics = full_is["ics"] + full_oos["ics"]
    all_ic_ts = full_is["ts"] + full_oos["ts"]
    ic_stride = max(1, int(math.ceil(len(all_ics) / 220)))
    cum = 0.0
    rolling_cs_ic = []
    for i in range(0, len(all_ics), ic_stride):
        w_seg = all_ics[max(0, i - 19) : i + 1]
        mv = float(np.mean(w_seg))
        cum += all_ics[i]
        rolling_cs_ic.append({
            "t": all_ic_ts[i],
            "ic": round(mv, 4),
            "cum_ic": round(cum, 3),
            "is_oos": all_ic_ts[i] >= int(ts[oos_split]),
        })

    return {
        "ok": True,
        "market": market,
        "factor_id": target_fid,
        "direction": target_direction,
        "direction_sign": target_sign,
        "interval": interval,
        "forward_horizon": h,
        "horizon_warning": horizon_warning,
        "universe_size": N,
        "symbols": syms,
        "aligned_bars": T,
        "oos_split_idx": oos_split,
        "oos_ratio": oos_ratio,
        "capital_guidance_cn": (
            "提示：该因子在 80% 样本内呈现显著短线反转特性，已自动按样本内方向反向定向（绝不偷看 20% 盲测 OOS）；小资金个人推荐「截面优选 Top + TSMOM 趋势过滤」纯数学 CTA 组合。"
            if target_direction == "reversal"
            else "提示：纯多空市场中性截面策略需要较高分散度与资金门槛；小资金个人推荐用「截面排名前 20% 选强 + 时序动量 (TSMOM) 择时」的纯数学 CTA 组合。"
        ),
        "summary": {
            "direction": target_direction,
            "direction_sign": target_sign,
            "short_leg_executable": not is_tradfi,
            "etf_count": int(np.sum(etf_mask)) if is_tradfi else 0,
            "equity_count": int(np.sum(eq_mask)) if is_tradfi else 0,
            "asset_group_neutralized": asset_group_neutralized,
            "is_oi_coverage_pct": is_oi_cov_pct,
            "oi_covariate_shift_guarded": oi_covariate_shift_guarded,
            "long_only_top_excess_ret_pct": round((float(q_eq[-1, -1]) - float(bench_eq[-1])) * 100.0, 2),
            "is_mean_ic": full_is["mean_ic"],
            "is_icir": full_is["icir"],
            "is_t_stat": full_is["t_stat"],
            "oos_mean_ic": full_oos["mean_ic"],
            "oos_icir": full_oos["icir"],
            "oos_t_stat": full_oos["t_stat"],
            "oos_pos_rate_pct": full_oos["pos_rate"],
            "ls_total_ret_pct": round((float(ls_eq[-1]) - 1.0) * 100.0, 2),
            "ls_gross_total_ret_pct": round((float(ls_gross_eq[-1]) - 1.0) * 100.0, 2),
            "cta_top_total_ret_pct": round((float(cta_top_eq[-1]) - 1.0) * 100.0, 2),
            "cta_top_gross_total_ret_pct": round((float(cta_top_gross_eq[-1]) - 1.0) * 100.0, 2),
            "ls_avg_turnover": round(float(np.mean(ls_turnovers)), 4) if ls_turnovers else 0.0,
            "cta_top_avg_turnover": round(float(np.mean(cta_turnovers)), 4) if cta_turnovers else 0.0,
            "ls_sharpe_is": _sharpe(ls_rets_is),
            "ls_sharpe_oos": _sharpe(ls_rets_oos),
            "gp_comparison": {
                "is_ar1_rho": gp_params["is_rho_1"],
                "is_ar1_phi": gp_params["is_phi"],
                "half_life_bars": gp_params["half_life_bars"],
                "gp_kappa": gp_params["kappa"],
                "gp_alpha": gp_params["alpha"],
                "gp_aim_discount": gp_params["aim_discount"],
                "gp_gross_total_ret_pct": round((float(gp_ls_gross_eq[-1]) - 1.0) * 100.0, 2),
                "gp_net_total_ret_pct": round((float(gp_ls_eq[-1]) - 1.0) * 100.0, 2),
                "gp_sharpe_is": _sharpe(gp_ls_rets_is),
                "gp_sharpe_oos": _sharpe(gp_ls_rets_oos),
                "gp_avg_turnover": round(float(np.mean(gp_ls_turnovers)), 4) if gp_ls_turnovers else 0.0,
                "turnover_reduction_pct": round(
                    (
                        (float(np.mean(ls_turnovers)) - float(np.mean(gp_ls_turnovers)))
                        / max(float(np.mean(ls_turnovers)), 1e-9)
                    )
                    * 100.0,
                    1,
                )
                if (ls_turnovers and gp_ls_turnovers)
                else 0.0,
                "net_ret_delta_pct": round((float(gp_ls_eq[-1]) - float(ls_eq[-1])) * 100.0, 2),
            },
            "q_final_returns_pct": [round((float(q_eq[-1, q]) - 1.0) * 100.0, 2) for q in range(q_cnt)],
            "q_gross_final_returns_pct": [round((float(q_gross_eq[-1, q]) - 1.0) * 100.0, 2) for q in range(q_cnt)],
        },
        "leaderboard": leaderboard,
        "latest_ranking": latest_ranking,
        "rolling_cs_ic": rolling_cs_ic,
        "curves": curves,
    }
