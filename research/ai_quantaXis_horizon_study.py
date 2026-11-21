from __future__ import annotations

import json
import math
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
CONSOLE = ROOT / "console"
sys.path.insert(0, str(RESEARCH))
sys.path.insert(0, str(CONSOLE))

import ai_quantaXis_backtest_v2 as short
import ai_quantaXis_backtest_v3 as composite
import us_largecap_model as base


START = short.START
HOLDOUT_START = short.HOLDOUT_START
HORIZONS = (63, 126)
STRATEGIES = ("63日预测排名", "126日预测排名", "SPY", "QQQ")
OUTPUT = RESEARCH / "results" / "ai_quantaXis_horizon_study_20201101_20261030_v1.json"
REBALANCE_DAYS = short.REBALANCE_DAYS
FIT_EVERY_DAYS = short.FIT_EVERY_DAYS
COST_BPS = short.COST_BPS


def _price_arrays(market: dict, calendar: list[date]) -> tuple[dict, dict]:
    calendar_index = {day: index for index, day in enumerate(calendar)}
    prices = {}
    labels = {horizon: {} for horizon in HORIZONS}
    for ticker, rows in market.items():
        close = np.full(len(calendar), np.nan, dtype=np.float64)
        for row in rows:
            index = calendar_index.get(row["date"])
            if index is not None:
                close[index] = float(row["close"])
        valid = np.isfinite(close) & (close > 0)
        adjacent = valid[1:] & valid[:-1]
        ratios = np.ones(len(calendar) - 1, dtype=np.float64)
        np.divide(close[1:], close[:-1], out=ratios, where=adjacent)
        close[np.flatnonzero(adjacent & (ratios > 11.0)) + 1] = np.nan
        valid = np.isfinite(close) & (close > 0)
        missing_prefix = np.concatenate(([0], np.cumsum(~valid, dtype=np.int64)))
        prices[ticker] = close
        for horizon in HORIZONS:
            starts = np.arange(0, len(calendar) - horizon)
            ends = starts + horizon
            complete = (
                valid[starts]
                & valid[ends]
                & (missing_prefix[ends + 1] - missing_prefix[starts] == 0)
            )
            values = np.full(len(calendar), np.nan, dtype=np.float32)
            starts = starts[complete]
            values[starts] = close[starts + horizon] / close[starts] - 1.0
            labels[horizon][ticker] = values
    return prices, labels


def _rank_training_rows(panels: dict, momentum: dict, labels: dict,
                        asof: date, horizon: int, pit_days: list,
                        snapshots: dict) -> tuple[np.ndarray, np.ndarray]:
    asof_index = base.TRAIN_CALENDAR_INDEX.get(asof)
    if asof_index is None:
        raise base.ResearchError("训练日期不在嘉信 SPY 交易日历中")
    first_index = max(0, asof_index - base.TRAINING_LOOKBACK_SESSIONS)
    by_day = {}
    for ticker, panel in panels.items():
        target = labels[horizon].get(ticker)
        long_features = momentum.get(ticker)
        if target is None or long_features is None:
            continue
        for day, short_features in panel["features"].items():
            index = base.TRAIN_CALENDAR_INDEX[day]
            if (index < first_index or index % base.TRAIN_SAMPLE_INTERVAL != 0
                    or index + horizon > asof_index):
                continue
            raw_return = float(target[index])
            long_values = long_features[index]
            if not math.isfinite(raw_return) or not np.isfinite(long_values).all():
                continue
            members = base._members_on(day, pit_days, snapshots)
            if members is not None and ticker not in members:
                continue
            values = np.concatenate((short_features, long_values))
            by_day.setdefault(day, []).append((values, raw_return))
    xs, ys = [], []
    for observations in by_day.values():
        if len(observations) < base.MIN_CROSS_SECTION:
            continue
        raw = np.asarray([row[1] for row in observations], dtype=np.float64)
        order = np.argsort(raw, kind="mergesort")
        sorted_returns = raw[order]
        sorted_ranks = np.empty(len(raw), dtype=np.float64)
        start = 0
        while start < len(raw):
            end = start + 1
            while end < len(raw) and sorted_returns[end] == sorted_returns[start]:
                end += 1
            rank = ((start + end - 1) / 2 + 0.5) / len(raw) - 0.5
            sorted_ranks[start:end] = rank
            start = end
        ranks = np.empty(len(raw), dtype=np.float64)
        ranks[order] = sorted_ranks
        xs.extend(row[0] for row in observations)
        ys.extend(ranks.tolist())
    if len(xs) < 500:
        raise base.ResearchError(f"{horizon} 日目标历史横截面不足，无法训练")
    return np.asarray(xs, dtype=np.float32), np.asarray(ys, dtype=np.float32)


def _ranked(model, panels: dict, momentum: dict, liquid: dict,
            day: date, day_index: int) -> list[dict]:
    tickers, features = [], []
    for ticker, panel in panels.items():
        mask = liquid.get(ticker)
        if mask is None or not mask[day_index]:
            continue
        short_features = panel["features"].get(day)
        long_features = momentum.get(ticker)
        if short_features is None or long_features is None:
            continue
        long_values = long_features[day_index]
        if not np.isfinite(long_values).all():
            continue
        tickers.append(ticker)
        features.append(np.concatenate((short_features, long_values)))
    if not features:
        return []
    matrix = np.asarray(features, dtype=np.float32)
    predictions = model.predict(matrix)
    rows = []
    for ticker, score, values in zip(tickers, predictions, matrix):
        if math.isfinite(float(score)) and float(score) > 0:
            rows.append({"ticker": ticker, "score": float(score), "volatility": float(values[6])})
    rows.sort(key=lambda row: (-row["score"], row["ticker"]))
    return rows[: base.TOP_K]


def _run(market: dict, panels: dict, calendar: list[date], liquid: dict,
         momentum: dict, labels: dict, pit_days: list, snapshots: dict) -> dict:
    daily_returns, quarantined = short._returns_by_symbol(market)
    holdings = {name: {} for name in STRATEGIES[:2]}
    turnovers = {name: [] for name in STRATEGIES}
    returns = {f"{name}_{bps}bp": [] for name in STRATEGIES for bps in COST_BPS}
    balances = {key: short.STARTING_CAPITAL for key in returns}
    days = []
    models = {horizon: None for horizon in HORIZONS}
    last_fit = {horizon: -FIT_EVERY_DAYS for horizon in HORIZONS}
    first_index = base.TRAIN_CALENDAR_INDEX[calendar[0]]
    for position, day in enumerate(calendar):
        days.append(day)
        gross_by_strategy = {}
        for name in STRATEGIES[:2]:
            gross = 0.0
            for ticker, weight in holdings[name].items():
                bar_return = daily_returns.get(ticker, {}).get(day)
                gross += weight * (0.0 if bar_return is None else bar_return)
            gross_by_strategy[name] = gross

        if position % REBALANCE_DAYS == 0:
            decision_day = base.TRAIN_CALENDAR[first_index + position - 1]
            decision_index = base.TRAIN_CALENDAR_INDEX[decision_day]
            for horizon, name in zip(HORIZONS, STRATEGIES[:2]):
                if models[horizon] is None or position - last_fit[horizon] >= FIT_EVERY_DAYS:
                    x, y = _rank_training_rows(
                        panels, momentum, labels, decision_day, horizon, pit_days, snapshots
                    )
                    models[horizon] = base._fit_model(x, y)
                    last_fit[horizon] = position
                candidates = _ranked(models[horizon], panels, momentum, liquid, decision_day, decision_index)
                new = {
                    row["ticker"]: min(
                        base.MAX_POSITION_WEIGHT,
                        base.TARGET_DAILY_RISK / max(row["volatility"], 0.005),
                    )
                    for row in candidates
                }
                turnovers[name].append(short._turnover(holdings[name], new))
                holdings[name] = new
            turnovers[STRATEGIES[2]].append(1.0 if position == 0 else 0.0)
            turnovers[STRATEGIES[3]].append(1.0 if position == 0 else 0.0)
        else:
            for name in STRATEGIES:
                turnovers[name].append(0.0)

        for name in STRATEGIES:
            gross = daily_returns.get(name, {}).get(day, 0.0) if name in STRATEGIES[2:] else gross_by_strategy[name]
            turnover = turnovers[name][-1]
            for bps in COST_BPS:
                key = f"{name}_{bps}bp"
                ending = balances[key] * (1.0 + gross) * (1.0 - turnover * bps / 10000.0)
                returns[key].append(ending / balances[key] - 1.0)
                balances[key] = ending
        if (position + 1) % 252 == 0:
            print(f"已回放 {position + 1} / {len(calendar)} 个交易日。", flush=True)
    return {"days": days, "returns": returns, "turnover": turnovers,
            "quarantined_price_jumps": quarantined}


def _metrics(sim: dict, start: date, end: date) -> dict:
    return {
        name: {
            f"{bps}bp": short._period_stats(
                sim["days"], sim["returns"][f"{name}_{bps}bp"], start, end,
                sim["turnover"][name], bps,
            )
            for bps in COST_BPS
        }
        for name in STRATEGIES
    }


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("本版本结果已存在；为保留每次研究记录，未覆盖")
    market, source_counts = base.load_market()
    calendar = sorted(row["date"] for row in market["SPY"] if row["date"] >= START)
    full_calendar = base.TRAIN_CALENDAR
    base.make_features = short._fast_make_features
    panels = base._make_panels(market)
    liquid = short._liquid_masks(market, full_calendar)
    pit_days, snapshots = base._load_pit()
    print("构造 63 日和 126 日未来横截面排名标签。", flush=True)
    momentum = composite._long_momentum_features(market, full_calendar)
    _prices, labels = _price_arrays(market, full_calendar)
    sim = _run(market, panels, calendar, liquid, momentum, labels, pit_days, snapshots)
    end = calendar[-1]
    periods = {
        "全区间": (START, end),
        "开发窗一": short.DEVELOPMENT_WINDOWS[0],
        "开发窗二": short.DEVELOPMENT_WINDOWS[1],
        "冻结留出": (HOLDOUT_START, end),
    }
    metrics = {name: _metrics(sim, start, stop) for name, (start, stop) in periods.items()}
    result = {
        "name": "AI QuantAxis 长周期监督目标诊断",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "requested_period": {"start": START.isoformat(), "end": end.isoformat()},
        "effective_period": {"start": calendar[0].isoformat(), "end": end.isoformat(), "sessions": len(calendar)},
        "rules": {
            "signal_to_execution": "前一交易日收盘生成信号，当日收盘调仓；调仓日收益归属旧持仓",
            "training_targets": {"63日预测排名": 63, "126日预测排名": 126},
            "features": "原 10 项短周期特征，加 6 个月与 12 减 1 个月动量",
            "rebalance_sessions": REBALANCE_DAYS,
            "refit_sessions": FIT_EVERY_DAYS,
            "position_limit": "最多 5 只股票，每只最多 20%，组合不超过 100%",
            "cost_bps_each_way": list(COST_BPS),
            "starting_capital_usd": short.STARTING_CAPITAL,
        },
        "data_quality": {
            "model_universe_size": len(panels),
            "historical_members_available": bool(pit_days),
            "delisted_returns_available": False,
            "total_return_includes_dividends": False,
            "price_adjustment": base._schwab_adjustment_mode(),
            "quarantined_price_jumps_over_11x": sim["quarantined_price_jumps"],
            "historical_source_counts": source_counts,
            "notes": [
                "历史成分股与退市回报不完整，存在幸存者偏差。",
                "价格收益按拆股调整，不含股息总回报。",
                "冻结留出期已在此前结果中查看，本次只作诊断，不能宣称独立样本外。",
            ],
        },
        "metrics": metrics,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果：{OUTPUT}", flush=True)
    for period, rows in metrics.items():
        print(period, flush=True)
        for name in STRATEGIES:
            item = rows[name]["5bp"]
            print(f"  {name}：年化 {item['cagr']:.4%}；最大回撤 {item['max_drawdown']:.2%}；夏普 {item['sharpe']:.3f}", flush=True)
    return OUTPUT


if __name__ == "__main__":
    try:
        run()
    except (base.ResearchError, OSError, RuntimeError, ValueError) as error:
        print(f"回测中止：{error}", file=sys.stderr)
        raise SystemExit(1)
