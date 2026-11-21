from __future__ import annotations

import json
import math
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
RESULTS = RESEARCH / "results"
OUTPUT = RESULTS / "ai_quantaXis_trend_momentum_study_20201101_20261030.json"
sys.path.insert(0, str(ROOT / ".research-python313"))
sys.path.insert(0, str(RESEARCH))

import numpy as np
import ai_quantaXis_backtest_v2 as previous
import ai_quantaXis_backtest_v3 as prior
import us_largecap_model as base


START = date(2020, 11, 1)
END = date(2026, 10, 30)
PERIODS = {
    "全区间": (START, END),
    "开发窗一": (START, date(2022, 10, 31)),
    "开发窗二": (date(2022, 11, 1), date(2024, 10, 31)),
    "已看过的留出窗": (date(2024, 11, 1), END),
}
STRATEGIES = ("6个月动量", "12减1个月动量", "双动量", "双动量加200日趋势")


def _long_term_trend(market: dict, decision_indexes: list[int], calendar: list[date]) -> dict:
    trend = {}
    for ticker, rows in market.items():
        if ticker in base.EXCLUDED or ticker in {"SPY", "QQQ"}:
            continue
        closes = np.full(len(calendar), np.nan, dtype=np.float64)
        for row in rows:
            index = base.TRAIN_CALENDAR_INDEX.get(row["date"])
            if index is not None:
                closes[index] = float(row["close"])
        present = np.isfinite(closes) & (closes > 0)
        missing_prefix = np.concatenate(([0], np.cumsum(~present, dtype=np.int64)))
        values = {}
        for index in decision_indexes:
            if index < 199 or not present[index]:
                continue
            if missing_prefix[index + 1] - missing_prefix[index - 199] != 0:
                continue
            values[index] = float(closes[index] / np.mean(closes[index - 199:index + 1]) - 1.0)
        if values:
            trend[ticker] = values
    return trend


def _select(
    name: str,
    index: int,
    momentum: dict[str, np.ndarray],
    trend: dict[str, dict[int, float]],
    liquid: dict[str, np.ndarray],
) -> dict[str, float]:
    candidates = []
    for ticker, values in momentum.items():
        if ticker in base.EXCLUDED or ticker in {"SPY", "QQQ"}:
            continue
        mask = liquid.get(ticker)
        if mask is None or index >= len(mask) or not mask[index] or index >= len(values):
            continue
        six_month, twelve_minus_one = map(float, values[index])
        if not math.isfinite(six_month) or not math.isfinite(twelve_minus_one):
            continue
        trend_value = trend.get(ticker, {}).get(index)
        if name == "6个月动量":
            score = six_month
            eligible = six_month > 0
        elif name == "12减1个月动量":
            score = twelve_minus_one
            eligible = twelve_minus_one > 0
        else:
            if six_month <= 0 or twelve_minus_one <= 0:
                continue
            eligible = True
            if name == "双动量加200日趋势":
                eligible = trend_value is not None and trend_value > 0
            score = 0.5 * six_month + 0.5 * twelve_minus_one
        if eligible:
            candidates.append((ticker, score))
    candidates.sort(key=lambda row: (-row[1], row[0]))
    return {ticker: 0.20 for ticker, _ in candidates[:5]}


def _run_strategy(calendar, daily_returns, holdings_by_day, bps):
    holdings = {}
    balance = 100_000.0
    returns, turnovers = [], []
    missing = 0
    for index, day in enumerate(calendar):
        gross = 0.0
        for ticker, weight in holdings.items():
            value = daily_returns.get(ticker, {}).get(day)
            if value is None:
                missing += 1
                value = 0.0
            gross += weight * value
        target = holdings_by_day.get(day)
        turnover = 0.0
        if target is not None:
            turnover = previous._turnover(holdings, target)
            holdings = target
        end_balance = balance * (1.0 + gross) * (1.0 - turnover * bps / 10_000.0)
        returns.append(end_balance / balance - 1.0)
        turnovers.append(turnover)
        balance = end_balance
    return returns, turnovers, missing


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("本版研究结果已存在，停止以免覆写")
    print("读取嘉信个股日线并构建只用历史数据的趋势信号。", flush=True)
    market, source_counts = base.load_market()
    full_calendar = base.TRAIN_CALENDAR
    calendar = [row["date"] for row in market["SPY"] if START <= row["date"] <= END]
    first_index = base.TRAIN_CALENDAR_INDEX[calendar[0]]
    execution_dates = [day for index, day in enumerate(calendar) if index % previous.REBALANCE_DAYS == 0]
    decision_dates = [full_calendar[base.TRAIN_CALENDAR_INDEX[day] - 1] for day in execution_dates]
    decision_indexes = [base.TRAIN_CALENDAR_INDEX[day] for day in decision_dates]
    trend = _long_term_trend(market, decision_indexes, full_calendar)
    liquid = previous._liquid_masks(market, full_calendar)
    momentum = prior._long_momentum_features(market, full_calendar)

    schedules = {name: {} for name in STRATEGIES}
    position_counts = {name: [] for name in STRATEGIES}
    for execution_day, decision_index in zip(execution_dates, decision_indexes):
        for name in STRATEGIES:
            target = _select(name, decision_index, momentum, trend, liquid)
            schedules[name][execution_day] = target
            position_counts[name].append(len(target))

    selected_symbols = {"SPY", "QQQ"}
    for schedule in schedules.values():
        for target in schedule.values():
            selected_symbols.update(target)
    selected_market = {ticker: market[ticker] for ticker in selected_symbols if ticker in market}
    daily_returns, quarantined = previous._returns_by_symbol(selected_market)

    metrics = {}
    missing_counts = {}
    for name in STRATEGIES:
        metrics[name] = {}
        for bps in (5, 10):
            values, turnovers, missing = _run_strategy(calendar, daily_returns, schedules[name], bps)
            missing_counts[f"{name}_{bps}bp"] = missing
            for period, (start, end) in PERIODS.items():
                indexes = [i for i, day in enumerate(calendar) if start <= day <= end]
                metrics[name].setdefault(period, {})[f"{bps}bp"] = base._stats(
                    [calendar[i] for i in indexes], [values[i] for i in indexes],
                    [turnovers[i] for i in indexes], bps,
                )
    for ticker in ("SPY", "QQQ"):
        values = [daily_returns.get(ticker, {}).get(day, 0.0) for day in calendar]
        turnovers = [1.0] + [0.0] * (len(calendar) - 1)
        metrics[ticker] = {}
        for period, (start, end) in PERIODS.items():
            indexes = [i for i, day in enumerate(calendar) if start <= day <= end]
            metrics[ticker][period] = {"5bp": base._stats(
                [calendar[i] for i in indexes], [values[i] for i in indexes],
                [turnovers[i] for i in indexes], 5,
            )}

    result = {
        "name": "嘉信个股中长期趋势与动量诊断",
        "data_source": "嘉信本地日线缓存",
        "adjustment_mode": base._schwab_adjustment_mode(),
        "period": {"start": calendar[0].isoformat(), "end": calendar[-1].isoformat(), "sessions": len(calendar)},
        "method": "每21个交易日用前一收盘可见的6个月/12减1个月收益排名；股价至少5美元，20日平均成交额至少2000万美元；最多5只，每只不超过20%，双边成本每边5/10基点。200日均线策略仅作预先定义的趋势过滤诊断。",
        "data_quality": {
            "point_in_time_constituents_available": base.PIT_FILE.exists(),
            "current_universe_survivorship_risk": True,
            "dividend_adjustment_mode": base._schwab_adjustment_mode(),
            "source_rows": source_counts,
            "quarantined_extreme_price_jumps": quarantined,
        },
        "mean_positions_per_rebalance": {name: float(np.mean(values)) for name, values in position_counts.items()},
        "missing_held_bar_counts": missing_counts,
        "metrics": metrics,
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已保存：{OUTPUT}", flush=True)
    for name in (*STRATEGIES, "SPY", "QQQ"):
        row = metrics[name]["全区间"]["5bp"]
        print(f"{name}：年化 {row['cagr']:.2%}，回撤 {row['max_drawdown']:.2%}，夏普 {row['sharpe']:.3f}", flush=True)
    return OUTPUT


if __name__ == "__main__":
    try:
        run()
    except (base.ResearchError, OSError, RuntimeError, ValueError) as error:
        print(f"研究中止：{error}", file=sys.stderr)
        raise SystemExit(1)
