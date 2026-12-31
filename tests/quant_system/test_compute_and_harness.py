"""Phase B 回归测试：HardwareBudgetGovernor 节流加速 + Microkernel Plugin Harness 隔离与安全红线。"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

from quant_system.compute import (
    HardwareBudgetGovernor,
    HardwareSnapshot,
    batch_monte_carlo_gbm,
    pairwise_sq_distances,
    run_compute_benchmark,
    spectral_cov_denoise,
)
from quant_system.harness import (
    PluginKind,
    PluginManifest,
    PrismPlugin,
    RiskHookDecision,
    discover_and_load_plugins,
    scaffold_plugin,
)


def test_hardware_budget_governor_cpu_cap_and_ollama_vram_guard() -> None:
    gov = HardwareBudgetGovernor(
        compute_backend="auto",
        max_cpu_ratio=0.50,
        max_vram_fraction=0.30,
        min_free_vram_mb=2048,
        batch_cooldown_ms=0,
    )
    assert gov.resolved_cpu_threads(total_cores=20) == 10
    assert gov.resolved_cpu_threads(total_cores=1) == 1

    # 模拟本机 RTX 4070 SUPER (12282 MB) 被 Ollama 占去 9281 MB，剩余 ~3000 MB：
    # 1) 小任务 (<50k 元素) 自动留在 CPU 防 PCIe 负加速
    snap_ollama = HardwareSnapshot(
        cpu_logical_cores=20,
        allowed_cpu_threads=10,
        arch="AMD64",
        gpu_name="RTX 4070 SUPER",
        gpu_backend="cuda",
        vram_total_mb=12282.0,
        vram_used_mb=9281.0,
        vram_free_mb=3001.0,
        available_backends=("numpy", "cuda"),
        max_cpu_ratio=0.50,
        max_vram_fraction=0.30,
        min_free_vram_mb=2048,
        batch_cooldown_ms=0,
    )
    b_small, r_small = gov.select_backend(n_elements=10_000, est_vram_mb=32.0, snapshot=snap_ollama)
    assert b_small == "numpy" and "below_gpu_crossover" in r_small

    # 2) 大任务但预计需 1200 MB -> 3001 - 1200 = 1801 < 2048 MB -> 自动保护 Ollama 退回 CPU
    b_tight, r_tight = gov.select_backend(n_elements=500_000, est_vram_mb=1200.0, snapshot=snap_ollama)
    assert b_tight == "numpy" and "vram_guard_triggered" in r_tight

    # 3) 大任务且仅需 256 MB -> 3001 - 256 = 2745 >= 2048 MB 且 <= 30% 总显存 -> 批准上 GPU
    b_ok, r_ok = gov.select_backend(n_elements=500_000, est_vram_mb=256.0, snapshot=snap_ollama)
    assert b_ok == "cuda" and r_ok == "gpu_budget_approved"


def test_compute_never_raises_process_thread_caps(monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 20)
    caps = {"OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "2", "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "2"}
    for name, value in caps.items():
        monkeypatch.setenv(name, value)
    gov = HardwareBudgetGovernor(compute_backend="numpy", max_cpu_ratio=0.5)
    pairwise_sq_distances(np.eye(4), governor=gov)
    assert {name: os.environ[name] for name in caps} == caps
    monkeypatch.delenv("OMP_NUM_THREADS")
    monkeypatch.setenv("MKL_NUM_THREADS", "16")
    gov.apply_cpu_thread_cap()
    assert os.environ["OMP_NUM_THREADS"] == os.environ["MKL_NUM_THREADS"] == "10"


def test_accelerated_ops_accuracy_and_benchmark() -> None:
    gov = HardwareBudgetGovernor(compute_backend="numpy", max_cpu_ratio=0.50, batch_cooldown_ms=0)
    mc = batch_monte_carlo_gbm(2048, 64, drift=0.0, vol=0.015, s0=100.0, seed=123, governor=gov)
    assert mc["backend_used"] == "numpy"
    assert 90.0 < mc["terminal_mean"] < 110.0
    assert mc["worst_p05_drawdown"] <= mc["mean_max_drawdown"] <= 0.0

    rng = np.random.default_rng(9)
    pts = rng.standard_normal((32, 4))
    d2, backend = pairwise_sq_distances(pts, governor=gov)
    ref = np.sum((pts[:, None, :] - pts[None, :, :]) ** 2, axis=-1)
    assert backend == "numpy"
    assert float(np.max(np.abs(d2 - ref))) < 1e-10

    rets = rng.standard_normal((120, 16)) * 0.01
    cov_clean, meta = spectral_cov_denoise(rets, governor=gov)
    assert cov_clean.shape == (16, 16)
    assert np.allclose(cov_clean, cov_clean.T, atol=1e-10)
    assert float(np.min(np.linalg.eigvalsh(cov_clean))) > 0.0
    assert meta["noise_eigenvalues_shrunk"] >= 0

    bench = run_compute_benchmark(governor=gov)
    assert bench["hardware"]["allowed_cpu_threads"] >= 1
    assert bench["benchmarks"]["monte_carlo_8192x128"]["elapsed_ms"] >= 0.0


def test_harness_plugin_scaffold_discovery_isolation_and_kill_switch_invariance(tmp_path: Path) -> None:
    # 1) 一键脚手架生成并自动热发现加载
    pfile = scaffold_plugin("my_tail_guard", kind="risk_hook", target_dir=tmp_path)
    assert pfile.exists()
    reg = discover_and_load_plugins(local_plugins_dir=tmp_path, include_entry_points=False)
    ids = {r["plugin_id"] for r in reg.list_plugins()}
    assert "builtin.venue.binance" in ids
    assert "builtin.channel.mcp" in ids
    assert "user.my_tail_guard" in ids
    assert reg.is_enabled("user.my_tail_guard")

    # 2) 单插件崩溃故障隔离：on_load 抛错绝不拖垮微内核
    class BrokenPlugin(PrismPlugin):
        manifest = PluginManifest(
            plugin_id="user.broken",
            name="broken",
            version="0.1.0",
            kind=PluginKind.STRATEGY_OPERATOR,
            description="intentional failure",
        )

        def on_load(self, ctx) -> None:
            raise RuntimeError("boom during load")

    assert reg.register(BrokenPlugin()) is False
    assert reg.is_enabled("user.broken") is False
    broken_row = [r for r in reg.list_plugins() if r["plugin_id"] == "user.broken"][0]
    assert "RuntimeError: boom" in broken_row["last_error"]

    # 3) RiskHookPlugin 只能收紧不能放大，且绝对无法绕过内核 KILL_SWITCH
    with pytest.raises(ValueError):
        RiskHookDecision(action="TIGHTEN", size_scale=1.5)

    class TightenHook(PrismPlugin):
        manifest = PluginManifest(
            plugin_id="user.tighten_50",
            name="tighten_50",
            version="0.1.0",
            kind=PluginKind.RISK_HOOK,
            description="halves size",
        )

        def evaluate_risk(self, intent: dict) -> RiskHookDecision:
            return RiskHookDecision(action="TIGHTEN", size_scale=0.5, reason="vol spike")

    reg.register(TightenHook())
    dec_ok = reg.evaluate_risk_hooks({"symbol": "BTCUSDT", "reduce_only": False}, kill_switch_active=False)
    assert dec_ok["allowed"] is True and dec_ok["size_scale"] == 0.5

    dec_kill = reg.evaluate_risk_hooks({"symbol": "BTCUSDT", "reduce_only": False}, kill_switch_active=True)
    assert dec_kill["allowed"] is False and dec_kill["blocked_by"] == "kernel.kill_switch"

    # KILL_SWITCH 激活时仍必须放行减仓逃生指令
    dec_escape = reg.evaluate_risk_hooks({"symbol": "BTCUSDT", "reduce_only": True}, kill_switch_active=True)
    assert dec_escape["allowed"] is True
