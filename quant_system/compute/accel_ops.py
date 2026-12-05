"""受 HardwareBudgetGovernor 节流保护的硬件协同量化数学原语（CPU 限核 + 可选 CUDA/MPS 自动加速）。"""

from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

from quant_system.compute.budget_governor import HardwareBudgetGovernor


def _try_gpu_module(backend: str) -> tuple[str, Any]:
    if backend == "cuda":
        try:
            import cupy as cp  # type: ignore[import-not-found]

            return ("cupy", cp)
        except Exception:  # noqa: BLE001
            pass
        try:
            import torch  # type: ignore[import-not-found]

            if torch.cuda.is_available():
                return ("torch_cuda", torch)
        except Exception:  # noqa: BLE001
            pass
    elif backend == "mps":
        try:
            import torch  # type: ignore[import-not-found]

            if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
                return ("torch_mps", torch)
        except Exception:  # noqa: BLE001
            pass
    return ("numpy", np)


def batch_monte_carlo_gbm(
    n_paths: int,
    n_steps: int,
    *,
    drift: float = 0.0,
    vol: float = 0.02,
    s0: float = 1.0,
    seed: int = 42,
    chunk_paths: int = 4096,
    governor: HardwareBudgetGovernor | None = None,
) -> dict[str, Any]:
    """分块节流 GBM 蒙特卡洛压力仿真（自动按显存/核数预算调度，绝不打满烧机）。"""
    gov = governor or HardwareBudgetGovernor()
    gov.apply_cpu_thread_cap()
    n_p = max(1, int(n_paths))
    n_s = max(1, int(n_steps))
    est_mb = (min(n_p, chunk_paths) * n_s * 8.0) / (1024.0 * 1024.0) * 3.0
    backend, reason = gov.select_backend(n_elements=n_p * n_s, est_vram_mb=est_mb)
    impl, mod = _try_gpu_module(backend)

    t0 = time.perf_counter()
    rng = np.random.default_rng(seed)
    mu = float(drift) - 0.5 * float(vol) * float(vol)
    sigma = float(vol)

    terminals = np.empty(n_p, dtype=np.float64)
    max_drawdowns = np.empty(n_p, dtype=np.float64)
    step_chunk = max(256, int(chunk_paths))

    for start in range(0, n_p, step_chunk):
        end = min(n_p, start + step_chunk)
        m = end - start
        z_np = rng.standard_normal((m, n_s))
        if impl == "cupy":
            z = mod.asarray(z_np, dtype=mod.float64)
            log_paths = mod.cumsum(mu + sigma * z, axis=1)
            prices = float(s0) * mod.exp(log_paths)
            peaks = mod.maximum.accumulate(mod.maximum(float(s0), prices), axis=1)
            dd = mod.min((prices - peaks) / peaks, axis=1)
            terminals[start:end] = mod.asnumpy(prices[:, -1])
            max_drawdowns[start:end] = mod.asnumpy(dd)
        elif impl in {"torch_cuda", "torch_mps"}:
            dev = "cuda" if impl == "torch_cuda" else "mps"
            z = mod.tensor(z_np, dtype=mod.float32, device=dev)
            log_paths = mod.cumsum(mu + sigma * z, dim=1)
            prices = float(s0) * mod.exp(log_paths)
            peaks, _ = mod.cummax(mod.clamp(prices, min=float(s0)), dim=1)
            dd, _ = mod.min((prices - peaks) / peaks, dim=1)
            terminals[start:end] = prices[:, -1].detach().cpu().numpy().astype(np.float64)
            max_drawdowns[start:end] = dd.detach().cpu().numpy().astype(np.float64)
        else:
            log_paths = np.cumsum(mu + sigma * z_np, axis=1)
            prices = float(s0) * np.exp(log_paths)
            peaks = np.maximum.accumulate(np.maximum(float(s0), prices), axis=1)
            dd = np.min((prices - peaks) / peaks, axis=1)
            terminals[start:end] = prices[:, -1]
            max_drawdowns[start:end] = dd
        if end < n_p:
            gov.duty_cycle_yield()

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return {
        "backend_used": impl,
        "routing_reason": reason,
        "n_paths": n_p,
        "n_steps": n_s,
        "elapsed_ms": round(elapsed_ms, 2),
        "terminal_mean": round(float(np.mean(terminals)), 6),
        "terminal_p05": round(float(np.percentile(terminals, 5)), 6),
        "terminal_p95": round(float(np.percentile(terminals, 95)), 6),
        "mean_max_drawdown": round(float(np.mean(max_drawdowns)), 6),
        "worst_p05_drawdown": round(float(np.percentile(max_drawdowns, 5)), 6),
    }


def pairwise_sq_distances(
    x: np.ndarray,
    *,
    governor: HardwareBudgetGovernor | None = None,
) -> tuple[np.ndarray, str]:
    """高效计算成对平方欧氏距离矩阵（供 TDA Vietoris-Rips 与流形核复用）。"""
    arr = np.asarray(x, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[:, None]
    n = arr.shape[0]
    gov = governor or HardwareBudgetGovernor()
    gov.apply_cpu_thread_cap()
    est_mb = (n * n * 8.0) / (1024.0 * 1024.0) * 2.5
    backend, _ = gov.select_backend(n_elements=n * n, est_vram_mb=est_mb)
    impl, mod = _try_gpu_module(backend)
    if impl == "cupy":
        gx = mod.asarray(arr)
        sq = mod.sum(gx * gx, axis=1, keepdims=True)
        d2 = mod.maximum(0.0, sq + sq.T - 2.0 * (gx @ gx.T))
        mod.fill_diagonal(d2, 0.0)
        return (mod.asnumpy(d2), impl)
    sq = np.sum(arr * arr, axis=1, keepdims=True)
    d2 = np.maximum(0.0, sq + sq.T - 2.0 * (arr @ arr.T))
    np.fill_diagonal(d2, 0.0)
    return (d2, "numpy")


def spectral_cov_denoise(
    returns_matrix: np.ndarray,
    *,
    governor: HardwareBudgetGovernor | None = None,
) -> tuple[np.ndarray, dict[str, Any]]:
    """保迹 Marchenko-Pastur 随机矩阵协方差去噪（受硬件配额节流保护）。"""
    ret = np.asarray(returns_matrix, dtype=np.float64)
    if ret.ndim != 2 or ret.shape[0] < 4 or ret.shape[1] < 2:
        raise ValueError("returns_matrix must be 2D with shape (T >= 4, N >= 2)")
    t_len, n_assets = ret.shape
    gov = governor or HardwareBudgetGovernor()
    gov.apply_cpu_thread_cap()
    backend, reason = gov.select_backend(n_elements=t_len * n_assets + n_assets * n_assets)

    xc = ret - np.mean(ret, axis=0, keepdims=True)
    cov = (xc.T @ xc) / float(max(1, t_len - 1))
    std = np.sqrt(np.maximum(np.diag(cov), 1e-12))
    corr = cov / np.outer(std, std)
    corr = 0.5 * (corr + corr.T)

    eigvals, eigvecs = np.linalg.eigh(corr)
    q_ratio = float(n_assets) / float(t_len)
    lambda_plus = (1.0 + math.sqrt(q_ratio)) ** 2
    noise_mask = eigvals <= lambda_plus
    denoised_vals = eigvals.copy()
    n_noise = int(np.sum(noise_mask))
    if n_noise > 0:
        denoised_vals[noise_mask] = float(np.mean(eigvals[noise_mask]))
    denoised_vals = np.maximum(denoised_vals, 1e-6)
    corr_clean = (eigvecs * denoised_vals[None, :]) @ eigvecs.T
    corr_clean = 0.5 * (corr_clean + corr_clean.T)
    diag_c = np.sqrt(np.maximum(np.diag(corr_clean), 1e-12))
    corr_clean = corr_clean / np.outer(diag_c, diag_c)
    cov_clean = corr_clean * np.outer(std, std)
    return (
        cov_clean,
        {
            "backend_used": backend,
            "routing_reason": reason,
            "lambda_plus": round(lambda_plus, 4),
            "noise_eigenvalues_shrunk": n_noise,
            "signal_eigenvalues_kept": n_assets - n_noise,
        },
    )


def run_compute_benchmark(governor: HardwareBudgetGovernor | None = None) -> dict[str, Any]:
    """运行综合软硬件加速体检与基准测试（供 `pquant compute bench` 调用）。"""
    gov = governor or HardwareBudgetGovernor.from_runtime_config()
    snap = gov.probe_hardware()
    mc = batch_monte_carlo_gbm(8192, 128, drift=0.0003, vol=0.018, seed=7, governor=gov)
    rng = np.random.default_rng(7)
    x = rng.standard_normal((256, 16))
    t_d0 = time.perf_counter()
    _, d_backend = pairwise_sq_distances(x, governor=gov)
    dist_ms = round((time.perf_counter() - t_d0) * 1000.0, 2)

    ret = rng.standard_normal((252, 64)) * 0.015
    t_r0 = time.perf_counter()
    _, rmt_meta = spectral_cov_denoise(ret, governor=gov)
    rmt_ms = round((time.perf_counter() - t_r0) * 1000.0, 2)
    return {
        "hardware": snap.to_dict(),
        "benchmarks": {
            "monte_carlo_8192x128": mc,
            "pairwise_distance_256x16": {"backend_used": d_backend, "elapsed_ms": dist_ms},
            "rmt_cov_denoise_252x64": {**rmt_meta, "elapsed_ms": rmt_ms},
        },
    }
