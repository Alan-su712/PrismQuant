"""Hardware Budget Governor: 充分利用本机 CPU/GPU 算力，同时严格防止满载烧机与显存 OOM。

核心保护机制：
1. CPU 核数硬配额（默认 <= 50% 逻辑核）：同步约束 BLAS/OMP 线程与并发工作池，保持桌面与 IDE 丝滑；
2. GPU 动态剩余显存守卫（默认保留 >= 2048 MB 空闲显存）：像 Ollama 等常驻模型占满大部分显存时，
   自动无感安全回退至限核 CPU，绝不 OOM、绝不抢崩本地大模型；
3. 批量占空比让出（batch_cooldown_ms）：长耗时蒙特卡洛/批量回测按块微休眠，杜绝风扇起飞。
"""

from __future__ import annotations

import concurrent.futures
import importlib.util
import os
import platform
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class HardwareSnapshot:
    cpu_logical_cores: int
    allowed_cpu_threads: int
    arch: str
    gpu_name: str | None
    gpu_backend: str | None  # "cuda" | "mps" | None
    vram_total_mb: float
    vram_used_mb: float
    vram_free_mb: float
    available_backends: tuple[str, ...]
    max_cpu_ratio: float
    max_vram_fraction: float
    min_free_vram_mb: int
    batch_cooldown_ms: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _probe_nvidia_smi_vram() -> tuple[str | None, float, float, float]:
    """轻量查询 NVIDIA GPU 名称与实时显存（MB），零第三方依赖。"""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return (None, 0.0, 0.0, 0.0)
    try:
        out = subprocess.check_output(
            [exe, "--query-gpu=name,memory.total,memory.used,memory.free", "--format=csv,noheader,nounits"],
            stderr=subprocess.DEVNULL,
            timeout=2.5,
            text=True,
        ).strip()
        if not out:
            return (None, 0.0, 0.0, 0.0)
        first = out.splitlines()[0]
        parts = [p.strip() for p in first.split(",")]
        if len(parts) >= 4:
            name = parts[0]
            total = float(parts[1])
            used = float(parts[2])
            free = float(parts[3])
            return (name, total, used, free)
    except Exception:  # noqa: BLE001
        pass
    return (None, 0.0, 0.0, 0.0)


def _detect_installed_backends() -> tuple[str, ...]:
    found = ["numpy"]
    if importlib.util.find_spec("numba") is not None:
        found.append("numba")
    if importlib.util.find_spec("cupy") is not None:
        found.append("cuda")
    elif importlib.util.find_spec("torch") is not None:
        try:
            import torch  # type: ignore[import-not-found]

            if torch.cuda.is_available():
                found.append("cuda")
            elif hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
                found.append("mps")
        except Exception:  # noqa: BLE001
            pass
    return tuple(dict.fromkeys(found))


class HardwareBudgetGovernor:
    """有节制的软硬件算力调度器（CPU 核数上限 + GPU 显存红线 + 批处理冷却）。"""

    def __init__(
        self,
        *,
        compute_backend: str = "auto",
        max_cpu_ratio: float = 0.50,
        max_cpu_threads: int = 0,
        max_vram_fraction: float = 0.30,
        min_free_vram_mb: int = 2048,
        batch_cooldown_ms: int = 15,
        gpu_min_elements: int = 50_000,
    ) -> None:
        self.compute_backend = str(compute_backend or "auto").strip().lower()
        self.max_cpu_ratio = min(0.95, max(0.10, float(max_cpu_ratio)))
        self.max_cpu_threads = max(0, int(max_cpu_threads))
        self.max_vram_fraction = min(0.85, max(0.05, float(max_vram_fraction)))
        self.min_free_vram_mb = max(256, int(min_free_vram_mb))
        self.batch_cooldown_ms = max(0, min(500, int(batch_cooldown_ms)))
        self.gpu_min_elements = max(1_000, int(gpu_min_elements))

    @classmethod
    def from_runtime_config(cls, rt_cfg: Any = None) -> HardwareBudgetGovernor:
        from quant_system.runtime_config import load_runtime_config, resolve_param_group

        cfg = rt_cfg if rt_cfg is not None else load_runtime_config()
        hw = resolve_param_group(cfg, "hardware")
        return cls(
            compute_backend=str(hw.get("compute_backend", "auto")),
            max_cpu_ratio=float(hw.get("max_cpu_ratio", 0.50)),
            max_cpu_threads=int(hw.get("max_cpu_threads", 0)),
            max_vram_fraction=float(hw.get("max_vram_fraction", 0.30)),
            min_free_vram_mb=int(hw.get("min_free_vram_mb", 2048)),
            batch_cooldown_ms=int(hw.get("batch_cooldown_ms", 15)),
        )

    def resolved_cpu_threads(self, *, total_cores: int | None = None) -> int:
        cores = max(1, int(total_cores if total_cores is not None else (os.cpu_count() or 1)))
        if self.max_cpu_threads > 0:
            return max(1, min(cores, self.max_cpu_threads))
        return max(1, min(cores, int(cores * self.max_cpu_ratio)))

    def apply_cpu_thread_cap(self) -> int:
        """为当前进程的 OpenMP / OpenBLAS / MKL 设置硬线程天花板，防止 BLAS 抢占 100% CPU。"""
        threads = self.resolved_cpu_threads()
        for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
            # 任务预算只能收紧已有上限，避免抬高启动器或用户设置的线程数。
            try:
                current = int(os.environ.get(var, "0"))
            except ValueError:
                current = 0
            if not 0 < current <= threads:
                os.environ[var] = str(threads)
        return threads

    def create_thread_pool(self) -> concurrent.futures.ThreadPoolExecutor:
        return concurrent.futures.ThreadPoolExecutor(
            max_workers=self.resolved_cpu_threads(),
            thread_name_prefix="pq-compute",
        )

    def probe_hardware(self) -> HardwareSnapshot:
        cores = max(1, int(os.cpu_count() or 1))
        allowed = self.resolved_cpu_threads(total_cores=cores)
        avail = _detect_installed_backends()
        gpu_name, total_mb, used_mb, free_mb = _probe_nvidia_smi_vram()
        gpu_backend: str | None = None
        if gpu_name and total_mb > 0:
            gpu_backend = "cuda"
        elif "mps" in avail:
            gpu_backend = "mps"
            gpu_name = "Apple Silicon MPS"
        return HardwareSnapshot(
            cpu_logical_cores=cores,
            allowed_cpu_threads=allowed,
            arch=platform.machine() or "unknown",
            gpu_name=gpu_name,
            gpu_backend=gpu_backend,
            vram_total_mb=round(total_mb, 1),
            vram_used_mb=round(used_mb, 1),
            vram_free_mb=round(free_mb, 1),
            available_backends=avail,
            max_cpu_ratio=self.max_cpu_ratio,
            max_vram_fraction=self.max_vram_fraction,
            min_free_vram_mb=self.min_free_vram_mb,
            batch_cooldown_ms=self.batch_cooldown_ms,
        )

    def select_backend(
        self,
        *,
        n_elements: int,
        est_vram_mb: float = 32.0,
        snapshot: HardwareSnapshot | None = None,
    ) -> tuple[str, str]:
        """根据问题规模、可用加速包与当前剩余显存动态选择最优安全后端。"""
        snap = snapshot if snapshot is not None else self.probe_hardware()
        pref = self.compute_backend
        if pref == "numpy":
            return ("numpy", "user_selected_numpy")
        if pref == "numba":
            if "numba" in snap.available_backends:
                return ("numba", "user_selected_numba")
            return ("numpy", "numba_not_installed_fallback_numpy")

        want_gpu = pref in {"auto", "cuda", "mps"}
        if want_gpu and snap.gpu_backend in {"cuda", "mps"} and snap.gpu_backend in snap.available_backends:
            if n_elements < self.gpu_min_elements and pref == "auto":
                fallback = "numba" if "numba" in snap.available_backends else "numpy"
                return (fallback, f"below_gpu_crossover({n_elements}<{self.gpu_min_elements})")
            if snap.gpu_backend == "cuda":
                max_task_vram = snap.vram_total_mb * self.max_vram_fraction
                if est_vram_mb > max_task_vram:
                    fallback = "numba" if "numba" in snap.available_backends else "numpy"
                    return (fallback, f"exceeds_vram_fraction({est_vram_mb:.0f}MB>{max_task_vram:.0f}MB)")
                if (snap.vram_free_mb - est_vram_mb) < self.min_free_vram_mb:
                    fallback = "numba" if "numba" in snap.available_backends else "numpy"
                    return (
                        fallback,
                        f"vram_guard_triggered(free={snap.vram_free_mb:.0f}MB,min_free={self.min_free_vram_mb}MB)",
                    )
            return (snap.gpu_backend, "gpu_budget_approved")

        if "numba" in snap.available_backends:
            return ("numba", "cpu_numba_throttled")
        return ("numpy", f"cpu_numpy_throttled({snap.allowed_cpu_threads}/{snap.cpu_logical_cores}_threads)")

    def duty_cycle_yield(self) -> None:
        """大批量计算分块间主动微休眠，确保桌面与常驻服务零卡顿。"""
        if self.batch_cooldown_ms > 0:
            time.sleep(self.batch_cooldown_ms / 1000.0)
