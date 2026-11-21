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
RESULTS = RESEARCH / "results"
sys.path.insert(0, str(RESEARCH))
sys.path.insert(0, str(CONSOLE))

import ai_quantaXis_backtest_v2 as previous
import deepseek_service
import us_largecap_model as base


START = previous.START
OUTPUT = RESULTS / "ai_quantaXis_backtest_20201101_20261030_v3.json"
STRATEGIES = ("现有模型复刻", "趋势流动性模型", "生产复合排序", "DeepSeek复合排序", "SPY", "QQQ")
DEVELOPMENT_WINDOWS = previous.DEVELOPMENT_WINDOWS
HOLDOUT_START = previous.HOLDOUT_START
MAX_POSITIONS = previous.MAX_POSITIONS
MAX_POSITION_WEIGHT = previous.MAX_POSITION_WEIGHT
STARTING_CAPITAL = previous.STARTING_CAPITAL
COST_BPS = previous.COST_BPS


def _long_momentum_features(market: dict, calendar: list[date]) -> dict[str, np.ndarray]:
    calendar_index = {day: index for index, day in enumerate(calendar)}
    length = len(calendar)
    result = {}
    for ticker, rows in market.items():
        closes = np.full(length, np.nan, dtype=np.float64)
        present = np.zeros(length, dtype=bool)
        for row in rows:
            index = calendar_index.get(row["date"])
            if index is not None:
                closes[index] = float(row["close"])
                present[index] = True
        if length <= 252:
            continue
        adjacent = present[1:] & present[:-1] & (closes[:-1] > 0)
        ratios = np.ones(length - 1, dtype=np.float64)
        np.divide(closes[1:], closes[:-1], out=ratios, where=adjacent)
        present[np.flatnonzero(adjacent & (ratios > 11.0)) + 1] = False
        missing_prefix = np.concatenate(([0], np.cumsum(~present, dtype=np.int64)))
        indexes = np.arange(252, length)
        valid = present[indexes] & (
            missing_prefix[indexes + 1] - missing_prefix[indexes - 252] == 0
        )
        indexes = indexes[valid]
        if not len(indexes):
            continue
        values = np.full((length, 2), np.nan, dtype=np.float32)
        values[indexes, 0] = closes[indexes] / closes[indexes - 126] - 1.0
        values[indexes, 1] = closes[indexes - 21] / closes[indexes - 252] - 1.0
        result[ticker] = values
    return result


def _percentiles(values: dict[str, float]) -> dict[str, float]:
    ordered = sorted(values.items(), key=lambda row: (-row[1], row[0]))
    denominator = max(1, len(ordered) - 1)
    return {ticker: 1.0 - index / denominator for index, (ticker, _value) in enumerate(ordered)}


def _composite_candidates(ranked: list[dict], momentum: dict[str, np.ndarray],
                          decision_index: int) -> list[dict]:
    model_scores = {row["ticker"]: float(row["score"]) for row in ranked}
    six_month = {}
    twelve_minus_one = {}
    momentum_by_ticker = {}
    for ticker in model_scores:
        values = momentum.get(ticker)
        if values is None or decision_index >= len(values):
            continue
        m6, m12 = values[decision_index]
        if not math.isfinite(float(m6)) or not math.isfinite(float(m12)):
            continue
        six_month[ticker] = float(m6)
        twelve_minus_one[ticker] = float(m12)
        momentum_by_ticker[ticker] = (float(m6), float(m12))
    model_percentiles = _percentiles(model_scores)
    six_percentiles = _percentiles(six_month)
    twelve_percentiles = _percentiles(twelve_minus_one)
    rows = []
    for row in ranked:
        ticker = row["ticker"]
        values = momentum_by_ticker.get(ticker)
        if values is None:
            continue
        m6, m12 = values
        if row["score"] <= 0 and m6 <= 0 and m12 <= 0:
            continue
        score = (
            0.50 * model_percentiles[ticker]
            + 0.25 * six_percentiles[ticker]
            + 0.25 * twelve_percentiles[ticker]
        )
        rows.append({
            "ticker": ticker,
            "score": float(score),
            "model_score": float(row["score"]),
            "momentum_6m": m6,
            "momentum_12_1": m12,
            "volatility": float(row["volatility"]),
            "features": np.append(np.asarray(row["features"], dtype=float), [m6, m12]),
        })
    rows.sort(key=lambda item: (-item["score"], item["ticker"]))
    return rows[: previous.MAX_CANDIDATES]


def _local_weights(candidates: list[dict]) -> dict[str, float]:
    return {
        row["ticker"]: min(
            MAX_POSITION_WEIGHT,
            base.TARGET_DAILY_RISK / max(float(row["volatility"]), 0.005),
        )
        for row in candidates[:MAX_POSITIONS]
    }


def _run(market: dict, panels: dict, calendar: list[date], liquid: dict,
         pit_days: list[date], snapshots: dict, momentum: dict) -> dict:
    daily_returns, quarantined = previous._returns_by_symbol(market)
    holdings = {name: {} for name in STRATEGIES[:4]}
    turnovers = {name: [] for name in STRATEGIES}
    returns = {f"{name}_{bps}bp": [] for name in STRATEGIES for bps in COST_BPS}
    balances = {key: STARTING_CAPITAL for key in returns}
    days = []
    rebalances = []
    model = None
    last_fit_position = -previous.FIT_EVERY_DAYS
    api_disabled = False
    api_error = ""
    api_calls = api_successes = 0
    api_spend = 0.0
    missing_held_bars = {name: 0 for name in STRATEGIES[:4]}
    candidate_counts = []
    first_calendar_index = base.TRAIN_CALENDAR_INDEX[calendar[0]]
    if first_calendar_index == 0:
        raise base.ResearchError("首次回测日期前缺少可用日线，无法避免同收盘价前视")

    feature_names = previous.FEATURE_NAMES + ("动量6个月", "动量12减1个月")
    previous.FEATURE_NAMES = feature_names
    for position, day in enumerate(calendar):
        days.append(day)
        gross_by_day = {}
        for name in STRATEGIES[:4]:
            gross = 0.0
            for ticker, weight in holdings[name].items():
                value = daily_returns.get(ticker, {}).get(day)
                if value is None:
                    missing_held_bars[name] += 1
                    value = 0.0
                gross += weight * value
            gross_by_day[name] = gross
        api_cost = 0.0
        if position % previous.REBALANCE_DAYS == 0:
            decision_day = base.TRAIN_CALENDAR[first_calendar_index + position - 1]
            if model is None or position - last_fit_position >= previous.FIT_EVERY_DAYS:
                train_x, train_y = base._training_rows(panels, decision_day, pit_days, snapshots)
                model = base._fit_model(train_x, train_y)
                last_fit_position = position
            decision_index = base.TRAIN_CALENDAR_INDEX[decision_day]
            ranked_full = previous._ranked_candidates(model, panels, decision_day, decision_index, None)
            ranked_liquid = previous._ranked_candidates(model, panels, decision_day, decision_index, liquid)
            full_new, _positions, _ranked = base._weights_for(model, panels, decision_day, pit_days, snapshots)
            stable = [
                row for row in ranked_liquid
                if row["score"] > 0 and row["features"][3] > 0 and row["features"][5] > 0
            ]
            composite = _composite_candidates(ranked_full, momentum, decision_index)
            local_new = _local_weights(composite)

            turnover_values = {
                STRATEGIES[0]: previous._turnover(holdings[STRATEGIES[0]], full_new),
                STRATEGIES[1]: previous._turnover(holdings[STRATEGIES[1]], previous._risk_weights(stable)),
                STRATEGIES[2]: previous._turnover(holdings[STRATEGIES[2]], local_new),
            }
            holdings[STRATEGIES[0]] = full_new
            holdings[STRATEGIES[1]] = previous._risk_weights(stable)
            holdings[STRATEGIES[2]] = local_new

            ai_new = {}
            risk_score = None
            candidate_count = 0
            if not api_disabled and composite:
                try:
                    api_calls += 1
                    ai_new, risk_score, api_cost, candidate_count = previous._deepseek_weights(
                        len(rebalances) + 1, composite
                    )
                    api_successes += 1
                    api_spend += api_cost
                except (deepseek_service.DeepSeekError, ValueError) as error:
                    api_disabled = True
                    api_error = str(error)
            turnover_values[STRATEGIES[3]] = previous._turnover(holdings[STRATEGIES[3]], ai_new)
            holdings[STRATEGIES[3]] = ai_new
            for name in STRATEGIES[:4]:
                turnovers[name].append(turnover_values[name])
            turnovers[STRATEGIES[4]].append(1.0 if position == 0 else 0.0)
            turnovers[STRATEGIES[5]].append(1.0 if position == 0 else 0.0)
            candidate_counts.append(candidate_count)
            rebalances.append({
                "execution_date": day.isoformat(),
                "decision_date": decision_day.isoformat(),
                "model_positions": [
                    {"ticker": ticker, "weight": round(weight, 6)}
                    for ticker, weight in sorted(full_new.items())
                ],
                "composite_positions": [
                    {"ticker": ticker, "weight": round(weight, 6)}
                    for ticker, weight in sorted(local_new.items())
                ],
                "deepseek_positions": [
                    {"ticker": ticker, "weight": round(weight, 6)}
                    for ticker, weight in sorted(ai_new.items())
                ],
                "deepseek_risk_score": risk_score,
                "deepseek_cost_usd": api_cost,
                "deepseek_candidates": candidate_count,
                "composite_candidates": len(composite),
            })
            if len(rebalances) % 6 == 0:
                print(
                    f"已完成 {len(rebalances)} / 72 次调仓；DeepSeek 成功 {api_successes} 次；"
                    f"本轮费用 ${api_spend:.6f}。",
                    flush=True,
                )
        else:
            for name in STRATEGIES[:4]:
                turnovers[name].append(0.0)
            turnovers[STRATEGIES[4]].append(0.0)
            turnovers[STRATEGIES[5]].append(0.0)

        for name in STRATEGIES:
            gross = daily_returns.get(name, {}).get(day, 0.0) if name in STRATEGIES[4:] else gross_by_day[name]
            turnover = turnovers[name][-1]
            for bps in COST_BPS:
                key = f"{name}_{bps}bp"
                fee = api_cost if name == STRATEGIES[3] else 0.0
                end_balance = balances[key] * (1.0 + gross) * (1.0 - turnover * bps / 10000.0) - fee
                daily_return = end_balance / balances[key] - 1.0
                balances[key] = end_balance
                returns[key].append(daily_return)

    return {
        "days": days,
        "returns": returns,
        "turnover": turnovers,
        "rebalances": rebalances,
        "api_calls": api_calls,
        "api_successes": api_successes,
        "api_spend": api_spend,
        "api_disabled": api_disabled,
        "api_error": api_error,
        "missing_held_bars": missing_held_bars,
        "mean_ai_candidate_count": float(np.mean(candidate_counts)) if candidate_counts else 0.0,
        "quarantined_price_jumps": quarantined,
    }


def _period_metrics(sim: dict, start: date, end: date) -> dict:
    return {
        name: {
            f"{bps}bp": previous._period_stats(
                sim["days"], sim["returns"][f"{name}_{bps}bp"], start, end,
                sim["turnover"][name], bps,
            )
            for bps in COST_BPS
        }
        for name in STRATEGIES
    }


def run() -> object:
    raise RuntimeError(
        "此旧版模拟器未计算持仓期间的权重漂移，历史收益已作废；请勿重新运行或用于选型。"
    )
    if OUTPUT.exists():
        raise RuntimeError("本版本结果已存在；为避免重复 API 费用和事后调参，已停止")
    if not deepseek_service.configured():
        raise RuntimeError("未配置 DeepSeek；没有发起回测或外部请求")
    usage_before = deepseek_service.usage()
    if usage_before.get("remainingUsd") is None or usage_before["remainingUsd"] <= 0:
        raise RuntimeError("DeepSeek 费用余额不可用或已达到上限；没有发起外部请求")

    print("读取嘉信本地日线缓存，构造生产链路使用的长周期动量特征。", flush=True)
    market, source_counts = base.load_market()
    full_calendar = base.TRAIN_CALENDAR
    calendar = sorted(row["date"] for row in market["SPY"] if row["date"] >= START)
    if not calendar:
        raise base.ResearchError("指定日期后没有可用 SPY 交易日")
    base.make_features = previous._fast_make_features
    panels = base._make_panels(market)
    liquid = previous._liquid_masks(market, full_calendar)
    pit_days, snapshots = base._load_pit()
    momentum = _long_momentum_features(market, full_calendar)
    print("本地特征已完成；开始复刻模型、复合排序与 DeepSeek 匿名模拟。", flush=True)
    sim = _run(market, panels, calendar, liquid, pit_days, snapshots, momentum)
    end = calendar[-1]
    periods = {
        "全区间": (START, end),
        "开发窗一": DEVELOPMENT_WINDOWS[0],
        "开发窗二": DEVELOPMENT_WINDOWS[1],
        "冻结留出": (HOLDOUT_START, end),
    }
    metrics = {name: _period_metrics(sim, start, stop) for name, (start, stop) in periods.items()}
    usage_after = deepseek_service.usage()
    result = {
        "name": "AI QuantAxis 生产复合排序与 DeepSeek 匿名策略回测",
        "model_version": f"{base.MODEL_VERSION}+COMPOSITE-MOMENTUM-1.0",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "requested_period": {"start": START.isoformat(), "end": end.isoformat()},
        "effective_period": {"start": calendar[0].isoformat(), "end": end.isoformat(), "sessions": len(calendar)},
        "rules": {
            "signal_to_execution": "只用前一交易日收盘数据生成信号，当日收盘调仓；调仓日收益计入旧持仓",
            "rebalance_sessions": previous.REBALANCE_DAYS,
            "model_refit_sessions": previous.FIT_EVERY_DAYS,
            "candidate_ranking": "复刻生产候选排序：模型横截面排名 50%、6 个月动量 25%、12 减 1 个月动量 25%",
            "deepseek_inputs": "每轮随机匿名代码，发送技术短周期与长周期数值及本地复合排名；不发送真实代码、日期、公司、账户、财报或新闻",
            "deepseek_risk": "模型返回风险分数与权重；本地校验结构、候选编号、单股 20% 与组合 100% 上限，风险分数按比例缩小总敞口",
            "max_positions": MAX_POSITIONS,
            "max_position_weight": MAX_POSITION_WEIGHT,
            "max_gross_exposure": 1.0,
            "cost_bps_each_way": list(COST_BPS),
            "starting_capital_usd": STARTING_CAPITAL,
        },
        "deepseek": {
            "model": usage_after.get("model", "deepseek-flash"),
            "blind_input": True,
            "sent_real_ticker_or_date": False,
            "candidate_limit_per_call": previous.MAX_CANDIDATES,
            "calls": sim["api_calls"],
            "successful_calls": sim["api_successes"],
            "run_cost_usd": round(sim["api_spend"], 6),
            "usage_before_usd": usage_before.get("spentUsd"),
            "usage_after_usd": usage_after.get("spentUsd"),
            "hard_cap_usd": usage_after.get("capUsd"),
            "mean_candidate_count": sim["mean_ai_candidate_count"],
            "failure": sim["api_error"],
            "interpretation": "当前 DeepSeek 模型对历史匿名数值作反事实决策，不是历史时点保存的模型版本，不能视为独立样本外成绩。",
        },
        "data_quality": {
            "model_universe_size": len(panels),
            "point_in_time_universe_available": bool(pit_days),
            "delisted_returns_available": False,
            "corporate_action_adjustment": base._schwab_adjustment_mode(),
            "total_return_includes_dividends": False,
            "quarantined_upward_jumps_over_11x": sim["quarantined_price_jumps"],
            "historical_source_counts": source_counts,
            "missing_held_bars": sim["missing_held_bars"],
            "notes": [
                "历史股票池仍缺完整历史成分与退市回报，存在幸存者偏差。",
                "价格收益按拆股调整，不含股息总回报。",
                "DeepSeek 使用匿名技术数值，没有历史时点存档；其历史决策可能含模型知识前视。",
                "最终留出区间已在旧结果中展示，本次只作诊断，不是全新未触碰的样本外验证。",
                "该回测只覆盖日线持仓，不包含分钟级交易、财报或新闻因子。",
            ],
        },
        "metrics": metrics,
        "rebalances": sim["rebalances"],
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果：{OUTPUT}", flush=True)
    print(f"股票数 {len(panels)}；DeepSeek {sim['api_successes']}/{sim['api_calls']} 次；本轮费用 ${sim['api_spend']:.6f}", flush=True)
    for period, table in metrics.items():
        print(period, flush=True)
        for name in STRATEGIES:
            item = table[name]["5bp"]
            print(f"  {name}：年化 {item['cagr']:.4%}；最大回撤 {item['max_drawdown']:.2%}；夏普 {item['sharpe']:.3f}", flush=True)
    return OUTPUT


if __name__ == "__main__":
    try:
        run()
    except (base.ResearchError, deepseek_service.DeepSeekError, OSError, RuntimeError, ValueError) as error:
        print(f"回测中止：{error}", file=sys.stderr)
        raise SystemExit(1)
