from __future__ import annotations

import json
import math
import random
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

import deepseek_service
import us_largecap_model as base


START = date(2020, 11, 1)
DEVELOPMENT_WINDOWS = (
    (date(2020, 11, 1), date(2022, 10, 31)),
    (date(2022, 11, 1), date(2024, 10, 31)),
)
HOLDOUT_START = date(2024, 11, 1)
REBALANCE_DAYS = 21
FIT_EVERY_DAYS = 63
MIN_PRICE = 5.0
MIN_AVERAGE_DOLLAR_VOLUME = 20_000_000.0
MAX_CANDIDATES = 25
MAX_POSITIONS = 5
MAX_POSITION_WEIGHT = 0.20
STARTING_CAPITAL = 100_000.0
COST_BPS = (5, 10)
FEATURE_NAMES = (
    "动量1日", "动量5日", "动量20日", "动量60日", "偏离20日均线", "偏离60日均线",
    "20日波动率", "短期波动率", "成交量偏离", "距20日高点回撤",
)
OUTPUT = RESULTS / "ai_quantaXis_backtest_20201101_20261030_v1.json"
OLD_RESULT = RESULTS / "robust_stock_backtest_20201101_20261030_schwab_clean_v3.json"


def _fast_make_features(rows: list[dict], calendar: list[date] | None = None) -> tuple[dict, dict]:
    by_day = {row["date"]: row for row in rows}
    days = calendar or sorted(by_day)
    closes = np.full(len(days), np.nan, dtype=float)
    volumes = np.full(len(days), np.nan, dtype=float)
    present = np.zeros(len(days), dtype=bool)
    calendar_index = {day: index for index, day in enumerate(days)}
    for day, row in by_day.items():
        index = calendar_index.get(day)
        if index is not None:
            closes[index] = float(row["close"])
            volumes[index] = float(row["volume"])
            present[index] = True
    if len(days) <= base.FEATURE_DAYS:
        return {}, {}
    adjacent = present[1:] & present[:-1] & (closes[:-1] > 0)
    ratios = np.ones(len(days) - 1, dtype=float)
    np.divide(closes[1:], closes[:-1], out=ratios, where=adjacent)
    quarantined = np.flatnonzero(adjacent & (ratios > 11.0)) + 1
    present[quarantined] = False
    missing_prefix = np.concatenate(([0], np.cumsum(~present, dtype=np.int64)))

    indexes = np.arange(base.FEATURE_DAYS, len(days))
    valid = present[indexes] & (
        missing_prefix[indexes + 1] - missing_prefix[indexes - base.FEATURE_DAYS] == 0
    )
    indexes = indexes[valid]
    if not len(indexes):
        return {}, {}
    close20 = np.lib.stride_tricks.sliding_window_view(closes, 20)
    close60 = np.lib.stride_tricks.sliding_window_view(closes, 60)
    volume20 = np.lib.stride_tricks.sliding_window_view(volumes, 20)
    daily_returns = closes[1:] / closes[:-1] - 1.0
    return20 = np.lib.stride_tricks.sliding_window_view(daily_returns, 20)
    returns_for_features = return20[indexes - 20]
    prices = closes[indexes]
    means20 = np.mean(close20[indexes - 19], axis=1)
    means60 = np.mean(close60[indexes - 59], axis=1)
    mean_volume20 = np.mean(volume20[indexes - 19], axis=1)
    values = np.column_stack((
        prices / closes[indexes - 1] - 1.0,
        prices / closes[indexes - 5] - 1.0,
        prices / closes[indexes - 20] - 1.0,
        prices / closes[indexes - 60] - 1.0,
        prices / means20 - 1.0,
        prices / means60 - 1.0,
        np.std(returns_for_features, axis=1, ddof=1),
        np.std(returns_for_features[:, -5:], axis=1, ddof=1),
        np.where(mean_volume20 <= 0, 0.0, volumes[indexes] / mean_volume20 - 1.0),
        np.max(close20[indexes - 19], axis=1) / prices - 1.0,
    ))
    finite = np.isfinite(values).all(axis=1)
    indexes = indexes[finite]
    values = values[finite].astype(np.float32)
    features = {days[index]: row for index, row in zip(indexes, values)}

    label_indexes = indexes[
        (indexes % base.TRAIN_SAMPLE_INTERVAL == 0)
        & (indexes + base.REBALANCE_DAYS < len(days))
    ]
    label_valid = (
        missing_prefix[label_indexes + base.REBALANCE_DAYS + 1]
        - missing_prefix[label_indexes] == 0
    )
    label_indexes = label_indexes[label_valid]
    labels = {
        days[index]: (
            float(closes[index + base.REBALANCE_DAYS] / closes[index] - 1.0),
            days[index + base.REBALANCE_DAYS],
        )
        for index in label_indexes
    }
    return features, labels


def _liquid_masks(market: dict, calendar: list[date]) -> dict[str, np.ndarray]:
    calendar_index = {day: index for index, day in enumerate(calendar)}
    window = np.ones(20, dtype=float)
    result = {}
    for ticker, rows in market.items():
        closes = np.full(len(calendar), np.nan, dtype=float)
        volumes = np.full(len(calendar), np.nan, dtype=float)
        for row in rows:
            index = calendar_index.get(row["date"])
            if index is not None:
                closes[index] = float(row["close"])
                volumes[index] = float(row["volume"])
        dollar_volume = closes * volumes
        valid = np.isfinite(dollar_volume) & np.isfinite(closes) & (closes > 0) & (volumes > 0)
        sums = np.convolve(np.where(valid, dollar_volume, 0.0), window, mode="valid")
        counts = np.convolve(valid.astype(float), window, mode="valid")
        mask = np.zeros(len(calendar), dtype=bool)
        mask[19:] = (
            (counts == 20)
            & (closes[19:] >= MIN_PRICE)
            & (sums / 20.0 >= MIN_AVERAGE_DOLLAR_VOLUME)
        )
        result[ticker] = mask
    return result


def _training_rows_liquid(panels: dict, asof: date, pit_days: list[date],
                          snapshots: dict, liquid: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    asof_index = base.TRAIN_CALENDAR_INDEX.get(asof)
    if asof_index is None:
        raise base.ResearchError("训练日期不在嘉信 SPY 交易日历中")
    first_index = max(0, asof_index - base.TRAINING_LOOKBACK_SESSIONS)
    by_day: dict[date, list[tuple[np.ndarray, float]]] = {}
    for ticker, panel in panels.items():
        ticker_liquid = liquid.get(ticker)
        if ticker_liquid is None:
            continue
        for day in panel["training_days"]:
            day_index = base.TRAIN_CALENDAR_INDEX.get(day)
            if day_index is None or day_index < first_index or day_index >= asof_index:
                continue
            if not ticker_liquid[day_index]:
                continue
            values = panel["features"].get(day)
            label = panel["labels"].get(day)
            if values is None or label is None or label[1] > asof:
                continue
            members = base._members_on(day, pit_days, snapshots)
            if members is not None and ticker not in members:
                continue
            by_day.setdefault(day, []).append((values, label[0]))
    xs, ys = [], []
    for observations in by_day.values():
        if len(observations) < base.MIN_CROSS_SECTION:
            continue
        raw = np.asarray([item[1] for item in observations], dtype=float)
        order = np.argsort(raw, kind="mergesort")
        sorted_returns = raw[order]
        sorted_ranks = np.empty(len(raw), dtype=float)
        start = 0
        while start < len(raw):
            end = start + 1
            while end < len(raw) and sorted_returns[end] == sorted_returns[start]:
                end += 1
            rank = ((start + end - 1) / 2 + 0.5) / len(raw) - 0.5
            sorted_ranks[start:end] = rank
            start = end
        ranks = np.empty(len(raw), dtype=float)
        ranks[order] = sorted_ranks
        xs.extend(item[0] for item in observations)
        ys.extend(ranks.tolist())
    if len(xs) < 500:
        raise base.ResearchError("流动性过滤后历史训练样本少于 500 条")
    return np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)


def _ranked_candidates(model, panels: dict, day: date, day_index: int,
                       liquid: dict[str, np.ndarray] | None) -> list[dict]:
    tickers, features = [], []
    for ticker, panel in panels.items():
        values = panel["features"].get(day)
        if values is None:
            continue
        if liquid is not None:
            mask = liquid.get(ticker)
            if mask is None or not mask[day_index]:
                continue
        tickers.append(ticker)
        features.append(values)
    if not features:
        return []
    matrix = np.asarray(features, dtype=float)
    predictions = model.predict(matrix)
    ranked = [
        {"ticker": ticker, "score": float(score), "volatility": float(values[6]), "features": values}
        for ticker, score, values in zip(tickers, predictions, matrix)
        if math.isfinite(float(score))
    ]
    ranked.sort(key=lambda row: row["score"], reverse=True)
    return ranked


def _local_weights(ranked: list[dict], inverse_volatility: bool,
                   require_positive: bool = False) -> dict[str, float]:
    eligible = [row for row in ranked if row["score"] > 0] if require_positive else ranked
    selected = eligible[:MAX_POSITIONS]
    if not selected:
        return {}
    if not inverse_volatility:
        return {row["ticker"]: MAX_POSITION_WEIGHT for row in selected}
    raw = [1.0 / max(row["volatility"], 0.005) for row in selected]
    total = sum(raw)
    return {
        row["ticker"]: min(MAX_POSITION_WEIGHT, weight / total)
        for row, weight in zip(selected, raw)
    }


def _deepseek_weights(day_number: int, ranked: list[dict]) -> tuple[dict[str, float], float, float, int]:
    eligible = ranked[:MAX_CANDIDATES]
    if not eligible:
        return {}, 0.0, 0.0, 0
    random.Random(day_number * 7919).shuffle(eligible)
    id_to_ticker = {}
    payload = []
    for index, row in enumerate(eligible, start=1):
        asset_id = f"R{index:02d}"
        id_to_ticker[asset_id] = row["ticker"]
        payload.append({
            "asset_id": asset_id,
            "local_rank_score": round(row["score"], 5),
            "features": {
                name: round(float(value), 5)
                for name, value in zip(FEATURE_NAMES, row["features"])
            },
        })
    system = (
        "你只负责匿名模拟组合决策。只按输入的数值判断，不使用现实证券知识，不索取或输出代码、公司名、日期、账户资料或真实订单。"
        "严格返回 JSON 对象，不要附加正文。"
    )
    prompt = (
        "这些是未知编号的股票量化特征。请独立挑选未来 21 个交易日的模拟持仓并评估组合风险；不确定时可以空仓。"
        "编号在每轮随机重排，不代表现实代码。不要尝试识别资产。"
        "只允许使用输入编号，最多选择 5 个，每个权重在 0 到 0.2 之间，组合总权重不超过 1。"
        "风险分数必须在 0 到 1 之间；风险分数越高，组合最终仓位会被本地系统按 1 减风险分数缩小。"
        "严格按格式返回：{\"portfolio_risk_score\":0.0,\"positions\":[{\"asset_id\":\"R01\",\"weight\":0.2}]}。"
        f"\n数值：{json.dumps(payload, ensure_ascii=False, separators=(',', ':'))}"
    )
    response = deepseek_service.complete(
        prompt, system, max_tokens=512, structured=True, thinking_enabled=False
    )
    try:
        data = json.loads(response.get("text") or "")
    except (TypeError, json.JSONDecodeError):
        raise ValueError("DeepSeek 返回内容不是有效 JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("positions"), list):
        raise ValueError("DeepSeek 返回结构无效")
    risk = data.get("portfolio_risk_score")
    if isinstance(risk, bool) or not isinstance(risk, (int, float)) or not math.isfinite(risk) or not 0 <= risk <= 1:
        raise ValueError("DeepSeek 风险分数无效")
    if len(data["positions"]) > MAX_POSITIONS:
        raise ValueError("DeepSeek 持仓数量超限")
    by_id = {}
    for row in data["positions"]:
        if not isinstance(row, dict):
            raise ValueError("DeepSeek 持仓结构无效")
        asset_id, weight = row.get("asset_id"), row.get("weight")
        if asset_id not in id_to_ticker or asset_id in by_id:
            raise ValueError("DeepSeek 返回未知或重复编号")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight):
            raise ValueError("DeepSeek 权重无效")
        if not 0 <= weight <= MAX_POSITION_WEIGHT:
            raise ValueError("DeepSeek 权重超限")
        if weight > 0:
            by_id[asset_id] = float(weight)
    total = sum(by_id.values())
    if total > 1.0 + 1e-8:
        raise ValueError("DeepSeek 组合总权重超限")
    scale = max(0.0, 1.0 - float(risk))
    weights = {id_to_ticker[key]: value * scale for key, value in by_id.items()}
    return weights, float(risk), float(response.get("costUsd") or 0.0), len(eligible)


def _returns_by_symbol(market: dict) -> tuple[dict[str, dict[date, float]], int]:
    result, quarantined = {}, 0
    for ticker, rows in market.items():
        series = {}
        for previous, current in zip(rows, rows[1:]):
            if previous["close"] <= 0:
                continue
            ratio = current["close"] / previous["close"]
            if ratio > 11.0:
                quarantined += 1
                continue
            series[current["date"]] = float(ratio - 1.0)
        result[ticker] = series
    return result, quarantined


def _turnover(old: dict, new: dict) -> float:
    return sum(abs(new.get(ticker, 0.0) - old.get(ticker, 0.0))
               for ticker in set(old) | set(new))


def _period_stats(days: list[date], returns: list[float], start: date, end: date,
                  turnover: list[float], bps: int) -> dict:
    indexes = [i for i, day in enumerate(days) if start <= day <= end]
    return base._stats(
        [days[i] for i in indexes], [returns[i] for i in indexes],
        [turnover[i] for i in indexes], bps,
    )


def _run_simulation(market: dict, panels: dict, calendar: list[date], liquid: dict[str, np.ndarray],
                    pit_days: list[date], snapshots: dict) -> dict:
    daily_returns, quarantined = _returns_by_symbol(market)
    strategies = ("旧阈值对照", "修复排名模型", "DeepSeek匿名策略", "SPY", "QQQ")
    holdings = {name: {} for name in strategies[:3]}
    turnover_rows = {name: [] for name in strategies}
    returns = {f"{name}_{bps}bp": [] for name in strategies for bps in COST_BPS}
    balances = {key: STARTING_CAPITAL for key in returns}
    days, rebalances = [], []
    model = None
    last_fit_position = -FIT_EVERY_DAYS
    api_disabled = False
    api_error = ""
    api_calls = api_successes = 0
    api_spend = 0.0
    missing_held_bars = {name: 0 for name in strategies[:3]}
    candidate_counts = []
    first_calendar_index = base.TRAIN_CALENDAR_INDEX[calendar[0]]
    if first_calendar_index == 0:
        raise base.ResearchError("首次回测日期前缺少可用日线，无法避免同收盘价前视")

    for position, day in enumerate(calendar):
        days.append(day)
        strategy_gross_by_day = {}
        for name in strategies[:3]:
            gross = 0.0
            for ticker, weight in holdings[name].items():
                value = daily_returns.get(ticker, {}).get(day)
                if value is None:
                    missing_held_bars[name] += 1
                    value = 0.0
                gross += weight * value
            strategy_gross_by_day[name] = gross
        api_cost = 0.0
        if position % REBALANCE_DAYS == 0:
            decision_day = base.TRAIN_CALENDAR[first_calendar_index + position - 1]
            if model is None or position - last_fit_position >= FIT_EVERY_DAYS:
                train_x, train_y = _training_rows_liquid(
                    panels, decision_day, pit_days, snapshots, liquid
                )
                model = base._fit_model(train_x, train_y)
                last_fit_position = position
            decision_index = first_calendar_index + position - 1
            ranked_all = _ranked_candidates(model, panels, decision_day, decision_index, None)
            ranked_liquid = _ranked_candidates(model, panels, decision_day, decision_index, liquid)
            full_new = _local_weights(ranked_all, inverse_volatility=True, require_positive=True)
            liquid_new = _local_weights(ranked_liquid, inverse_volatility=False)
            turnover_rows["旧阈值对照"].append(_turnover(holdings["旧阈值对照"], full_new))
            turnover_rows["修复排名模型"].append(_turnover(holdings["修复排名模型"], liquid_new))
            holdings["旧阈值对照"] = full_new
            holdings["修复排名模型"] = liquid_new

            risk_score = None
            ai_new = {}
            candidate_count = 0
            if not api_disabled and ranked_liquid:
                try:
                    api_calls += 1
                    ai_new, risk_score, api_cost, candidate_count = _deepseek_weights(
                        len(rebalances) + 1, ranked_liquid
                    )
                    api_successes += 1
                    api_spend += api_cost
                except (deepseek_service.DeepSeekError, ValueError) as error:
                    api_disabled = True
                    api_error = str(error)
            turnover_rows["DeepSeek匿名策略"].append(
                _turnover(holdings["DeepSeek匿名策略"], ai_new)
            )
            holdings["DeepSeek匿名策略"] = ai_new
            candidate_counts.append(candidate_count)
            rebalances.append({
                "execution_date": day.isoformat(),
                "decision_date": decision_day.isoformat(),
                "local_positions": [
                    {"ticker": row["ticker"], "weight": round(liquid_new[row["ticker"]], 6)}
                    for row in ranked_liquid[:MAX_POSITIONS]
                    if row["ticker"] in liquid_new
                ],
                "deepseek_positions": [
                    {"ticker": ticker, "weight": round(weight, 6)}
                    for ticker, weight in sorted(ai_new.items())
                ],
                "deepseek_risk_score": risk_score,
                "deepseek_cost_usd": api_cost,
                "deepseek_candidates": candidate_count,
                "local_candidates": len(ranked_liquid),
            })
            if len(rebalances) % 6 == 0:
                print(
                    f"已完成 {len(rebalances)} / 72 次调仓；DeepSeek 成功 {api_successes} 次；"
                    f"本轮费用 ${api_spend:.6f}。",
                    flush=True,
                )
        else:
            for name in strategies[:3]:
                turnover_rows[name].append(0.0)
        for name in strategies[3:]:
            turnover_rows[name].append(1.0 if position == 0 else 0.0)

        # 基准与股票策略的收益逐项计算，信号在前一收盘生成，交易按当日收盘记成本。
        for name in strategies:
            if name == "SPY" or name == "QQQ":
                gross = daily_returns.get(name, {}).get(day, 0.0)
            else:
                gross = strategy_gross_by_day[name]
            turnover = turnover_rows[name][-1]
            for bps in COST_BPS:
                key = f"{name}_{bps}bp"
                trade_factor = (1.0 + gross) * (1.0 - turnover * bps / 10000.0)
                fee = api_cost if name == "DeepSeek匿名策略" else 0.0
                end_balance = balances[key] * trade_factor - fee
                daily_return = end_balance / balances[key] - 1.0
                balances[key] = end_balance
                returns[key].append(daily_return)

    return {
        "days": days, "returns": returns, "turnover": turnover_rows,
        "rebalances": rebalances, "api_calls": api_calls,
        "api_successes": api_successes, "api_spend": api_spend,
        "api_disabled": api_disabled, "api_error": api_error,
        "missing_held_bars": missing_held_bars,
        "mean_ai_candidate_count": float(np.mean(candidate_counts)) if candidate_counts else 0.0,
        "quarantined_price_jumps": quarantined,
    }


def _stats_by_period(sim: dict, start: date, end: date) -> dict:
    output = {}
    for name in ("旧阈值对照", "修复排名模型", "DeepSeek匿名策略", "SPY", "QQQ"):
        output[name] = {
            f"{bps}bp": _period_stats(
                sim["days"], sim["returns"][f"{name}_{bps}bp"], start, end,
                sim["turnover"][name], bps,
            ) for bps in COST_BPS
        }
    return output


def run() -> Path:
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

    print("读取嘉信本地日线缓存并构造历史特征。", flush=True)
    market, source_counts = base.load_market()
    calendar = sorted(row["date"] for row in market["SPY"] if row["date"] >= START)
    if not calendar:
        raise base.ResearchError("指定日期后没有可用 SPY 交易日")
    print(f"已读取 {len(market)} 个代码；正在构造滚动特征和流动性筛选。", flush=True)
    base.make_features = _fast_make_features
    panels = base._make_panels(market)
    liquid = _liquid_masks(market, base.TRAIN_CALENDAR)
    pit_days, snapshots = base._load_pit()
    print("本地数据准备完成；开始逐时点训练，并调用 DeepSeek 进行匿名反事实选股。", flush=True)
    sim = _run_simulation(market, panels, calendar, liquid, pit_days, snapshots)
    end = calendar[-1]
    periods = {
        "全区间": (START, end),
        "开发窗一": DEVELOPMENT_WINDOWS[0],
        "开发窗二": DEVELOPMENT_WINDOWS[1],
        "冻结留出": (HOLDOUT_START, end),
    }
    metrics = {name: _stats_by_period(sim, start, stop) for name, (start, stop) in periods.items()}
    usage_after = deepseek_service.usage()
    old_result = json.loads(OLD_RESULT.read_text(encoding="utf-8")) if OLD_RESULT.exists() else {}
    result = {
        "name": "AI QuantAxis 流动性筛选与 DeepSeek 匿名组合回测",
        "model_version": f"{base.MODEL_VERSION}+AI-QS-LIQUID-1.0",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "requested_period": {"start": START.isoformat(), "end": end.isoformat()},
        "effective_period": {"start": calendar[0].isoformat(), "end": end.isoformat(), "sessions": len(calendar)},
        "rules": {
            "signal_to_execution": "只用前一交易日收盘数据生成信号，当日收盘调仓；调仓日收益计入旧持仓",
            "rebalance_sessions": REBALANCE_DAYS,
            "model_refit_sessions": FIT_EVERY_DAYS,
            "training_universe": f"历史当日股价至少 {MIN_PRICE:.0f} 美元，且过去 20 个交易日平均成交额至少 {MIN_AVERAGE_DOLLAR_VOLUME:.0f} 美元",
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
            "candidate_limit_per_call": MAX_CANDIDATES,
            "calls": sim["api_calls"],
            "successful_calls": sim["api_successes"],
            "run_cost_usd": round(sim["api_spend"], 6),
            "usage_before_usd": usage_before.get("spentUsd"),
            "usage_after_usd": usage_after.get("spentUsd"),
            "hard_cap_usd": usage_after.get("capUsd"),
            "mean_candidate_count": sim["mean_ai_candidate_count"],
            "failure": sim["api_error"],
            "interpretation": "当前模型对历史数据作匿名反事实选择，不是历史时点保存的 DeepSeek 模型版本，可能存在模型知识前视；不作为独立有效样本外成绩。",
        },
        "data_quality": {
            "model_universe_size": len(panels),
            "liquid_universe_latest_count": int(sum(mask[-1] for mask in liquid.values())),
            "point_in_time_universe_available": bool(pit_days),
            "delisted_returns_available": False,
            "corporate_action_adjustment": base._schwab_adjustment_mode(),
            "total_return_includes_dividends": False,
            "quarantined_upward_jumps_over_11x": sim["quarantined_price_jumps"],
            "historical_source_counts": source_counts,
            "missing_held_bars": sim["missing_held_bars"],
            "notes": [
                "历史股票池仍来自当前挂牌目录，缺历史成分与退市回报，存在幸存者偏差。",
                "输入 DeepSeek 的资产编号每轮重排，不发送真实股票代码、公司名、日期、财报或新闻；数值模式仍可能被推断识别。",
                "使用拆股调整价格收益，不含股息总回报；跳空超过 11 倍的上行数据点隔离。",
                "期权历史报价不足，没有把期权纳入收益。",
                "冻结留出区间曾在旧版结果中展示；本次结果是修复候选的复测，不宣称全新未触碰留出。",
            ],
        },
        "metrics": metrics,
        "rebalances": sim["rebalances"],
        "old_baseline_reference": {
            "model_version": old_result.get("model_version"),
            "final_holdout": old_result.get("final_holdout"),
        },
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果：{OUTPUT}", flush=True)
    print(f"数据：{len(panels)} 只股票；{calendar[0]} 至 {end}；DeepSeek 调用 {sim['api_successes']}/{sim['api_calls']}；本轮 API 费用 ${sim['api_spend']:.6f}", flush=True)
    for period, table in metrics.items():
        print(period, flush=True)
        for name in ("旧阈值对照", "修复排名模型", "DeepSeek匿名策略", "SPY", "QQQ"):
            item = table[name]["5bp"]
            print(f"  {name}：年化 {item['cagr']:.4%}；累计 {item['multiple']:.4f} 倍；最大回撤 {item['max_drawdown']:.2%}；夏普 {item['sharpe']}", flush=True)
    return OUTPUT


if __name__ == "__main__":
    try:
        run()
    except Exception as error:
        print(f"回测失败：{type(error).__name__}: {error}", flush=True)
        raise SystemExit(1)
