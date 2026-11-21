"""固定测试 1.90% 目标权重与 1.99% 硬上限的裁单缓冲。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
V35_DIR = ROOT / "research" / "experiments" / "v35_accrual_top50_dev"
sys.path.insert(0, str(V35_DIR))

import top50_backtest as experiment


OUTPUT = Path(__file__).resolve().parent / "buffer_dev_results.json"
REFERENCE = V35_DIR / "top50_dev_results.json"
TARGET_WEIGHT = 0.019
HARD_CAP = 0.0199


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("隔离实验结果已存在，为避免覆盖停止")
    if not REFERENCE.exists():
        raise RuntimeError("缺少 v35 固定基准结果")

    engine = experiment.engine
    original_simulate = engine._simulate
    original_output = experiment.OUTPUT
    original_weight = experiment.WEIGHT_LIMIT

    def simulate_with_hard_cap(*args, **kwargs):
        prior_cap = engine.DAILY_WEIGHT_CAP
        engine.DAILY_WEIGHT_CAP = HARD_CAP
        try:
            return original_simulate(*args, **kwargs)
        finally:
            engine.DAILY_WEIGHT_CAP = prior_cap

    engine._simulate = simulate_with_hard_cap
    experiment.OUTPUT = OUTPUT
    experiment.WEIGHT_LIMIT = TARGET_WEIGHT
    try:
        experiment.run()
    finally:
        engine._simulate = original_simulate
        experiment.OUTPUT = original_output
        experiment.WEIGHT_LIMIT = original_weight

    result = json.loads(OUTPUT.read_text(encoding="utf-8"))
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    result["experiment"] = "FM-RANK-3.29-top50-buffer-dev-only"
    result["parameters"]["daily_weight_cap"] = HARD_CAP
    result["parameters"]["target_invested_weight"] = experiment.POSITION_LIMIT * TARGET_WEIGHT
    result["parameters"]["trade_buffer"] = (
        "目标1.90%，开盘和收盘硬上限1.99%；其余因子、股票池和调仓日期保持v35规则。"
    )
    comparisons = {}
    for period in result["development_results"]["accrual_quality_momentum"]:
        current = result["development_results"]["accrual_quality_momentum"][period]
        previous = reference["development_results"]["accrual_quality_momentum"][period]
        comparisons[period] = {}
        for bps in (5, 10, 20):
            key = f"{bps}bp"
            current_stats = current[key]
            previous_stats = previous[key]
            current_fee = result["schwab_fee_estimates"]["accrual_quality_momentum"][period][key]
            previous_fee = reference["schwab_fee_estimates"]["accrual_quality_momentum"][period][key]
            comparisons[period][key] = {
                "cagr_delta_vs_1_99_target": current_stats["cagr"] - previous_stats["cagr"],
                "max_drawdown_delta_vs_1_99_target": (
                    current_stats["max_drawdown"] - previous_stats["max_drawdown"]
                ),
                "turnover_reduction": (
                    1.0 - current_stats["turnover_annualized"] / previous_stats["turnover_annualized"]
                    if previous_stats["turnover_annualized"] else None
                ),
                "schwab_order_count_delta": (
                    current_fee["schwab_fee_estimate"]["order_count"]
                    - previous_fee["schwab_fee_estimate"]["order_count"]
                ),
                "commission_delta_usd": (
                    current_fee["schwab_fee_estimate"]["commission_usd"]
                    - previous_fee["schwab_fee_estimate"]["commission_usd"]
                ),
            }

    period_passes = []
    for period, rows in comparisons.items():
        base = rows["5bp"]
        period_passes.append(
            base["cagr_delta_vs_1_99_target"] >= -0.005
            and base["max_drawdown_delta_vs_1_99_target"] >= -0.03
            and base["turnover_reduction"] is not None
            and base["turnover_reduction"] >= 0.20
        )
    robust_vs_qqq = all(
        result["development_results"]["accrual_quality_momentum"][period]["20bp"]["cagr"]
        > result["benchmarks"]["QQQ"][period]["20bp"]["cagr"]
        for period in comparisons
    )
    result["comparison_vs_v35"] = comparisons
    result["predeclared_buffer_check"] = {
        "rule": "两段5bp年化降幅不超过0.5个百分点、回撤恶化不超过3个百分点、年换手下降至少20%；且两段20bp均跑赢QQQ。",
        "passes_period_checks": all(period_passes),
        "passes_20bp_qqq_check": robust_vs_qqq,
        "passes_all": all(period_passes) and robust_vs_qqq,
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "result_path": str(OUTPUT),
        "development_results": result["development_results"],
        "benchmarks": result["benchmarks"],
        "comparison_vs_v35": comparisons,
        "predeclared_buffer_check": result["predeclared_buffer_check"],
        "portfolio_diagnostics": result["portfolio_diagnostics"],
    }, ensure_ascii=True))
    return OUTPUT


if __name__ == "__main__":
    run()
