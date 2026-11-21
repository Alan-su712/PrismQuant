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
OUTPUT = RESEARCH / "results" / "ai_quantaXis_momentum_baseline_20201101_20261030_v1.json"
START = date(2020, 11, 1)
END = date(2026, 10, 30)
HOLDOUT_START = date(2024, 11, 1)
DEVELOPMENT_WINDOWS = ((START, date(2022, 10, 31)), (date(2022, 11, 1), date(2024, 10, 31)))
LOOKBACK = 252
SKIP = 21
REBALANCE_DAYS = 21
MIN_PRICE = 5.0
MIN_DOLLAR_VOLUME = 20_000_000.0
MAX_POSITIONS = 5
MAX_POSITION_WEIGHT = 0.20
COST_BPS = (5, 10)


def _load_data() -> tuple[list[date], dict[str, np.ndarray], dict[str, np.ndarray]]:
    aliases = {}
    with (DATA / "current_stock_universe.csv").open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            symbol = str(row.get("symbol") or "").strip().upper()
            key = str(row.get("cache_key") or "").strip().lower()
            if symbol and key:
                aliases[key] = symbol

    rows_by_ticker = {}
    for path in (DATA / "daily").glob("*.csv"):
        ticker = aliases.get(path.stem.lower(), path.stem.upper())
        if ticker in {"BNO", "EEM", "IWM", "SHY", "USO", "UW"}:
            continue
        rows = []
        with path.open("r", newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                try:
                    day = date.fromisoformat(row.get("date") or row.get("time", "")[:10])
                    close, volume = float(row["close"]), float(row["volume"])
                except (KeyError, TypeError, ValueError):
                    continue
                if close > 0 and volume > 0:
                    rows.append((day, close, volume))
        if len(rows) >= LOOKBACK + 2:
            rows_by_ticker[ticker] = rows
    spy = next((rows for ticker, rows in rows_by_ticker.items() if ticker == "SPY"), None)
    qqq_path = DATA / "daily" / "qqq.csv"
    if qqq_path.exists():
        rows = []
        with qqq_path.open("r", newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                try:
                    rows.append((date.fromisoformat(row["date"]), float(row["close"]), float(row["volume"])))
                except (KeyError, TypeError, ValueError):
                    continue
        rows_by_ticker["QQQ"] = rows
    if not spy or "QQQ" not in rows_by_ticker:
        raise RuntimeError("缺少 SPY 或 QQQ 基准日线")
    calendar = [row[0] for row in spy if row[0] <= END]
    index = {day: i for i, day in enumerate(calendar)}
    closes, volumes = {}, {}
    for ticker, rows in rows_by_ticker.items():
        close = np.full(len(calendar), np.nan)
        volume = np.full(len(calendar), np.nan)
        for day, price, shares in rows:
            i = index.get(day)
            if i is not None:
                close[i] = price
                volume[i] = shares
        closes[ticker], volumes[ticker] = close, volume
    return calendar, closes, volumes


def _daily_returns(closes: dict[str, np.ndarray]) -> dict[str, dict[int, float]]:
    result = {}
    for ticker, values in closes.items():
        row = {}
        valid_indexes = np.flatnonzero(np.isfinite(values) & (values > 0))
        for previous_index, index in zip(valid_indexes, valid_indexes[1:]):
            ratio = values[index] / values[previous_index]
            if ratio <= 11.0:
                row[int(index)] = float(ratio - 1.0)
        result[ticker] = row
    return result


def _select(closes: dict[str, np.ndarray], volumes: dict[str, np.ndarray], index: int) -> dict[str, float]:
    candidates = []
    for ticker, close in closes.items():
        if ticker in {"SPY", "QQQ"} or index < LOOKBACK:
            continue
        current = close[index]
        history = close[index - LOOKBACK : index + 1]
        volume = volumes[ticker][index - 19 : index + 1]
        if (not math.isfinite(current) or current < MIN_PRICE
                or not np.isfinite(history).all() or not np.isfinite(volume).all()):
            continue
        dollar_volume = history * volumes[ticker][index - LOOKBACK : index + 1]
        if not np.isfinite(dollar_volume).all() or float(np.mean(dollar_volume[-20:])) < MIN_DOLLAR_VOLUME:
            continue
        momentum = close[index - SKIP] / close[index - LOOKBACK] - 1.0
        if math.isfinite(float(momentum)) and momentum > 0:
            candidates.append((ticker, float(momentum)))
    candidates.sort(key=lambda row: (-row[1], row[0]))
    selected = candidates[:MAX_POSITIONS]
    return {ticker: MAX_POSITION_WEIGHT for ticker, _score in selected}


def _stats(days: list[date], values: list[float], turnover: list[float], bps: int) -> dict:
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


def _run(calendar: list[date], closes: dict[str, np.ndarray], volumes: dict[str, np.ndarray]) -> dict:
    returns_by_ticker = _daily_returns(closes)
    holdings = {}
    series = {bps: [] for bps in COST_BPS}
    turnovers = []
    balances = {bps: 1.0 for bps in COST_BPS}
    first_index = next((index for index, day in enumerate(calendar) if day >= START), len(calendar))
    for index, day in enumerate(calendar):
        if index < first_index:
            for bps in COST_BPS:
                series[bps].append(0.0)
            turnovers.append(0.0)
            continue
        gross = sum(weight * returns_by_ticker.get(ticker, {}).get(index, 0.0)
                    for ticker, weight in holdings.items())
        turnover = 0.0
        if (index - first_index) % REBALANCE_DAYS == 0 and index > 0:
            proposed = _select(closes, volumes, index - 1)
            turnover = sum(abs(proposed.get(ticker, 0.0) - holdings.get(ticker, 0.0))
                           for ticker in set(proposed) | set(holdings))
            holdings = proposed
        turnovers.append(turnover)
        for bps in COST_BPS:
            previous = balances[bps]
            balances[bps] = previous * (1.0 + gross) * (1.0 - turnover * bps / 10000.0)
            series[bps].append(balances[bps] / previous - 1.0)
    return {"returns": series, "turnover": turnovers}


def run() -> Path:
    calendar, closes, volumes = _load_data()
    sim = _run(calendar, closes, volumes)
    periods = {
        "全区间": (START, END),
        "开发窗一": DEVELOPMENT_WINDOWS[0],
        "开发窗二": DEVELOPMENT_WINDOWS[1],
        "已看过的留出窗": (HOLDOUT_START, END),
    }
    metrics = {}
    for label, (start, end) in periods.items():
        indexes = [i for i, day in enumerate(calendar) if start <= day <= end]
        metrics[label] = {}
        for bps in COST_BPS:
            metrics[label][f"{bps}bp"] = _stats(
                [calendar[i] for i in indexes],
                [sim["returns"][bps][i] for i in indexes],
                [sim["turnover"][i] for i in indexes],
                bps,
            )
    result = {
        "name": "AI QuantAxis 12减1个月横截面动量基线",
        "rules": {
            "signal_to_execution": "使用前一交易日收盘信息，当日收盘调仓；调仓日收益归属旧持仓",
            "ranking": "过去252个交易日收益，跳过最近21个交易日，买入动量为正的前5只",
            "liquidity": "信号日股价不少于5美元，过去20个交易日平均成交额不少于2000万美元",
            "position_limit": "最多5只股票，每只20%，不借款；候选不足时持有现金",
            "rebalance_sessions": REBALANCE_DAYS,
            "cost_bps_each_way": list(COST_BPS),
        },
        "data_quality": {
            "universe_size": len(closes) - 2,
            "point_in_time_universe_available": False,
            "delisted_returns_available": False,
            "price_adjustment": "split_adjusted; dividends excluded",
            "notes": ["该结果是既有数据集上的横截面动量基线，不含DeepSeek历史决策；幸存者偏差仍存在。"],
        },
        "metrics": metrics,
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return OUTPUT


if __name__ == "__main__":
    try:
        print(run())
    except (OSError, RuntimeError, ValueError) as error:
        print(f"回测中止：{error}", file=sys.stderr)
        raise SystemExit(1)
