"""顶级私募核心数学核（L2 纯数学层，零外部业务依赖）。

实现四大严格因果、抗过拟合与无矩阵求逆的机构量化核心算法：
1. `compute_cscv_pbo_and_cpcv`: Bailey, Borwein, López de Prado & Zhu (2017)
   CSCV / PBO（回测过拟合概率）+ 带 Purge/Embargo 零泄漏边界的 CPCV 路径统计。
2. `compute_hrp_weights`: López de Prado (2016) Hierarchical Risk Parity
   （层次风险平价，零协方差求逆 + 轻量对角收缩 + 盒约束精确单纯形投影）。
3. `causal_cross_sectional_orthogonalize`: Two Sigma / WorldQuant 逐期因果
   截面 OLS 正交化（严格截面独立，零跨时间步信息借用）。
4. `fit_predict_causal_meta_sizer`: López de Prado 因果 Meta-Labeling
   （元标签下注缩放，严格 `s <= t - horizon_bars - embargo_bars` 且仅在历史训练集内标准化）。
"""

from __future__ import annotations

import itertools
import math
from typing import Any, Sequence

import numpy as np
from scipy.cluster import hierarchy as sch
from scipy.spatial import distance as ssd
from scipy.special import expit
from scipy.stats import rankdata
from sklearn.linear_model import LogisticRegression

__all__ = [
    "compute_cscv_pbo_and_cpcv",
    "compute_hrp_weights",
    "causal_cross_sectional_orthogonalize",
    "fit_predict_causal_meta_sizer",
]


def _column_annualized_sharpes(mat: np.ndarray, sqrt_ppy: float) -> np.ndarray:
    """稳健计算二维收益矩阵 `(L, M)` 每列的年化夏普比率。"""
    n_rows, n_cols = mat.shape
    sharpes = np.zeros(n_cols, dtype=np.float64)
    if n_rows < 2:
        return sharpes

    finite_mask = np.isfinite(mat)
    if bool(np.all(finite_mask)):
        mu = np.mean(mat, axis=0)
        sd = np.std(mat, axis=0, ddof=1)
        valid = sd > 1e-12
        sharpes[valid] = (mu[valid] / sd[valid]) * sqrt_ppy
        const_nonzero = (~valid) & (np.abs(mu) > 1e-12)
        if np.any(const_nonzero):
            sharpes[const_nonzero] = np.sign(mu[const_nonzero]) * 100.0
        return sharpes

    counts = np.sum(finite_mask, axis=0)
    safe_mat = np.where(finite_mask, mat, 0.0)
    has_obs = counts >= 2
    if not np.any(has_obs):
        return sharpes

    mu = np.zeros(n_cols, dtype=np.float64)
    mu[has_obs] = np.sum(safe_mat[:, has_obs], axis=0) / counts[has_obs]
    diff = np.where(finite_mask, mat - mu[None, :], 0.0)
    var = np.zeros(n_cols, dtype=np.float64)
    var[has_obs] = np.sum(diff[:, has_obs] ** 2, axis=0) / (counts[has_obs] - 1)
    sd = np.sqrt(np.maximum(var, 0.0))

    valid = has_obs & (sd > 1e-12)
    sharpes[valid] = (mu[valid] / sd[valid]) * sqrt_ppy
    const_nonzero = has_obs & (~valid) & (np.abs(mu) > 1e-12)
    if np.any(const_nonzero):
        sharpes[const_nonzero] = np.sign(mu[const_nonzero]) * 100.0
    return sharpes


def compute_cscv_pbo_and_cpcv(
    strategy_returns_matrix: np.ndarray | Sequence[Sequence[float]],
    *,
    n_blocks: int = 8,
    purge_bars: int = 5,
    embargo_bars: int = 5,
    periods_per_year: float = 252.0,
) -> dict[str, Any]:
    """计算 Bailey, Borwein, López de Prado & Zhu (2017) CSCV/PBO 与 CPCV 路径统计。

    Parameters
    ----------
    strategy_returns_matrix:
        形状 `(T, M)` 的候选策略逐期收益矩阵，`T` 为时间步，`M >= 2` 为候选策略数。
    n_blocks:
        目标偶数分块数（默认 8；若单块长度不足 `max(20, purge_bars + embargo_bars + 8)`
        则自动安全降至 6 或 4）。
    purge_bars:
        训练块后紧邻测试块时，从该训练块尾部剔除的 bar 数，防止标签跨界泄漏。
    embargo_bars:
        训练块前紧邻测试块时，从该训练块头部剔除的 bar 数，防止序列自相关泄漏。
    periods_per_year:
        年化周期数（例如 tradfi 日线 252.0，crypto 1h 为 8760.0）。
    """
    try:
        arr = np.asarray(strategy_returns_matrix, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        return {"ok": False, "error": f"strategy_returns_matrix 无法转为浮点二维矩阵: {exc}"}

    if arr.ndim != 2:
        return {"ok": False, "error": f"strategy_returns_matrix 必须为二维矩阵 (T, M)，收到 ndim={arr.ndim}"}

    t_len, n_strats = arr.shape
    if n_strats < 2:
        return {"ok": False, "error": f"至少需要 M >= 2 条候选策略才能计算 CSCV/PBO，收到 M={n_strats}"}

    ppy = float(periods_per_year)
    if not math.isfinite(ppy) or ppy <= 0.0:
        return {"ok": False, "error": f"periods_per_year 必须为正有限数值，收到 {periods_per_year!r}"}

    purge = max(0, int(purge_bars))
    embargo = max(0, int(embargo_bars))
    req_blocks = int(n_blocks)
    if req_blocks < 4:
        return {"ok": False, "error": f"n_blocks 必须 >= 4 且为偶数，收到 {n_blocks!r}"}
    if req_blocks % 2 != 0:
        req_blocks -= 1

    min_block_len = max(20, purge + embargo + 8)
    candidate_blocks: list[int] = []
    for cand in (req_blocks, 8, 6, 4):
        if 4 <= cand <= req_blocks and cand % 2 == 0 and cand not in candidate_blocks:
            candidate_blocks.append(cand)

    eff_blocks: int | None = None
    for cand in candidate_blocks:
        if t_len // cand >= min_block_len:
            eff_blocks = cand
            break

    if eff_blocks is None:
        return {
            "ok": False,
            "error": (
                f"样本长度 T={t_len} 不足，无法切分为至少 4 块满足单块 >= {min_block_len} "
                f"(purge={purge}, embargo={embargo})"
            ),
        }

    # 将非有限值清洗为 NaN，防止 Inf 污染均值与方差
    clean = np.where(np.isfinite(arr), arr, np.nan)
    sqrt_ppy = math.sqrt(ppy)

    # 均分全样本为 eff_blocks 个严格连续块 [start_b, end_b)
    split_indices = np.array_split(np.arange(t_len, dtype=np.int64), eff_blocks)
    block_bounds: list[tuple[int, int]] = [(int(idx[0]), int(idx[-1]) + 1) for idx in split_indices]

    logits: list[float] = []
    is_best_sharpes: list[float] = []
    oos_selected_sharpes: list[float] = []
    excluded_counts: list[int] = []

    half_s = eff_blocks // 2
    for train_comb in itertools.combinations(range(eff_blocks), half_s):
        train_set = set(train_comb)
        train_parts: list[np.ndarray] = []
        excluded = 0
        for b in train_comb:
            s_b, e_b = block_bounds[b]
            # 前相邻块 b-1 是测试块 -> 剔除训练块头部 embargo_bars 根
            adj_s = s_b + (embargo if (b - 1) >= 0 and (b - 1) not in train_set else 0)
            # 后相邻块 b+1 是测试块 -> 剔除训练块尾部 purge_bars 根
            adj_e = e_b - (purge if (b + 1) < eff_blocks and (b + 1) not in train_set else 0)
            excluded += (adj_s - s_b) + (e_b - adj_e)
            if adj_e > adj_s:
                train_parts.append(clean[adj_s:adj_e])

        test_parts = [clean[block_bounds[b][0] : block_bounds[b][1]] for b in range(eff_blocks) if b not in train_set]
        train_mat = np.concatenate(train_parts, axis=0)
        test_mat = np.concatenate(test_parts, axis=0)

        is_sharpes = _column_annualized_sharpes(train_mat, sqrt_ppy)
        oos_sharpes = _column_annualized_sharpes(test_mat, sqrt_ppy)

        n_star = int(np.argmax(is_sharpes))
        is_best_sharpes.append(float(is_sharpes[n_star]))
        oos_selected_sharpes.append(float(oos_sharpes[n_star]))
        excluded_counts.append(excluded)

        # 平局中位相对秩 omega_c = (rank_0based + 0.5) / M ∈ (0, 1)
        ranks_1based = rankdata(oos_sharpes, method="average")
        rank_0based = float(ranks_1based[n_star]) - 1.0
        omega_c = (rank_0based + 0.5) / float(n_strats)
        logit_c = math.log(omega_c / (1.0 - omega_c))
        logits.append(logit_c)

    logits_arr = np.asarray(logits, dtype=np.float64)
    is_arr = np.asarray(is_best_sharpes, dtype=np.float64)
    oos_arr = np.asarray(oos_selected_sharpes, dtype=np.float64)

    pbo = float(np.mean(logits_arr < 0.0))
    logit_median = float(np.median(logits_arr))
    oos_sharpe_median = float(np.median(oos_arr))
    oos_sharpe_p05 = float(np.percentile(oos_arr, 5.0))
    oos_positive_path_ratio = float(np.mean(oos_arr > 0.0))

    # OOS Sharpe 对 IS Sharpe 的 OLS 退化斜率
    is_centered = is_arr - float(np.mean(is_arr))
    denom = float(np.dot(is_centered, is_centered))
    if denom > 1e-12:
        degradation_slope = float(np.dot(is_centered, oos_arr - float(np.mean(oos_arr))) / denom)
    else:
        degradation_slope = 0.0

    if pbo <= 0.25:
        verdict = "ROBUST_LOW_PBO"
    elif pbo <= 0.45:
        verdict = "MODERATE_PBO"
    else:
        verdict = "HIGH_OVERFIT_RISK"

    full_sharpes = _column_annualized_sharpes(clean, sqrt_ppy)
    variant_sharpe_spread = round(float(np.max(full_sharpes) - np.min(full_sharpes)), 4)
    cpcv_all_paths_positive = bool(oos_positive_path_ratio >= 1.0 - 1e-12)
    plateau_flatness_note = (
        "FLAT_ROBUST_PLATEAU_RANK_NOISE"
        if (cpcv_all_paths_positive and oos_sharpe_p05 >= 0.40 and variant_sharpe_spread <= 0.15)
        else ""
    )

    return {
        "ok": True,
        "pbo": round(pbo, 6),
        "pbo_pct": round(pbo * 100.0, 2),
        "logit_median": round(logit_median, 6),
        "oos_sharpe_median": round(oos_sharpe_median, 6),
        "oos_sharpe_p05": round(oos_sharpe_p05, 6),
        "oos_positive_path_ratio": round(oos_positive_path_ratio, 6),
        "is_vs_oos_degradation_slope": round(degradation_slope, 6),
        "n_combinations": int(len(logits)),
        "n_blocks": int(eff_blocks),
        "purge_bars": int(purge),
        "embargo_bars": int(embargo),
        "avg_excluded_train_bars": round(float(np.mean(excluded_counts)), 2),
        "verdict": verdict,
        "variant_sharpe_spread": variant_sharpe_spread,
        "cpcv_all_paths_positive": cpcv_all_paths_positive,
        "plateau_flatness_note": plateau_flatness_note,
    }


def _cluster_variance(cov: np.ndarray, items: list[int]) -> float:
    """使用对角逆方差权重（零矩阵求逆）计算子簇方差 V = w^T Sigma w。"""
    sub_cov = cov[np.ix_(items, items)]
    diag = np.maximum(np.diag(sub_cov), 1e-16)
    ivp = 1.0 / diag
    ivp_sum = float(np.sum(ivp))
    if ivp_sum <= 0.0 or not math.isfinite(ivp_sum):
        ivp = np.full(len(items), 1.0 / len(items), dtype=np.float64)
    else:
        ivp = ivp / ivp_sum
    return float(ivp @ sub_cov @ ivp)


def _project_box_simplex(weights: np.ndarray, min_w: float, max_w: float) -> np.ndarray:
    """在保持自由资产原始相对比例的前提下，将权重精确投影至 {sum(w)=1, min_w <= w_i <= max_w}。"""
    n = weights.shape[0]
    w = np.where(np.isfinite(weights), np.maximum(weights, 0.0), 0.0)
    total = float(np.sum(w))
    if total <= 1e-18:
        w = np.full(n, 1.0 / n, dtype=np.float64)
    else:
        w = w / total

    hi_mask = np.zeros(n, dtype=bool)
    lo_mask = np.zeros(n, dtype=bool)
    base_w = w.copy()

    for _ in range(max(16, 2 * n)):
        over = (~hi_mask) & (w > max_w + 1e-12)
        under = (~lo_mask) & (w < min_w - 1e-12)
        if not np.any(over) and not np.any(under):
            break
        hi_mask |= over
        lo_mask |= under
        free = ~(hi_mask | lo_mask)

        w_next = np.empty(n, dtype=np.float64)
        w_next[hi_mask] = max_w
        w_next[lo_mask] = min_w
        rem = 1.0 - max_w * float(np.sum(hi_mask)) - min_w * float(np.sum(lo_mask))

        n_free = int(np.sum(free))
        if n_free == 0:
            w = np.clip(w_next, min_w, max_w)
            s = float(np.sum(w))
            if s > 0.0:
                w /= s
            break

        free_base = base_w[free]
        free_sum = float(np.sum(free_base))
        if free_sum > 1e-18 and rem > 0.0:
            w_next[free] = free_base * (rem / free_sum)
        else:
            w_next[free] = max(0.0, rem) / float(n_free)
        w = w_next

    w = np.clip(w, min_w, max_w)
    s = float(np.sum(w))
    if abs(s - 1.0) > 1e-12 and s > 0.0:
        # 微小浮点残差优先在未触及边界的自由权重中吸收
        diff = 1.0 - s
        adjustable = (w > min_w + 1e-12) if diff < 0.0 else (w < max_w - 1e-12)
        if np.any(adjustable):
            room = (w[adjustable] - min_w) if diff < 0.0 else (max_w - w[adjustable])
            room_sum = float(np.sum(room))
            if room_sum > 1e-18:
                w[adjustable] += diff * (room / room_sum)
        w = np.clip(w, min_w, max_w)
        w /= float(np.sum(w))
    return w


def compute_hrp_weights(
    returns_window: np.ndarray,
    *,
    linkage_method: str = "ward",
    min_weight: float = 0.0,
    max_weight: float = 0.35,
) -> dict[str, Any]:
    """计算 López de Prado (2016) 层次风险平价（HRP，零协方差求逆）组合权重。

    Parameters
    ----------
    returns_window:
        形状 `(T, N)` 的历史收益窗口（由调用方保证仅含 `<= t-1` 已知数据）。
    linkage_method:
        `scipy.cluster.hierarchy.linkage` 聚合方法，默认 `"ward"`。
    min_weight:
        单资产权重下限（默认 0.0；若 `min_weight * N > 1.0` 自动收紧至 `1.0 / N`）。
    max_weight:
        单资产权重上限（默认 0.35；若 `max_weight * N < 1.0` 自动放宽至 `1.0 / N`）。
    """
    arr = np.asarray(returns_window, dtype=np.float64)
    if arr.ndim != 2:
        raise ValueError(f"returns_window 必须为二维矩阵 (T, N)，收到 ndim={arr.ndim}")

    t_len, n_assets = arr.shape
    if n_assets == 0:
        raise ValueError("returns_window 至少需要 1 个资产 (N >= 1)")

    min_w = float(min_weight)
    max_w = float(max_weight)
    if not math.isfinite(min_w) or not math.isfinite(max_w) or max_w <= 0.0:
        raise ValueError(f"权重上下界无效: min_weight={min_weight!r}, max_weight={max_weight!r}")
    min_w = max(0.0, min_w)
    if min_w * n_assets > 1.0:
        min_w = 1.0 / float(n_assets)
    if max_w * n_assets < 1.0:
        max_w = 1.0 / float(n_assets)
    if min_w > max_w:
        min_w = max_w = 1.0 / float(n_assets)

    if n_assets == 1:
        w_one = np.array([1.0], dtype=np.float64)
        return {
            "weights": w_one,
            "effective_n": 1.0,
            "max_weight_actual": 1.0,
            "cluster_order": [0],
            "max_cluster_concentration": 1.0,
        }

    if t_len < 2:
        w_eq = np.full(n_assets, 1.0 / float(n_assets), dtype=np.float64)
        return {
            "weights": w_eq,
            "effective_n": float(n_assets),
            "max_weight_actual": float(np.max(w_eq)),
            "cluster_order": list(range(n_assets)),
            "max_cluster_concentration": float(np.max(w_eq)),
        }

    # 清洗 NaN/Inf：按窗口内各列有限均值中心化，缺失位置填 0（保持矩阵严格半正定）
    finite_mask = np.isfinite(arr)
    counts = np.sum(finite_mask, axis=0)
    safe_arr = np.where(finite_mask, arr, 0.0)
    col_means = np.divide(
        np.sum(safe_arr, axis=0),
        np.maximum(counts, 1),
        out=np.zeros(n_assets, dtype=np.float64),
        where=counts > 0,
    )
    centered = np.where(finite_mask, arr - col_means[None, :], 0.0)
    # 有效观测不足 2 期的列强制置零（视为退化零方差列）
    insufficient = counts < 2
    if np.any(insufficient):
        centered[:, insufficient] = 0.0

    cov_sample = (centered.T @ centered) / float(max(t_len - 1, 1))
    cov_sample = 0.5 * (cov_sample + cov_sample.T)
    diag_raw = np.diag(cov_sample).copy()
    non_degen = diag_raw > 1e-12

    if not np.any(non_degen):
        w_eq = np.full(n_assets, 1.0 / float(n_assets), dtype=np.float64)
        return {
            "weights": w_eq,
            "effective_n": float(n_assets),
            "max_weight_actual": float(np.max(w_eq)),
            "cluster_order": list(range(n_assets)),
            "max_cluster_concentration": float(np.max(w_eq)),
        }

    med_var = float(np.median(diag_raw[non_degen]))
    # 零方差/常量列不赋予接近 0 的方差，防止逆方差分配把 100% 权重压向停牌资产
    degen_idx = np.where(~non_degen)[0]
    if degen_idx.size > 0:
        cov_sample[degen_idx, :] = 0.0
        cov_sample[:, degen_idx] = 0.0
        cov_sample[degen_idx, degen_idx] = med_var

    # 轻量对角收缩（Ledoit-Wolf 风格，收缩强度随 N/T 温和自适应）保障小样本严格正定
    shrink_delta = min(0.50, max(0.01, 0.5 * float(n_assets) / float(n_assets + t_len)))
    diag_target = np.diag(np.diag(cov_sample))
    cov_shrunk = (1.0 - shrink_delta) * cov_sample + shrink_delta * diag_target
    cov_shrunk = 0.5 * (cov_shrunk + cov_shrunk.T)
    jitter = 1e-12 * max(med_var, 1.0)
    cov_shrunk[np.arange(n_assets), np.arange(n_assets)] += jitter

    # 相关性矩阵与度量距离矩阵 d_ij = sqrt(0.5 * (1 - rho_ij))
    std_vec = np.sqrt(np.maximum(np.diag(cov_shrunk), 1e-18))
    corr = cov_shrunk / np.outer(std_vec, std_vec)
    corr = np.clip(0.5 * (corr + corr.T), -1.0, 1.0)
    np.fill_diagonal(corr, 1.0)

    dist = np.sqrt(np.maximum(0.0, 0.5 * (1.0 - corr)))
    dist = 0.5 * (dist + dist.T)
    np.fill_diagonal(dist, 0.0)

    # 层次聚类 + 准对角化叶序
    condensed_dist = ssd.squareform(dist, checks=False)
    link = sch.linkage(condensed_dist, method=linkage_method)
    cluster_order = [int(i) for i in sch.leaves_list(link)]

    # 递归二分逆方差分配（零矩阵求逆）
    w = np.ones(n_assets, dtype=np.float64)
    clusters: list[list[int]] = [cluster_order]
    while clusters:
        next_clusters: list[list[int]] = []
        for items in clusters:
            if len(items) <= 1:
                continue
            mid = len(items) // 2
            left = items[:mid]
            right = items[mid:]
            v_left = _cluster_variance(cov_shrunk, left)
            v_right = _cluster_variance(cov_shrunk, right)
            denom = v_left + v_right
            if denom <= 1e-18 or not math.isfinite(denom):
                alpha = 0.5
            else:
                alpha = 1.0 - (v_left / denom)
            w[left] *= alpha
            w[right] *= 1.0 - alpha
            if len(left) > 1:
                next_clusters.append(left)
            if len(right) > 1:
                next_clusters.append(right)
        clusters = next_clusters

    w = _project_box_simplex(w, min_w, max_w)
    effective_n = float(1.0 / max(float(np.sum(w * w)), 1e-16))
    max_weight_actual = float(np.max(w))

    # 基于层次树切分 k = max(2, min(N, round(sqrt(N)))) 簇，评估最大单簇权重集中度
    n_clusters = max(2, min(n_assets, int(round(math.sqrt(n_assets)))))
    cluster_labels = sch.fcluster(link, t=n_clusters, criterion="maxclust")
    max_cluster_conc = max(float(np.sum(w[cluster_labels == cid])) for cid in np.unique(cluster_labels))

    return {
        "weights": w,
        "effective_n": effective_n,
        "max_weight_actual": max_weight_actual,
        "cluster_order": cluster_order,
        "max_cluster_concentration": max_cluster_conc,
    }


def _mean_abs_pairwise_cross_sectional_corr(matrices: Sequence[np.ndarray]) -> float:
    """计算全时序平均截面两两因子绝对相关系数。"""
    k_cnt = len(matrices)
    if k_cnt < 2:
        return 0.0
    t_len = matrices[0].shape[0]
    pair_corrs: list[float] = []
    for t in range(t_len):
        for i in range(k_cnt):
            vi = matrices[i][t]
            fi = np.isfinite(vi)
            for j in range(i + 1, k_cnt):
                vj = matrices[j][t]
                mask = fi & np.isfinite(vj)
                if int(np.sum(mask)) < 2:
                    continue
                x = vi[mask]
                y = vj[mask]
                sx = float(np.std(x, ddof=0))
                sy = float(np.std(y, ddof=0))
                if sx <= 1e-12 or sy <= 1e-12:
                    pair_corrs.append(0.0)
                    continue
                xm = x - float(np.mean(x))
                ym = y - float(np.mean(y))
                corr = float(np.mean(xm * ym)) / (sx * sy)
                pair_corrs.append(min(1.0, max(0.0, abs(corr))))
    return float(np.mean(pair_corrs)) if pair_corrs else 0.0


def causal_cross_sectional_orthogonalize(
    factor_matrices: Sequence[np.ndarray],
    *,
    standardize: bool = True,
) -> dict[str, Any]:
    """Two Sigma / WorldQuant 逐期因果截面正交化（严格零跨时间步信息借用）。

    对每个独立时间截面 `t`，仅使用该时刻 `t` 非 NaN 的标的索引，对第 `k` 个因子去除常数项与
    前序正交基 `Q_0[t], ..., Q_{k-1}[t]` 的横截面 OLS 投影（`np.linalg.lstsq`）。
    """
    if not factor_matrices:
        raise ValueError("factor_matrices 至少需要 1 个因子矩阵 (K >= 1)")

    mats = [np.asarray(m, dtype=np.float64) for m in factor_matrices]
    ref_shape = mats[0].shape
    if mats[0].ndim != 2:
        raise ValueError(f"每个因子矩阵必须为二维 (T, N)，收到 shape={ref_shape}")
    for idx, mat in enumerate(mats[1:], start=1):
        if mat.shape != ref_shape:
            raise ValueError(f"第 {idx} 个因子矩阵形状 {mat.shape} 与首个矩阵 {ref_shape} 不一致")

    t_len, n_assets = ref_shape
    k_cnt = len(mats)
    out_list = [np.full((t_len, n_assets), np.nan, dtype=np.float64) for _ in range(k_cnt)]

    for t in range(t_len):
        # 严格只访问当前截面 t，绝不读取 t' != t 的任何数据
        prior_basis_t: list[np.ndarray] = []
        for k in range(k_cnt):
            raw_k = mats[k][t]
            valid = np.isfinite(raw_k)
            for prev_q in prior_basis_t:
                valid = valid & np.isfinite(prev_q)

            n_valid = int(np.sum(valid))
            if n_valid == 0:
                prior_basis_t.append(out_list[k][t])
                continue
            if n_valid == 1:
                out_list[k][t, valid] = 0.0
                prior_basis_t.append(out_list[k][t])
                continue

            y = raw_k[valid]
            y_std = float(np.std(y, ddof=0))

            # 构造横截面 OLS 设计矩阵：[1, Q_0[t, valid], ..., Q_{k-1}[t, valid]]
            design_cols: list[np.ndarray] = [np.ones(n_valid, dtype=np.float64)]
            for prev_q in prior_basis_t:
                pq = prev_q[valid]
                if float(np.std(pq, ddof=0)) > 1e-12:
                    design_cols.append(pq)

            design = np.column_stack(design_cols)
            coef, *_ = np.linalg.lstsq(design, y, rcond=None)
            resid = y - design @ coef

            r_std = float(np.std(resid, ddof=0))
            # 防止完全共线产生的 1e-16 浮点微残差在标准化时被放大为伪信号
            if r_std <= max(1e-12, 1e-10 * y_std):
                q_vec = np.zeros(n_valid, dtype=np.float64)
            elif standardize:
                q_vec = (resid - float(np.mean(resid))) / r_std
            else:
                q_vec = resid

            out_list[k][t, valid] = q_vec
            prior_basis_t.append(out_list[k][t])

    mean_before = _mean_abs_pairwise_cross_sectional_corr(mats)
    mean_after = _mean_abs_pairwise_cross_sectional_corr(out_list)
    return {
        "factors": out_list,
        "mean_abs_corr_before": float(mean_before),
        "mean_abs_corr_after": float(mean_after),
    }


def fit_predict_causal_meta_sizer(
    primary_signals: np.ndarray,
    feature_matrix: np.ndarray,
    forward_returns: np.ndarray,
    *,
    horizon_bars: int = 1,
    embargo_bars: int = 5,
    min_train_obs: int = 120,
    refit_step: int = 20,
    c_reg: float = 0.5,
    min_bet_size: float = 0.15,
) -> dict[str, Any]:
    """López de Prado 严格因果 Meta-Labeling（元标签下注缩放器）。

    在决策时刻 `t` 预测一阶信号获胜概率 `p_t ∈ [0, 1]` 时：
    - 训练集严格限制在索引 `s <= t - horizon_bars - embargo_bars`（且 `primary_signals[s] != 0`、无 NaN）；
    - 特征零均值单位方差标准化仅在当前可用历史训练集上拟合，严禁全样本标准化；
    - 仅输出非负下注缩放系数 `bet_size ∈ [min_bet_size, 1.0]`（无信号时为 `0.0`），永不翻转一阶方向。
    """
    sig = np.asarray(primary_signals, dtype=np.float64).reshape(-1)
    fwd = np.asarray(forward_returns, dtype=np.float64).reshape(-1)
    feat = np.asarray(feature_matrix, dtype=np.float64)
    if feat.ndim == 1:
        feat = feat.reshape(-1, 1)
    if feat.ndim != 2:
        raise ValueError(f"feature_matrix 必须为二维 (T, F)，收到 ndim={feat.ndim}")

    t_len = sig.shape[0]
    if fwd.shape[0] != t_len or feat.shape[0] != t_len:
        raise ValueError(
            f"输入长度不匹配: primary_signals={t_len}, feature_matrix={feat.shape[0]}, forward_returns={fwd.shape[0]}"
        )

    c_val = float(c_reg)
    if not math.isfinite(c_val) or c_val <= 0.0:
        raise ValueError(f"c_reg 必须为正有限数值，收到 {c_reg!r}")

    h_bars = max(1, int(horizon_bars))
    e_bars = max(0, int(embargo_bars))
    causal_lag = h_bars + e_bars
    min_obs = max(2, int(min_train_obs))
    step = max(1, int(refit_step))
    min_bet = float(np.clip(float(min_bet_size), 0.0, 1.0))

    if t_len == 0:
        return {
            "bet_sizes": np.empty(0, dtype=np.float64),
            "probs": np.empty(0, dtype=np.float64),
            "n_refits": 0,
            "avg_bet_size": 0.0,
            "active_ratio": 0.0,
        }

    active_mask = np.isfinite(sig) & (sig != 0.0)
    feat_finite = np.all(np.isfinite(feat), axis=1)
    fwd_finite = np.isfinite(fwd)
    trainable_mask = active_mask & feat_finite & fwd_finite

    # 二阶标签：一阶有信号且方向与前向收益同号为 1，否则 0
    meta_labels = np.where(active_mask & fwd_finite & ((np.sign(sig) * fwd) > 0.0), 1, 0).astype(np.int64)

    bet_sizes = np.zeros(t_len, dtype=np.float64)
    probs = np.zeros(t_len, dtype=np.float64)

    coef_vec: np.ndarray | None = None
    intercept_val: float = 0.0
    scaler_mean: np.ndarray | None = None
    scaler_std: np.ndarray | None = None
    last_refit_t: int | None = None
    n_refits = 0

    for t in range(t_len):
        cutoff = t - causal_lag
        if cutoff >= 0:
            need_refit = last_refit_t is None or (t - last_refit_t) >= step
            if need_refit:
                hist_sel = trainable_mask[: cutoff + 1]
                n_avail = int(np.sum(hist_sel))
                if n_avail >= min_obs:
                    y_hist = meta_labels[: cutoff + 1][hist_sel]
                    # 必须同时包含 0 和 1 两类才可拟合二分类逻辑回归
                    has_pos = bool(np.any(y_hist == 1))
                    has_neg = bool(np.any(y_hist == 0))
                    if has_pos and has_neg:
                        x_hist = feat[: cutoff + 1][hist_sel]
                        # 严格仅在当前历史训练集上拟合标准化参数
                        mu = np.mean(x_hist, axis=0)
                        sd = np.std(x_hist, axis=0, ddof=0)
                        sd_safe = np.where(sd > 1e-12, sd, 1.0)
                        x_hist_std = (x_hist - mu) / sd_safe

                        clf = LogisticRegression(C=c_val, max_iter=200, solver="lbfgs")
                        clf.fit(x_hist_std, y_hist)
                        # classes_ 必排序为 [0, 1]，coef_[0] 与 intercept_[0] 精确对应类别 1 的对数几率
                        coef_vec = np.asarray(clf.coef_[0], dtype=np.float64)
                        intercept_val = float(clf.intercept_[0])
                        scaler_mean = mu
                        scaler_std = sd_safe
                        last_refit_t = t
                        n_refits += 1

        if not active_mask[t]:
            probs[t] = 0.0
            bet_sizes[t] = 0.0
            continue

        if coef_vec is None or scaler_mean is None or scaler_std is None or not feat_finite[t]:
            p_t = 1.0
            bet_t = 1.0
        else:
            x_t_std = (feat[t] - scaler_mean) / scaler_std
            logit_t = float(np.dot(coef_vec, x_t_std) + intercept_val)
            p_t = float(expit(logit_t))
            bet_t = float(np.clip(min_bet + (1.0 - min_bet) * max(0.0, 2.0 * p_t - 1.0), min_bet, 1.0))

        probs[t] = p_t
        bet_sizes[t] = bet_t

    active_count = int(np.sum(active_mask))
    active_ratio = float(active_count) / float(t_len)
    avg_bet_size = float(np.mean(bet_sizes[active_mask])) if active_count > 0 else 0.0

    return {
        "bet_sizes": bet_sizes,
        "probs": probs,
        "n_refits": int(n_refits),
        "avg_bet_size": avg_bet_size,
        "active_ratio": active_ratio,
    }
