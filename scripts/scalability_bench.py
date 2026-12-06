"""纯数学 CTA pipeline 的扩展性基准（合成行情，无网络/无数据仓依赖）。

用途：验证“更大标的池 / 更长历史”下的耗时与 Python 内存分配曲线，
输出可直接粘贴进 `docs/CLAIMS.md` 的可复现数字。

示例：
    python scripts/scalability_bench.py --symbols 200 --bars 1500 --json
    python scripts/scalability_bench.py --symbols 48 --bars 600

退出码：pipeline 返回 ok 时为 0，否则 1。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import tracemalloc
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.service import generate_deterministic_benchmark_candles


def build_synthetic_panel(symbols: int, bars: int, market: str) -> dict[str, list[dict]]:
    """构造确定性合成面板：每个标的行情独立、时间轴一致，不需要 DuckDB 或网络。"""
    prefix = "SYN" if market == "crypto" else "SYEQ"
    return {
        f"{prefix}{idx:03d}USDT": generate_deterministic_benchmark_candles(
            f"{prefix}{idx:03d}USDT", "15m", bars
        )
        for idx in range(symbols)
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PrismQuant CTA pipeline scalability benchmark")
    parser.add_argument("--symbols", type=int, default=48, help="合成标的数量（>=2）")
    parser.add_argument("--bars", type=int, default=600, help="每个标的的 K 线数量（>=140）")
    parser.add_argument("--market", choices=["crypto", "tradfi"], default="crypto")
    parser.add_argument("--no-fast", action="store_true", help="关闭 fast mode（包含对照子回测）")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    if args.symbols < 2 or args.bars < 140:
        print("错误：--symbols 必须 >=2 且 --bars 必须 >=140", file=sys.stderr)
        return 2

    panel = build_synthetic_panel(args.symbols, args.bars, args.market)
    tracemalloc.start()
    started = time.perf_counter()
    result = run_pure_math_cta_pipeline(
        panel,
        market=args.market,
        fast_mode=not args.no_fast,
    )
    elapsed_s = time.perf_counter() - started
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    payload = {
        "ok": bool(result.get("ok")),
        "market": args.market,
        "symbols_requested": args.symbols,
        "symbols_used": len(result.get("symbols") or []),
        "bars_requested": args.bars,
        "total_bars": int(result.get("total_bars") or 0),
        "fast_mode": not args.no_fast,
        "elapsed_s": round(elapsed_s, 3),
        "peak_tracemalloc_mb": round(peak_bytes / 1_000_000.0, 1),
        "engine_version": result.get("engine_version"),
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print("PrismQuant CTA pipeline 扩展性基准")
        print(
            f"  标的 {payload['symbols_used']}/{payload['symbols_requested']} × "
            f"{payload['bars_requested']} 根 | fast={payload['fast_mode']} | "
            f"total_bars={payload['total_bars']}"
        )
        print(
            f"  耗时 {payload['elapsed_s']:.2f}s | Python 峰值分配 {payload['peak_tracemalloc_mb']:.1f} MB | "
            f"engine={payload['engine_version']}"
        )
        if not payload["ok"]:
            print("  结果：FAILED（pipeline 返回 ok=False）")
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
