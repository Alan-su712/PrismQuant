"""Random Matrix Theory (RMT) Eigenvalue Denoising & SPD Fisher-Rao Geodesic Engine (V5 Lab).

Mathematical pillars (zero overlap with V4.5 Wasserstein / Koopman / TDA):
  1. Marchenko-Pastur (1967) / Laloux et al. (1999) Random Matrix Denoising:
       Clips sample correlation eigenvalues inside the noise bulk
       lambda <= lambda_+ = sigma^2 * (1 + sqrt(N / T))^2
       to their constant mean (strictly preserving matrix trace = N), optionally
       strips the top market mode (Detoning), and projects onto the SPD correlation
       manifold. Extracts Absorption Ratio & RMT Noise Bulk Share.
  2. Symmetric Positive Definite (SPD) Riemannian Manifold Affine-Invariant
     Fisher-Rao Geodesic Distance:
       d_FR(Sigma_A, Sigma_B) = || log(Sigma_B^{-1/2} Sigma_A Sigma_B^{-1/2}) ||_F
     Detects cross-sectional correlation breakdown before scalar volatility spikes.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np


def _ensure_spd_cov(mat: np.ndarray, *, ridge: float = 1e-5) -> np.ndarray:
    arr = np.asarray(mat, dtype=np.float64)
    arr = 0.5 * (arr + arr.T)
    n = arr.shape[0]
    # Gentle Ledoit-Wolf style ridge toward scaled identity
    avg_var = max(1e-8, float(np.trace(arr)) / max(1, n))
    arr = (1.0 - ridge) * arr + ridge * avg_var * np.eye(n, dtype=np.float64)
    eigvals, eigvecs = np.linalg.eigh(arr)
    eigvals = np.maximum(eigvals, 1e-8 * avg_var)
    spd = (eigvecs * eigvals) @ eigvecs.T
    return 0.5 * (spd + spd.T)


def rmt_denoise_correlation(
    returns_matrix: np.ndarray,
    *,
    detone: bool = False,
) -> dict[str, Any]:
    """Denoise cross-sectional correlation matrix via Marchenko-Pastur RMT."""
    x = np.asarray(returns_matrix, dtype=np.float64)
    if x.ndim != 2 or x.shape[1] < 2 or x.shape[0] < 4:
        raise ValueError("returns_matrix must be 2D with shape (T >= 4, N >= 2)")

    x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    t_obs, n_assets = x.shape

    std = np.std(x, axis=0, ddof=1)
    std = np.where(std > 1e-12, std, 1.0)
    z = (x - np.mean(x, axis=0, keepdims=True)) / std[None, :]
    raw_corr = (z.T @ z) / max(1, t_obs - 1)
    raw_corr = 0.5 * (raw_corr + raw_corr.T)
    np.fill_diagonal(raw_corr, 1.0)

    eigvals_asc, eigvecs_asc = np.linalg.eigh(raw_corr)
    order = np.argsort(eigvals_asc)[::-1]
    eigvals = np.maximum(1e-8, eigvals_asc[order])
    eigvecs = eigvecs_asc[:, order]
    # Normalize trace to exact N
    eigvals = eigvals * (n_assets / float(np.sum(eigvals)))

    q_aspect = float(t_obs) / float(n_assets)
    # Variance of random bulk after accounting for dominant market mode lambda_1
    sigma2_bulk = max(0.05, 1.0 - float(eigvals[0]) / float(n_assets))
    lambda_plus = sigma2_bulk * ((1.0 + math.sqrt(1.0 / max(q_aspect, 1e-4))) ** 2)
    lambda_minus = sigma2_bulk * ((1.0 - math.sqrt(1.0 / max(q_aspect, 1e-4))) ** 2)

    signal_mask = eigvals > lambda_plus
    if not bool(np.any(signal_mask)):
        signal_mask[0] = True
    noise_mask = ~signal_mask

    denoised_eigs = eigvals.copy()
    if int(np.sum(noise_mask)) > 0:
        denoised_eigs[noise_mask] = float(np.mean(eigvals[noise_mask]))

    corr_clean = (eigvecs * denoised_eigs) @ eigvecs.T
    if detone and n_assets >= 3:
        mkt_comp = denoised_eigs[0] * np.outer(eigvecs[:, 0], eigvecs[:, 0])
        corr_clean = corr_clean - mkt_comp

    # Rescale back to unit-diagonal valid SPD correlation matrix
    diag = np.maximum(1e-8, np.diag(corr_clean))
    inv_sd = 1.0 / np.sqrt(diag)
    corr_clean = corr_clean * np.outer(inv_sd, inv_sd)
    corr_clean = 0.5 * (corr_clean + corr_clean.T)
    np.fill_diagonal(corr_clean, 1.0)

    # Final SPD eigenvalue floor projection
    ev_c, vec_c = np.linalg.eigh(corr_clean)
    if float(np.min(ev_c)) < 1e-7:
        ev_c = np.maximum(ev_c, 1e-7)
        corr_clean = (vec_c * ev_c) @ vec_c.T
        inv_sd2 = 1.0 / np.sqrt(np.maximum(1e-8, np.diag(corr_clean)))
        corr_clean = corr_clean * np.outer(inv_sd2, inv_sd2)
        np.fill_diagonal(corr_clean, 1.0)

    absorption_ratio = float(eigvals[0]) / float(n_assets)
    noise_ratio = float(np.sum(eigvals[noise_mask])) / float(n_assets)

    return {
        "denoised_corr": corr_clean,
        "raw_corr": raw_corr,
        "eigenvalues": [round(float(v), 4) for v in eigvals[: min(12, n_assets)]],
        "denoised_eigenvalues": [round(float(v), 4) for v in denoised_eigs[: min(12, n_assets)]],
        "lambda_plus": round(float(lambda_plus), 4),
        "lambda_minus": round(float(lambda_minus), 4),
        "n_assets": int(n_assets),
        "t_obs": int(t_obs),
        "n_signal_factors": int(np.sum(signal_mask)),
        "absorption_ratio": round(absorption_ratio, 4),
        "rmt_noise_ratio": round(noise_ratio, 4),
    }


def spd_fisher_rao_distance(
    cov_a: np.ndarray,
    cov_b: np.ndarray,
    *,
    ridge: float = 1e-5,
) -> float:
    """Affine-invariant Riemannian geodesic distance on the SPD manifold."""
    sa = _ensure_spd_cov(cov_a, ridge=ridge)
    sb = _ensure_spd_cov(cov_b, ridge=ridge)
    if sa.shape != sb.shape:
        raise ValueError(f"SPD matrices must have identical shape, got {sa.shape} vs {sb.shape}")

    if np.allclose(sa, sb, rtol=1e-11, atol=1e-13):
        return 0.0

    eig_b, vec_b = np.linalg.eigh(sb)
    inv_sqrt_b = (vec_b * (1.0 / np.sqrt(np.maximum(eig_b, 1e-12)))) @ vec_b.T
    whitened = inv_sqrt_b @ sa @ inv_sqrt_b
    whitened = 0.5 * (whitened + whitened.T)
    gen_eigs = np.linalg.eigvalsh(whitened)
    log_eigs = np.log(np.maximum(gen_eigs, 1e-12))
    return float(np.sqrt(np.sum(np.square(log_eigs))))


def analyze_rmt_fisher_rao_regime(
    returns_matrix: np.ndarray,
    *,
    symbols: list[str] | None = None,
    recent_window: int = 20,
    baseline_window: int = 60,
) -> dict[str, Any]:
    """Compute live RMT spectrum + SPD Fisher-Rao geodesic changepoint alert."""
    x = np.asarray(returns_matrix, dtype=np.float64)
    if x.ndim != 2 or x.shape[1] < 2 or x.shape[0] < 12:
        raise ValueError("returns_matrix requires shape (T >= 12, N >= 2)")

    x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    t_total, n_assets = x.shape
    rec_w = min(max(6, int(recent_window)), t_total // 2)
    base_w = min(max(rec_w + 6, int(baseline_window)), t_total)

    window_all = x[-base_w:]
    rmt_info = rmt_denoise_correlation(window_all, detone=False)

    recent_slice = window_all[-rec_w:]
    prior_slice = window_all[:-rec_w] if window_all.shape[0] - rec_w >= 6 else window_all[:rec_w]

    cov_recent = np.cov(recent_slice, rowvar=False, ddof=1)
    cov_prior = np.cov(prior_slice, rowvar=False, ddof=1)

    d_fr = spd_fisher_rao_distance(cov_recent, cov_prior)
    # Dimension-normalized geodesic tension per sqrt(N)
    norm_fr = d_fr / math.sqrt(float(n_assets))
    ar = float(rmt_info["absorption_ratio"])

    if norm_fr >= 1.35 or (norm_fr >= 1.05 and ar >= 0.62):
        regime = "CORRELATION_BREAKDOWN"
        de_risk = round(max(0.55, 1.0 - 0.22 * min(2.0, norm_fr)), 3)
    elif norm_fr >= 0.80 or ar >= 0.55:
        regime = "REGIME_SHIFT"
        de_risk = round(max(0.75, 1.0 - 0.14 * min(1.8, norm_fr)), 3)
    else:
        regime = "CALM"
        de_risk = 1.0

    return {
        "symbols": list(symbols)[:n_assets] if symbols else [f"ASSET_{i + 1}" for i in range(n_assets)],
        "n_assets": int(n_assets),
        "t_obs": int(window_all.shape[0]),
        "recent_window": int(rec_w),
        "fisher_rao_distance": round(d_fr, 4),
        "normalized_geodesic": round(norm_fr, 4),
        "absorption_ratio": round(ar, 4),
        "rmt_noise_ratio": rmt_info["rmt_noise_ratio"],
        "lambda_plus": rmt_info["lambda_plus"],
        "n_signal_factors": rmt_info["n_signal_factors"],
        "eigenvalues": rmt_info["eigenvalues"],
        "denoised_eigenvalues": rmt_info["denoised_eigenvalues"],
        "regime": regime,
        "de_risk_multiplier": de_risk,
    }
