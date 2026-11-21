"""点时自由现金流因子消融研究；不使用既有留出期作为验收。"""

from __future__ import annotations

import json
import math
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[3]
V43_DIR = ROOT / "research" / "experiments" / "v43_pit_sp500_fundamental_momentum"
sys.path.insert(0, str(V43_DIR))
import run_backtest as base

EXPERIMENT = Path(__file__).resolve().parent
OUTPUT = EXPERIMENT / "result.json"
DATA_END = date(2024, 12, 31)
DEV_START = date(2011, 1, 1)
DEV_END = date(2020, 12, 31)
OLD_HOLDOUT_START = date(2021, 1, 1)
OLD_HOLDOUT_END = date(2024, 12, 31)
POSITIONS = 50
WEIGHT_CAP = 0.0199
MIN_HISTORY = 240
MAX_GAP = 6
MAX_IC_MONTHS = 36
MIN_IC_MONTHS = 24
FEES_BPS = (5, 10)


def memberships(signal_days: list[date]) -> tuple[dict, dict]:
    connection = base.duckdb.connect()
    frame = connection.execute(
        """
        SELECT upper(replace(replace(ticker, '.', '-'), '/', '-')) AS ticker,
               CAST(start AS DATE) AS start, CAST("end" AS DATE) AS "end"
        FROM read_parquet(?)
        """,
        [str(base.DATA_DIR / "membership_intervals.parquet")],
    ).df()
    connection.close()
    frame["ticker"] = frame["ticker"].map(base.normalize_symbol)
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


def percentile(values: dict[str, float]) -> dict[str, float]:
    return base.rank(pd.Series(values, dtype=float)).to_dict() if values else {}


def correlation(left: list[float], right: list[float]) -> float | None:
    if len(left) < 20 or len(left) != len(right):
        return None
    value = float(np.corrcoef(left, right)[0, 1])
    return value if math.isfinite(value) else None


def dynamic_weights(history: list[dict]) -> tuple[float, float, dict]:
    recent = history[-MAX_IC_MONTHS:]
    if len(recent) < MIN_IC_MONTHS:
        return 0.5, 0.5, {"ic_months": len(recent), "mean_fcf_ic": None,
                           "mean_momentum_ic": None}
    fcf_mean = float(np.mean([row["fcf_ic"] for row in recent]))
    momentum_mean = float(np.mean([row["momentum_ic"] for row in recent]))
    positive = [max(0.0, fcf_mean), max(0.0, momentum_mean)]
    total = sum(positive)
    normalized = [0.5, 0.5] if total <= 0 else [value / total for value in positive]
    weights = [0.25 + 0.5 * value for value in normalized]
    return weights[0], weights[1], {
        "ic_months": len(recent),
        "mean_fcf_ic": fcf_mean,
        "mean_momentum_ic": momentum_mean,
    }


def main() -> None:
    calendar, price_panel, benchmark_prices, _no_trade, price_audit = base.load_prices(DATA_END)
    signal_days = base.month_end_sessions(calendar, DATA_END)
    membership, membership_audit = memberships(signal_days)
    cik_map, map_audit = base.load_cik_map(signal_days)
    sec_metrics, sec_audit = base.load_sec_metrics(cik_map, signal_days)

    day_index = {day: index for index, day in enumerate(calendar)}
    month_ends = []
    for index, day in enumerate(calendar):
        if index + 1 == len(calendar) or calendar[index + 1].month != day.month:
            month_ends.append((day.year, day.month, index))
    month_end_index = {(year, month): index for year, month, index in month_ends}
    month_end_positions = [index for _year, _month, index in month_ends]
    month_end_slots = {index: slot for slot, index in enumerate(month_end_positions)}
    observed = price_panel.to_numpy(dtype=np.float64, copy=False)
    symbols = list(price_panel.columns)
    symbol_index = {symbol: index for index, symbol in enumerate(symbols)}

    feature_panels: dict[date, dict[str, dict[str, float]]] = {}
    forward_labels: dict[date, dict[str, float]] = {}
    label_end: dict[date, date] = {}
    coverage = []

    for day in signal_days:
        index = day_index[day]
        month_end = month_end_index[(day.year, day.month)]
        slot = month_end_slots[month_end]
        if slot + 1 >= len(month_end_positions):
            continue
        entry_index = index + 1
        exit_index = month_end_positions[slot + 1]
        if entry_index >= exit_index:
            continue

        momentum_raw = {}
        fcf_raw = {}
        fcf_margin_raw = {}
        forward_raw = {}
        for symbol in membership.get(day, set()):
            column = symbol_index.get(symbol)
            if column is None:
                continue
            history = observed[index - 252:index + 1, column]
            if (len(history) != 253 or np.isfinite(history).sum() < MIN_HISTORY
                    or not np.isfinite(history[-22]) or not np.isfinite(history[0])
                    or history[0] <= 0
                    or np.diff(np.flatnonzero(np.isfinite(history))).max(initial=0) > MAX_GAP):
                continue
            entry = observed[entry_index, column]
            if not np.isfinite(entry) or entry <= 0:
                continue
            momentum = float(history[-22] / history[0] - 1.0)
            if not math.isfinite(momentum):
                continue
            momentum_raw[symbol] = momentum

            cik = cik_map.get((day, symbol))
            metrics = sec_metrics.get((day, cik)) if cik else None
            fcf = metrics.get("free_cash_flow_asset") if metrics else None
            if fcf is not None and math.isfinite(float(fcf)):
                fcf_raw[symbol] = float(fcf)
            fcf_margin = metrics.get("fcf_margin") if metrics else None
            if fcf_margin is not None and math.isfinite(float(fcf_margin)):
                fcf_margin_raw[symbol] = float(fcf_margin)

            exit_values = observed[entry_index:exit_index + 1, column]
            valid_exit = np.flatnonzero(np.isfinite(exit_values))
            if not len(valid_exit):
                continue
            last_exit = entry_index + int(valid_exit[-1])
            if exit_index - last_exit > MAX_GAP:
                continue
            exit_price = float(observed[last_exit, column])
            if exit_price > 0:
                forward_raw[symbol] = exit_price / float(entry) - 1.0

        fcf_rank = percentile(fcf_raw)
        fcf_margin_rank = percentile(fcf_margin_raw)
        momentum_rank = percentile({symbol: momentum_raw[symbol] for symbol in fcf_rank
                                    if symbol in momentum_raw})
        common = set(fcf_rank).intersection(momentum_rank)
        feature_panels[day] = {
            symbol: {
                "fcf": fcf_rank[symbol],
                "fcf_margin": fcf_margin_rank.get(symbol),
                "momentum": momentum_rank[symbol],
            }
            for symbol in common
        }
        forward_labels[day] = percentile(forward_raw)
        label_end[day] = calendar[exit_index]
        coverage.append({
            "date": day.isoformat(),
            "pit_members": len(membership.get(day, set())),
            "momentum_eligible": len(momentum_raw),
            "fcf_eligible": len(fcf_raw),
            "model_eligible": len(common),
            "forward_labeled": len(forward_raw),
        })

    matured_ic_history = []
    targets = {}
    fcf_only_targets = {}
    cashflow_pair_targets = {}
    weight_history = []
    for day in signal_days:
        if day not in feature_panels:
            continue
        panel = feature_panels[day]
        fcf_only_targets[day] = sorted(panel, key=lambda symbol: (-panel[symbol]["fcf"], symbol))[:POSITIONS]
        pair_scores = {
            symbol: 0.5 * values["fcf"] + 0.5 * values["fcf_margin"]
            for symbol, values in panel.items()
            if values["fcf_margin"] is not None
        }
        if len(pair_scores) >= POSITIONS:
            cashflow_pair_targets[day] = sorted(
                pair_scores, key=lambda symbol: (-pair_scores[symbol], symbol)
            )[:POSITIONS]
        for prior_day, panel in feature_panels.items():
            if prior_day >= day or label_end.get(prior_day, date.max) > day:
                continue
            if any(record["date"] == prior_day for record in matured_ic_history):
                continue
            labels = forward_labels.get(prior_day, {})
            common = sorted(set(panel).intersection(labels))
            fcf_ic = correlation([panel[name]["fcf"] for name in common],
                                 [labels[name] for name in common])
            momentum_ic = correlation([panel[name]["momentum"] for name in common],
                                      [labels[name] for name in common])
            if fcf_ic is not None and momentum_ic is not None:
                matured_ic_history.append({"date": prior_day, "fcf_ic": fcf_ic,
                                           "momentum_ic": momentum_ic})
        matured_ic_history.sort(key=lambda row: row["date"])
        w_fcf, w_momentum, diagnostic = dynamic_weights(matured_ic_history)
        scores = {
            symbol: w_fcf * values["fcf"] + w_momentum * values["momentum"]
            for symbol, values in feature_panels[day].items()
        }
        if len(scores) >= POSITIONS:
            targets[day] = sorted(scores, key=lambda symbol: (-scores[symbol], symbol))[:POSITIONS]
        weight_history.append({
            "date": day.isoformat(),
            "fcf_weight": w_fcf,
            "momentum_weight": w_momentum,
            **diagnostic,
            "selected_count": len(targets.get(day, [])),
        })

    benchmarks = base.benchmark_nav(benchmark_prices)
    periods = {
        "development_2011_2020": (DEV_START, DEV_END),
        "development_fold_2011_2014": (date(2011, 1, 1), date(2014, 12, 31)),
        "development_fold_2015_2018": (date(2015, 1, 1), date(2018, 12, 31)),
        "development_fold_2019_2020": (date(2019, 1, 1), date(2020, 12, 31)),
        "previously_exposed_2021_2024": (OLD_HOLDOUT_START, OLD_HOLDOUT_END),
    }
    strategy_results = {}
    ablation_results = {}
    simulation_audits = {}
    for fee in FEES_BPS:
        nav, audit = base.simulate(calendar, price_panel, targets, fee)
        simulation_audits[f"{fee}bp"] = audit
        invested = date.fromisoformat(audit["first_invested_session"])
        strategy_results[f"{fee}bp"] = {}
        for name, (start, end) in periods.items():
            strategy_results[f"{fee}bp"][name] = {
                "strategy": base.performance(nav, start, end, invested),
                "aligned_vs_SPY": base.aligned_performance(nav, benchmarks["SPY"], start, end, invested),
                "aligned_vs_QQQ": base.aligned_performance(nav, benchmarks["QQQ"], start, end, invested),
            }
        ablation_results[f"{fee}bp"] = {}
        for model_name, model_targets in (
            ("fcf_asset_only", fcf_only_targets),
            ("fcf_asset_plus_fcf_margin_50_50", cashflow_pair_targets),
        ):
            model_nav, _model_audit = base.simulate(calendar, price_panel, model_targets, fee)
            ablation_results[f"{fee}bp"][model_name] = {}
            for period_name, (start, end) in periods.items():
                ablation_results[f"{fee}bp"][model_name][period_name] = {
                    "strategy": base.performance(model_nav, start, end, invested),
                    "aligned_vs_SPY": base.aligned_performance(model_nav, benchmarks["SPY"], start, end, invested),
                    "aligned_vs_QQQ": base.aligned_performance(model_nav, benchmarks["QQQ"], start, end, invested),
                }

    test = strategy_results["5bp"]["previously_exposed_2021_2024"]
    cagr = test["strategy"]["cagr"]
    spy_cagr = test["aligned_vs_SPY"]["benchmark"]["cagr"]
    qqq_cagr = test["aligned_vs_QQQ"]["benchmark"]["cagr"]
    result = {
        "version": "v45-cashflow-factor-ablation",
        "status": "exploratory_candidate_not_live",
        "source_strategy": "V43 PIT price/membership/SEC point-in-time pipeline plus QuantDinger IC methodology",
        "model": {
            "universe": "当月历史标普500成分普通股",
            "factors": ["SEC点时自由现金流/资产横截面百分位", "12减1月复权动量横截面百分位"],
            "dynamic_rule": "使用最近36个已成熟月度Rank IC；至少24个月后按正IC归一化，并向50/50等权收缩50%；不足24个月时50/50",
            "rebalance": "每月末收盘计算，下一交易日收盘调仓",
            "positions": POSITIONS,
            "max_position_weight": WEIGHT_CAP,
            "long_only": True,
            "leverage": False,
            "cost_bps_per_side": list(FEES_BPS),
        },
        "ablation_models": {
            "fcf_asset_only": "自由现金流/资产单因子诊断；非最终候选",
            "fcf_asset_plus_fcf_margin_50_50": "自由现金流/资产与自由现金流率等权；非最终候选",
        },
        "data": {
            **price_audit,
            "point_in_time_membership": membership_audit,
            "cik_bridge": map_audit,
            "sec_companyfacts": sec_audit,
            "source_hashes": {
                name: base.digest(base.DATA_DIR / name) for name in (
                    "prices.parquet", "membership_intervals.parquet", "no_trade_days.csv",
                    "exit_gaps.csv", "recycled_tickers.csv",
                )
            },
        },
        "coverage": coverage,
        "dynamic_weight_history": weight_history,
        "simulation_audit": simulation_audits,
        "results": strategy_results,
        "ablation_results": ablation_results,
        "acceptance": {
            "evidence_grade": "related strategy results on this period were already reviewed; diagnostic only",
            "fresh_holdout": False,
            "net_cagr_gt_50_percent_at_5bp": bool(cagr is not None and cagr > 0.5),
            "beats_spy_at_5bp": bool(cagr is not None and spy_cagr is not None and cagr > spy_cagr),
            "beats_qqq_at_5bp": bool(cagr is not None and qqq_cagr is not None and cagr > qqq_cagr),
            "passed": False,
        },
        "limitations": [
            "SEC standardized point-in-time fundamental factors are sparse before 2010; this candidate begins when the feature is available.",
            "Historical prices come from the local archived dataset; PIT membership metadata has a CRSP cross-check, but not complete delisted returns.",
            "2021-2024 is explicitly marked previously exposed and cannot be used as an independent acceptance holdout.",
            "No live orders are sent; all figures are historical simulation only.",
        ],
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "output": str(OUTPUT),
        "data_last_session": price_audit["last_session"],
        "signal_months": len(targets),
        "dev_5bp": strategy_results["5bp"]["development_2011_2020"],
        "old_holdout_5bp": test,
        "old_holdout_10bp": strategy_results["10bp"]["previously_exposed_2021_2024"],
        "ablation_5bp": {
            name: result["development_2011_2020"]
            for name, result in ablation_results["5bp"].items()
        },
        "acceptance": result["acceptance"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
