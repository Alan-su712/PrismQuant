"""PrismQuant 软硬件协同加速层（Hardware Budget Governor + 向量化/GPU 算子）。"""

from quant_system.compute.accel_ops import (
    batch_monte_carlo_gbm,
    pairwise_sq_distances,
    run_compute_benchmark,
    spectral_cov_denoise,
)
from quant_system.compute.budget_governor import HardwareBudgetGovernor, HardwareSnapshot

__all__ = [
    "HardwareBudgetGovernor",
    "HardwareSnapshot",
    "batch_monte_carlo_gbm",
    "pairwise_sq_distances",
    "run_compute_benchmark",
    "spectral_cov_denoise",
]
