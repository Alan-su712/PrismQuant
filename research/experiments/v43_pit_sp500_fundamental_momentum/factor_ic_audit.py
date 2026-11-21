"""只在 V43 开发期检验点时财务与动量因子的月度 Rank IC。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

import run_backtest as engine


ROOT = Path(__file__).resolve().parents[3]
EXPERIMENT = Path(__file__).resolve().parent
QD_BENCHMARK = (
    ROOT / "QuantDinger" / "backend_api_python" / "app" / "services"
    / "strategy_v2" / "factor_benchmark.py"
)
OUTPUT = EXPERIMENT / "long_history_factor_ic_audit.json"
START = date(2001, 1, 1)
END = date(2020, 12, 31)
MIN_HISTORY = 240
MAX_GAP = 6
MIN_CROSS_SECTION = 50
FEATURES = {
    "operating_margin": ("operating_margin", 1.0),
    "fcf_margin": ("fcf_margin", 1.0),
    "roa": ("roa", 1.0),
    "revenue_growth": ("revenue_growth", 1.0),
    "net_income_growth": ("net_income_growth", 1.0),
    "revenue_growth_acceleration": ("revenue_growth_acceleration", 1.0),
    "gross_profitability_asset": ("gross_profitability", 1.0),
    "operating_profitability_asset": ("operating_profitability_asset", 1.0),
    "operating_cash_flow_asset": ("operating_cash_flow_asset", 1.0),
    "free_cash_flow_asset": ("free_cash_flow_asset", 1.0),
    "low_asset_growth": ("asset_growth", -1.0),
    "net_income_change_asset": ("net_income_change_asset", 1.0),
}


def load_factor_benchmark():
    spec = importlib.util.spec_from_file_location("qd_factor_benchmark", QD_BENCHMARK)
    if spec is None or spec.loader is None:
        raise RuntimeError("无法加载 QuantDinger 因子基准模块")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.FactorBenchmarkEngine


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_memberships(signal_days: list[date]) -> tuple[dict, dict]:
    """Read parquet through DuckDB to avoid a local pandas/pyarrow version conflict."""
    connection = engine.duckdb.connect()
    frame = connection.execute(
        """
        SELECT upper(replace(replace(ticker, '.', '-'), '/', '-')) AS ticker,
               CAST(start AS DATE) AS start, CAST("end" AS DATE) AS "end"
        FROM read_parquet(?)
        """,
        [str(engine.DATA_DIR / "membership_intervals.parquet")],
    ).df()
    connection.close()
    frame["ticker"] = frame["ticker"].map(engine.normalize_symbol)
    frame["start"] = pd.to_datetime(frame["start"]).dt.date
    frame["end"] = pd.to_datetime(frame["end"]).dt.date
    by_day = {}
    for day in signal_days:
        active = frame.loc[
            (frame["start"] <= day) & (frame["end"].isna() | (frame["end"] > day)),
            "ticker",
        ]
        by_day[day] = set(active)
    return by_day, {
        "interval_rows": int(len(frame)),
        "unique_interval_tickers": int(frame["ticker"].nunique()),
        "active_member_count_min": min(map(len, by_day.values())) if by_day else 0,
        "active_member_count_max": max(map(len, by_day.values())) if by_day else 0,
    }


def finite_number(value) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def newey_west_p_value(values: list[float], lags: int = 3) -> float:
    """Two-sided normal approximation for a monthly mean with Bartlett HAC variance."""
    count = len(values)
    if count < 3:
        return 1.0
    average = sum(values) / count
    centered = [value - average for value in values]
    long_run_variance = sum(value * value for value in centered) / count
    effective_lags = min(max(0, lags), count - 1)
    for lag in range(1, effective_lags + 1):
        autocovariance = sum(
            centered[index] * centered[index - lag]
            for index in range(lag, count)
        ) / count
        weight = 1.0 - lag / (effective_lags + 1.0)
        long_run_variance += 2.0 * weight * autocovariance
    standard_error = math.sqrt(max(long_run_variance, 1e-15) / count)
    return math.erfc(abs(average / standard_error) / math.sqrt(2.0))


def main() -> None:
    protocol = engine.read_protocol()
    if protocol.get("version") != "v43" or not protocol.get("selection_frozen"):
        raise RuntimeError("V43 协议版本或冻结状态不符合预期")

    calendar, panel, _benchmarks, _no_trade, price_audit = engine.load_prices(END)
    if date.fromisoformat(price_audit["last_session"]) > END:
        raise RuntimeError("价格数据越过开发期截止日")
    signal_days = [
        day for index, day in enumerate(calendar[:-1])
        if START <= day <= END
        and (calendar[index + 1].year, calendar[index + 1].month) != (day.year, day.month)
    ]
    memberships, membership_audit = load_memberships(signal_days)
    cik_map, map_audit = engine.load_cik_map(signal_days)
    sec_metrics, sec_audit = engine.load_sec_metrics(cik_map, signal_days)

    day_index = {day: index for index, day in enumerate(calendar)}
    month_ends = []
    for index, day in enumerate(calendar):
        if index + 1 == len(calendar) or calendar[index + 1].month != day.month:
            month_ends.append((day.year, day.month, index))
    month_end_index = {(year, month): index for year, month, index in month_ends}
    month_end_positions = [index for _year, _month, index in month_ends]
    month_end_slot = {index: slot for slot, index in enumerate(month_end_positions)}
    panel_values = panel.to_numpy(dtype=np.float64, copy=False)
    symbol_index = {symbol: index for index, symbol in enumerate(panel.columns)}

    monthly: dict[str, list[dict]] = {name: [] for name in (*FEATURES, "momentum_12_1")}
    coverage_by_factor: dict[str, list[float]] = {name: [] for name in monthly}
    monthly_coverage = []
    for day in signal_days:
        index = day_index[day]
        this_month_end = month_end_index[(day.year, day.month)]
        end_slot = month_end_slot[this_month_end]
        if end_slot + 1 >= len(month_end_positions):
            continue
        entry_index = index + 1
        exit_index = month_end_positions[end_slot + 1]
        if entry_index >= exit_index:
            continue

        factor_values = {name: {} for name in monthly}
        forward_returns = {}
        members = memberships.get(day, set())
        for symbol in members:
            column = symbol_index.get(symbol)
            if column is None:
                continue
            history = panel_values[index - 252:index + 1, column]
            if (len(history) != 253 or np.isfinite(history).sum() < MIN_HISTORY
                    or not np.isfinite(history[-22]) or not np.isfinite(history[0])
                    or history[0] <= 0 or np.diff(np.flatnonzero(np.isfinite(history))).max(initial=0) > MAX_GAP):
                continue
            entry = panel_values[entry_index, column]
            if not np.isfinite(entry) or entry <= 0:
                continue
            exit_values = panel_values[entry_index:exit_index + 1, column]
            valid_exit = np.flatnonzero(np.isfinite(exit_values))
            if not len(valid_exit):
                continue
            last_exit = entry_index + int(valid_exit[-1])
            if exit_index - last_exit > MAX_GAP:
                continue
            exit_price = float(panel_values[last_exit, column])
            if exit_price <= 0:
                continue
            forward_returns[symbol] = exit_price / float(entry) - 1.0
            cik = cik_map.get((day, symbol))
            metrics = sec_metrics.get((day, cik)) if cik else None
            if metrics:
                for factor, (source, orientation) in FEATURES.items():
                    value = finite_number(metrics.get(source))
                    if value is not None:
                        factor_values[factor][symbol] = orientation * value
            momentum = float(history[-22] / history[0] - 1.0)
            if math.isfinite(momentum):
                factor_values["momentum_12_1"][symbol] = momentum

        for factor, values in factor_values.items():
            pairs = [(value, forward_returns[symbol]) for symbol, value in values.items()
                     if symbol in forward_returns]
            coverage = len(pairs) / len(members) if members else 0.0
            coverage_by_factor[factor].append(coverage)
            if len(pairs) < MIN_CROSS_SECTION:
                continue
            left = pd.Series([pair[0] for pair in pairs]).rank(method="average")
            right = pd.Series([pair[1] for pair in pairs]).rank(method="average")
            ic = float(left.corr(right))
            if math.isfinite(ic):
                monthly[factor].append({"time": day.isoformat(), "value": ic,
                                        "observations": len(pairs)})
        monthly_coverage.append({"date": day.isoformat(), "pit_members": len(members),
                                 "forward_labeled": len(forward_returns)})

    results = []
    for factor, series in monthly.items():
        coverage_values = coverage_by_factor[factor]
        source_feature, orientation = FEATURES.get(factor, ("momentum_12_1", 1.0))
        results.append({
            "factorId": factor,
            "factorParams": {
                "raw_feature": source_feature,
                "forward_horizon": "next_month_end",
                "orientation": "higher_is_better" if orientation > 0 else "lower_is_better",
            },
            "coverage": float(np.mean(coverage_values)) if coverage_values else 0.0,
            "averageTurnover": 0.0,
            "netLongShortReturn": 0.0,
            "pointInTimeUniverseApplied": True,
            "executionAssumptions": {"periodsPerYear": 12},
            "icSeries": series,
        })

    benchmark_class = load_factor_benchmark()
    benchmark = benchmark_class().run(
        results,
        train_fraction=0.6,
        false_discovery_rate=0.1,
        minimum_oos_observations=24,
        minimum_abs_oos_ic=0.02,
        minimum_coverage=0.5,
        holding_period=1,
    )
    # The borrowed engine's default p-value assumes independent monthly ICs.
    # Use a three-lag Newey-West estimate for the research gate, then BH-correct all factors.
    robust_statistics = {}
    robust_p_values = []
    for result in results:
        series = sorted(result["icSeries"], key=lambda item: item["time"])
        values = [float(item["value"]) for item in series]
        split = max(1, int(len(values) * 0.6))
        if len(values) >= 26:
            split = min(split, len(values) - 24)
        train_mean = sum(values[:split]) / split if split else 0.0
        test_values = values[split:]
        test_mean = sum(test_values) / len(test_values) if test_values else 0.0
        p_value = newey_west_p_value(test_values, lags=3)
        robust_p_values.append(p_value)
        robust_statistics[result["factorId"]] = {
            "newey_west_oos_p_value": p_value,
            "newey_west_lags": 3,
            "newey_west_same_sign": train_mean * test_mean > 0,
        }
    robust_q_values = benchmark_class._benjamini_hochberg(robust_p_values)
    for result, q_value in zip(results, robust_q_values):
        robust_statistics[result["factorId"]]["newey_west_q_value"] = q_value

    raw_rankings = {row["factorId"]: row for row in benchmark["rankings"]}
    for factor, stats in robust_statistics.items():
        row = raw_rankings[factor]
        if (row["testObservationCount"] < 24 or row["coverage"] < 0.5):
            classification = "insufficient"
        elif (stats["newey_west_same_sign"] and abs(row["testRankIc"]) >= 0.02
              and stats["newey_west_q_value"] <= 0.1):
            classification = "alive" if row["testRankIc"] > 0 else "reversed"
        elif (abs(row["trainRankIc"]) >= 0.02
              and (not stats["newey_west_same_sign"]
                   or abs(row["testRankIc"]) < abs(row["trainRankIc"]) * 0.35)):
            classification = "decaying"
        elif stats["newey_west_same_sign"] and abs(row["testRankIc"]) >= 0.02:
            classification = "candidate"
        else:
            classification = "dead"
        stats["newey_west_classification"] = classification

    # Do not use the borrowed engine's composite score: it expects long-short returns.
    ranking = [{**{key: row[key] for key in (
        "factorId", "observationCount", "trainObservationCount", "testObservationCount",
        "rankIc", "trainRankIc", "testRankIc", "testPositiveRate", "oosRetention",
        "pValue", "qValue", "coverage", "sameSign", "classification"
    )}, **robust_statistics[row["factorId"]]} for row in benchmark["rankings"]]
    ranking.sort(key=lambda row: (
        row["newey_west_classification"] != "alive",
        row["newey_west_q_value"],
        -abs(row["testRankIc"]),
    ))
    classification_counts = {
        label: sum(row["newey_west_classification"] == label for row in ranking)
        for label in ("alive", "reversed", "candidate", "decaying", "dead", "insufficient")
    }
    output = {
        "version": "v43-point-in-time-factor-ic-audit",
        "scope": "development_only",
        "signal_start": START.isoformat(),
        "data_end": END.isoformat(),
        "data_last_session": price_audit["last_session"],
        "final_holdout_loaded_or_used": False,
        "universe": "当月历史标普500成分股；SEC披露日严格早于信号日",
        "label": "信号后下一交易日收盘买入，持有至下一个月末收盘；停牌退出价沿用不超过6个交易日的最后可交易复权收盘价",
        "factor_method": "逐月横截面 Spearman Rank IC；60%时间顺序开发、40%时间顺序验证；Benjamini-Hochberg 控制多重检验 FDR=10%",
        "robust_inference": "验证段月度 Rank IC 均值采用 Newey-West Bartlett HAC 方差（固定3阶滞后）估计双侧p值，再对13个因子作 Benjamini-Hochberg 校正；稳健分类仅用此校正结果",
        "factor_benchmark_validation": benchmark["validation"],
        "factor_ic_correlation": benchmark["correlation"],
        "summary": {
            "factor_count": len(ranking),
            "classification_counts": classification_counts,
            "positive_oos_ic_count": sum(row["testRankIc"] > 0 for row in ranking),
            "negative_oos_ic_count": sum(row["testRankIc"] < 0 for row in ranking),
            "fdr_survivors": [row["factorId"] for row in ranking
                              if row["newey_west_classification"] == "alive"],
        },
        "factor_rankings": ranking,
        "monthly_rank_ic": {
            row["factorId"]: row["icSeries"] for row in results
        },
        "monthly_coverage": monthly_coverage,
        "point_in_time_audit": {
            "membership": membership_audit,
            "symbol_cik_bridge": map_audit,
            "sec_companyfacts": sec_audit,
            "filing_cutoff": "filed < signal_date; period end <= signal_date",
        },
        "source_hashes": {
            "quantdinger_factor_benchmark_py": sha256(QD_BENCHMARK),
            "v43_protocol_json": sha256(engine.PROTOCOL_FILE),
            "prices_parquet": sha256(engine.DATA_DIR / "prices.parquet"),
            "membership_intervals_parquet": sha256(engine.DATA_DIR / "membership_intervals.parquet"),
        },
        "sec_companyfacts_snapshot": {
            "file": str(engine.COMPANYFACTS.relative_to(ROOT)),
            "bytes": engine.COMPANYFACTS.stat().st_size,
            "modified_at": date.fromtimestamp(engine.COMPANYFACTS.stat().st_mtime).isoformat(),
        },
        "limitations": [
            "该筛选只用于开发期因子诊断，不构成交易策略或收益验收。",
            "退市回报数据不完整；信号后至月末无可验证成交价的证券会从该月横截面剔除。",
            "因子之间相关，BH校正和Rank IC不能消除所有数据挖掘偏差。",
            "借用引擎的复合评分依赖长短仓收益，本审计不使用该评分，只采用其时序切分、IC统计和BH校正结果。",
            "HAC p值为有限样本正态近似；三个滞后是本次预先固定的月度误差相关长度，仍需作滞后敏感性检查。",
        ],
    }
    OUTPUT.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(OUTPUT), "rankings": ranking,
                      "summary": output["summary"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
