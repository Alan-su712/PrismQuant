from __future__ import annotations

import csv
import json
import math
import sys
from datetime import date
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
DATA = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks"
RESULTS = RESEARCH / "results"
SOURCE = RESULTS / "ai_quantaXis_backtest_20201101_20261030_v4_deepseek.json"
OUTPUT = RESULTS / "ai_quantaXis_regime_gate_study_20201101_20261030_v1.json"
START = date(2020, 11, 1)
HOLDOUT_START = date(2024, 11, 1)
DEVELOPMENT_WINDOWS = (
    (START, date(2022, 10, 31)),
    (date(2022, 11, 1), date(2024, 10, 31)),
)
END = date(2026, 10, 30)
GATES = ("无过滤", "SPY收盘高于200日均线", "大盘与个股均高于200日均线")
MAX_LOOKBACK = 200
COST_BPS = (5, 10)


def _load_rows(tickers: set[str], cache_keys: dict[str, str]) -> dict[str, list[tuple[date, float]]]:
    result = {}
    for ticker in tickers:
        key = cache_keys.get(ticker, ticker).lower()
        path = DATA / "daily" / f"{key}.csv"
        if not path.exists():
            continue
        rows = []
        with path.open("r", newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                try:
                    day = date.fromisoformat(row.get("date") or row.get("time", "")[:10])
                    close = float(row["close"])
                except (KeyError, TypeError, ValueError):
                    continue
                if close > 0:
                    rows.append((day, close))
        rows.sort()
        result[ticker] = rows
    return result


def _daily_returns(rows: list[tuple[date, float]]) -> dict[date, float]:
    result = {}
    for (_previous_day, previous_close), (current_day, current_close) in zip(rows, rows[1:]):
        if previous_close <= 0:
            continue
        ratio = current_close / previous_close
        if ratio <= 11.0:
            result[current_day] = ratio - 1.0
    return result


def _sma_gate(rows: list[tuple[date, float]]) -> dict[date, bool]:
    result = {}
    closes = []
    for day, close in rows:
        closes.append(close)
        if len(closes) >= MAX_LOOKBACK:
            result[day] = close > float(np.mean(closes[-MAX_LOOKBACK:]))
    return result


def _metrics(days: list[date], values: list[float], turnover: list[float], bps: int) -> dict:
    array = np.asarray(values, dtype=float)
    equity = np.cumprod(1.0 + array)
    peaks = np.maximum.accumulate(np.maximum(1.0, equity))
    years = (days[-1] - days[0]).days / 365.25
    deviation = float(np.std(array, ddof=1)) if len(array) > 1 else 0.0
    return {
        "start": days[0].isoformat(),
        "end": days[-1].isoformat(),
        "cagr": None if years <= 0 or equity[-1] <= 0 else float(equity[-1] ** (1.0 / years) - 1.0),
        "max_drawdown": float(np.min(equity / peaks - 1.0)),
        "sharpe": None if deviation <= 0 else float(np.mean(array) / deviation * math.sqrt(252)),
        "multiple": float(equity[-1]),
        "turnover_annualized": float(sum(turnover) / years) if years > 0 else 0.0,
        "estimated_cost": float(sum(turnover) * bps / 10000.0),
    }


def _simulate(days: list[date], rebalances: dict, returns: dict, spy_gate: dict,
              ticker_gates: dict, gate_name: str, bps: int) -> tuple[list[float], list[float]]:
    holdings: dict[str, float] = {}
    daily, turnovers = [], []
    balance = 1.0
    previous_balance = 1.0
    for day in days:
        gross = sum(weight * returns.get(ticker, {}).get(day, 0.0)
                    for ticker, weight in holdings.items())
        turnover = 0.0
        rebalance = rebalances.get(day)
        if rebalance is not None:
            decision_day = date.fromisoformat(rebalance["decision_date"])
            market_ok = spy_gate.get(decision_day, False)
            proposed = {row["ticker"]: float(row["weight"])
                        for row in rebalance["composite_positions"]}
            if gate_name == GATES[1] and not market_ok:
                proposed = {}
            elif gate_name == GATES[2]:
                proposed = {
                    ticker: weight for ticker, weight in proposed.items()
                    if market_ok and ticker_gates.get(ticker, {}).get(decision_day, False)
                }
            turnover = sum(abs(proposed.get(ticker, 0.0) - holdings.get(ticker, 0.0))
                           for ticker in set(proposed) | set(holdings))
            holdings = proposed
        balance = balance * (1.0 + gross) * (1.0 - turnover * bps / 10000.0)
        daily.append(balance / previous_balance - 1.0)
        previous_balance = balance
        turnovers.append(turnover)
    return daily, turnovers


def run() -> Path:
    if not SOURCE.exists():
        raise FileNotFoundError("缺少流动性约束 DeepSeek 回测结果")
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    rebalances = {
        date.fromisoformat(row["execution_date"]): row for row in source["rebalances"]
    }
    tickers = {"SPY", "QQQ"}
    for row in rebalances.values():
        tickers.update(item["ticker"] for item in row["composite_positions"])
    cache_keys = {}
    with (DATA / "current_stock_universe.csv").open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            cache_keys[str(row.get("symbol") or "").upper()] = str(row.get("cache_key") or "")
    prices = _load_rows(tickers, cache_keys)
    spy_rows = prices.get("SPY", [])
    spy_gate = _sma_gate(spy_rows)
    ticker_gates = {ticker: _sma_gate(rows) for ticker, rows in prices.items()}
    returns = {ticker: _daily_returns(rows) for ticker, rows in prices.items()}
    days = [day for day, _close in spy_rows if START <= day <= END]
    if not days or "SPY" not in returns or "QQQ" not in returns:
        raise RuntimeError("缺少完整 SPY/QQQ 日线")

    result = {
        "name": "AI QuantAxis 200日趋势风险门控诊断",
        "source_version": source["model_version"],
        "rules": {
            "signal_time": "使用调仓前一交易日收盘及之前数据；SPY/个股收盘价高于截至当日200日均线时允许持仓",
            "gate_variants": list(GATES),
            "max_positions": 5,
            "max_position_weight": 0.2,
            "cost_bps_each_way": list(COST_BPS),
            "limitations": "复用已生成的V4复合模型持仓，只评估趋势门控；不是新训练或新的独立留出验证。",
        },
        "metrics": {},
        "baseline_reproduction_max_cagr_error": None,
    }
    for gate_name in GATES:
        daily_by_cost = {}
        for bps in COST_BPS:
            daily, turnover = _simulate(days, rebalances, returns, spy_gate, ticker_gates, gate_name, bps)
            daily_by_cost[bps] = (daily, turnover)
        result["metrics"][gate_name] = {}
        for label, start, end in (
            ("全区间", START, END),
            ("开发窗一", *DEVELOPMENT_WINDOWS[0]),
            ("开发窗二", *DEVELOPMENT_WINDOWS[1]),
            ("已看过的留出窗", HOLDOUT_START, END),
        ):
            indexes = [i for i, day in enumerate(days) if start <= day <= end]
            result["metrics"][gate_name][label] = {}
            for bps in COST_BPS:
                daily, turnover = daily_by_cost[bps]
                result["metrics"][gate_name][label][f"{bps}bp"] = _metrics(
                    [days[i] for i in indexes], [daily[i] for i in indexes],
                    [turnover[i] for i in indexes], bps,
                )
        if gate_name == GATES[0]:
            measured = result["metrics"][gate_name]["全区间"]["5bp"]["cagr"]
            original = source["metrics"]["全区间"]["流动性约束复合排序"]["5bp"]["cagr"]
            result["baseline_reproduction_max_cagr_error"] = abs(measured - original)
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return OUTPUT


if __name__ == "__main__":
    try:
        print(run())
    except (OSError, RuntimeError, ValueError) as error:
        print(f"研究中止：{error}", file=sys.stderr)
        raise SystemExit(1)
