"""PrismFlow-TradFi RMT 随机矩阵 Marchenko-Pastur 谱去噪与换手率正则化风险预算分配器。"""

from __future__ import annotations

import numpy as np

_MIN_VOL = 1e-6
_MIN_VAR = 1e-8


def _cap_and_normalize(
    weights: np.ndarray,
    *,
    max_weight: float,
    gross_exposure: float,
) -> np.ndarray:
    """对非负权重执行迭代注水裁剪（Water-filling）以同时满足单票上限与总敞口限制。"""
    n_assets = weights.shape[0]
    w = np.where(np.isfinite(weights) & (weights > 0.0), weights, 0.0).astype(
        np.float64
    )
    total = float(w.sum())
    if n_assets == 0 or total <= 1e-12 or max_weight <= 0.0 or gross_exposure <= 0.0:
        return np.zeros(n_assets, dtype=np.float64)

    active = w > 0.0
    target_gross = min(float(gross_exposure), float(active.sum()) * float(max_weight))
    if target_gross <= 1e-12:
        return np.zeros(n_assets, dtype=np.float64)

    out = np.zeros(n_assets, dtype=np.float64)
    remaining_mask = active.copy()
    remaining_budget = target_gross

    # 最多 N 轮必收敛：每轮把超上限仓位锁定到 max_weight 并把剩余预算按比例重分配
    for _ in range(n_assets):
        if not np.any(remaining_mask) or remaining_budget <= 1e-15:
            break
        sub = w[remaining_mask]
        sub_sum = float(sub.sum())
        if sub_sum <= 1e-15:
            break
        candidate = sub * (remaining_budget / sub_sum)
        over = candidate > max_weight + 1e-12
        if not np.any(over):
            out[remaining_mask] = candidate
            remaining_budget = 0.0
            break
        rem_indices = np.flatnonzero(remaining_mask)
        capped_indices = rem_indices[over]
        out[capped_indices] = max_weight
        remaining_mask[capped_indices] = False
        remaining_budget = max(0.0, remaining_budget - float(capped_indices.size) * max_weight)

    out = np.clip(out, 0.0, max_weight)
    out_sum = float(out.sum())
    if out_sum > gross_exposure + 1e-12:
        out *= gross_exposure / out_sum
    return out


class SpectralManifoldAllocator:
    """RMT Marchenko-Pastur 谱去噪 + 换手率正则化风险预算分配器。"""

    def __init__(
        self,
        *,
        min_rmt_samples: int = 4,
        ridge_eps: float = 1e-6,
    ) -> None:
        self.min_rmt_samples = int(min_rmt_samples)
        self.ridge_eps = float(ridge_eps)

    @staticmethod
    def denoise_covariance_rmt(returns_window: np.ndarray) -> np.ndarray:
        """基于 Marchenko-Pastur 定理对 ``(W, N)`` 收益率窗口做谱去噪并还原稳健协方差阵。"""
        mat = np.asarray(returns_window, dtype=np.float64)
        if mat.ndim != 2:
            raise ValueError(
                f"returns_window must be 2D (W, N), got shape {mat.shape}"
            )
        w_len, n_assets = mat.shape
        if n_assets == 0:
            return np.empty((0, 0), dtype=np.float64)

        # 逐列提取有效收益，构造稳健方差估计
        col_vols = np.full(n_assets, _MIN_VOL, dtype=np.float64)
        valid_cols = np.zeros(n_assets, dtype=bool)
        for j in range(n_assets):
            col = mat[:, j]
            finite_vals = col[np.isfinite(col)]
            if finite_vals.size >= 2:
                std_j = float(np.std(finite_vals, ddof=1))
                col_vols[j] = max(std_j, _MIN_VOL)
                valid_cols[j] = True
            elif finite_vals.size == 1:
                col_vols[j] = _MIN_VOL

        diag_cov = np.diag(np.maximum(col_vols**2, _MIN_VAR))
        if n_assets < 2 or w_len < 4:
            return diag_cov

        # 过滤全有限行以估计相关性；若完全行不足则对稀疏缺失做均值插补，不足时退化对角阵
        finite_row_mask = np.isfinite(mat).all(axis=1)
        clean_mat = mat[finite_row_mask]
        if clean_mat.shape[0] < max(4, n_assets):
            if np.all(valid_cols):
                filled = mat.copy()
                for j in range(n_assets):
                    col = filled[:, j]
                    fin = np.isfinite(col)
                    if not np.all(fin):
                        col_mean = float(np.mean(col[fin])) if np.any(fin) else 0.0
                        filled[~fin, j] = col_mean
                any_fin_rows = np.isfinite(mat).any(axis=1)
                clean_mat = filled[any_fin_rows]
            else:
                return diag_cov

        w_eff = clean_mat.shape[0]
        if w_eff < max(4, n_assets):
            return diag_cov

        # 在 clean_mat 上重新估计各列波动率，保证样本协方差迹与去噪协方差迹严格对等
        means = np.mean(clean_mat, axis=0, keepdims=True)
        centered = clean_mat - means
        vols = np.sqrt(np.sum(centered**2, axis=0) / float(w_eff - 1))
        vols = np.maximum(vols, _MIN_VOL)
        z_mat = centered / vols[None, :]

        corr = (z_mat.T @ z_mat) / float(w_eff - 1)
        corr = 0.5 * (corr + corr.T)
        np.fill_diagonal(corr, 1.0)

        evals, evecs = np.linalg.eigh(corr)
        evals = np.maximum(evals, 0.0)
        trace_corr = float(np.sum(evals))
        if trace_corr > 1e-12:
            evals *= float(n_assets) / trace_corr
        else:
            evals = np.ones(n_assets, dtype=np.float64)

        lambda_plus = (1.0 + np.sqrt(float(n_assets) / float(max(w_eff, 1)))) ** 2
        noise_mask = evals <= lambda_plus
        evals_denoised = evals.copy()
        if np.any(noise_mask):
            noise_mean = float(np.mean(evals[noise_mask]))
            evals_denoised[noise_mask] = noise_mean

        # 若最小特征值接近奇异，做保持迹为 N 的正定凸收缩
        if np.min(evals_denoised) < 1e-5:
            shrink = 1e-3
            evals_denoised = (1.0 - shrink) * evals_denoised + shrink * 1.0

        corr_denoised = (evecs * evals_denoised) @ evecs.T
        corr_denoised = 0.5 * (corr_denoised + corr_denoised.T)

        diag_d = np.sqrt(np.maximum(np.diag(corr_denoised), 1e-12))
        corr_norm = corr_denoised / np.outer(diag_d, diag_d)
        np.fill_diagonal(corr_norm, 1.0)

        cov_denoised = np.outer(vols, vols) * corr_norm
        cov_denoised = 0.5 * (cov_denoised + cov_denoised.T)
        return cov_denoised

    def allocate_weights(
        self,
        scores: np.ndarray,
        returns_window: np.ndarray | None,
        *,
        current_weights: np.ndarray | None = None,
        top_k: int = 5,
        max_weight: float = 0.30,
        gross_exposure: float = 1.0,
        turnover_penalty: float = 0.15,
        use_rmt: bool = True,
    ) -> np.ndarray:
        """结合信号强度、RMT 去噪风险预算与换手平滑计算多资产配置权重。"""
        score_vec = np.asarray(scores, dtype=np.float64).reshape(-1)
        n_assets = score_vec.shape[0]
        if n_assets == 0 or top_k <= 0 or gross_exposure <= 0.0 or max_weight <= 0.0:
            return np.zeros(n_assets, dtype=np.float64)

        pos_idx = np.flatnonzero(np.isfinite(score_vec) & (score_vec > 0.0))
        if pos_idx.size == 0:
            # 没有任何正 alpha 信号时保持空仓；若有换手平滑也逐步衰减或直接退仓
            target_raw = np.zeros(n_assets, dtype=np.float64)
        else:
            # 稳定降序选取前 top_k 个正分标的
            order = np.argsort(-score_vec[pos_idx], kind="mergesort")
            selected = pos_idx[order[: min(top_k, pos_idx.size)]]
            sel_scores = score_vec[selected]
            score_tilt = sel_scores / float(sel_scores.sum())

            risk_weights = np.full(selected.size, 1.0 / float(selected.size), dtype=np.float64)
            if returns_window is not None:
                ret_mat = np.asarray(returns_window, dtype=np.float64)
                if ret_mat.ndim == 2 and ret_mat.shape[1] == n_assets and ret_mat.shape[0] >= 2:
                    sub_ret = ret_mat[:, selected]
                    if use_rmt:
                        cov = self.denoise_covariance_rmt(sub_ret)
                    else:
                        # 未使用 RMT 时基于样本方差对角或带正则样本协方差做逆波动率预算
                        vols = np.full(selected.size, _MIN_VOL, dtype=np.float64)
                        for idx_col in range(selected.size):
                            col = sub_ret[:, idx_col]
                            fin = col[np.isfinite(col)]
                            if fin.size >= 2:
                                vols[idx_col] = max(float(np.std(fin, ddof=1)), _MIN_VOL)
                        cov = np.diag(np.maximum(vols**2, _MIN_VAR))

                    diag_var = np.maximum(np.diag(cov), _MIN_VAR)
                    inv_vol = 1.0 / np.sqrt(diag_var)
                    inv_vol_w = inv_vol / float(inv_vol.sum())

                    if use_rmt and selected.size >= 2:
                        cov_reg = cov + self.ridge_eps * np.eye(selected.size, dtype=np.float64)
                        try:
                            ones = np.ones(selected.size, dtype=np.float64)
                            w_mv = np.linalg.solve(cov_reg, ones)
                            w_mv = np.maximum(w_mv, 0.0)
                            mv_sum = float(w_mv.sum())
                            if mv_sum > 1e-12:
                                w_mv /= mv_sum
                                risk_weights = 0.5 * inv_vol_w + 0.5 * w_mv
                            else:
                                risk_weights = inv_vol_w
                        except np.linalg.LinAlgError:
                            risk_weights = inv_vol_w
                    else:
                        risk_weights = inv_vol_w

            blended_sub = 0.5 * risk_weights + 0.5 * score_tilt
            blended_sub /= float(blended_sub.sum())
            target_gross = min(
                float(gross_exposure), float(selected.size) * float(max_weight)
            )
            target_raw = np.zeros(n_assets, dtype=np.float64)
            target_raw[selected] = blended_sub * target_gross

        if current_weights is not None:
            curr = np.asarray(current_weights, dtype=np.float64).reshape(-1)
            if curr.shape[0] != n_assets:
                raise ValueError(
                    f"current_weights length {curr.shape[0]} != n_assets {n_assets}"
                )
            curr_clean = np.where(np.isfinite(curr) & (curr > 0.0), curr, 0.0)
            gamma = float(np.clip(turnover_penalty, 0.0, 0.95))
            if pos_idx.size > 0 or float(curr_clean.sum()) > 1e-12:
                target_raw = (1.0 - gamma) * target_raw + gamma * curr_clean

        return _cap_and_normalize(
            target_raw,
            max_weight=max_weight,
            gross_exposure=gross_exposure,
        )
