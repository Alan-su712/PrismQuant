"""扩展性冒烟：合成大面板贯穿 CTA pipeline，并验证 scalability_bench 脚本可独立运行。

目的：在 CI 与本地回归里锁定“更大标的池不炸、不依赖网络/数据仓”的底线；
真正的耗时/内存曲线由 `scripts/scalability_bench.py` 手动跑（数字见 docs/CLAIMS.md）。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.service import generate_deterministic_benchmark_candles

REPO_ROOT = Path(__file__).resolve().parents[2]


def _synthetic_panel(symbols: int, bars: int) -> dict[str, list[dict]]:
    return {
        f"SYN{idx:03d}USDT": generate_deterministic_benchmark_candles(
            f"SYN{idx:03d}USDT", "15m", bars
        )
        for idx in range(symbols)
    }


def test_synthetic_panel_32_symbols_pipeline_completes() -> None:
    result = run_pure_math_cta_pipeline(_synthetic_panel(32, 320), fast_mode=True)

    assert result.get("ok") is True
    assert len(result.get("symbols") or []) == 32
    assert result.get("fast_mode") is True
    assert int(result.get("total_bars") or 0) >= 140
    for key in ("stage_b_in_sample_80", "stage_b_oos_20", "oos_audit", "cost_breakdown"):
        assert key in result


def test_scalability_bench_script_reports_json() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "scalability_bench.py"),
            "--symbols",
            "12",
            "--bars",
            "220",
            "--json",
        ],
        capture_output=True,
        text=True,
        timeout=180,
        cwd=str(REPO_ROOT),
    )
    assert proc.returncode == 0, (proc.stderr or proc.stdout)[-2000:]
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["ok"] is True
    assert payload["symbols_used"] == 12
    assert payload["total_bars"] >= 140
    assert payload["elapsed_s"] >= 0.0
