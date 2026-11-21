from __future__ import annotations

import json
import math
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
CONSOLE = ROOT / "console"
RESULTS = RESEARCH / "results"
OUTPUT = RESULTS / "ai_quantaXis_deepseek_momentum_study_20201101_20261030.json"
sys.path.insert(0, str(ROOT / ".research-python313"))
sys.path.insert(0, str(RESEARCH))
sys.path.insert(0, str(CONSOLE))

import numpy as np
import ai_quantaXis_backtest_v2 as previous
import ai_quantaXis_backtest_v3 as prior
import deepseek_service
import us_largecap_model as base


START = date(2020, 11, 1)
END = date(2026, 10, 30)
PERIODS = {
    "全区间": (START, END),
    "开发窗一": (START, date(2022, 10, 31)),
    "开发窗二": (date(2022, 11, 1), date(2024, 10, 31)),
    "已看过的留出窗": (date(2024, 11, 1), END),
}
FEATURE_NAMES = ("动量6个月", "动量12减1个月", "偏离200日均线", "距252日高点回撤", "20日波动率", "成交量偏离")
previous.FEATURE_NAMES = FEATURE_NAMES


def _market_features(market: dict, decision_indexes: list[int], calendar: list[date]) -> dict:
    result = {}
    for ticker, rows in market.items():
        if ticker in base.EXCLUDED or ticker in {"SPY", "QQQ"}:
            continue
        closes = np.full(len(calendar), np.nan, dtype=np.float64)
        volumes = np.full(len(calendar), np.nan, dtype=np.float64)
        for row in rows:
            index = base.TRAIN_CALENDAR_INDEX.get(row["date"])
            if index is not None:
                closes[index] = float(row["close"])
                volumes[index] = float(row["volume"])
        present = np.isfinite(closes) & (closes > 0) & np.isfinite(volumes) & (volumes > 0)
        missing_prefix = np.concatenate(([0], np.cumsum(~present, dtype=np.int64)))
        returns = np.full(len(calendar), np.nan, dtype=np.float64)
        adjacent = present[1:] & present[:-1]
        ratios = np.full(len(calendar) - 1, np.nan, dtype=np.float64)
        np.divide(closes[1:], closes[:-1], out=ratios, where=adjacent)
        returns[1:] = ratios - 1.0
        values = {}
        for index in decision_indexes:
            if index < 251 or not present[index]:
                continue
            if missing_prefix[index + 1] - missing_prefix[index - 251] != 0:
                continue
            values[index] = {
                "trend_200": float(closes[index] / np.mean(closes[index - 199:index + 1]) - 1.0),
                "high_252": float(closes[index] / np.max(closes[index - 251:index + 1]) - 1.0),
                "volatility_20": float(np.std(returns[index - 19:index + 1], ddof=1)),
                "volume_deviation": float(volumes[index] / np.mean(volumes[index - 19:index + 1]) - 1.0),
            }
        if values:
            result[ticker] = values
    return result


def _percentiles(values: dict[str, float]) -> dict[str, float]:
    ordered = sorted(values.items(), key=lambda row: (-row[1], row[0]))
    denominator = max(1, len(ordered) - 1)
    return {ticker: 1.0 - index / denominator for index, (ticker, _value) in enumerate(ordered)}


def _ranked_candidates(index: int, momentum: dict, technical: dict, liquid: dict) -> list[dict]:
    eligible = {}
    for ticker, values in momentum.items():
        if ticker in base.EXCLUDED or ticker in {"SPY", "QQQ"} or index >= len(values):
            continue
        mask = liquid.get(ticker)
        state = technical.get(ticker, {}).get(index)
        if mask is None or index >= len(mask) or not mask[index] or state is None:
            continue
        six, twelve_minus_one = map(float, values[index])
        if not math.isfinite(six) or not math.isfinite(twelve_minus_one) or twelve_minus_one <= 0:
            continue
        eligible[ticker] = (six, twelve_minus_one, state)
    if not eligible:
        return []
    long_rank = _percentiles({ticker: row[1] for ticker, row in eligible.items()})
    six_rank = _percentiles({ticker: row[0] for ticker, row in eligible.items()})
    ranked = []
    for ticker, (six, twelve_minus_one, state) in eligible.items():
        score = 0.75 * long_rank[ticker] + 0.25 * six_rank[ticker]
        features = np.asarray([
            six,
            twelve_minus_one,
            state["trend_200"],
            state["high_252"],
            state["volatility_20"],
            state["volume_deviation"],
        ], dtype=np.float32)
        ranked.append({"ticker": ticker, "score": score, "features": features})
    ranked.sort(key=lambda row: (-row["score"], row["ticker"]))
    return ranked[:previous.MAX_CANDIDATES]


def _simulate(calendar, daily_returns, schedule, costs, bps):
    holdings = {}
    balance = 100_000.0
    values, turnovers, missing = [], [], 0
    for day in calendar:
        gross = 0.0
        for ticker, weight in holdings.items():
            value = daily_returns.get(ticker, {}).get(day)
            if value is None:
                missing += 1
                value = 0.0
            gross += weight * value
        turnover = 0.0
        target = schedule.get(day)
        if target is not None:
            turnover = previous._turnover(holdings, target)
            holdings = target
        fee = costs.get(day, 0.0)
        end_balance = balance * (1.0 + gross) * (1.0 - turnover * bps / 10_000.0) - fee
        values.append(end_balance / balance - 1.0)
        turnovers.append(turnover)
        balance = end_balance
    return values, turnovers, missing


def _stats_by_period(calendar, returns, turnovers, bps):
    result = {}
    for name, (start, end) in PERIODS.items():
        indexes = [i for i, day in enumerate(calendar) if start <= day <= end]
        result[name] = {f"{bps}bp": base._stats(
            [calendar[i] for i in indexes],
            [returns[i] for i in indexes],
            [turnovers[i] for i in indexes],
            bps,
        )}
    return result


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("本版研究结果已存在，停止以免覆写")
    if not deepseek_service.configured():
        raise RuntimeError("DeepSeek 尚未配置，没有发起外部请求")
    usage_before = deepseek_service.usage()
    if usage_before.get("remainingUsd") is None or usage_before["remainingUsd"] <= 0:
        raise RuntimeError("DeepSeek 剩余费用不可用或已到上限，没有发起外部请求")

    print("读取嘉信日线，建立匿名中长期动量候选集。", flush=True)
    market, source_counts = base.load_market()
    full_calendar = base.TRAIN_CALENDAR
    calendar = [row["date"] for row in market["SPY"] if START <= row["date"] <= END]
    execution_dates = [day for index, day in enumerate(calendar) if index % previous.REBALANCE_DAYS == 0]
    decision_dates = [full_calendar[base.TRAIN_CALENDAR_INDEX[day] - 1] for day in execution_dates]
    decision_indexes = [base.TRAIN_CALENDAR_INDEX[day] for day in decision_dates]
    momentum = prior._long_momentum_features(market, full_calendar)
    liquid = previous._liquid_masks(market, full_calendar)
    technical = _market_features(market, decision_indexes, full_calendar)

    local_schedule, ai_schedule, api_costs, records = {}, {}, {}, []
    api_spend = api_calls = 0
    for row_number, (execution_day, decision_index) in enumerate(zip(execution_dates, decision_indexes), start=1):
        candidates = _ranked_candidates(decision_index, momentum, technical, liquid)
        local_schedule[execution_day] = {row["ticker"]: 0.20 for row in candidates[:5]}
        if candidates:
            positions, risk, fee, candidate_count = previous._deepseek_weights(row_number, candidates)
            api_calls += 1
            api_spend += fee
            ai_schedule[execution_day] = positions
            api_costs[execution_day] = fee
            records.append({
                "execution_date": execution_day.isoformat(),
                "decision_date": decision_dates[row_number - 1].isoformat(),
                "local_positions": [{"ticker": t, "weight": w} for t, w in local_schedule[execution_day].items()],
                "deepseek_positions": [{"ticker": t, "weight": w} for t, w in positions.items()],
                "risk_score": risk,
                "api_cost_usd": fee,
                "candidate_count": candidate_count,
            })
        else:
            ai_schedule[execution_day] = {}
            records.append({"execution_date": execution_day.isoformat(), "decision_date": decision_dates[row_number - 1].isoformat(), "local_positions": [], "deepseek_positions": [], "risk_score": None, "api_cost_usd": 0.0, "candidate_count": 0})
        if row_number % 6 == 0:
            remaining = deepseek_service.usage().get("remainingUsd")
            print(f"已完成 {row_number}/{len(execution_dates)} 次；本轮调用费 ${api_spend:.4f}；剩余额度 ${remaining:.2f}。", flush=True)

    selected_symbols = {"SPY", "QQQ"}
    for schedule in (local_schedule, ai_schedule):
        for positions in schedule.values():
            selected_symbols.update(positions)
    selected_market = {ticker: market[ticker] for ticker in selected_symbols if ticker in market}
    daily_returns, quarantined = previous._returns_by_symbol(selected_market)
    metrics, missing = {}, {}
    for name, schedule, costs in (
        ("本地长动量", local_schedule, {}),
        ("DeepSeek匿名选股", ai_schedule, api_costs),
    ):
        metrics[name] = {}
        for bps in (5, 10):
            returns, turnovers, missing_count = _simulate(calendar, daily_returns, schedule, costs, bps)
            metrics[name][f"{bps}bp"] = _stats_by_period(calendar, returns, turnovers, bps)
            missing[f"{name}_{bps}bp"] = missing_count
    for ticker in ("SPY", "QQQ"):
        returns = [daily_returns.get(ticker, {}).get(day, 0.0) for day in calendar]
        turnovers = [1.0] + [0.0] * (len(calendar) - 1)
        metrics[ticker] = {"5bp": _stats_by_period(calendar, returns, turnovers, 5)}

    usage_after = deepseek_service.usage()
    result = {
        "name": "匿名DeepSeek长动量选股对照",
        "period": {"start": calendar[0].isoformat(), "end": calendar[-1].isoformat(), "sessions": len(calendar)},
        "method": {
            "candidate_screen": "嘉信当前普通股目录中，信号日股价至少5美元、过去20日平均成交额至少2000万美元、12减1个月动量为正的股票",
            "candidate_rank": "本地使用75%长动量排名、25%六个月动量排名，最多提供25只匿名候选",
            "deepseek_input": "只含随机编号和数值因子，不包含股票代码、公司名、日期、账户或新闻；DeepSeek选最多5只并给风险分数，回测引擎负责限仓和费用",
            "portfolio": "最多5只，每只不超过20%，多余资金留现金；每21个交易日调仓",
            "costs": "每边5基点，压力测试每边10基点；扣除逐次记录的DeepSeek费用",
            "limitations": "当前普通股目录存在幸存者偏差，缺乏历史成分及退市回报；分数由当前模型对历史匿名因子的重放生成，结果仅作研究",
        },
        "data_quality": {
            "adjustment_mode": base._schwab_adjustment_mode(),
            "historical_constituent_file_available": base.PIT_FILE.exists(),
            "loaded_market_rows": source_counts,
            "quarantined_extreme_price_jumps": quarantined,
        },
        "deepseek": {
            "api_calls": api_calls,
            "api_spend_usd": api_spend,
            "usage_before": {key: usage_before.get(key) for key in ("spentUsd", "remainingUsd", "limitUsd")},
            "usage_after": {key: usage_after.get(key) for key in ("spentUsd", "remainingUsd", "limitUsd")},
            "risk_scores": {str(value): sum(row.get("risk_score") == value for row in records) for value in sorted({row.get("risk_score") for row in records if row.get("risk_score") is not None})},
        },
        "missing_held_bar_counts": missing,
        "rebalances": records,
        "metrics": metrics,
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已保存：{OUTPUT}", flush=True)
    for name in ("本地长动量", "DeepSeek匿名选股", "SPY", "QQQ"):
        row = metrics[name]["5bp"]["全区间"]["5bp"]
        print(f"{name}：年化 {row['cagr']:.2%}，回撤 {row['max_drawdown']:.2%}，夏普 {row['sharpe']:.3f}", flush=True)
    print(f"DeepSeek 实际调用 {api_calls} 次，费用 ${api_spend:.4f}，剩余额度 ${usage_after.get('remainingUsd'):.2f}。", flush=True)
    return OUTPUT


if __name__ == "__main__":
    try:
        run()
    except (base.ResearchError, deepseek_service.DeepSeekError, OSError, RuntimeError, ValueError) as error:
        print(f"研究中止：{error}", file=sys.stderr)
        raise SystemExit(1)
