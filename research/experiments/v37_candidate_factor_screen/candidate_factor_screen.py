"""比较已有财务与动量策略，仅使用2023年底以前的开发数据。"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
V36_DIR = ROOT / "research" / "experiments" / "v36_accrual_trade_buffer"
sys.path.insert(0, str(V36_DIR))

import buffer_backtest as buffer_experiment


OUTPUT_DIR = Path(__file__).resolve().parent
OUTPUT = OUTPUT_DIR / "candidate_factor_dev_results.json"
DEV_WINDOWS = {
    "开发期一": (date(2017, 10, 31), date(2020, 12, 31)),
    "开发期二": (date(2021, 1, 1), date(2023, 12, 31)),
}
CORE_STRATEGIES = (
    "fundamental_momentum",
    "fundamental_momentum_buffer",
    "fundamental_acceleration",
    "factor_ic_dynamic",
    "factor_ic_groups_dynamic",
    "quality_gate_momentum",
    "growth_replacement_momentum",
    "gross_profitability_momentum",
    "net_income_growth_momentum",
    "net_income_change_asset_momentum",
    "accrual_quality_momentum",
    "operating_asset_momentum",
    "ocf_asset_momentum",
    "fcf_asset_momentum",
    "low_asset_growth_momentum",
    "profitability_investment_momentum",
    "independent_investment_momentum",
)
CONTROL_STRATEGIES = ("fundamental_only", "momentum_only")
MODEL_STRATEGIES = ("ridge_dynamic", "hgb_factor_rank")


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("隔离实验结果已存在，为避免覆盖停止")
    if any(end > date(2023, 12, 31) for _start, end in DEV_WINDOWS.values()):
        raise RuntimeError("开发区间越过封存边界")

    experiment = buffer_experiment
    engine = experiment.experiment.engine
    original_evaluate = engine._evaluate
    original_output = experiment.OUTPUT
    captured = {}

    def capture_development_evaluation(*args, **kwargs):
        evaluation = original_evaluate(*args, **kwargs)
        captured["evaluation"] = evaluation
        return evaluation

    engine._evaluate = capture_development_evaluation
    experiment.OUTPUT = OUTPUT
    try:
        experiment.run()
    finally:
        engine._evaluate = original_evaluate
        experiment.OUTPUT = original_output

    if "evaluation" not in captured:
        raise RuntimeError("未捕获到策略评估结果")

    result = json.loads(OUTPUT.read_text(encoding="utf-8"))
    evaluation = captured["evaluation"]
    all_names = CORE_STRATEGIES + CONTROL_STRATEGIES + MODEL_STRATEGIES
    missing = [name for name in all_names if name not in evaluation["strategies"]]
    if missing:
        raise RuntimeError(f"策略评估结果缺少候选：{', '.join(missing)}")

    costs = (5, 10, 20)
    candidates = {}
    for name in all_names:
        candidates[name] = {
            period: {
                f"{bps}bp_each_side": evaluation["strategies"][name][period][f"{bps}bp"]
                for bps in costs
            }
            for period in DEV_WINDOWS
        }

    benchmarks = {
        symbol: {
            period: {
                f"{bps}bp_each_side": evaluation["benchmarks"][symbol][period][f"{bps}bp"]
                for bps in costs
            }
            for period in DEV_WINDOWS
        }
        for symbol in ("SPY", "QQQ")
    }
    gates = {}
    for name in CORE_STRATEGIES:
        gates[name] = {}
        for bps in (5, 10, 20):
            passed = True
            for period in DEV_WINDOWS:
                candidate_cagr = candidates[name][period][f"{bps}bp_each_side"]["cagr"]
                passed &= candidate_cagr > 0.50
                passed &= all(
                    candidate_cagr > benchmarks[benchmark][period][f"{bps}bp_each_side"]["cagr"]
                    for benchmark in ("SPY", "QQQ")
                )
            gates[name][f"{bps}bp_each_side"] = bool(passed)

    result["experiment"] = "FM-RANK-v37-existing-candidate-factor-screen-dev-only"
    result["candidate_results"] = candidates
    result["benchmarks"] = benchmarks
    result["predeclared_screen"] = {
        "development_windows_only": True,
        "target": "两个开发区间的净年化严格高于50%，并在相同区间与成本下同时跑赢SPY和QQQ",
        "per_stock_target_weight": 0.019,
        "per_stock_hard_weight_cap": 0.0199,
        "costs_bps_each_side": list(costs),
        "fundamental_momentum_candidate_gates": gates,
        "any_candidate_passes_5bp": any(gates[name]["5bp_each_side"] for name in CORE_STRATEGIES),
        "any_candidate_passes_10bp": any(gates[name]["10bp_each_side"] for name in CORE_STRATEGIES),
        "any_candidate_passes_20bp": any(gates[name]["20bp_each_side"] for name in CORE_STRATEGIES),
        "fresh_out_of_sample": False,
    }
    result["candidate_method_notes"] = [
        "所有策略共用同一嘉信行情、SEC点时财务、流动性门槛、调仓日、50只上限和1.90%目标仓位。",
        "每只股票最高1.99%；因报价缺失而冻结的仓位仍可能超过该值，结果会保留这一限制。",
        "策略只从现有代码库取值；包含财务质量、增长、投资、应计质量与12减1月动量的组合，另列单因子对照。",
        "岭回归和梯度提升是本地模型对照；本次没有调用外部模型生成个股信号。",
        "本次结果属于已查看开发区间上的因子筛查，不是独立样本外验证。",
    ]
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "result_path": str(OUTPUT),
        "price_range": result["data_quality"]["price_start"],
        "data_cutoff": result["data_cutoff"],
        "candidate_cagr_5bp": {
            name: {
                period: candidates[name][period]["5bp_each_side"]["cagr"]
                for period in DEV_WINDOWS
            }
            for name in all_names
        },
        "benchmark_cagr_5bp": {
            symbol: {
                period: benchmarks[symbol][period]["5bp_each_side"]["cagr"]
                for period in DEV_WINDOWS
            }
            for symbol in ("SPY", "QQQ")
        },
        "screen": result["predeclared_screen"],
    }, ensure_ascii=True))
    return OUTPUT


if __name__ == "__main__":
    run()
