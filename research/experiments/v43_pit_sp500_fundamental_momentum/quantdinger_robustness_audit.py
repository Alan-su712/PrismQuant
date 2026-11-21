"""仅使用 V43 开发期与 QuantDinger 统计函数进行稳健性审计。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from datetime import date
from pathlib import Path

import run_backtest as engine


ROOT = Path(__file__).resolve().parents[3]
QD_STATS = (
    ROOT
    / "QuantDinger"
    / "backend_api_python"
    / "app"
    / "services"
    / "strategy_evolution"
    / "statistics.py"
)
OUTPUT = Path(__file__).resolve().with_name("quantdinger_robustness_audit.json")
DEV_START = date(2011, 1, 1)
DEV_END = date(2020, 12, 31)
FOLDS = (
    (date(2011, 1, 1), date(2012, 12, 31)),
    (date(2013, 1, 1), date(2014, 12, 31)),
    (date(2015, 1, 1), date(2016, 12, 31)),
    (date(2017, 1, 1), date(2018, 12, 31)),
    (date(2019, 1, 1), date(2020, 12, 31)),
)


def load_qd_statistics():
    spec = importlib.util.spec_from_file_location("quantdinger_statistics", QD_STATS)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 QuantDinger 统计模块")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sha256(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def main() -> None:
    stats = load_qd_statistics()
    protocol = engine.read_protocol()
    if protocol.get("version") != "v43" or not protocol.get("selection_frozen"):
        raise RuntimeError("V43 协议版本或冻结状态不符合预期")

    calendar, panel, benchmark_prices, _no_trade, price_audit = engine.load_prices(DEV_END)
    if date.fromisoformat(price_audit["last_session"]) > DEV_END:
        raise RuntimeError("价格数据越过开发期截止日")
    signal_days = engine.month_end_sessions(calendar, DEV_END)
    memberships, _ = engine.load_memberships(signal_days)
    cik_map, _ = engine.load_cik_map(signal_days)
    sec_metrics, _ = engine.load_sec_metrics(cik_map, signal_days)
    targets, _ = engine.make_targets(
        calendar, panel, signal_days, memberships, cik_map, sec_metrics, "development"
    )
    benchmarks = engine.benchmark_nav(benchmark_prices)

    candidate_names = list(protocol["candidate_strategies"])
    score_matrix: list[list[float]] = []
    candidate_folds: dict[str, dict[str, float | None]] = {}
    selected_nav = None
    selected_returns: list[float] = []
    selected_audit = None
    fee_bps = 10

    for name in candidate_names:
        nav, simulation_audit = engine.simulate(calendar, panel, targets[name], fee_bps)
        invested = date.fromisoformat(simulation_audit["first_invested_session"])
        fold_scores: list[float] = []
        fold_details: dict[str, float | None] = {}
        for index, (start, end) in enumerate(FOLDS, start=1):
            aligned = engine.aligned_performance(
                nav, benchmarks["QQQ"], start, end, invested
            )
            score = aligned.get("excess_cagr")
            fold_scores.append(float(score) if score is not None else float("nan"))
            fold_details[f"fold_{index}_{start.year}_{end.year}"] = (
                float(score) if score is not None else None
            )
        candidate_folds[name] = fold_details
        score_matrix.append(fold_scores)
        if name == protocol["selected_strategy"]:
            selected_nav = nav
            selected_audit = simulation_audit

    if selected_nav is None:
        raise RuntimeError("冻结策略未出现在开发候选集中")
    daily_returns = selected_nav.pct_change()
    selected_returns = [
        float(value)
        for day, value in daily_returns.items()
        if DEV_START <= day <= DEV_END and value == value
    ]
    observed_sharpe = stats.sample_sharpe(selected_returns)

    result = {
        "version": "v43-quantdinger-robustness-audit",
        "scope": "development_only",
        "data_end": DEV_END.isoformat(),
        "final_holdout_loaded_or_used": False,
        "cost_bps_per_side": fee_bps,
        "selected_strategy": protocol["selected_strategy"],
        "data_rows": price_audit["rows"],
        "data_last_session": price_audit["last_session"],
        "candidate_fold_excess_cagr_vs_qqq": candidate_folds,
        "probability_of_backtest_overfitting": stats.probability_of_backtest_overfitting(
            score_matrix
        ),
        "deflated_sharpe": stats.deflated_sharpe(
            selected_returns,
            observed_sharpe=observed_sharpe,
            trials=len(candidate_names),
        ),
        "block_bootstrap": stats.monte_carlo_bootstrap(
            selected_returns, paths=1000, block_size=21, seed=4301
        ),
        "selected_strategy_simulation_audit": selected_audit,
        "source_hashes": {
            "quantdinger_statistics_py": sha256(QD_STATS),
            "v43_protocol_json": sha256(engine.PROTOCOL_FILE),
            "prices_parquet": sha256(engine.DATA_DIR / "prices.parquet"),
            "membership_intervals_parquet": sha256(
                engine.DATA_DIR / "membership_intervals.parquet"
            ),
        },
        "method_caveats": [
            "PBO 使用五个连续、非重叠两年区间的相对 QQQ 年化超额；样本较少，不能当作未来概率保证。",
            "Deflated Sharpe 的试验数按四个预先声明的候选策略计算；它不覆盖未记录的人工试验。",
            "区块自助法重采样已实现的开发期日收益，不是新的独立市场样本。",
            "该审计不修改 V43 协议、模型参数或最终留出结果。",
        ],
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "output": str(OUTPUT),
        "data_last_session": price_audit["last_session"],
        "pbo": result["probability_of_backtest_overfitting"],
        "deflated_sharpe": result["deflated_sharpe"],
        "bootstrap_percentiles": result["block_bootstrap"].get("percentiles"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
