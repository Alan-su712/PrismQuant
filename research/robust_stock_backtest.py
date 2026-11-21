from __future__ import annotations

import json
import math
import sys
from datetime import date
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
RESULTS = RESEARCH / "results"
sys.path.insert(0, str(RESEARCH))

import us_largecap_model as base


START = date(2020, 11, 1)
DEV_WINDOWS = ((date(2020, 11, 1), date(2022, 10, 31)),
               (date(2022, 11, 1), date(2024, 10, 31)))
HOLDOUT_START = date(2024, 11, 1)
REBALANCE_DAYS = 21
FIT_EVERY_DAYS = 63
MAX_POSITIONS = base.TOP_K
COSTS = (5, 10)
STRATEGIES = (
    "legacy_hgb",
    "momentum_6m",
    "momentum_12_1",
    "risk_adjusted_12_1",
    "trend_filtered_12_1",
)
NAMES = {
    "legacy_hgb": "现有梯度提升模型",
    "momentum_6m": "六个月动量",
    "momentum_12_1": "十二减一月动量",
    "risk_adjusted_12_1": "风险调整十二减一月动量",
    "trend_filtered_12_1": "趋势过滤十二减一月动量",
}
OUTPUT = RESULTS / "robust_stock_backtest_20201101_20261030_clean_v4.json"
DEVELOPMENT_OUTPUT = RESULTS / "robust_stock_backtest_20201101_20241031_clean_v4_development.json"
PREVIOUS_RESULT = RESULTS / "robust_stock_backtest_20201101_20261030_schwab_clean_v3.json"


def _market_arrays(market: dict, calendar: list[date]) -> tuple[dict, dict, dict]:
    arrays = {}
    returns = {}
    price_jump_audit = {
        "rule": "SPY 交易日历相邻两日价格比值超过 11 倍或低于 1/11 时隔离后一个报价点",
        "adjacent_intervals_checked": 0,
        "quarantined_upward_jumps": 0,
        "symbols_with_upward_jumps": set(),
        "quarantined_downward_jumps": 0,
        "symbols_with_downward_jumps": set(),
    }
    calendar_index = {day: index for index, day in enumerate(calendar)}
    for symbol, rows in market.items():
        raw_closes = np.full(len(calendar), np.nan, dtype=float)
        for row in rows:
            index = calendar_index.get(row["date"])
            if index is not None:
                raw_closes[index] = float(row["close"])
        closes = raw_closes.copy()
        series_returns = {}
        for index in range(1, len(calendar)):
            if (np.isfinite(raw_closes[index]) and np.isfinite(raw_closes[index - 1])
                    and raw_closes[index - 1] > 0):
                ratio = raw_closes[index] / raw_closes[index - 1]
                price_jump_audit["adjacent_intervals_checked"] += 1
                if ratio > 11.0:
                    closes[index] = np.nan
                    price_jump_audit["quarantined_upward_jumps"] += 1
                    price_jump_audit["symbols_with_upward_jumps"].add(symbol)
                elif ratio < 1.0 / 11.0:
                    closes[index] = np.nan
                    price_jump_audit["quarantined_downward_jumps"] += 1
                    price_jump_audit["symbols_with_downward_jumps"].add(symbol)
                else:
                    series_returns[calendar[index]] = float(ratio - 1.0)
        arrays[symbol] = (calendar, closes, calendar_index)
        returns[symbol] = series_returns
    price_jump_audit["symbols_with_upward_jumps"] = len(price_jump_audit["symbols_with_upward_jumps"])
    price_jump_audit["symbols_with_downward_jumps"] = len(price_jump_audit["symbols_with_downward_jumps"])
    price_jump_audit["quarantined_jumps_total"] = (
        price_jump_audit["quarantined_upward_jumps"]
        + price_jump_audit["quarantined_downward_jumps"]
    )
    return arrays, returns, price_jump_audit


def _stock_scores(kind: str, day: date, arrays: dict, spy_uptrend: bool) -> list[tuple[str, float]]:
    candidates = []
    for symbol, (days, closes, by_day) in arrays.items():
        if symbol in {"SPY", "QQQ"} or day not in by_day:
            continue
        index = by_day[day]
        if index < 252:
            continue
        if not np.isfinite(closes[index - 252:index + 1]).all():
            continue
        six_month = closes[index] / closes[index - 126] - 1.0
        twelve_minus_one = closes[index - 21] / closes[index - 252] - 1.0
        if kind == "momentum_6m":
            score = six_month
        elif kind == "momentum_12_1":
            score = twelve_minus_one
        elif kind == "risk_adjusted_12_1":
            daily = closes[index - 63 + 1:index + 1] / closes[index - 63:index] - 1.0
            volatility = float(np.std(daily, ddof=1))
            score = twelve_minus_one / volatility if volatility > 0 else -math.inf
        elif kind == "trend_filtered_12_1":
            if not spy_uptrend or index < 199 or closes[index] <= float(np.mean(closes[index - 199:index + 1])):
                continue
            score = twelve_minus_one
        else:
            raise ValueError("未知的动量候选")
        if math.isfinite(score) and score > 0:
            candidates.append((symbol, score))
    candidates.sort(key=lambda item: item[1], reverse=True)
    chosen = candidates[:MAX_POSITIONS]
    return [(symbol, 1.0 / MAX_POSITIONS) for symbol, _score in chosen]


def _weights(kind: str, day: date, arrays: dict, spy_uptrend: bool,
             model=None, panels: dict | None = None, pit_days=None, snapshots=None) -> dict[str, float]:
    if kind == "legacy_hgb":
        weights, _positions, _ranked = base._weights_for(model, panels, day, pit_days, snapshots)
        return weights
    return dict(_stock_scores(kind, day, arrays, spy_uptrend))


def _simulate(kinds: tuple[str, ...], market: dict, panels: dict, calendar: list[date],
              cutoff: date) -> tuple[dict[str, list[dict]], dict]:
    arrays, daily_returns, price_jump_audit = _market_arrays(market, base.TRAIN_CALENDAR)
    pit_days, snapshots = base._load_pit()
    selected_days = [day for day in calendar if START <= day <= cutoff]
    result = {kind: [] for kind in kinds}
    holdings = {kind: {} for kind in kinds}
    missing_held_bars = {kind: 0 for kind in kinds}
    fitted_model = None
    last_fit = -FIT_EVERY_DAYS
    spy_days, spy_closes, spy_map = arrays["SPY"]

    for position, day in enumerate(selected_days):
        returns_for_day = {}
        for kind in kinds:
            gross = 0.0
            missing = 0
            for symbol, weight in holdings[kind].items():
                row_return = daily_returns.get(symbol, {}).get(day)
                if row_return is None:
                    missing += 1
                    missing_held_bars[kind] += 1
                    row_return = 0.0
                gross += weight * row_return
            turnover = 0.0
            if position % REBALANCE_DAYS == 0:
                if "legacy_hgb" in kinds and (fitted_model is None or position - last_fit >= FIT_EVERY_DAYS):
                    train_x, train_y = base._training_rows(panels, day, pit_days, snapshots)
                    fitted_model = base._fit_model(train_x, train_y)
                    last_fit = position
                spy_index = spy_map.get(day)
                spy_uptrend = bool(
                    spy_index is not None and spy_index >= 199
                    and spy_closes[spy_index] > float(np.mean(spy_closes[spy_index - 199:spy_index + 1]))
                )
                new = _weights(kind, day, arrays, spy_uptrend, fitted_model,
                               panels, pit_days, snapshots)
                turnover = sum(abs(new.get(symbol, 0.0) - holdings[kind].get(symbol, 0.0))
                               for symbol in set(new) | set(holdings[kind]))
                holdings[kind] = new
            returns_for_day[kind] = (gross, turnover, missing)
        for kind, (gross, turnover, missing) in returns_for_day.items():
            result[kind].append({
                "date": day,
                "gross": gross,
                "turnover": turnover,
                "missing_held_bars": missing,
                "net_5": (1.0 + gross) * (1.0 - turnover * 5 / 10000.0) - 1.0,
                "net_10": (1.0 + gross) * (1.0 - turnover * 10 / 10000.0) - 1.0,
            })
    for kind in kinds:
        if result[kind]:
            result[kind][-1]["total_missing_held_bars"] = missing_held_bars[kind]
    return result, price_jump_audit


def _stats(rows: list[dict], start: date, end: date) -> dict:
    selected = [row for row in rows if start <= row["date"] <= end]
    if not selected:
        return {"metrics": {}, "stress_metrics": {}}
    days = [row["date"] for row in selected]
    turnovers = [row["turnover"] for row in selected]
    return {
        "metrics": base._stats(days, [row["net_5"] for row in selected], turnovers, 5),
        "stress_metrics": base._stats(days, [row["net_10"] for row in selected], turnovers, 10),
        "gross_metrics": base._stats(days, [row["gross"] for row in selected], [0.0] * len(selected), 0),
        "missing_held_bars": sum(row.get("missing_held_bars", 0) for row in selected),
    }


def _benchmark(market: dict, symbol: str, calendar: list[date], start: date, end: date,
               charge_entry: bool = True) -> dict:
    symbol_rows = market[symbol]
    rows_by_day = {row["date"]: row["close"] for row in symbol_rows}
    dates = [day for day in calendar if start <= day <= end and day in rows_by_day]
    gross_values = []
    for day in dates:
        previous_rows = [row for row in symbol_rows if row["date"] < day]
        previous = previous_rows[-1]["close"] if previous_rows else None
        current = rows_by_day[day]
        gross_values.append(current / previous - 1.0 if previous and previous > 0 else 0.0)
    values = list(gross_values)
    stress = list(gross_values)
    if values and charge_entry:
        values[0] = (1.0 + values[0]) * (1.0 - 5 / 10000.0) - 1.0
        stress[0] = (1.0 + stress[0]) * (1.0 - 10 / 10000.0) - 1.0
    return {
        "metrics": base._stats(dates, values, [0.0] * len(values), 5),
        "stress_metrics": base._stats(dates, stress, [0.0] * len(stress), 10),
    }


def _development_selection(dev_results: dict, qqq: dict) -> tuple[str, dict]:
    scored = []
    for kind in STRATEGIES:
        excess = []
        sharpes = []
        for window in ("window_1", "window_2"):
            metrics = dev_results[kind][window]["metrics"]
            qqq_metrics = qqq[window]["metrics"]
            cagr = metrics.get("cagr")
            qqq_cagr = qqq_metrics.get("cagr")
            if cagr is None or qqq_cagr is None:
                excess.append(-math.inf)
                sharpes.append(-math.inf)
            else:
                excess.append(cagr - qqq_cagr)
                sharpes.append(metrics.get("sharpe") or -math.inf)
        scored.append((min(excess), sum(sharpes) / len(sharpes), kind, excess))
    scored.sort(reverse=True)
    best = scored[0]
    return best[2], {
        "rule": "先最大化两个开发窗口中相对 QQQ 年化收益差的较小值；并列时比较平均夏普。候选参数固定，不用最终留出区间选型。",
        "selected_by_development": best[2],
        "development_excess_vs_qqq": {"window_1": best[3][0], "window_2": best[3][1]},
        "beat_qqq_in_both_development_windows": all(value > 0 for value in best[3]),
        "ranking": [
            {"strategy": item[2], "min_excess_cagr_vs_qqq": item[0],
             "average_sharpe": item[1], "window_excess": item[3]}
            for item in scored
        ],
    }


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("本版本回测结果已存在；为保持最终留出区间只评估一次，已停止")
    market, source_counts = base.load_market()
    calendar = sorted(row["date"] for row in market["SPY"] if row["date"] >= START)
    panels = base._make_panels(market)
    last_day = calendar[-1]
    dev_end = DEV_WINDOWS[-1][1]
    dev_runs, _dev_price_jump_audit = _simulate(STRATEGIES, market, panels, calendar, dev_end)
    dev_results = {
        kind: {
            "name": NAMES[kind],
            "window_1": _stats(dev_runs[kind], *DEV_WINDOWS[0]),
            "window_2": _stats(dev_runs[kind], *DEV_WINDOWS[1]),
        }
        for kind in STRATEGIES
    }
    benchmark_dev = {
        symbol: {
            f"window_{index + 1}": _benchmark(
                market, symbol, calendar, *window, charge_entry=index == 0
            )
            for index, window in enumerate(DEV_WINDOWS)
        }
        for symbol in ("SPY", "QQQ")
    }
    selected, selection = _development_selection(
        dev_results,
        {f"window_{index + 1}": benchmark_dev["QQQ"][f"window_{index + 1}"]
         for index in range(len(DEV_WINDOWS))},
    )

    final_kinds = tuple(dict.fromkeys((selected, "legacy_hgb")))
    final_runs, _final_price_jump_audit = _simulate(final_kinds, market, panels, calendar, last_day)
    full_period = {
        kind: {"name": NAMES[kind], **_stats(final_runs[kind], START, last_day)}
        for kind in final_kinds
    }
    holdout = {
        kind: {"name": NAMES[kind], **_stats(final_runs[kind], HOLDOUT_START, last_day)}
        for kind in final_kinds
    }
    full_benchmarks = {
        symbol: _benchmark(market, symbol, calendar, START, last_day)
        for symbol in ("SPY", "QQQ", "NVDA")
    }
    holdout_benchmarks = {
        symbol: _benchmark(market, symbol, calendar, HOLDOUT_START, last_day,
                           charge_entry=False)
        for symbol in ("SPY", "QQQ", "NVDA")
    }
    option_root = ROOT / "data_clean" / "pre2025" / "schwab" / "options"
    options = sorted(path for path in option_root.rglob("*.json") if path.name != "latest_options.json")
    source_period_counts = {"嘉信官方行情": 0, "本地 Lean 日线": 0}
    for symbol in panels:
        for row in market[symbol]:
            if START <= row["date"] <= last_day:
                source_period_counts[row["source"]] = source_period_counts.get(row["source"], 0) + 1
    result = {
        "model_version": base.MODEL_VERSION,
        "created_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(timespec="seconds"),
        "requested_period": {"start": START.isoformat(), "end": last_day.isoformat()},
        "effective_period": {"start": calendar[0].isoformat(), "end": last_day.isoformat(), "sessions": len(calendar)},
        "scope": {
            "market_data_symbols": sorted(market),
            "model_stock_count": len(panels),
            "model_stocks": sorted(panels),
            "all_us_stocks_included": False,
            "point_in_time_universe_available": False,
            "delisted_returns_available": False,
            "daily_rows_in_model_universe": source_period_counts,
            "source_counts_all_loaded_history": source_counts,
            "options_included": False,
            "options_snapshot_file_count": len(options),
            "options_snapshot_dates": sorted({path.stem[:8] for path in options}),
            "options_note": "只有 2026 年 11 月 1 日附近的期权链快照，没有 2020 年以来的历史报价，不能计算历史期权收益。",
            "return_basis": "嘉信日线抽样重叠数据指向拆股复权，但未逐代码验证；超过 11 倍或低于 1/11 的单日价格跳变已隔离；不含股息总回报。",
        },
        "protocol": {
            "rebalance_sessions": REBALANCE_DAYS,
            "long_only": True,
            "max_gross_exposure": 1.0,
            "cost_bps_each_way": list(COSTS),
            "development_windows": [{"start": a.isoformat(), "end": b.isoformat()} for a, b in DEV_WINDOWS],
            "frozen_holdout_start": HOLDOUT_START.isoformat(),
            "candidate_set": [{"strategy": key, "name": NAMES[key]} for key in STRATEGIES],
        },
        "selection": selection,
        "development": dev_results,
        "development_benchmarks": benchmark_dev,
        "selected_strategy": selected,
        "full_period": {"strategies": full_period, "benchmarks": full_benchmarks},
        "final_holdout": {"strategies": holdout, "benchmarks": holdout_benchmarks},
        "notes": [
            "候选策略只在 2020 年 11 月至 2024 年 10 月的两个开发窗口中选择；最近两年仅对选中策略、原模型和预先指定的基准评估。",
            "本结果不使用期权历史收益、历史成分股名单、退市回报、财报或新闻数据。",
            "NVDA 是买入持有参照，不参与模型挑选；它不能代表事先可知的全市场最优股票。",
            "回测是探索性研究，不保证未来收益；模型策略未通过冻结留出测试前不会替换现有模拟信号。",
        ],
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"回测结果：{OUTPUT}")
    print(f"样本股票数：{len(panels)}；日期：{calendar[0]} 至 {last_day}；期权纳入：否")
    print(f"开发期选择：{NAMES[selected]}；开发期两窗均跑赢 QQQ：{selection['beat_qqq_in_both_development_windows']}")
    for label, data in (("全区间", result["full_period"]), ("冻结留出", result["final_holdout"])):
        print(label)
        for kind, item in data["strategies"].items():
            metrics = item.get("metrics") or {}
            print(f"  {item['name']}: 年化 {metrics.get('cagr')}, 回撤 {metrics.get('max_drawdown')}, 倍数 {metrics.get('multiple')}")
        for symbol, item in data["benchmarks"].items():
            metrics = item.get("metrics") or {}
            print(f"  {symbol} 买入持有: 年化 {metrics.get('cagr')}, 回撤 {metrics.get('max_drawdown')}, 倍数 {metrics.get('multiple')}")
    return OUTPUT


def run_development() -> Path:
    if DEVELOPMENT_OUTPUT.exists():
        raise RuntimeError("本版本开发期结果已存在，已停止以避免覆盖")
    market, _ = base.load_market()
    dev_end = DEV_WINDOWS[-1][1]
    market = {
        symbol: [row for row in rows if row["date"] <= dev_end]
        for symbol, rows in market.items()
    }
    base.TRAIN_CALENDAR = [row["date"] for row in market["SPY"]]
    base.TRAIN_CALENDAR_INDEX = {
        day: index for index, day in enumerate(base.TRAIN_CALENDAR)
    }
    calendar = [day for day in base.TRAIN_CALENDAR if day >= START]
    panels = base._make_panels(market)
    runs, price_jump_audit = _simulate(("legacy_hgb",), market, panels, calendar, dev_end)
    corrected = runs["legacy_hgb"]
    after = {
        f"window_{index + 1}": _stats(corrected, *window)
        for index, window in enumerate(DEV_WINDOWS)
    }
    benchmarks = {
        symbol: {
            f"window_{index + 1}": _benchmark(
                market, symbol, calendar, *window, charge_entry=index == 0
            )
            for index, window in enumerate(DEV_WINDOWS)
        }
        for symbol in ("SPY", "QQQ")
    }
    previous = json.loads(PREVIOUS_RESULT.read_text(encoding="utf-8"))
    before = previous["development"]["legacy_hgb"]
    previous_benchmarks = previous["development_benchmarks"]
    interval_count = price_jump_audit["adjacent_intervals_checked"]
    pre_fix_return_samples = interval_count - price_jump_audit["quarantined_upward_jumps"]
    post_fix_return_samples = (
        pre_fix_return_samples - price_jump_audit["quarantined_downward_jumps"]
    )
    row_count = sum(len(rows) for rows in market.values())
    result = {
        "model_version": base.MODEL_VERSION,
        "created_at": __import__("datetime").datetime.now(
            __import__("datetime").timezone.utc
        ).isoformat(timespec="seconds"),
        "period": {
            "warmup_start": base.TRAIN_CALENDAR[0].isoformat(),
            "development_start": START.isoformat(),
            "development_end": calendar[-1].isoformat(),
            "windows": [
                {"start": start.isoformat(), "end": end.isoformat()}
                for start, end in DEV_WINDOWS
            ],
            "final_holdout_evaluated": False,
        },
        "repair": {
            "change": "将超过 11 倍上跳与低于 1/11 下跳统一从日收益、特征和动量窗口隔离",
            "cost_assumptions_unchanged_bps_each_way": list(COSTS),
            "warmup_and_development_return_samples_before_fix": pre_fix_return_samples,
            "warmup_and_development_return_samples_after_fix": post_fix_return_samples,
            "daily_return_samples_removed": pre_fix_return_samples - post_fix_return_samples,
            "price_rows_loaded_through_development_end": row_count,
            "quarantined_jump_audit": price_jump_audit,
            "model_sample_counts_after_fix": {
                "symbols": len(panels),
                "feature_rows": sum(len(panel["features"]) for panel in panels.values()),
                "training_rows": sum(len(panel["training_days"]) for panel in panels.values()),
            },
        },
        "comparison": {
            "before_fix": {
                "legacy_hgb": before,
                "benchmarks": {
                    symbol: previous_benchmarks[symbol]
                    for symbol in ("SPY", "QQQ")
                },
                "source_result_created_at": previous.get("created_at"),
                "source_price_jump_rule": previous["scope"]["data_quality_review"]["price_jump_rule"],
            },
            "after_fix": {"legacy_hgb": after, "benchmarks": benchmarks},
        },
        "limitations": [
            "本次只验证清洗修正对旧基线的影响，不调参、不读取或评估最终留出期。",
            "当前股票池仍是嘉信当前挂牌代码；历史退市股票与退市回报不完整。",
            "行情为拆股调整价格，不含股息再投资；异常跳变隔离不等于逐项公司行动核验。",
            "旧基线最多持有 5 只股票、单股上限 20%，不满足目标分散持仓约束。",
        ],
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    DEVELOPMENT_OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"开发期结果：{DEVELOPMENT_OUTPUT}")
    print(f"价格收益样本：修正前 {pre_fix_return_samples}，修正后 {post_fix_return_samples}")
    for index in range(2):
        window = f"window_{index + 1}"
        print(
            f"窗口{index + 1}：修正前年化 {before[window]['metrics']['cagr']:.4%}；"
            f"修正后年化 {after[window]['metrics']['cagr']:.4%}；"
            f"SPY {benchmarks['SPY'][window]['metrics']['cagr']:.4%}；"
            f"QQQ {benchmarks['QQQ'][window]['metrics']['cagr']:.4%}"
        )
    return DEVELOPMENT_OUTPUT


if __name__ == "__main__":
    run()
