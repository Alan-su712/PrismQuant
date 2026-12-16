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

from quant_system.research_os.hmm_regime import _bars_per_year, canonicalize_market
from quant_system.research_os.orderflow_features import extract_microstructure_features

CS_FACTOR_SPECS: list[dict[str, str]] = [
    {
        "id": "csmom_vol_adj",
        "name_cn": "波动率调节截面动量 (CSMOM)",
        "name_en": "Vol-Adjusted Cross-Sectional Momentum",
        "family": "cross_sectional",
        "horizon_tier": "medium_trend",
        "recommended_role": "alpha_core",
        "desc_cn": "横跨全标的池比较 24 期风险调整动量排名，做多领涨强者、避开弱势拖油瓶。",
    },
    {
        "id": "tsmom_multi",
        "name_cn": "多周期共振时序动量 (TSMOM)",
        "name_en": "Multi-Horizon Time-Series Momentum",
        "family": "momentum",
        "horizon_tier": "medium_trend",
        "recommended_role": "alpha_core",
        "desc_cn": "融合 8 / 24 / 72 三周期波动率归一化趋势动量，经典纯数学 CTA 核心引擎。",
    },
    {
        "id": "orderflow_momentum",
        "name_cn": "真实订单流驱动动量 (OFI-Mom)",
        "name_en": "Order-Flow Confirmed Momentum",
        "family": "orderflow",
        "horizon_tier": "fast_microstructure",
        "recommended_role": "execution_timing",
        "desc_cn": "用真实主动买卖失衡与净买额确认短期冲击，适合下沉执行层做 Maker 挂单择时与毒流过滤。",
    },
    {
        "id": "oi_funding_momentum",
        "name_cn": "持仓量 + 资金费率健康动量 (OI-FR)",
        "name_en": "OI-Expansion & Healthy Funding Momentum",
        "family": "derivatives",
        "horizon_tier": "medium_trend",
        "recommended_role": "alpha_core",
        "desc_cn": "奖励“价格走强 + 真实持仓量增仓 + 资金费率未过度拥挤”的持续性趋势。",
    },
    {
        "id": "residual_momentum",
        "name_cn": "剔除大盘 Beta 残差动量 (Resid-Mom)",
        "name_en": "Market-Neutral Residual Momentum",
        "family": "cross_sectional",
        "horizon_tier": "medium_trend",
        "recommended_role": "alpha_core",
        "desc_cn": "剥离市场整体涨跌（Beta）后的特质 Alpha 动量，显著降低大盘系统性回撤。",
    },
    {
        "id": "micro_entropy_pulse",
        "name_cn": "成交笔数脉冲 × 熵压缩 (Micro-Pulse)",
        "name_en": "Trade-Count Surge × Entropy Compression",
        "family": "microstructure",
        "horizon_tier": "fast_microstructure",
        "recommended_role": "execution_timing",
        "desc_cn": "结合逐笔活跃度脉冲与收益香农熵压缩，半衰期短，建议作为执行层扫损与择时滤网。",
    },
    {
        "id": "funding_carry_slow",
        "name_cn": "慢周期资金费率拥挤/套息 (Slow-Carry)",
        "name_en": "Slow Funding Carry & Crowding Reversal",
        "family": "derivatives",
        "horizon_tier": "slow_structural",
        "recommended_role": "alpha_core",
        "desc_cn": "基于 24–72 期因果累计资金费率拥挤度反向排序，奖励低拥挤/负费率标的、回避长期高正费率透支山寨，自带低换手费率顺风。",
    },
    {
        "id": "oi_price_divergence_slow",
        "name_cn": "慢周期 OI 杠杆背离 (Slow-OI-Div)",
        "name_en": "Slow OI De-Leveraging & Price Divergence",
        "family": "derivatives",
        "horizon_tier": "slow_structural",
        "recommended_role": "alpha_core",
        "desc_cn": "衡量 24–72 期风险调节趋势与慢周期 OI 杠杆扩张背离度，奖励去杠杆出清后的健康趋势、惩罚滞涨堆杠杆雷区。",
    },
]

_CRYPTO_ONLY_CS_FACTORS: frozenset[str] = frozenset({
    "oi_funding_momentum",
    "funding_carry_slow",
    "oi_price_divergence_slow",
})


def _rank_1d(arr: np.ndarray) -> np.ndarray:
    """标准平局中位秩（average/midrank，1-based），避免相等/全零值按索引顺位伪造排序。"""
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


def _spearman_1d(a: np.ndarray, b: np.ndarray) -> float:
    m = np.isfinite(a) & np.isfinite(b)
    if int(np.sum(m)) < 4:
        return math.nan
    xa = a[m]
    xb = b[m]
    if float(np.std(xa)) <= 1e-12 or float(np.std(xb)) <= 1e-12:
        return 0.0
    rx = _rank_1d(xa)
    ry = _rank_1d(xb)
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
        # 相对方差守卫：防止跨标的同步宏观字段的极微小浮点残差被放大成虚假二值分组信号
        if sd > max(1e-9, abs(mu) * 1e-6):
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
    """将多标的富数据按严格 Point-In-Time 规则对齐成 (T × N) 面板张量。

    严格 PIT 契约（修复 P0-1 / P0-2）：
    1. 严禁按全样本长度 len(bars)>=80 过滤标的，允许早期活跃后退出的短命标的在其有效区间参与；
    2. 严禁使用依赖全样本总标的数的覆盖率比例构造时间轴，仅要求任意时刻至少 4 个标的真实可观测；
    3. 严禁将标的上市后的首根未来 K 线回填到上市前；上市前与退市后所有特征张量保持 NaN 且掩码为 False；
    4. 仅在真实观测 bar 上提取微结构特征并精确映射回原时间索引；OI 覆盖掩码仅统计当时真实观测且 oi>0 的记录；
    5. `close_ff` 仅在已上市后用历史真实收盘价前向填充，专门用于已持仓标的退市/缺口估值，绝不伪造因子或掩码。
    """
    clean_syms = [s for s, bars in panel_by_sym.items() if bars and len(bars) >= 1]
    if len(clean_syms) < 4:
        return {"ok": False, "error": f"横截面分析至少需要 4 个有效标的，当前仅 {len(clean_syms)} 个"}

    ts_counts: dict[int, int] = {}
    sym_maps: dict[str, dict[int, dict[str, Any]]] = {}
    for sym in clean_syms:
        m: dict[int, dict[str, Any]] = {}
        for b in panel_by_sym[sym]:
            try:
                t_val = int(b["t"])
                c_val = float(b.get("c", 0.0))
            except (KeyError, TypeError, ValueError):
                continue
            if not math.isfinite(c_val) or c_val <= 0.0:
                continue
            m[t_val] = b
        sym_maps[sym] = m
        for t_val in m:
            ts_counts[t_val] = ts_counts.get(t_val, 0) + 1

    # 固定绝对门槛（>=4 个当期真实可交易标的），确保未来新增/删改标的绝不回溯改变历史时间轴
    min_active_syms = 4
    common_ts = sorted([t for t, c in ts_counts.items() if c >= min_active_syms])
    if len(common_ts) < 2:
        return {"ok": False, "error": f"标的池共同对齐时间点仅 {len(common_ts)} 根，不足以进行截面分析"}

    T = len(common_ts)
    N = len(clean_syms)
    aligned_bars: dict[str, list[dict[str, Any]]] = {}
    feat_tensors: dict[str, np.ndarray] = {}
    observed_mask = np.zeros((T, N), dtype=bool)
    oi_observed_mask = np.zeros((T, N), dtype=bool)
    bar_age = np.zeros((T, N), dtype=np.int32)
    close_ff = np.full((T, N), np.nan, dtype=np.float64)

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
        real_bars: list[dict[str, Any]] = []
        real_indices: list[int] = []
        last_real_close = math.nan
        age_cnt = 0
        for i_t, t in enumerate(common_ts):
            b = s_map.get(t)
            if b is not None:
                c_val = float(b["c"])
                age_cnt += 1
                observed_mask[i_t, j] = True
                bar_age[i_t, j] = age_cnt
                last_real_close = c_val
                close_ff[i_t, j] = c_val
                try:
                    raw_oi = float(b.get("oi", 0.0) or 0.0)
                except (TypeError, ValueError):
                    raw_oi = 0.0
                if math.isfinite(raw_oi) and raw_oi > 1e-9:
                    oi_observed_mask[i_t, j] = True
                filled.append(b)
                real_bars.append(b)
                real_indices.append(i_t)
            elif math.isfinite(last_real_close):
                # 上市后缺口/退市后：仅对 close_ff 前向沿用历史真实收盘价供退市估值；
                # 绝不将 observed_mask/oi_observed_mask 置 True，绝不复制历史 oi/funding_rate
                bar_age[i_t, j] = age_cnt
                close_ff[i_t, j] = last_real_close
                filled.append({
                    "t": t,
                    "o": last_real_close,
                    "h": last_real_close,
                    "l": last_real_close,
                    "c": last_real_close,
                    "v": 0.0,
                    "qv": 0.0,
                    "n": 0,
                    "tbv": 0.0,
                    "tbqv": 0.0,
                    "oi": 0.0,
                    "oi_usd": 0.0,
                    "funding_rate": 0.0,
                    "taker_ls_ratio": 1.0,
                    "_observed": False,
                    "_ffill": True,
                })
            else:
                # 上市前严禁拷贝未来第一根 bar：写入中性占位，所有张量保持 NaN
                filled.append({
                    "t": t,
                    "o": 0.0,
                    "h": 0.0,
                    "l": 0.0,
                    "c": 0.0,
                    "v": 0.0,
                    "qv": 0.0,
                    "n": 0,
                    "tbv": 0.0,
                    "tbqv": 0.0,
                    "oi": 0.0,
                    "oi_usd": 0.0,
                    "funding_rate": 0.0,
                    "taker_ls_ratio": 1.0,
                    "_unlisted": True,
                    "_observed": False,
                })
        aligned_bars[sym] = filled
        if real_bars:
            ex = extract_microstructure_features(real_bars)
            f = ex["fields"]
            idx_arr = np.asarray(real_indices, dtype=np.int64)
            for fn in field_names:
                if fn in f:
                    feat_tensors[fn][idx_arr, j] = f[fn]

    tradable_mask = observed_mask.copy()
    return {
        "ok": True,
        "ts": np.array(common_ts, dtype=np.int64),
        "symbols": clean_syms,
        "T": T,
        "N": N,
        "observed_mask": observed_mask,
        "tradable_mask": tradable_mask,
        "listed_mask": tradable_mask,
        "oi_observed_mask": oi_observed_mask,
        "bar_age": bar_age,
        "close_ff": close_ff,
        "tensors": feat_tensors,
        "aligned_bars": aligned_bars,
    }


def _rolling_log_ret(close_mat: np.ndarray, step: int) -> np.ndarray:
    T, N = close_mat.shape
    out = np.full((T, N), np.nan, dtype=np.float64)
    if step < T:
        c_cur = close_mat[step:]
        c_prev = close_mat[:-step]
        valid = np.isfinite(c_cur) & np.isfinite(c_prev) & (c_cur > 1e-12) & (c_prev > 1e-12)
        out[step:] = np.where(valid, np.log(np.where(valid, c_cur, 1.0) / np.where(valid, c_prev, 1.0)), np.nan)
    return out


def _ema_2d(mat: np.ndarray, span: int, listed_mask: np.ndarray | None = None) -> np.ndarray:
    """严格因果 2D 指数移动平均：仅在已观测位置更新并输出，未上市/退市/缺失位置保持 NaN。"""
    T, N = mat.shape
    alpha = 2.0 / (max(1, int(span)) + 1.0)
    out = np.full((T, N), np.nan, dtype=np.float64)
    for j in range(N):
        prev = math.nan
        for t in range(T):
            if listed_mask is not None and not bool(listed_mask[t, j]):
                continue
            v = float(mat[t, j])
            if not math.isfinite(v):
                continue
            if not math.isfinite(prev):
                prev = v
            else:
                prev = alpha * v + (1.0 - alpha) * prev
            out[t, j] = prev
    return out


def _compute_newey_west_tstat(
    arr: Sequence[float] | np.ndarray,
    horizon: int,
    *,
    autocov_divisor: str = "n",
) -> dict[str, Any]:
    """计算带 Newey-West (1987) Bartlett HAC 修正的均值 t 统计量（修复 P1-1 / P1-2）。

    硬约束：
    1. 当 horizon > 1 时，最大滞后 L 至少为 horizon - 1，绝不静默截断为 n // 3；
    2. 若有效观测数不足以可靠估计到 L = horizon - 1 阶（需 n >= max(10, 2*L + 2)），
       返回 t_stat=None, t_stat_valid=False，禁止输出虚高/截断 t 值；
    3. 彻底移除 0.5*gamma0 固定方差下限托底；当原始 HAC 方差 <= 0 或非有限时，
       返回 t_stat=None, t_stat_valid=False, hac_status="NON_POSITIVE_VARIANCE"。
    """
    x = np.asarray(arr, dtype=np.float64)
    x = x[np.isfinite(x)]
    n = int(x.size)
    h = max(1, int(horizon))
    req_lag = max(0, h - 1)
    min_required = 10 if h == 1 else max(10, 2 * req_lag + 2)

    if n < 10:
        return {
            "t_stat": None,
            "t_stat_valid": False,
            "hac_lag": None,
            "required_hac_lag": req_lag,
            "min_required_obs": min_required,
            "n_obs": n,
            "nw_var": None,
            "gamma0": None,
            "hac_status": "INSUFFICIENT_SAMPLES",
        }

    mu = float(np.mean(x))
    u = x - mu
    gamma0 = float(np.dot(u, u)) / float(n)

    if h > 1 and n < min_required:
        return {
            "t_stat": None,
            "t_stat_valid": False,
            "hac_lag": None,
            "required_hac_lag": req_lag,
            "min_required_obs": min_required,
            "n_obs": n,
            "nw_var": None,
            "gamma0": gamma0,
            "hac_status": "INSUFFICIENT_SAMPLES_FOR_HAC",
        }

    if not math.isfinite(gamma0) or gamma0 <= 1e-18:
        return {
            "t_stat": None,
            "t_stat_valid": False,
            "hac_lag": req_lag,
            "required_hac_lag": req_lag,
            "min_required_obs": min_required,
            "n_obs": n,
            "nw_var": gamma0 if math.isfinite(gamma0) else None,
            "gamma0": gamma0 if math.isfinite(gamma0) else None,
            "hac_status": "NON_POSITIVE_VARIANCE",
        }

    nw_var = gamma0
    if req_lag > 0:
        for lag in range(1, req_lag + 1):
            w_k = 1.0 - float(lag) / float(req_lag + 1)
            denom = float(n - lag) if autocov_divisor == "n-k" else float(n)
            if denom <= 0.0:
                return {
                    "t_stat": None,
                    "t_stat_valid": False,
                    "hac_lag": None,
                    "required_hac_lag": req_lag,
                    "min_required_obs": min_required,
                    "n_obs": n,
                    "nw_var": None,
                    "gamma0": gamma0,
                    "hac_status": "INSUFFICIENT_SAMPLES_FOR_HAC",
                }
            gamma_k = float(np.dot(u[lag:], u[:-lag])) / denom
            nw_var += 2.0 * w_k * gamma_k

    if not math.isfinite(nw_var) or nw_var <= 1e-18:
        return {
            "t_stat": None,
            "t_stat_valid": False,
            "hac_lag": req_lag,
            "required_hac_lag": req_lag,
            "min_required_obs": min_required,
            "n_obs": n,
            "nw_var": float(nw_var) if math.isfinite(nw_var) else None,
            "gamma0": gamma0,
            "hac_status": "NON_POSITIVE_VARIANCE",
        }

    se = math.sqrt(nw_var / float(n))
    if not math.isfinite(se) or se <= 1e-15:
        return {
            "t_stat": None,
            "t_stat_valid": False,
            "hac_lag": req_lag,
            "required_hac_lag": req_lag,
            "min_required_obs": min_required,
            "n_obs": n,
            "nw_var": float(nw_var),
            "gamma0": gamma0,
            "hac_status": "NON_POSITIVE_VARIANCE",
        }

    raw_t = mu / se
    return {
        "t_stat": float(raw_t),
        "t_stat_valid": True,
        "hac_lag": req_lag,
        "required_hac_lag": req_lag,
        "min_required_obs": min_required,
        "n_obs": n,
        "nw_var": float(nw_var),
        "gamma0": gamma0,
        "hac_status": "OK",
    }


def _pit_quantile_count(n_valid: int) -> int:
    """仅根据调仓当下 PIT 有效可交易标的数决定分组数（严禁引用全样本最终 N，修复 Round-2 问题 2）。

    规则：
    - n_valid < 3：无法形成底/中/顶至少 3 组，当期空仓清仓（返回 0）；
    - n_valid >= 3：q_t = min(5, max(3, n_valid // 2))
      （3~7 标的 -> 3 组；8~9 标的 -> 4 组；>=10 标的 -> 5 组）。
    """
    nv = int(n_valid)
    if nv < 3:
        return 0
    return min(5, max(3, nv // 2))


def _map_chunks_to_canonical_q_slots(chunks: Sequence[np.ndarray]) -> dict[int, np.ndarray]:
    """将当期 q_t ∈ {3, 4, 5} 切分结果映射到语义恒定的 5 槽位 [0=Q1/Bottom, 1=Q2, 2=Q_mid, 3=Q4, 4=Q_top]。

    保证跨期 q_t 动态变化时，Bottom(0)、Mid(2)、Top(4) 语义与漂移权重轨道绝不断层错位。
    """
    q_t = len(chunks)
    if q_t == 5:
        return {0: chunks[0], 1: chunks[1], 2: chunks[2], 3: chunks[3], 4: chunks[4]}
    if q_t == 4:
        return {0: chunks[0], 1: chunks[1], 2: chunks[2], 4: chunks[3]}
    if q_t == 3:
        return {0: chunks[0], 2: chunks[1], 4: chunks[2]}
    return {}


# 维护保证金强平阈值（期初净值的 15%，对应单期亏损 >= 85% 时触发强制平仓清算；
# 处于机构 Prime Brokerage / 永续合约 10%~25% 维护保证金红线中枢，杜绝极小正净值如 0.05 引发 39x 杠杆爆炸）
DEFAULT_LIQUIDATION_NAV: float = 0.15
# 兜底总杠杆硬上限（即使自定义更低 liquidation_nav 或极端双向剧烈波动，亦阻止非预期杠杆失控）
DEFAULT_MAX_DRIFTED_GROSS: float = 4.0


def _compute_drifted_weights(
    weights: np.ndarray,
    period_returns: np.ndarray,
    *,
    liquidation_nav: float = DEFAULT_LIQUIDATION_NAV,
    max_gross_leverage: float = DEFAULT_MAX_DRIFTED_GROSS,
    return_status: bool = False,
) -> np.ndarray | tuple[np.ndarray, dict[str, Any]]:
    """根据持有期各标的实际简单收益率计算调仓前真实漂移权重（含偿付能力与维护保证金强平护栏）。

    设期初组合净值为 1，各标的权重为 w_i，持有期收益率为 r_i，真实期末净值 nav = 1 + sum_k w_k * r_k：
    1. 除法前先检查偿付能力：若 nav <= 0（或非有限值），组合已破产/穿仓，严禁使用 1e-6 地板做分母，
       直接返回全零权重并标记 bankrupt=True, liquidated=True；
    2. 若 0 < nav <= liquidation_nav（默认 0.15），触及维护保证金强平红线，直接按强平清算返回全零权重
       并标记 liquidated=True, bankrupt=False，防止极小正净值把权重放大数十倍；
    3. 仅当 nav > max(0, liquidation_nav) 时按真实期末净值归一化 w_drift_i = w_i * (1 + r_i) / nav；
       若漂移后总杠杆仍超过 max_gross_leverage（默认 4.0），按比例去杠杆并标记 leverage_capped=True。
    """
    w = np.asarray(weights, dtype=np.float64)
    zeros = np.zeros_like(w, dtype=np.float64)
    if w.size == 0 or float(np.sum(np.abs(w))) <= 1e-12:
        status = {
            "raw_end_nav": 1.0,
            "bankrupt": False,
            "liquidated": False,
            "leverage_capped": False,
            "gross_leverage": 0.0,
        }
        return (zeros, status) if return_status else zeros

    r = np.nan_to_num(np.asarray(period_returns, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    gross_ret = float(np.dot(w, r))
    raw_end_nav = 1.0 + gross_ret
    eff_liq_nav = max(0.0, float(liquidation_nav))
    eff_max_gross = float(max_gross_leverage) if max_gross_leverage is not None else 0.0

    if (not math.isfinite(raw_end_nav)) or raw_end_nav <= 0.0:
        status = {
            "raw_end_nav": float(raw_end_nav) if math.isfinite(raw_end_nav) else 0.0,
            "bankrupt": True,
            "liquidated": True,
            "leverage_capped": False,
            "gross_leverage": 0.0,
        }
        return (zeros, status) if return_status else zeros

    if eff_liq_nav > 0.0 and raw_end_nav <= eff_liq_nav:
        status = {
            "raw_end_nav": float(raw_end_nav),
            "bankrupt": False,
            "liquidated": True,
            "leverage_capped": False,
            "gross_leverage": 0.0,
        }
        return (zeros, status) if return_status else zeros

    drifted = (w * (1.0 + r)) / raw_end_nav
    if not np.all(np.isfinite(drifted)):
        status = {
            "raw_end_nav": float(raw_end_nav),
            "bankrupt": True,
            "liquidated": True,
            "leverage_capped": False,
            "gross_leverage": 0.0,
        }
        return (zeros, status) if return_status else zeros

    gross_lev = float(np.sum(np.abs(drifted)))
    leverage_capped = False
    if eff_max_gross > 0.0 and gross_lev > eff_max_gross:
        drifted = drifted * (eff_max_gross / gross_lev)
        gross_lev = eff_max_gross
        leverage_capped = True

    status = {
        "raw_end_nav": float(raw_end_nav),
        "bankrupt": False,
        "liquidated": False,
        "leverage_capped": leverage_capped,
        "gross_leverage": gross_lev,
    }
    return (drifted, status) if return_status else drifted


_TRADFI_ETF_SET: frozenset[str] = frozenset({
    "SPY", "QQQ", "IWM", "DIA", "TLT", "IEF", "SHY", "AGG", "BND", "LQD", "HYG",
    "GLD", "SLV", "IAU", "USO", "UNG", "VNQ", "EEM", "EFA", "FXI", "SOXX", "SMH",
    "ARKK", "XLK", "XLF", "XLE", "XLV", "XLI", "XLP", "XLY", "XLU", "XLB", "XLRE", "XLC",
})


def compute_cs_momentum_factors(panel: dict[str, Any], *, oos_split: int | None = None) -> dict[str, np.ndarray]:
    """在 (T × N) 富数据面板上计算 6 大核心截面与动量因子张量（严格 Point-In-Time、遵守有效观测掩码、逐期因果 OI 门控）。"""
    ten = panel["tensors"]
    close = ten["close"]
    T, N = close.shape
    raw_mask = panel.get("observed_mask")
    if raw_mask is None:
        raw_mask = panel.get("listed_mask")
    obs_mask = (
        np.asarray(raw_mask, dtype=bool)
        if raw_mask is not None
        else (np.isfinite(close) & (close > 1e-12))
    )
    raw_oi_mask = panel.get("oi_observed_mask")
    oi_tensor = ten.get("oi")
    if raw_oi_mask is not None:
        oi_obs_mask = np.asarray(raw_oi_mask, dtype=bool) & obs_mask
    elif oi_tensor is not None:
        oi_obs_mask = obs_mask & np.isfinite(oi_tensor) & (oi_tensor > 1e-9)
    else:
        oi_obs_mask = np.zeros((T, N), dtype=bool)

    raw_age = panel.get("bar_age")
    bar_age = (
        np.asarray(raw_age, dtype=np.int32)
        if raw_age is not None
        else np.cumsum(obs_mask.astype(np.int32), axis=0)
    )
    raw_close_ff = panel.get("close_ff")
    if raw_close_ff is not None:
        close_ff = np.asarray(raw_close_ff, dtype=np.float64)
    else:
        close_ff = np.full((T, N), np.nan, dtype=np.float64)
        for j in range(N):
            last_c = math.nan
            for t in range(T):
                if bool(obs_mask[t, j]) and math.isfinite(float(close[t, j])) and float(close[t, j]) > 1e-12:
                    last_c = float(close[t, j])
                    close_ff[t, j] = last_c
                elif math.isfinite(last_c):
                    close_ff[t, j] = last_c

    ret_1_raw = np.where(obs_mask, ten["ret_1"], np.nan)
    rv = np.where(obs_mask, np.maximum(np.nan_to_num(ten["rv_14"], nan=0.002), 0.0008), np.nan)
    ofi = np.where(obs_mask, np.nan_to_num(ten["orderflow_imbalance"], nan=0.0), np.nan)
    buy_dur = np.where(obs_mask, np.nan_to_num(ten["buy_notional_duration"], nan=0.0), np.nan)
    oi_z = np.where(obs_mask, np.nan_to_num(ten["oi_change_z"], nan=0.0), np.nan)
    fr_bps = np.where(obs_mask, np.nan_to_num(ten["funding_pressure"], nan=0.0), np.nan)
    trd_z = np.where(obs_mask, np.nan_to_num(ten["trade_count_z"], nan=0.0), np.nan)
    ent = np.where(obs_mask, np.nan_to_num(ten["np_entropy"], nan=0.5), np.nan)
    log_qv = np.where(obs_mask, np.log1p(np.maximum(np.nan_to_num(ten["quote_vol"], nan=0.0), 0.0)), np.nan)

    # 滚动对数收益：严格要求当期真实可观测且该标的截至当期已有足够真实历史（绝不使用未来回填，退市后立即为 NaN）
    r8 = np.where(obs_mask & (bar_age > 8), _rolling_log_ret(close_ff, 8), np.nan)
    r24 = np.where(obs_mask & (bar_age > 24), _rolling_log_ret(close_ff, 24), np.nan)
    r72 = np.where(obs_mask & (bar_age > 72), _rolling_log_ret(close_ff, 72), np.nan)

    # 1) 波动率调节横截面动量（对流动性中性化，仅当期已上市且历史足够标的参与）
    csmom_raw = np.where(obs_mask & np.isfinite(r24), r24 / (rv * math.sqrt(24.0)), np.nan)
    csmom_vol_adj = cs_zscore(cs_neutralize(csmom_raw, log_qv))

    # 2) 多周期共振时序动量 (TSMOM)：未上市、已退市及上市未满 24 根处保持 NaN；满 24 根未满 72 根按已有周期因果归一化
    rv_safe = np.where(obs_mask & np.isfinite(rv), rv, 1.0)
    t8 = np.tanh(np.nan_to_num(r8, nan=0.0) / (rv_safe * math.sqrt(8.0)))
    t24 = np.tanh(np.nan_to_num(r24, nan=0.0) / (rv_safe * math.sqrt(24.0)))
    t72 = np.tanh(np.nan_to_num(r72, nan=0.0) / (rv_safe * math.sqrt(72.0)))
    has_r72 = np.isfinite(r72)
    tsmom_short = (0.30 * t8 + 0.45 * t24) / 0.75
    tsmom_full = 0.30 * t8 + 0.45 * t24 + 0.25 * t72
    tsmom_raw = np.where(obs_mask & np.isfinite(r24), np.where(has_r72, tsmom_full, tsmom_short), np.nan)
    tsmom_raw[:24] = np.nan

    # 3) 真实订单流驱动动量（主动买卖失衡平滑 × 风险调节动量，未上市/退市不污染截面）
    ofi_ema = _ema_2d(ofi, 8, listed_mask=obs_mask)
    buy_dur_ema = _ema_2d(buy_dur, 6, listed_mask=obs_mask)
    of_mom_raw = (
        0.55 * cs_zscore(ofi_ema)
        + 0.25 * cs_zscore(buy_dur_ema)
        + 0.20 * cs_zscore(np.where(obs_mask & np.isfinite(r8), r8 / (rv * math.sqrt(8.0)), np.nan))
    )
    of_mom_raw = np.where(obs_mask, of_mom_raw, np.nan)

    # 4) 持仓量增仓 + 费率未过热动量（逐期因果累计真实 OI 覆盖率门控；若指定 oos_split 则在 OOS 冻结于 split-1 防协变量突变）
    cum_obs = np.cumsum(np.sum(obs_mask.astype(np.int64), axis=1))
    cum_oi_obs = np.cumsum(np.sum(oi_obs_mask.astype(np.int64), axis=1))
    causal_oi_cov = np.divide(
        cum_oi_obs.astype(np.float64),
        np.maximum(cum_obs.astype(np.float64), 1.0),
    )
    if oos_split is not None and T > 0:
        eff_split = max(1, min(T, int(oos_split)))
        cov_for_gate = causal_oi_cov.copy()
        if eff_split < T:
            cov_for_gate[eff_split:] = causal_oi_cov[eff_split - 1]
    else:
        cov_for_gate = causal_oi_cov

    use_oi_t = (cov_for_gate >= 0.25)[:, None]
    fr_penalty = np.where(obs_mask, np.maximum(0.0, np.nan_to_num(fr_bps, nan=0.0) - 2.5) * 0.25, np.nan)
    mom_norm = np.where(obs_mask, np.nan_to_num(r24 / (rv_safe * math.sqrt(24.0)), nan=0.0), np.nan)
    oi_z_ema = _ema_2d(oi_z, 6, listed_mask=obs_mask)
    oi_fr_comb = np.where(
        use_oi_t,
        0.50 * np.nan_to_num(oi_z_ema, nan=0.0) + 0.50 * mom_norm - fr_penalty,
        mom_norm - fr_penalty,
    )
    oi_fr_comb = np.where(obs_mask, oi_fr_comb, np.nan)
    oi_fr_raw = cs_zscore(oi_fr_comb)
    oi_fr_raw = np.where(obs_mask, oi_fr_raw, np.nan)

    # 5) 剔除等权大盘 Beta 后的残差动量（等权大盘仅在当日真实观测标的上平均，未上市/退市绝对不稀释大盘收益）
    mkt_ret = np.full((T, 1), np.nan, dtype=np.float64)
    for t in range(T):
        row_r = ret_1_raw[t]
        fin_r = np.isfinite(row_r)
        if np.any(fin_r):
            mkt_ret[t, 0] = float(np.mean(row_r[fin_r]))
    resid_ret = ret_1_raw - mkt_ret
    resid_cum = np.full((T, N), np.nan, dtype=np.float64)
    for t in range(24, T):
        seg = resid_ret[t - 23 : t + 1]
        for j in range(N):
            if not bool(obs_mask[t, j]):
                continue
            col = seg[:, j]
            if not np.all(np.isfinite(col)):
                continue
            sd = max(float(np.std(col)), 0.0008)
            resid_cum[t, j] = float(np.sum(col)) / (sd * math.sqrt(24.0))
    residual_momentum = cs_zscore(resid_cum)

    # 6) 逐笔脉冲 × 香农熵压缩
    trd_ema = _ema_2d(trd_z, 5, listed_mask=obs_mask)
    micro_raw = cs_zscore(trd_ema * (1.0 - ent) * np.sign(ofi_ema + 1e-6))
    micro_raw = np.where(obs_mask, micro_raw, np.nan)

    # 7) 慢周期资金费率拥挤/套息因子（严格因果 24–72 期 EMA，反向排序奖励低拥挤/负费率标的，自带低换手费率顺风）
    fr_ema_24 = _ema_2d(fr_bps, 24, listed_mask=obs_mask)
    fr_ema_72 = _ema_2d(fr_bps, 72, listed_mask=obs_mask)
    fr_slow_crowd = 0.55 * np.nan_to_num(fr_ema_24, nan=0.0) + 0.45 * np.nan_to_num(fr_ema_72, nan=0.0)
    funding_carry_slow_raw = np.where(obs_mask & (bar_age > 24), -fr_slow_crowd, np.nan)
    funding_carry_slow = cs_zscore(funding_carry_slow_raw)
    funding_carry_slow = np.where(obs_mask & (bar_age > 24), funding_carry_slow, np.nan)

    # 8) 慢周期 OI 杠杆背离因子（严格因果 24–72 期趋势 vs 慢周期 OI 杠杆扩张，惩罚滞涨堆杠杆、奖励去杠杆后的健康趋势）
    r24_norm = np.where(obs_mask & np.isfinite(r24), r24 / (rv_safe * math.sqrt(24.0)), np.nan)
    r72_norm = np.where(obs_mask & np.isfinite(r72), r72 / (rv_safe * math.sqrt(72.0)), np.nan)
    slow_trend_raw = np.where(
        obs_mask & np.isfinite(r24),
        np.where(has_r72, 0.55 * np.nan_to_num(r24_norm, nan=0.0) + 0.45 * np.nan_to_num(r72_norm, nan=0.0), r24_norm),
        np.nan,
    )
    oi_slow_24 = _ema_2d(oi_z, 24, listed_mask=obs_mask)
    oi_slow_72 = _ema_2d(oi_z, 72, listed_mask=obs_mask)
    oi_slow_exp = np.where(
        obs_mask & (bar_age > 24),
        0.55 * np.nan_to_num(oi_slow_24, nan=0.0) + 0.45 * np.nan_to_num(oi_slow_72, nan=0.0),
        np.nan,
    )
    slow_trend_z = cs_zscore(slow_trend_raw)
    oi_slow_z = cs_zscore(oi_slow_exp)
    oi_div_comb = np.where(
        use_oi_t,
        slow_trend_z - 0.65 * np.nan_to_num(oi_slow_z, nan=0.0),
        slow_trend_z,
    )
    oi_div_comb = np.where(obs_mask & (bar_age > 24), oi_div_comb, np.nan)
    oi_price_divergence_slow = cs_zscore(oi_div_comb)
    oi_price_divergence_slow = np.where(obs_mask & (bar_age > 24), oi_price_divergence_slow, np.nan)

    return {
        "csmom_vol_adj": csmom_vol_adj,
        "tsmom_multi": tsmom_raw,
        "orderflow_momentum": of_mom_raw,
        "oi_funding_momentum": oi_fr_raw,
        "residual_momentum": residual_momentum,
        "micro_entropy_pulse": micro_raw,
        "funding_carry_slow": funding_carry_slow,
        "oi_price_divergence_slow": oi_price_divergence_slow,
    }


def _estimate_panel_signal_half_life(fm: np.ndarray, start_idx: int, end_idx: int) -> float | None:
    """严格基于样本内区间 [start_idx, end_idx) 的一阶滞后自相关估计因子信号半衰期（单位：bar）。"""
    s0 = max(0, int(start_idx))
    s1 = min(int(fm.shape[0]), int(end_idx))
    if s1 - s0 < 10:
        return None
    sub = fm[s0:s1]
    rhos: list[float] = []
    for j in range(sub.shape[1]):
        col = sub[:, j]
        x0 = col[:-1]
        x1 = col[1:]
        valid = np.isfinite(x0) & np.isfinite(x1)
        if int(np.sum(valid)) < 8:
            continue
        a = x0[valid]
        b = x1[valid]
        sa = float(np.std(a))
        sb = float(np.std(b))
        if sa <= 1e-12 or sb <= 1e-12:
            continue
        rho = float(np.corrcoef(a, b)[0, 1])
        if math.isfinite(rho):
            rhos.append(rho)
    if not rhos:
        return None
    med_rho = float(np.median(rhos))
    if med_rho <= 0.0:
        return 0.5
    if med_rho >= 0.995:
        return 250.0
    hl = -math.log(2.0) / math.log(med_rho)
    return round(max(0.5, min(250.0, hl)), 2)


def run_cross_sectional_momentum_analysis(
    panel_by_sym: Mapping[str, Sequence[dict[str, Any]]],
    *,
    factor_id: str = "csmom_vol_adj",
    forward_horizon: int = 8,
    interval: str = "15m",
    market: str = "crypto",
    oos_ratio: float = 0.20,
    fee_bps_one_way: float = 4.0,
    gp_kappa_override: float | None = None,
    liquidation_nav: float = DEFAULT_LIQUIDATION_NAV,
) -> dict[str, Any]:
    """执行完整多标的截面 + 动量因子评估（严格 T-1 信号 -> T 收盘成交、PIT universe、漂移换手 + 期末清仓、真实 HAC t 值）。"""
    panel = _align_universe_panel(panel_by_sym)
    if not panel.get("ok"):
        return panel

    T = panel["T"]
    N = panel["N"]
    ts = panel["ts"]
    syms = panel["symbols"]
    close = panel["tensors"]["close"]
    close_ff = np.asarray(panel["close_ff"], dtype=np.float64)
    obs_mask = np.asarray(panel["observed_mask"], dtype=bool)
    tradable_mask = np.asarray(panel["tradable_mask"], dtype=bool)
    oi_obs_mask = np.asarray(panel["oi_observed_mask"], dtype=bool)
    h = max(1, min(48, int(forward_horizon)))
    canon_mkt = canonicalize_market(market)
    is_tradfi = canon_mkt == "tradfi"
    bpy = _bars_per_year(interval, market=canon_mkt)
    horizon_warning = (
        "forward_horizon < 4 换手极高，仅供微结构自相关诊断，不可直接交易"
        if h < 4
        else None
    )

    if T < 100 + h:
        return {"ok": False, "error": f"多标的对齐后仅 {T} 根，至少需要 {100 + h} 根"}

    # 从 close[t] 成交持有至 t+h 的实际可实现收益率（中途退市按截至 t+h 的最后真实收盘价 close_ff[t+h] 结算，绝不偷看未来退市）
    fwd_ret = np.full((T, N), np.nan, dtype=np.float64)
    valid_fwd = (
        tradable_mask[:-h]
        & np.isfinite(close[:-h])
        & (close[:-h] > 1e-12)
        & np.isfinite(close_ff[h:])
        & (close_ff[h:] > 1e-12)
    )
    fwd_ret[:-h] = np.where(valid_fwd, (close_ff[h:] - close[:-h]) / np.where(valid_fwd, close[:-h], 1.0), np.nan)

    oos_split = int(T * (1.0 - max(0.10, min(0.35, float(oos_ratio)))))
    all_factors = compute_cs_momentum_factors(panel, oos_split=oos_split)

    # 严格仅按前 80% 样本内真实观测到的 oi>0 统计 OI 覆盖率（不计未上市、不计回填/占位）
    is_cut = max(1, oos_split)
    obs_is_total = int(np.sum(obs_mask[:is_cut]))
    oi_obs_is_total = int(np.sum(oi_obs_mask[:is_cut]))
    is_oi_cov_listed = (float(oi_obs_is_total) / float(obs_is_total)) if obs_is_total > 0 else 0.0
    is_oi_cov_pct = round(is_oi_cov_listed * 100.0, 2)
    oi_covariate_shift_guarded = bool((not is_tradfi) and is_oi_cov_listed < 0.25)

    # 美股资产分层去均值（逐期 t 按当期实际可交易标的判断，绝不用全样本标的数前视开关）
    etf_mask = np.array([str(s).upper() in _TRADFI_ETF_SET for s in syms], dtype=bool)
    eq_mask = ~etf_mask
    asset_group_neutralized = False
    if is_tradfi:
        for fid, fraw in list(all_factors.items()):
            f_adj = np.copy(fraw)
            for t in range(T):
                etf_t = etf_mask & obs_mask[t]
                eq_t = eq_mask & obs_mask[t]
                if int(np.sum(etf_t)) < 2 or int(np.sum(eq_t)) < 3:
                    continue
                asset_group_neutralized = True
                for grp_mask in (etf_t, eq_t):
                    vals = f_adj[t, grp_mask]
                    fin = np.isfinite(vals)
                    if int(np.sum(fin)) >= 2:
                        vals_c = np.copy(vals)
                        vals_c[fin] = vals_c[fin] - float(np.mean(vals_c[fin]))
                        f_adj[t, grp_mask] = vals_c
            all_factors[fid] = f_adj

    target_fid = factor_id if factor_id in all_factors else "csmom_vol_adj"

    def _score_factor(fmat: np.ndarray, start_t: int, end_t: int) -> dict[str, Any]:
        # P0-3 严格对齐执行时点：用 t-1 收盘已知信号 fmat[t-1] 预测从 close[t] 到 close[t+h] 的收益 fwd_ret[t]
        ics: list[float] = []
        ic_ts: list[int] = []
        t_lo = max(1, int(start_t))
        t_hi = max(t_lo, int(end_t) - h)
        for t in range(t_lo, t_hi):
            sig_t = np.where(tradable_mask[t], fmat[t - 1], np.nan)
            ic_t = _spearman_1d(sig_t, fwd_ret[t])
            if math.isfinite(ic_t):
                ics.append(ic_t)
                ic_ts.append(int(ts[t]))
        if len(ics) < 10:
            return {
                "mean_ic": 0.0,
                "icir": 0.0,
                "t_stat": None,
                "t_stat_valid": False,
                "hac_lag": None,
                "required_hac_lag": max(0, h - 1),
                "hac_status": "INSUFFICIENT_SAMPLES",
                "nw_var": None,
                "n_ic_obs": len(ics),
                "pos_rate": 50.0,
                "ics": [],
                "ts": [],
            }
        arr = np.array(ics, dtype=np.float64)
        mu = float(np.mean(arr))
        sd = float(np.std(arr))
        icir = mu / max(sd, 1e-6)
        hac = _compute_newey_west_tstat(arr, horizon=h)
        raw_t = hac["t_stat"]
        t_stat_val = round(max(-30.0, min(30.0, float(raw_t))), 2) if (hac["t_stat_valid"] and raw_t is not None) else None
        pos_rate = float(np.mean(arr > 0) * 100.0)
        return {
            "mean_ic": round(mu, 4),
            "icir": round(icir, 3),
            "t_stat": t_stat_val,
            "t_stat_valid": bool(hac["t_stat_valid"]),
            "hac_lag": hac["hac_lag"],
            "required_hac_lag": hac["required_hac_lag"],
            "hac_status": hac["hac_status"],
            "nw_var": hac["nw_var"],
            "n_ic_obs": int(arr.size),
            "pos_rate": round(pos_rate, 1),
            "ics": ics,
            "ts": ic_ts,
        }

    # 1) 6 大截面/动量因子横向赛马榜（严格仅依 80% 样本内符号定向与排序，绝不偷看 20% OOS）
    def _infer_is_direction(is_stats: dict[str, Any]) -> tuple[int, str]:
        t_val = is_stats.get("t_stat")
        if (
            bool(is_stats.get("t_stat_valid"))
            and t_val is not None
            and float(is_stats.get("mean_ic", 0.0)) <= -0.008
            and float(t_val) <= -1.0
        ):
            return -1, "reversal"
        return 1, "momentum"

    def _orient_stats(stats: dict[str, Any], sign: int) -> dict[str, Any]:
        out = dict(stats)
        if sign >= 0:
            return out
        out["mean_ic"] = round(-float(stats["mean_ic"]), 4)
        out["icir"] = round(-float(stats["icir"]), 3)
        out["t_stat"] = round(-float(stats["t_stat"]), 2) if stats.get("t_stat") is not None else None
        out["pos_rate"] = round(100.0 - float(stats["pos_rate"]), 1)
        out["ics"] = [-float(x) for x in (stats.get("ics") or [])]
        out["ts"] = list(stats.get("ts") or [])
        return out

    leaderboard: list[dict[str, Any]] = []
    direction_by_fid: dict[str, tuple[int, str]] = {}
    for spec in CS_FACTOR_SPECS:
        fid = spec["id"]
        fm = all_factors[fid]
        raw_is = _score_factor(fm, 25, oos_split)
        raw_oos = _score_factor(fm, oos_split, T)
        sign, dir_label = _infer_is_direction(raw_is)
        direction_by_fid[fid] = (sign, dir_label)
        is_s = _orient_stats(raw_is, sign)
        oos_s = _orient_stats(raw_oos, sign)
        applicable = not (is_tradfi and fid in _CRYPTO_ONLY_CS_FACTORS)
        half_life_bars = _estimate_panel_signal_half_life(fm, 25, oos_split)
        leaderboard.append({
            "id": fid,
            "name_cn": spec["name_cn"],
            "name_en": spec["name_en"],
            "family": spec["family"],
            "horizon_tier": spec.get("horizon_tier", "medium_trend"),
            "recommended_role": spec.get("recommended_role", "alpha_core"),
            "signal_half_life_bars": half_life_bars,
            "desc_cn": spec["desc_cn"],
            "applicable": applicable,
            "direction": dir_label,
            "direction_sign": sign,
            "raw_is_mean_ic": raw_is["mean_ic"],
            "raw_oos_mean_ic": raw_oos["mean_ic"],
            "is_mean_ic": is_s["mean_ic"],
            "is_icir": is_s["icir"],
            "is_t_stat": is_s["t_stat"],
            "is_t_stat_valid": is_s["t_stat_valid"],
            "is_hac_lag": is_s["hac_lag"],
            "is_hac_status": is_s["hac_status"],
            "is_pos_rate_pct": is_s["pos_rate"],
            "oos_mean_ic": oos_s["mean_ic"],
            "oos_icir": oos_s["icir"],
            "oos_t_stat": oos_s["t_stat"],
            "oos_t_stat_valid": oos_s["t_stat_valid"],
            "oos_hac_lag": oos_s["hac_lag"],
            "oos_hac_status": oos_s["hac_status"],
            "oos_pos_rate_pct": oos_s["pos_rate"],
        })
    leaderboard.sort(
        key=lambda r: (
            bool(r.get("applicable", True)),
            bool(r.get("is_t_stat_valid", False)),
            float(r["is_icir"]),
            float(r["is_t_stat"]) if r.get("is_t_stat") is not None else float("-inf"),
        ),
        reverse=True,
    )

    # 2) 针对当前选定因子计算组合回测：
    #    - 严格 T-1 信号 (fmat[t-1]) -> T 收盘成交 (close[t]) -> 持有收益 [close[t], close_ff[t+h]]；
    #    - 严格基于持有期漂移后的真实权重计算换手，含中间清仓与样本末强制清仓；
    #    - 覆盖 Q 分组、LS、GP（含 parity 基准）、CTA 全部四类组合。
    target_sign, target_direction = direction_by_fid.get(target_fid, (1, "momentum"))
    fmat = all_factors[target_fid] * float(target_sign)
    # 严禁使用全样本最终 N 决定分组数：固定 5 个语义槽位 [0=Bottom, 1=Q2, 2=Mid, 3=Q4, 4=Top]，
    # 每个调仓日仅按当时 PIT 有效可交易标的数 idx_valid.size 动态计算当期分组数 q_t。
    q_slots = 5
    q_slot_ever_used = [False] * q_slots
    is_rebal_indices = list(range(25, max(25, oos_split - h), h))
    oos_rebal_indices = list(range(oos_split, max(oos_split, T - h), h))
    rebal_indices = is_rebal_indices + oos_rebal_indices
    n_steps = len(rebal_indices)

    q_eq = np.ones((n_steps + 1, q_slots), dtype=np.float64)
    q_gross_eq = np.ones((n_steps + 1, q_slots), dtype=np.float64)
    ls_eq = np.ones(n_steps + 1, dtype=np.float64)
    ls_gross_eq = np.ones(n_steps + 1, dtype=np.float64)
    gp_ls_eq = np.ones(n_steps + 1, dtype=np.float64)
    gp_ls_gross_eq = np.ones(n_steps + 1, dtype=np.float64)
    gp_ref_eq = np.ones(n_steps + 1, dtype=np.float64)
    gp_ref_gross_eq = np.ones(n_steps + 1, dtype=np.float64)
    cta_top_eq = np.ones(n_steps + 1, dtype=np.float64)
    cta_top_gross_eq = np.ones(n_steps + 1, dtype=np.float64)
    bench_eq = np.ones(n_steps + 1, dtype=np.float64)
    curve_ts = [int(ts[min(T - 1, 25)])]
    curve_is_oos = [False]
    ls_rets_is: list[float] = []
    ls_rets_oos: list[float] = []
    gp_ls_rets_is: list[float] = []
    gp_ls_rets_oos: list[float] = []
    gp_ref_rets_is: list[float] = []
    gp_ref_rets_oos: list[float] = []
    q_turnovers: list[list[float]] = [[] for _ in range(q_slots)]
    ls_turnovers: list[float] = []
    gp_ls_turnovers: list[float] = []
    gp_ref_turnovers: list[float] = []
    cta_turnovers: list[float] = []
    rebal_audit: list[dict[str, Any]] = []

    fee_one_way = max(0.0, float(fee_bps_one_way)) * 1e-4
    short_borrow_per_step = (
        (0.5 * 0.015 / max(1.0, bpy / max(1, h)))
        if (is_tradfi and fee_one_way > 0.0)
        else 0.0
    )
    # 全部记录“当前真实漂移后持仓权重”，首期从 0 建仓；并记录各轨道破产与强平状态
    eff_liq_nav = max(0.0, float(liquidation_nav))
    cur_q_w = np.zeros((q_slots, N), dtype=np.float64)
    cur_ls_w = np.zeros(N, dtype=np.float64)
    cur_gp_ls_w = np.zeros(N, dtype=np.float64)
    cur_gp_ref_w = np.zeros(N, dtype=np.float64)
    cur_cta_w = np.zeros(N, dtype=np.float64)
    q_bankrupt = [False] * q_slots
    ls_bankrupt = False
    gp_ref_bankrupt = False
    gp_ls_bankrupt = False
    cta_bankrupt = False
    q_liq_cnt = [0] * q_slots
    ls_liq_cnt = 0
    gp_ref_liq_cnt = 0
    gp_ls_liq_cnt = 0
    cta_liq_cnt = 0

    def _step_leg_with_solvency(
        w_target: np.ndarray,
        cur_w: np.ndarray,
        ret_vec: np.ndarray,
        prev_eq: float,
        prev_gross_eq: float,
        is_bankrupt: bool,
        *,
        apply_short_borrow: bool = False,
    ) -> tuple[np.ndarray, float, float, float, float, float, bool, bool]:
        """单条组合轨的偿付能力与强平推进：破产后停止交易/计费并锁零净值，严禁 1e-6 续命归一化。"""
        zeros_n = np.zeros(N, dtype=np.float64)
        if is_bankrupt or prev_eq <= 0.0:
            return zeros_n, 0.0, 0.0, 0.0, 0.0, 0.0, True, False
        turn = float(np.sum(np.abs(w_target - cur_w)))
        g_ret = float(np.dot(w_target, ret_vec))
        borrow_c = (
            short_borrow_per_step * (float(np.sum(np.maximum(0.0, -w_target))) / 0.5)
            if apply_short_borrow
            else 0.0
        )
        n_ret = g_ret - turn * fee_one_way - borrow_c
        drifted, d_st = _compute_drifted_weights(
            w_target,
            ret_vec,
            liquidation_nav=eff_liq_nav,
            max_gross_leverage=DEFAULT_MAX_DRIFTED_GROSS,
            return_status=True,
        )
        # 非破产维护保证金强平（0 < raw_end_nav <= eff_liq_nav）：仓位被强平归零，必须补计强平换手与手续费
        if bool(d_st["liquidated"]) and (not bool(d_st["bankrupt"])):
            liq_turn = float(np.sum(np.abs(w_target) * np.maximum(0.0, 1.0 + ret_vec)))
            turn += liq_turn
            n_ret -= liq_turn * fee_one_way
        raw_gross_eq = prev_gross_eq * (1.0 + g_ret)
        raw_net_eq = prev_eq * (1.0 + n_ret)
        hit_bankrupt = (
            bool(d_st["bankrupt"])
            or (not math.isfinite(raw_net_eq))
            or raw_net_eq <= 0.0
            or (1.0 + n_ret) <= 0.0
        )
        if hit_bankrupt:
            next_gross = max(0.0, raw_gross_eq) if (math.isfinite(raw_gross_eq) and (1.0 + g_ret) > 0.0) else 0.0
            return zeros_n, turn, max(-1.0, g_ret), -1.0, next_gross, 0.0, True, True
        next_gross = max(0.0, raw_gross_eq) if math.isfinite(raw_gross_eq) else 0.0
        return drifted, turn, g_ret, n_ret, next_gross, float(raw_net_eq), False, bool(d_st["liquidated"])

    # Gârleanu & Pedersen (2013) 样本内衰减率估计 + 最优部分调仓对照参数（零 OOS 泄漏）
    from quant_system.research_os.gp_rebalancer import build_gp_schedule_params, step_gp_weights

    gp_params = build_gp_schedule_params(
        fmat,
        oos_split,
        fee_bps_one_way=fee_bps_one_way,
        step=h,
        kappa_override=gp_kappa_override,
    )
    gp_alpha = float(gp_params["alpha"])
    gp_aim_disc = float(gp_params["aim_discount"])

    tsmom_mat = all_factors["tsmom_multi"]
    is_step_count = len(is_rebal_indices)
    has_is_oos_purge_gap = bool(
        is_step_count > 0
        and len(oos_rebal_indices) > 0
        and (int(is_rebal_indices[-1]) + h) < int(oos_rebal_indices[0])
    )
    for step_i, t in enumerate(rebal_indices):
        # IS 末步与 oos_split 之间存在 purge 空白期时，在进入 OOS 首步前强制清仓归零权重，
        # 防止断层漂移权重跨界继承（并将 IS 期末平仓换手与费率计入 IS 末步而非白嫖免手费）
        if has_is_oos_purge_gap and step_i == is_step_count:
            for q in range(q_slots):
                if (not q_bankrupt[q]) and q_eq[step_i, q] > 0.0:
                    pt_q = float(np.sum(np.abs(cur_q_w[q])))
                    if pt_q > 1e-12:
                        next_q_val = q_eq[step_i, q] * (1.0 - pt_q * fee_one_way)
                        if (not math.isfinite(next_q_val)) or next_q_val <= 0.0:
                            q_bankrupt[q] = True
                            q_eq[step_i, q] = 0.0
                        else:
                            q_eq[step_i, q] = next_q_val
                        if q_turnovers[q]:
                            q_turnovers[q][-1] += pt_q
                cur_q_w[q] = 0.0

            if (not ls_bankrupt) and ls_eq[step_i] > 0.0:
                pt_ls = float(np.sum(np.abs(cur_ls_w)))
                if pt_ls > 1e-12:
                    pt_ls_cost = pt_ls * fee_one_way
                    next_ls_val = ls_eq[step_i] * (1.0 - pt_ls_cost)
                    if (not math.isfinite(next_ls_val)) or next_ls_val <= 0.0:
                        ls_bankrupt = True
                        ls_eq[step_i] = 0.0
                        if ls_rets_is:
                            ls_rets_is[-1] = -1.0
                    else:
                        ls_eq[step_i] = next_ls_val
                        if ls_rets_is:
                            ls_rets_is[-1] = (1.0 + ls_rets_is[-1]) * (1.0 - pt_ls_cost) - 1.0
                    if ls_turnovers:
                        ls_turnovers[-1] += pt_ls
            cur_ls_w = np.zeros(N, dtype=np.float64)

            if (not gp_ref_bankrupt) and gp_ref_eq[step_i] > 0.0:
                pt_gr = float(np.sum(np.abs(cur_gp_ref_w)))
                if pt_gr > 1e-12:
                    pt_gr_cost = pt_gr * fee_one_way
                    next_gr_val = gp_ref_eq[step_i] * (1.0 - pt_gr_cost)
                    if (not math.isfinite(next_gr_val)) or next_gr_val <= 0.0:
                        gp_ref_bankrupt = True
                        gp_ref_eq[step_i] = 0.0
                        if gp_ref_rets_is:
                            gp_ref_rets_is[-1] = -1.0
                    else:
                        gp_ref_eq[step_i] = next_gr_val
                        if gp_ref_rets_is:
                            gp_ref_rets_is[-1] = (1.0 + gp_ref_rets_is[-1]) * (1.0 - pt_gr_cost) - 1.0
                    if gp_ref_turnovers:
                        gp_ref_turnovers[-1] += pt_gr
            cur_gp_ref_w = np.zeros(N, dtype=np.float64)

            if (not gp_ls_bankrupt) and gp_ls_eq[step_i] > 0.0:
                pt_gl = float(np.sum(np.abs(cur_gp_ls_w)))
                if pt_gl > 1e-12:
                    pt_gl_cost = pt_gl * fee_one_way
                    next_gl_val = gp_ls_eq[step_i] * (1.0 - pt_gl_cost)
                    if (not math.isfinite(next_gl_val)) or next_gl_val <= 0.0:
                        gp_ls_bankrupt = True
                        gp_ls_eq[step_i] = 0.0
                        if gp_ls_rets_is:
                            gp_ls_rets_is[-1] = -1.0
                    else:
                        gp_ls_eq[step_i] = next_gl_val
                        if gp_ls_rets_is:
                            gp_ls_rets_is[-1] = (1.0 + gp_ls_rets_is[-1]) * (1.0 - pt_gl_cost) - 1.0
                    if gp_ls_turnovers:
                        gp_ls_turnovers[-1] += pt_gl
            cur_gp_ls_w = np.zeros(N, dtype=np.float64)

            if (not cta_bankrupt) and cta_top_eq[step_i] > 0.0:
                pt_cta = float(np.sum(np.abs(cur_cta_w)))
                if pt_cta > 1e-12:
                    next_cta_val = cta_top_eq[step_i] * (1.0 - pt_cta * fee_one_way)
                    if (not math.isfinite(next_cta_val)) or next_cta_val <= 0.0:
                        cta_bankrupt = True
                        cta_top_eq[step_i] = 0.0
                    else:
                        cta_top_eq[step_i] = next_cta_val
                    if cta_turnovers:
                        cta_turnovers[-1] += pt_cta
            cur_cta_w = np.zeros(N, dtype=np.float64)

        is_step_strict_is = (t + h) < oos_split
        is_step_strict_oos = t >= oos_split
        sig_t = t - 1
        row = fmat[sig_t]
        ret_row = fwd_ret[t]
        ret_clean = np.nan_to_num(ret_row, nan=0.0, posinf=0.0, neginf=0.0)

        # P0-2 & P0-3 & Round-2 问题 2：调仓资格与分组数 q_t 严格仅依赖截至 t 已知的 PIT 有效标的数
        elig_mask = tradable_mask[t] & np.isfinite(row)
        idx_valid = np.where(elig_mask)[0]
        q_t = _pit_quantile_count(int(idx_valid.size))

        if q_t < 3:
            # 当期有效标的不足 3 个、无法分组时目标权重归零：对未破产轨道的既有漂移持仓真实平仓并计换手与费用
            for q in range(q_slots):
                if q_bankrupt[q] or q_eq[step_i, q] <= 0.0:
                    q_bankrupt[q] = True
                    q_turnovers[q].append(0.0)
                    cur_q_w[q] = 0.0
                    q_gross_eq[step_i + 1, q] = 0.0
                    q_eq[step_i + 1, q] = 0.0
                    continue
                turn_q = float(np.sum(np.abs(cur_q_w[q])))
                q_turnovers[q].append(turn_q)
                cur_q_w[q] = 0.0
                q_gross_eq[step_i + 1, q] = q_gross_eq[step_i, q]
                next_q_eq = q_eq[step_i, q] * (1.0 - turn_q * fee_one_way)
                if (not math.isfinite(next_q_eq)) or next_q_eq <= 0.0:
                    q_bankrupt[q] = True
                    q_eq[step_i + 1, q] = 0.0
                else:
                    q_eq[step_i + 1, q] = next_q_eq

            if ls_bankrupt or ls_eq[step_i] <= 0.0:
                ls_bankrupt = True
                turn_ls, ls_r = 0.0, 0.0
                cur_ls_w = np.zeros(N, dtype=np.float64)
                ls_turnovers.append(0.0)
                ls_gross_eq[step_i + 1] = 0.0
                ls_eq[step_i + 1] = 0.0
            else:
                turn_ls = float(np.sum(np.abs(cur_ls_w)))
                cur_ls_w = np.zeros(N, dtype=np.float64)
                ls_turnovers.append(turn_ls)
                ls_r = -turn_ls * fee_one_way
                ls_gross_eq[step_i + 1] = ls_gross_eq[step_i]
                next_ls_eq = ls_eq[step_i] * (1.0 + ls_r)
                if (not math.isfinite(next_ls_eq)) or next_ls_eq <= 0.0:
                    ls_bankrupt = True
                    ls_r = -1.0
                    ls_eq[step_i + 1] = 0.0
                else:
                    ls_eq[step_i + 1] = next_ls_eq

            if gp_ref_bankrupt or gp_ref_eq[step_i] <= 0.0:
                gp_ref_bankrupt = True
                turn_gp_ref, gp_ref_r = 0.0, 0.0
                cur_gp_ref_w = np.zeros(N, dtype=np.float64)
                gp_ref_turnovers.append(0.0)
                gp_ref_gross_eq[step_i + 1] = 0.0
                gp_ref_eq[step_i + 1] = 0.0
            else:
                turn_gp_ref = float(np.sum(np.abs(cur_gp_ref_w)))
                cur_gp_ref_w = np.zeros(N, dtype=np.float64)
                gp_ref_turnovers.append(turn_gp_ref)
                gp_ref_r = -turn_gp_ref * fee_one_way
                gp_ref_gross_eq[step_i + 1] = gp_ref_gross_eq[step_i]
                next_gp_ref_eq = gp_ref_eq[step_i] * (1.0 + gp_ref_r)
                if (not math.isfinite(next_gp_ref_eq)) or next_gp_ref_eq <= 0.0:
                    gp_ref_bankrupt = True
                    gp_ref_r = -1.0
                    gp_ref_eq[step_i + 1] = 0.0
                else:
                    gp_ref_eq[step_i + 1] = next_gp_ref_eq

            if gp_ls_bankrupt or gp_ls_eq[step_i] <= 0.0:
                gp_ls_bankrupt = True
                turn_gp_ls, gp_ls_r = 0.0, 0.0
                cur_gp_ls_w = np.zeros(N, dtype=np.float64)
                gp_ls_turnovers.append(0.0)
                gp_ls_gross_eq[step_i + 1] = 0.0
                gp_ls_eq[step_i + 1] = 0.0
            else:
                turn_gp_ls = float(np.sum(np.abs(cur_gp_ls_w)))
                cur_gp_ls_w = np.zeros(N, dtype=np.float64)
                gp_ls_turnovers.append(turn_gp_ls)
                gp_ls_r = -turn_gp_ls * fee_one_way
                gp_ls_gross_eq[step_i + 1] = gp_ls_gross_eq[step_i]
                next_gp_ls_eq = gp_ls_eq[step_i] * (1.0 + gp_ls_r)
                if (not math.isfinite(next_gp_ls_eq)) or next_gp_ls_eq <= 0.0:
                    gp_ls_bankrupt = True
                    gp_ls_r = -1.0
                    gp_ls_eq[step_i + 1] = 0.0
                else:
                    gp_ls_eq[step_i + 1] = next_gp_ls_eq

            if cta_bankrupt or cta_top_eq[step_i] <= 0.0:
                cta_bankrupt = True
                turn_cta, cta_r = 0.0, 0.0
                cur_cta_w = np.zeros(N, dtype=np.float64)
                cta_turnovers.append(0.0)
                cta_top_gross_eq[step_i + 1] = 0.0
                cta_top_eq[step_i + 1] = 0.0
            else:
                turn_cta = float(np.sum(np.abs(cur_cta_w)))
                cur_cta_w = np.zeros(N, dtype=np.float64)
                cta_turnovers.append(turn_cta)
                cta_r = -turn_cta * fee_one_way
                cta_top_gross_eq[step_i + 1] = cta_top_gross_eq[step_i]
                next_cta_eq = cta_top_eq[step_i] * (1.0 + cta_r)
                if (not math.isfinite(next_cta_eq)) or next_cta_eq <= 0.0:
                    cta_bankrupt = True
                    cta_top_eq[step_i + 1] = 0.0
                else:
                    cta_top_eq[step_i + 1] = next_cta_eq

            bench_eq[step_i + 1] = bench_eq[step_i]
            if is_step_strict_is:
                ls_rets_is.append(ls_r)
                gp_ls_rets_is.append(gp_ls_r)
                gp_ref_rets_is.append(gp_ref_r)
            elif is_step_strict_oos:
                ls_rets_oos.append(ls_r)
                gp_ls_rets_oos.append(gp_ls_r)
                gp_ref_rets_oos.append(gp_ref_r)
            rebal_audit.append({
                "t": int(t),
                "signal_t": int(sig_t),
                "exit_t": int(min(T - 1, t + h)),
                "q_cnt": 0,
                "universe": [syms[k] for k in idx_valid],
                "q_weights": {"q1": {}, "q_mid": {}, "q_top": {}},
                "ls_weights": {},
                "cta_weights": {},
                "gp_ls_weights": {},
                "turnovers": {
                    "ls": turn_ls,
                    "gp_ls": turn_gp_ls,
                    "gp_ref": turn_gp_ref,
                    "cta": turn_cta,
                },
            })
            curve_ts.append(int(ts[min(T - 1, t + h)]))
            curve_is_oos.append(is_step_strict_oos)
            continue

        bench_eq[step_i + 1] = max(0.0, bench_eq[step_i] * (1.0 + float(np.mean(ret_clean[idx_valid]))))

        order = idx_valid[np.argsort(row[idx_valid], kind="mergesort")]
        chunks = np.array_split(order, q_t)
        slot_chunks = _map_chunks_to_canonical_q_slots(chunks)

        # Q1 ~ Q_top 分组（语义锚定 5 槽位，按漂移后真实权重计换手，并在持有期末执行偿付能力/强平检查）
        q_step_turns: list[float] = []
        q_target_by_slot: dict[int, np.ndarray] = {}
        for q in range(q_slots):
            ch = slot_chunks.get(q)
            w_q = np.zeros(N, dtype=np.float64)
            if (not q_bankrupt[q]) and ch is not None and ch.size > 0:
                q_slot_ever_used[q] = True
                w_q[ch] = 1.0 / float(ch.size)
            q_target_by_slot[q] = w_q
            next_qw, turn_q, _q_g, _q_n, next_qg_eq, next_qn_eq, q_bk, q_liq = _step_leg_with_solvency(
                w_q,
                cur_q_w[q],
                ret_clean,
                float(q_eq[step_i, q]),
                float(q_gross_eq[step_i, q]),
                q_bankrupt[q],
                apply_short_borrow=False,
            )
            q_bankrupt[q] = q_bk
            if q_liq:
                q_liq_cnt[q] += 1
            cur_q_w[q] = next_qw
            q_turnovers[q].append(turn_q)
            if ch is not None and ch.size > 0:
                q_step_turns.append(turn_q)
            q_gross_eq[step_i + 1, q] = next_qg_eq
            q_eq[step_i + 1, q] = next_qn_eq

        # 市场中性多空（做多 Top + 做空 Bottom，gross=1.0；破产后停仓停费）
        w_ls_raw = np.zeros(N, dtype=np.float64)
        top_ch = chunks[-1]
        bot_ch = chunks[0]
        if top_ch.size > 0:
            w_ls_raw[top_ch] += 0.5 / float(top_ch.size)
        if bot_ch.size > 0:
            w_ls_raw[bot_ch] -= 0.5 / float(bot_ch.size)
        w_ls = np.zeros(N, dtype=np.float64) if ls_bankrupt else w_ls_raw
        cur_ls_w, turn_ls, _ls_g, ls_r, ls_gross_eq[step_i + 1], ls_eq[step_i + 1], ls_bankrupt, ls_liq = _step_leg_with_solvency(
            w_ls,
            cur_ls_w,
            ret_clean,
            float(ls_eq[step_i]),
            float(ls_gross_eq[step_i]),
            ls_bankrupt,
            apply_short_borrow=True,
        )
        if ls_liq:
            ls_liq_cnt += 1
        ls_turnovers.append(turn_ls)

        # 同目标敞口（Parity）静态基准 w_ref = aim_discount * w_ls_raw（独立跟踪自身破产状态）
        w_gp_ref = np.zeros(N, dtype=np.float64) if gp_ref_bankrupt else (w_ls_raw * gp_aim_disc)
        cur_gp_ref_w, turn_gp_ref, _gp_ref_g, gp_ref_r, gp_ref_gross_eq[step_i + 1], gp_ref_eq[step_i + 1], gp_ref_bankrupt, gp_ref_liq = _step_leg_with_solvency(
            w_gp_ref,
            cur_gp_ref_w,
            ret_clean,
            float(gp_ref_eq[step_i]),
            float(gp_ref_gross_eq[step_i]),
            gp_ref_bankrupt,
            apply_short_borrow=True,
        )
        if gp_ref_liq:
            gp_ref_liq_cnt += 1
        gp_ref_turnovers.append(turn_gp_ref)

        # 同窗配对 Gârleanu & Pedersen (2013) 动态平滑调仓多空对照（独立跟踪自身破产状态）
        if gp_ls_bankrupt:
            w_gp_ls = np.zeros(N, dtype=np.float64)
        else:
            prev_gp_tradable = np.where(tradable_mask[t], cur_gp_ls_w, 0.0)
            w_gp_ls = step_gp_weights(
                prev_gp_tradable,
                w_ls_raw,
                alpha=gp_alpha,
                aim_discount=gp_aim_disc,
                max_gross=1.0,
            )
            w_gp_ls = np.where(tradable_mask[t], w_gp_ls, 0.0)
        cur_gp_ls_w, turn_gp_ls, _gp_ls_g, gp_ls_r, gp_ls_gross_eq[step_i + 1], gp_ls_eq[step_i + 1], gp_ls_bankrupt, gp_ls_liq = _step_leg_with_solvency(
            w_gp_ls,
            cur_gp_ls_w,
            ret_clean,
            float(gp_ls_eq[step_i]),
            float(gp_ls_gross_eq[step_i]),
            gp_ls_bankrupt,
            apply_short_borrow=True,
        )
        if gp_ls_liq:
            gp_ls_liq_cnt += 1
        gp_ls_turnovers.append(turn_gp_ls)

        # 「截面优选 Top + 体制适配趋势过滤」纯多头 CTA（严格用 t-1 时刻 TSMOM 信号）
        # 当因子样本内定向为 reversal 时，反转多头天然偏超卖，仅剔除极端自由落体（>-0.75），避免与追涨阈值 >0.05 互斥错杀
        top_syms = chunks[-1]
        ts_scores = np.nan_to_num(tsmom_mat[sig_t, top_syms], nan=0.0)
        long_mask = (ts_scores > -0.75) if target_direction == "reversal" else (ts_scores > 0.05)
        w_cta = np.zeros(N, dtype=np.float64)
        if (not cta_bankrupt) and np.any(long_mask):
            sel = top_syms[long_mask]
            w_cta[sel] = 1.0 / float(sel.size)
        cur_cta_w, turn_cta, _cta_g, _cta_r, cta_top_gross_eq[step_i + 1], cta_top_eq[step_i + 1], cta_bankrupt, cta_liq = _step_leg_with_solvency(
            w_cta,
            cur_cta_w,
            ret_clean,
            float(cta_top_eq[step_i]),
            float(cta_top_gross_eq[step_i]),
            cta_bankrupt,
            apply_short_borrow=False,
        )
        if cta_liq:
            cta_liq_cnt += 1
        cta_turnovers.append(turn_cta)

        if is_step_strict_is:
            ls_rets_is.append(ls_r)
            gp_ls_rets_is.append(gp_ls_r)
            gp_ref_rets_is.append(gp_ref_r)
        elif is_step_strict_oos:
            ls_rets_oos.append(ls_r)
            gp_ls_rets_oos.append(gp_ls_r)
            gp_ref_rets_oos.append(gp_ref_r)

        rebal_audit.append({
            "t": int(t),
            "signal_t": int(sig_t),
            "exit_t": int(min(T - 1, t + h)),
            "q_cnt": int(q_t),
            "universe": [syms[k] for k in idx_valid],
            "q_weights": {
                "q1": {syms[k]: round(float(q_target_by_slot[0][k]), 6) for k in range(N) if abs(q_target_by_slot[0][k]) > 1e-12},
                "q_mid": {syms[k]: round(float(q_target_by_slot[2][k]), 6) for k in range(N) if abs(q_target_by_slot[2][k]) > 1e-12},
                "q_top": {syms[k]: round(float(q_target_by_slot[4][k]), 6) for k in range(N) if abs(q_target_by_slot[4][k]) > 1e-12},
            },
            "ls_weights": {syms[k]: round(float(w_ls[k]), 6) for k in range(N) if abs(w_ls[k]) > 1e-12},
            "cta_weights": {syms[k]: round(float(w_cta[k]), 6) for k in range(N) if abs(w_cta[k]) > 1e-12},
            "gp_ls_weights": {syms[k]: round(float(w_gp_ls[k]), 6) for k in range(N) if abs(w_gp_ls[k]) > 1e-12},
            "turnovers": {
                "q": q_step_turns,
                "ls": turn_ls,
                "gp_ls": turn_gp_ls,
                "gp_ref": turn_gp_ref,
                "cta": turn_cta,
            },
        })
        curve_ts.append(int(ts[min(T - 1, t + h)]))
        curve_is_oos.append(is_step_strict_oos)

    # 样本末强制清仓（P1-6）：仅对未破产轨道将期末漂移后剩余持仓全部平仓，已破产轨道已停止计费
    liq_q_turns_all: list[float] = []
    for q in range(q_slots):
        lt_q = 0.0 if (q_bankrupt[q] or q_eq[-1, q] <= 0.0) else float(np.sum(np.abs(cur_q_w[q])))
        liq_q_turns_all.append(lt_q)
        if lt_q > 1e-12:
            next_q_end = q_eq[-1, q] * (1.0 - lt_q * fee_one_way)
            if (not math.isfinite(next_q_end)) or next_q_end <= 0.0:
                q_bankrupt[q] = True
                q_eq[-1, q] = 0.0
            else:
                q_eq[-1, q] = next_q_end
            cur_q_w[q] = 0.0

    active_q_slots = [q for q in range(q_slots) if q_slot_ever_used[q]]
    if not active_q_slots:
        active_q_slots = [0, 2, 4]
    liq_q_turns = [liq_q_turns_all[q] for q in active_q_slots]

    liq_ls_turn = 0.0 if (ls_bankrupt or ls_eq[-1] <= 0.0) else float(np.sum(np.abs(cur_ls_w)))
    if liq_ls_turn > 1e-12:
        liq_ls_cost = liq_ls_turn * fee_one_way
        next_ls_end = ls_eq[-1] * (1.0 - liq_ls_cost)
        if (not math.isfinite(next_ls_end)) or next_ls_end <= 0.0:
            ls_bankrupt = True
            ls_eq[-1] = 0.0
            if ls_rets_oos:
                ls_rets_oos[-1] = -1.0
            elif ls_rets_is:
                ls_rets_is[-1] = -1.0
        else:
            ls_eq[-1] = next_ls_end
            if ls_rets_oos:
                ls_rets_oos[-1] = (1.0 + ls_rets_oos[-1]) * (1.0 - liq_ls_cost) - 1.0
            elif ls_rets_is:
                ls_rets_is[-1] = (1.0 + ls_rets_is[-1]) * (1.0 - liq_ls_cost) - 1.0
        cur_ls_w = np.zeros(N, dtype=np.float64)

    liq_gp_ref_turn = 0.0 if (gp_ref_bankrupt or gp_ref_eq[-1] <= 0.0) else float(np.sum(np.abs(cur_gp_ref_w)))
    if liq_gp_ref_turn > 1e-12:
        liq_gp_ref_cost = liq_gp_ref_turn * fee_one_way
        next_gp_ref_end = gp_ref_eq[-1] * (1.0 - liq_gp_ref_cost)
        if (not math.isfinite(next_gp_ref_end)) or next_gp_ref_end <= 0.0:
            gp_ref_bankrupt = True
            gp_ref_eq[-1] = 0.0
            if gp_ref_rets_oos:
                gp_ref_rets_oos[-1] = -1.0
            elif gp_ref_rets_is:
                gp_ref_rets_is[-1] = -1.0
        else:
            gp_ref_eq[-1] = next_gp_ref_end
            if gp_ref_rets_oos:
                gp_ref_rets_oos[-1] = (1.0 + gp_ref_rets_oos[-1]) * (1.0 - liq_gp_ref_cost) - 1.0
            elif gp_ref_rets_is:
                gp_ref_rets_is[-1] = (1.0 + gp_ref_rets_is[-1]) * (1.0 - liq_gp_ref_cost) - 1.0
        cur_gp_ref_w = np.zeros(N, dtype=np.float64)

    liq_gp_ls_turn = 0.0 if (gp_ls_bankrupt or gp_ls_eq[-1] <= 0.0) else float(np.sum(np.abs(cur_gp_ls_w)))
    if liq_gp_ls_turn > 1e-12:
        liq_gp_ls_cost = liq_gp_ls_turn * fee_one_way
        next_gp_ls_end = gp_ls_eq[-1] * (1.0 - liq_gp_ls_cost)
        if (not math.isfinite(next_gp_ls_end)) or next_gp_ls_end <= 0.0:
            gp_ls_bankrupt = True
            gp_ls_eq[-1] = 0.0
            if gp_ls_rets_oos:
                gp_ls_rets_oos[-1] = -1.0
            elif gp_ls_rets_is:
                gp_ls_rets_is[-1] = -1.0
        else:
            gp_ls_eq[-1] = next_gp_ls_end
            if gp_ls_rets_oos:
                gp_ls_rets_oos[-1] = (1.0 + gp_ls_rets_oos[-1]) * (1.0 - liq_gp_ls_cost) - 1.0
            elif gp_ls_rets_is:
                gp_ls_rets_is[-1] = (1.0 + gp_ls_rets_is[-1]) * (1.0 - liq_gp_ls_cost) - 1.0
        cur_gp_ls_w = np.zeros(N, dtype=np.float64)

    liq_cta_turn = 0.0 if (cta_bankrupt or cta_top_eq[-1] <= 0.0) else float(np.sum(np.abs(cur_cta_w)))
    if liq_cta_turn > 1e-12:
        next_cta_end = cta_top_eq[-1] * (1.0 - liq_cta_turn * fee_one_way)
        if (not math.isfinite(next_cta_end)) or next_cta_end <= 0.0:
            cta_bankrupt = True
            cta_top_eq[-1] = 0.0
        else:
            cta_top_eq[-1] = next_cta_end
        cur_cta_w = np.zeros(N, dtype=np.float64)

    q_total_turnovers = [float(np.sum(q_turnovers[q])) + liq_q_turns_all[q] for q in active_q_slots]
    ls_total_turnover = float(np.sum(ls_turnovers)) + liq_ls_turn
    gp_ls_total_turnover = float(np.sum(gp_ls_turnovers)) + liq_gp_ls_turn
    gp_ref_total_turnover = float(np.sum(gp_ref_turnovers)) + liq_gp_ref_turn
    cta_total_turnover = float(np.sum(cta_turnovers)) + liq_cta_turn

    # 3) 最新一期横截面实时排名前后榜（仅展示最新时刻实际在市可交易标的）
    latest_row = fmat[-1]
    latest_ts = tsmom_mat[-1]
    latest_ofi = panel["tensors"]["orderflow_imbalance"][-1]
    latest_ranking: list[dict[str, Any]] = []
    for j, sym in enumerate(syms):
        if not bool(tradable_mask[-1, j]):
            continue
        latest_ranking.append({
            "symbol": sym,
            "factor_score": round(float(latest_row[j]), 3) if math.isfinite(latest_row[j]) else 0.0,
            "tsmom": round(float(latest_ts[j]), 3) if math.isfinite(latest_ts[j]) else 0.0,
            "ofi": round(float(latest_ofi[j]), 3) if math.isfinite(latest_ofi[j]) else 0.0,
            "last_price": round(float(close[-1, j]), 4) if math.isfinite(close[-1, j]) else 0.0,
        })
    latest_ranking.sort(key=lambda r: r["factor_score"], reverse=True)

    # 降采样曲线至 <= 260 点（严格补入末点保真，确保曲线终点与期末净值一致）
    stride = max(1, int(math.ceil(len(curve_ts) / 260)))
    sample_idx = list(range(0, len(curve_ts), stride))
    if curve_ts and sample_idx[-1] != len(curve_ts) - 1:
        sample_idx.append(len(curve_ts) - 1)
    curves = []
    for i in sample_idx:
        curves.append({
            "t": curve_ts[i],
            "is_oos": curve_is_oos[i],
            "q1": round(float(q_eq[i, 0]), 5),
            "q_mid": round(float(q_eq[i, 2]), 5),
            "q_top": round(float(q_eq[i, 4]), 5),
            "ls_eq": round(float(ls_eq[i]), 5),
            "gp_ls_eq": round(float(gp_ls_eq[i]), 5),
            "gp_ref_eq": round(float(gp_ref_eq[i]), 5),
            "cta_top_eq": round(float(cta_top_eq[i]), 5),
        })

    # 计算多空组合样本内 / 样本外夏普（无偏样本标准差 ddof=1）
    rebal_per_year = bpy / max(1, h)
    def _sharpe(arr_list: list[float]) -> float:
        if len(arr_list) < 5:
            return 0.0
        a = np.array(arr_list, dtype=np.float64)
        sd = float(np.std(a, ddof=1))
        return round(float((np.mean(a) / sd) * math.sqrt(rebal_per_year)) if sd > 1e-12 else 0.0, 2)

    full_is = _score_factor(fmat, 25, oos_split)
    full_oos = _score_factor(fmat, oos_split, T)

    # 滚动截面 IC（最近 200 点；先算全序列前缀累计 IC 再按 ic_stride 抽样并补入末点保真）
    all_ics = full_is["ics"] + full_oos["ics"]
    all_ic_ts = full_is["ts"] + full_oos["ts"]
    ic_stride = max(1, int(math.ceil(len(all_ics) / 220)))
    cum_ics = np.cumsum(np.asarray(all_ics, dtype=np.float64)) if all_ics else np.zeros(0, dtype=np.float64)
    ic_sample_idx = list(range(0, len(all_ics), ic_stride))
    if all_ics and ic_sample_idx[-1] != len(all_ics) - 1:
        ic_sample_idx.append(len(all_ics) - 1)
    rolling_cs_ic = []
    for i in ic_sample_idx:
        w_seg = all_ics[max(0, i - 19) : i + 1]
        mv = float(np.mean(w_seg))
        rolling_cs_ic.append({
            "t": all_ic_ts[i],
            "ic": round(mv, 4),
            "cum_ic": round(float(cum_ics[i]), 3),
            "is_oos": all_ic_ts[i] >= int(ts[oos_split]),
        })

    n_turn_denom = max(1, n_steps)
    ls_avg_turn = ls_total_turnover / float(n_turn_denom)
    gp_ls_avg_turn = gp_ls_total_turnover / float(n_turn_denom)
    gp_ref_avg_turn = gp_ref_total_turnover / float(n_turn_denom)
    cta_avg_turn = cta_total_turnover / float(n_turn_denom)

    return {
        "ok": True,
        "market": market,
        "canonical_market": canon_mkt,
        "execution_rule": "t_minus_1_signal_to_t_close",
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
            "long_only_top_excess_ret_pct": round((float(q_eq[-1, 4]) - float(bench_eq[-1])) * 100.0, 2),
            "is_mean_ic": full_is["mean_ic"],
            "is_icir": full_is["icir"],
            "is_t_stat": full_is["t_stat"],
            "is_t_stat_valid": full_is["t_stat_valid"],
            "is_hac_lag": full_is["hac_lag"],
            "is_hac_status": full_is["hac_status"],
            "oos_mean_ic": full_oos["mean_ic"],
            "oos_icir": full_oos["icir"],
            "oos_t_stat": full_oos["t_stat"],
            "oos_t_stat_valid": full_oos["t_stat_valid"],
            "oos_hac_lag": full_oos["hac_lag"],
            "oos_hac_status": full_oos["hac_status"],
            "oos_pos_rate_pct": full_oos["pos_rate"],
            "ls_total_ret_pct": round((float(ls_eq[-1]) - 1.0) * 100.0, 2),
            "ls_gross_total_ret_pct": round((float(ls_gross_eq[-1]) - 1.0) * 100.0, 2),
            "cta_top_total_ret_pct": round((float(cta_top_eq[-1]) - 1.0) * 100.0, 2),
            "cta_top_gross_total_ret_pct": round((float(cta_top_gross_eq[-1]) - 1.0) * 100.0, 2),
            "ls_avg_turnover": round(ls_avg_turn, 4) if n_steps > 0 else 0.0,
            "ls_total_turnover": round(ls_total_turnover, 6),
            "cta_top_avg_turnover": round(cta_avg_turn, 4) if n_steps > 0 else 0.0,
            "cta_top_total_turnover": round(cta_total_turnover, 6),
            "q_total_turnovers": [round(v, 6) for v in q_total_turnovers],
            "terminal_liquidation": {
                "q_turnovers": [round(v, 6) for v in liq_q_turns],
                "ls_turnover": round(liq_ls_turn, 6),
                "gp_ls_turnover": round(liq_gp_ls_turn, 6),
                "gp_ref_turnover": round(liq_gp_ref_turn, 6),
                "cta_turnover": round(liq_cta_turn, 6),
            },
            "ls_sharpe_is": _sharpe(ls_rets_is),
            "ls_sharpe_oos": _sharpe(ls_rets_oos),
            "ls_rets_is_count": len(ls_rets_is),
            "ls_rets_oos_count": len(ls_rets_oos),
            "gp_comparison": {
                "comparison_basis": "aim_discount_parity_static",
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
                "gp_avg_turnover": round(gp_ls_avg_turn, 4) if n_steps > 0 else 0.0,
                "gp_total_turnover": round(gp_ls_total_turnover, 6),
                "parity_ref_gross_total_ret_pct": round((float(gp_ref_gross_eq[-1]) - 1.0) * 100.0, 2),
                "parity_ref_net_total_ret_pct": round((float(gp_ref_eq[-1]) - 1.0) * 100.0, 2),
                "parity_ref_sharpe_is": _sharpe(gp_ref_rets_is),
                "parity_ref_sharpe_oos": _sharpe(gp_ref_rets_oos),
                "parity_ref_avg_turnover": round(gp_ref_avg_turn, 4) if n_steps > 0 else 0.0,
                "parity_ref_total_turnover": round(gp_ref_total_turnover, 6),
                "turnover_reduction_pct": round(
                    (
                        (gp_ref_avg_turn - gp_ls_avg_turn)
                        / max(gp_ref_avg_turn, 1e-9)
                    )
                    * 100.0,
                    1,
                )
                if (gp_ref_turnovers and gp_ls_turnovers)
                else 0.0,
                "net_ret_delta_pct": round((float(gp_ls_eq[-1]) - float(gp_ref_eq[-1])) * 100.0, 2),
                "sharpe_oos_delta": round(_sharpe(gp_ls_rets_oos) - _sharpe(gp_ref_rets_oos), 2),
                "gp_bankrupt": bool(gp_ls_bankrupt),
                "parity_ref_bankrupt": bool(gp_ref_bankrupt),
            },
            "solvency_audit": {
                "liquidation_nav_threshold": round(eff_liq_nav, 4),
                "max_drifted_gross_leverage": round(DEFAULT_MAX_DRIFTED_GROSS, 2),
                "ls_bankrupt": bool(ls_bankrupt),
                "gp_ls_bankrupt": bool(gp_ls_bankrupt),
                "gp_ref_bankrupt": bool(gp_ref_bankrupt),
                "cta_bankrupt": bool(cta_bankrupt),
                "q_bankrupt": [bool(q_bankrupt[q]) for q in active_q_slots],
                "ls_liquidations": int(ls_liq_cnt),
                "gp_ls_liquidations": int(gp_ls_liq_cnt),
                "gp_ref_liquidations": int(gp_ref_liq_cnt),
                "cta_liquidations": int(cta_liq_cnt),
                "q_liquidations": [int(q_liq_cnt[q]) for q in active_q_slots],
            },
            "q_final_returns_pct": [round((float(q_eq[-1, q]) - 1.0) * 100.0, 2) for q in active_q_slots],
            "q_gross_final_returns_pct": [round((float(q_gross_eq[-1, q]) - 1.0) * 100.0, 2) for q in active_q_slots],
        },
        "leaderboard": leaderboard,
        "latest_ranking": latest_ranking,
        "rolling_cs_ic": rolling_cs_ic,
        "curves": curves,
        "rebal_audit": rebal_audit,
        "is_period_returns": {
            "ls": [float(r) for r in ls_rets_is],
            "gp_ls": [float(r) for r in gp_ls_rets_is],
            "gp_ref": [float(r) for r in gp_ref_rets_is],
        },
        "oos_period_returns": {
            "ls": [float(r) for r in ls_rets_oos],
            "gp_ls": [float(r) for r in gp_ls_rets_oos],
            "gp_ref": [float(r) for r in gp_ref_rets_oos],
        },
    }
