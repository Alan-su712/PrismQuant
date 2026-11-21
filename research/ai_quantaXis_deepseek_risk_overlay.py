from __future__ import annotations

import csv
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
RESULTS = RESEARCH / "results"
SOURCE = RESULTS / "ai_quantaXis_backtest_20201101_20261030_v4_deepseek.json"
OUTPUT = RESULTS / "ai_quantaXis_deepseek_risk_overlay_20201101_20261030.json"
sys.path.insert(0, str(ROOT / ".research-python313"))
sys.path.insert(0, str(RESEARCH))

import numpy as np
import ai_quantaXis_backtest_v2 as previous
import us_largecap_model as base


PERIODS = {
    "全区间": (date(2020, 11, 1), date(2026, 10, 30)),
    "开发窗一": (date(2020, 11, 1), date(2022, 10, 31)),
    "开发窗二": (date(2022, 11, 1), date(2024, 10, 31)),
    "冻结留出": (date(2024, 11, 1), date(2026, 10, 30)),
}


def _load_universe() -> dict[str, str]:
    result = {}
    with base.STOCK_UNIVERSE_PATH.open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            symbol = (row.get("symbol") or "").strip().upper()
            cache_key = (row.get("cache_key") or "").strip().lower()
            if symbol and cache_key:
                result[symbol] = cache_key
    return result


def _load_prices(symbols: set[str]) -> tuple[dict[str, list[dict]], dict[str, int]]:
    aliases = _load_universe()
    mode = base._schwab_adjustment_mode()
    if mode not in {"raw", "split_adjusted", "total_return_adjusted"}:
        raise base.ResearchError("嘉信日线复权口径无效，停止风险叠加复算")
    market = {}
    counts = {}
    for symbol in sorted(symbols):
        key = aliases.get(symbol, symbol.lower())
        path = base.SCHWAB_DAILY / f"{key}.csv"
        if not path.exists():
            raise base.ResearchError(f"持仓日线文件缺失：{symbol}")
        rows = base._load_schwab_csv(path, symbol, mode)
        rows = [row for row in rows if PERIODS["全区间"][0] <= row["date"] <= PERIODS["全区间"][1]]
        if len(rows) < 2:
            raise base.ResearchError(f"持仓日线不足：{symbol}")
        market[symbol] = rows
        counts[symbol] = len(rows)
    return market, counts


def _position_map(rows: list[dict]) -> dict[str, float]:
    return {str(row["ticker"]).upper(): float(row["weight"]) for row in rows}


def _simulate(
    calendar: list[date],
    daily_returns: dict[str, dict[date, float]],
    rebalances: list[dict],
    risk_overlay: bool,
    bps: int,
) -> tuple[list[float], list[float], int]:
    schedule = {date.fromisoformat(row["execution_date"]): row for row in rebalances}
    holdings: dict[str, float] = {}
    balances = 100_000.0
    returns, turnover_rows = [], []
    missing_bars = 0
    for index, day in enumerate(calendar):
        gross = 0.0
        for ticker, weight in holdings.items():
            value = daily_returns.get(ticker, {}).get(day)
            if value is None:
                missing_bars += 1
                value = 0.0
            gross += weight * value

        turnover = 1.0 if index == 0 else 0.0
        fee = 0.0
        row = schedule.get(day)
        if row is not None:
            target = _position_map(row["composite_positions"])
            if risk_overlay:
                score = float(row["deepseek_risk_score"])
                target = {ticker: weight * (1.0 - score) for ticker, weight in target.items()}
                fee = float(row.get("deepseek_cost_usd") or 0.0)
            turnover = previous._turnover(holdings, target)
            holdings = target

        end_balance = balances * (1.0 + gross) * (1.0 - turnover * bps / 10_000.0) - fee
        returns.append(end_balance / balances - 1.0)
        turnover_rows.append(turnover)
        balances = end_balance

    return returns, turnover_rows, missing_bars


def _next_period_returns(
    calendar: list[date], daily_returns: dict[str, dict[date, float]], rebalances: list[dict]
) -> list[tuple[float, float]]:
    output = []
    for index, row in enumerate(rebalances):
        start = date.fromisoformat(row["execution_date"])
        end = date.fromisoformat(rebalances[index + 1]["execution_date"]) if index + 1 < len(rebalances) else calendar[-1]
        weights = _position_map(row["composite_positions"])
        equity = 1.0
        for day in calendar:
            if start < day <= end:
                gross = sum(weight * daily_returns.get(ticker, {}).get(day, 0.0) for ticker, weight in weights.items())
                equity *= 1.0 + gross
        output.append((float(row["deepseek_risk_score"]), equity - 1.0))
    return output


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("该对照结果已存在，避免覆写已保存的研究记录")
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    rebalances = source["rebalances"]
    scores = [row.get("deepseek_risk_score") for row in rebalances]
    if not rebalances or any(score is None or not 0 <= float(score) <= 1 for score in scores):
        raise base.ResearchError("DeepSeek 风险分数缺失或超出范围")

    symbols = {"SPY", "QQQ"}
    for row in rebalances:
        symbols.update(_position_map(row["composite_positions"]))
    market, row_counts = _load_prices(symbols)
    daily_returns, quarantined = previous._returns_by_symbol(market)
    calendar = [row["date"] for row in market["SPY"]]
    calendar = [day for day in calendar if PERIODS["全区间"][0] <= day <= PERIODS["全区间"][1]]
    if not calendar or calendar[0] < date(2020, 11, 2) or calendar[-1] < date(2026, 10, 30):
        raise base.ResearchError("SPY 日历没有覆盖完整研究区间")

    metrics = {}
    missing = {}
    for name, overlay in (("本地复合组合", False), ("本地组合加DeepSeek风险缩放", True)):
        metrics[name] = {}
        for bps in (5, 10):
            strategy_returns, turnovers, missing_bars = _simulate(
                calendar, daily_returns, rebalances, overlay, bps
            )
            missing[f"{name}_{bps}bp"] = missing_bars
            for period, (start, end) in PERIODS.items():
                indexes = [i for i, day in enumerate(calendar) if start <= day <= end]
                metrics[name].setdefault(period, {})[f"{bps}bp"] = base._stats(
                    [calendar[i] for i in indexes],
                    [strategy_returns[i] for i in indexes],
                    [turnovers[i] for i in indexes],
                    bps,
                )

    for symbol in ("SPY", "QQQ"):
        benchmark_returns = [daily_returns.get(symbol, {}).get(day, 0.0) for day in calendar]
        benchmark_turnover = [1.0] + [0.0] * (len(calendar) - 1)
        metrics[symbol] = {}
        for period, (start, end) in PERIODS.items():
            indexes = [i for i, day in enumerate(calendar) if start <= day <= end]
            metrics[symbol].setdefault(period, {})["5bp"] = base._stats(
                [calendar[i] for i in indexes],
                [benchmark_returns[i] for i in indexes],
                [benchmark_turnover[i] for i in indexes],
                5,
            )

    next_returns = _next_period_returns(calendar, daily_returns, rebalances)
    score_array = np.asarray([item[0] for item in next_returns], dtype=float)
    return_array = np.asarray([item[1] for item in next_returns], dtype=float)
    correlation = float(np.corrcoef(score_array, return_array)[0, 1]) if np.std(score_array) > 0 else None
    buckets = {}
    for score in sorted(set(score_array.tolist())):
        values = return_array[score_array == score]
        buckets[f"{score:.2f}"] = {
            "periods": int(len(values)),
            "mean_next_rebalance_return": float(np.mean(values)),
            "median_next_rebalance_return": float(np.median(values)),
            "negative_period_share": float(np.mean(values < 0)),
        }

    result = {
        "name": "DeepSeek风险缩放离线对照",
        "source_result": SOURCE.name,
        "method": {
            "baseline": "复用已保存的本地复合选股持仓与权重",
            "overlay": "每次调仓将本地持仓权重乘以 1 - DeepSeek 风险分数，余量作为现金；扣除已记录的 DeepSeek 调用费用",
            "execution": "沿用原回测时点：当日旧持仓承受收盘收益，新目标于收盘更新并从下一交易日开始生效",
            "costs": "调仓双边成本每边 5bp；压力测试每边 10bp",
            "limits": "DeepSeek 分数为历史重放时生成，并非当时真实在线调用；历史成分股、退市回报与股息数据不完整，仅作诊断研究",
        },
        "market_data": {
            "source": "嘉信本地日线缓存",
            "adjustment_mode": base._schwab_adjustment_mode(),
            "symbols_loaded": len(market),
            "daily_rows_by_symbol": row_counts,
            "quarantined_extreme_price_jumps": quarantined,
            "calendar_start": calendar[0].isoformat(),
            "calendar_end": calendar[-1].isoformat(),
        },
        "deepseek": {
            "saved_rebalance_scores": len(scores),
            "risk_score_values": {f"{float(score):.2f}": scores.count(score) for score in sorted(set(scores))},
            "score_next_period_return_correlation": correlation,
            "score_bucket_next_period_returns": buckets,
            "new_api_calls": 0,
        },
        "missing_held_bar_counts": missing,
        "metrics": metrics,
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已保存：{OUTPUT}", flush=True)
    for name in ("本地复合组合", "本地组合加DeepSeek风险缩放", "SPY", "QQQ"):
        row = metrics[name]["全区间"]["5bp"]
        print(f"{name}：年化 {row['cagr']:.2%}，最大回撤 {row['max_drawdown']:.2%}，夏普 {row['sharpe']:.3f}", flush=True)
    print(f"DeepSeek 分数与下期收益相关系数：{correlation}", flush=True)
    return OUTPUT


if __name__ == "__main__":
    try:
        run()
    except (base.ResearchError, OSError, RuntimeError, ValueError) as error:
        print(f"复算中止：{error}", file=sys.stderr)
        raise SystemExit(1)
