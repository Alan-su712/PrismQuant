from __future__ import annotations

import json
import math
import random
import sys
from datetime import date
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
CONSOLE = ROOT / "console"
sys.path.insert(0, str(RESEARCH))
sys.path.insert(0, str(CONSOLE))

import deepseek_service
import us_largecap_model as local_model


START_DATE = date(2020, 11, 1)
REBALANCE_DAYS = local_model.REBALANCE_DAYS
FIT_EVERY_DAYS = 63
COSTS_BPS = (5, 10)
MAX_POSITIONS = local_model.TOP_K
MAX_POSITION_WEIGHT = 1.0 / MAX_POSITIONS
FEATURE_NAMES = (
    "动量1日", "动量5日", "动量20日", "动量60日", "偏离20日均线", "偏离60日均线",
    "20日波动率", "短期波动率", "成交量偏离", "距20日高点回撤",
)
OUTPUT = RESEARCH / "results" / "deepseek_blind_backtest_20201101_20261030_v3.json"


def _returns_by_symbol(market: dict) -> dict:
    result = {}
    for symbol, rows in market.items():
        series = {}
        for previous, current in zip(rows, rows[1:]):
            if previous["close"] > 0:
                series[current["date"]] = current["close"] / previous["close"] - 1.0
        result[symbol] = series
    return result


def _anonymous_candidates(model, panels: dict, day: date) -> tuple[list[dict], dict[str, str]]:
    candidates = []
    for symbol, panel in panels.items():
        features = panel["features"].get(day)
        if features is None:
            continue
        score = float(model.predict(features.reshape(1, -1))[0])
        if not math.isfinite(score) or score <= 0:
            continue
        candidates.append((symbol, features, score))

    random.Random(day.toordinal()).shuffle(candidates)
    mapping = {}
    payload = []
    for index, (symbol, features, score) in enumerate(candidates, start=1):
        asset_id = f"R{index:02d}"
        mapping[asset_id] = symbol
        payload.append({
            "asset_id": asset_id,
            "local_forecast_next_21_sessions": round(score, 5),
            "features": {
                name: round(float(value), 5)
                for name, value in zip(FEATURE_NAMES, features)
            },
        })
    return payload, mapping


def _deepseek_weights(day_number: int, candidates: list[dict], mapping: dict[str, str]) -> tuple[dict, float, float]:
    if not candidates:
        return {}, 0.0, 0.0
    system = (
        "你参与匿名随机模拟股市的盲测，只根据输入数值作决定。"
        "不要识别资产，不要使用现实公司知识，不要索取或输出证券代码、公司名、账户资料或真实订单。"
        "只返回符合用户格式的 json，并确保内容是有效的 JSON 对象。"
    )
    prompt = (
        "这是一组不对应现实证券的随机模拟市场序列。请只依据当前数值，为接下来的 21 个交易日选择模拟持仓并评估组合风险。"
        "资产编号每轮随机变化，不代表现实代码。不要推测现实身份；不确定时可以空仓。"
        "请严格只输出 json 对象，不要输出正文或 Markdown。格式示例："
        "{\"portfolio_risk_score\":0.0,\"positions\":[{\"asset_id\":\"R01\",\"weight\":0.2}]}。"
        f"本轮序号：{day_number}。最多选 {MAX_POSITIONS} 个输入编号；每个权重须在 0 到 {MAX_POSITION_WEIGHT:.1f} 之间；"
        "总权重不超过 1；风险分数必须在 0 到 1 之间。只使用输入编号和数值，不要附加文字。\n"
        f"数值：{json.dumps(candidates, ensure_ascii=False, separators=(',', ':'))}"
    )
    response = deepseek_service.complete(
        prompt, system, max_tokens=512, structured=True, thinking_enabled=False
    )
    response_text = str(response.get("text") or "")
    if not response_text.strip():
        raise ValueError("模型 json 输出为空")
    try:
        data = json.loads(response_text)
    except (TypeError, json.JSONDecodeError):
        raise ValueError("模型返回内容不是有效 JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("positions"), list):
        raise ValueError("模型返回结构无效")
    risk = data.get("portfolio_risk_score")
    if isinstance(risk, bool) or not isinstance(risk, (int, float)) or not 0 <= risk <= 1:
        raise ValueError("模型风险分数无效")
    if len(data["positions"]) > MAX_POSITIONS:
        raise ValueError("模型返回持仓数量超限")

    weights_by_id = {}
    for row in data["positions"]:
        if not isinstance(row, dict):
            raise ValueError("模型持仓结构无效")
        asset_id = row.get("asset_id")
        weight = row.get("weight")
        if asset_id not in mapping or asset_id in weights_by_id:
            raise ValueError("模型返回了未知或重复编号")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise ValueError("模型持仓权重无效")
        if not math.isfinite(weight) or weight < 0 or weight > MAX_POSITION_WEIGHT + 1e-9:
            raise ValueError("模型持仓权重超限")
        if weight:
            weights_by_id[asset_id] = float(weight)
    if sum(weights_by_id.values()) > 1.0 + 1e-8:
        raise ValueError("模型组合总权重超限")

    risk = float(risk)
    risk_cap = max(0.0, 1.0 - risk)
    total = sum(weights_by_id.values())
    scale = min(1.0, risk_cap / total) if total else 0.0
    weights = {mapping[asset_id]: weight * scale for asset_id, weight in weights_by_id.items()}
    return weights, risk, float(response.get("costUsd") or 0.0)


def _net_return(gross: float, turnover: float, costs_bps: int) -> float:
    return (1.0 + gross) * (1.0 - turnover * costs_bps / 10000.0) - 1.0


def _turnover(old: dict, new: dict) -> float:
    return sum(abs(new.get(symbol, 0.0) - old.get(symbol, 0.0))
               for symbol in set(old) | set(new))


def _stats(days: list[date], returns: list[float], turnovers: list[float], costs_bps: int) -> dict:
    return local_model._stats(days, returns, turnovers, costs_bps)


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("本次结果文件已存在；为避免重复产生 API 费用，已停止")
    if not deepseek_service.configured():
        raise RuntimeError("未配置 DeepSeek API 密钥")

    market, source_counts = local_model.load_market()
    calendar = sorted(row["date"] for row in market[local_model.BENCHMARK]
                      if row["date"] >= START_DATE)
    if not calendar:
        raise RuntimeError("指定日期后没有可用的 SPY 交易日")
    panels = local_model._make_panels(market)
    pit_days, snapshots = local_model._load_pit()
    daily_returns = _returns_by_symbol(market)

    local_weights = {}
    ai_weights = {}
    fit_model = None
    last_fit_index = -10_000
    api_disabled = False
    api_error = ""
    api_calls = 0
    api_successes = 0
    missing_held_bars = {"本地模型": 0, "DeepSeek": 0}
    dates = []
    returns = {
        "本地模型_5bp": [], "本地模型_10bp": [],
        "DeepSeek_5bp": [], "DeepSeek_10bp": [],
        "SPY_5bp": [], "SPY_10bp": [], "QQQ_5bp": [], "QQQ_10bp": [],
    }
    turnovers = {key: [] for key in returns}
    rebalances = []

    for index, day in enumerate(calendar):
        dates.append(day)
        gross = {"本地模型": 0.0, "DeepSeek": 0.0}
        for label, holdings in (("本地模型", local_weights), ("DeepSeek", ai_weights)):
            for symbol, weight in holdings.items():
                value = daily_returns.get(symbol, {}).get(day)
                if value is None:
                    missing_held_bars[label] += 1
                else:
                    gross[label] += weight * value

        turnover_local = 0.0
        turnover_ai = 0.0
        if index % REBALANCE_DAYS == 0:
            if fit_model is None or index - last_fit_index >= FIT_EVERY_DAYS:
                train_x, train_y = local_model._training_rows(panels, day, pit_days, snapshots)
                fit_model = local_model._fit_model(train_x, train_y)
                last_fit_index = index

            local_new, selected, _ranked = local_model._weights_for(
                fit_model, panels, day, pit_days, snapshots
            )
            turnover_local = _turnover(local_weights, local_new)
            local_weights = local_new

            risk_score = None
            call_cost = 0.0
            ai_error = ""
            ai_new = {}
            if not api_disabled:
                candidate_payload, id_to_symbol = _anonymous_candidates(fit_model, panels, day)
                if candidate_payload:
                    try:
                        api_calls += 1
                        ai_new, risk_score, call_cost = _deepseek_weights(
                            index // REBALANCE_DAYS + 1, candidate_payload, id_to_symbol
                        )
                        api_successes += 1
                    except (deepseek_service.DeepSeekError, ValueError) as error:
                        api_disabled = True
                        api_error = str(error)
                        ai_error = "DeepSeek 本轮失败，后续保持空仓"
            turnover_ai = _turnover(ai_weights, ai_new)
            ai_weights = ai_new
            rebalances.append({
                "date": day.isoformat(),
                "local_positions": [
                    {"symbol": row["ticker"], "weight": row["weight"]}
                    for row in selected
                ],
                "deepseek_positions": [
                    {"symbol": symbol, "weight": round(weight, 6)}
                    for symbol, weight in sorted(ai_weights.items())
                ],
                "deepseek_risk_score": risk_score,
                "deepseek_cost_usd": call_cost,
                "deepseek_error": ai_error,
                "local_gross_exposure": round(sum(local_weights.values()), 6),
                "deepseek_gross_exposure": round(sum(ai_weights.values()), 6),
            })

        for name, value, turnover in (
            ("本地模型", gross["本地模型"], turnover_local),
            ("DeepSeek", gross["DeepSeek"], turnover_ai),
        ):
            turnovers[f"{name}_5bp"].append(turnover)
            turnovers[f"{name}_10bp"].append(turnover)
            returns[f"{name}_5bp"].append(_net_return(value, turnover, 5))
            returns[f"{name}_10bp"].append(_net_return(value, turnover, 10))

        for symbol in ("SPY", "QQQ"):
            benchmark_return = 0.0 if index == 0 else daily_returns.get(symbol, {}).get(day, 0.0)
            turnover = 1.0 if index == 0 else 0.0
            turnovers[f"{symbol}_5bp"].append(turnover)
            turnovers[f"{symbol}_10bp"].append(turnover)
            returns[f"{symbol}_5bp"].append(_net_return(benchmark_return, turnover, 5))
            returns[f"{symbol}_10bp"].append(_net_return(benchmark_return, turnover, 10))

        if index % REBALANCE_DAYS == 0:
            print(
                f"第 {len(rebalances)} 轮/{day.isoformat()}："
                f"本地持仓 {len(local_weights)} 只，DeepSeek 持仓 {len(ai_weights)} 只，"
                f"累计成功调用 {api_successes} 次。",
                flush=True,
            )

    end = calendar[-1]
    metrics = {
        key: _stats(dates, values, turnovers[key], 5 if key.endswith("5bp") else 10)
        for key, values in returns.items()
    }
    period_source_counts = {}
    for rows in market.values():
        for row in rows:
            if START_DATE <= row["date"] <= end:
                source = row.get("source", "未知")
                period_source_counts[source] = period_source_counts.get(source, 0) + 1

    usage = deepseek_service.usage()
    result = {
        "name": "匿名随机模拟市场 DeepSeek 辅助选股回测",
        "requested_start": START_DATE.isoformat(),
        "first_trading_day": calendar[0].isoformat(),
        "end": end.isoformat(),
        "sessions": len(calendar),
        "rebalances": len(rebalances),
        "model": local_model.MODEL_NAME,
        "model_version": local_model.MODEL_VERSION,
        "portfolio_rules": {
            "long_only": True,
            "rebalance_every_sessions": REBALANCE_DAYS,
            "local_fit_every_sessions": FIT_EVERY_DAYS,
            "max_positions": MAX_POSITIONS,
            "max_position_weight": MAX_POSITION_WEIGHT,
            "max_gross_exposure": 1.0,
            "cost_bps_each_way": list(COSTS_BPS),
        },
        "deepseek": {
            "model": usage.get("model", "deepseek-flash"),
            "blind_prompt": True,
            "prompt_context": "要求 API 将匿名特征当作随机模拟市场；不发送真实代码、日期、公司名、财报或新闻。",
            "features_sent": list(FEATURE_NAMES) + ["本地模型21日预测收益"],
            "underlying_data_is_real_historical_equity_data": True,
            "calls": api_calls,
            "successful_calls": api_successes,
            "failure": api_error,
            "spent_usd_total": usage.get("spentUsd"),
            "remaining_usd": usage.get("remainingUsd"),
            "hard_cap_usd": usage.get("capUsd"),
        },
        "data_quality": {
            "model_universe_size": len(panels),
            "point_in_time_universe_available": bool(pit_days),
            "pit_snapshot_count": len(pit_days),
            "delisted_return_data_available": False,
            "daily_source_counts_in_period": period_source_counts,
            "corporate_action_adjustment": local_model._schwab_adjustment_mode(),
            "missing_held_bars": missing_held_bars,
            "quality_grade": "探索性研究",
            "notes": [
                "股票池来自当前本地可用代码，不是历史时点大型股名单，存在幸存者偏差。",
                "DeepSeek 仅收到每轮匿名化的短期数值特征；匿名编号每轮重排，不发送代码、日期、公司资料或新闻。",
                "当前模型 API 可能从数值模式推断身份，无法保证绝对不可识别。",
                "期权历史报价不覆盖本回测区间，因此没有纳入期权收益。",
                "收益为拆股复权日线的价格回报，股息总回报未得到数据验证。",
                "DeepSeek 失败或返回无效结构时，该轮转为空仓并停止后续 API 请求。",
            ],
        },
        "metrics": metrics,
        "rebalances_detail": rebalances,
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果已保存：{OUTPUT}", flush=True)
    print(f"DeepSeek 调用：{api_successes}/{api_calls}；累计费用：{usage.get('spentUsd')} 美元", flush=True)
    for name in ("本地模型_5bp", "DeepSeek_5bp", "SPY_5bp", "QQQ_5bp"):
        item = metrics[name]
        print(
            f"{name}：年化 {item.get('cagr')}; 累计 {item.get('multiple')}; "
            f"最大回撤 {item.get('max_drawdown')}; 夏普 {item.get('sharpe')}",
            flush=True,
        )
    return OUTPUT


if __name__ == "__main__":
    try:
        run()
    except Exception as error:
        print(f"回测失败：{type(error).__name__}: {error}", flush=True)
        raise SystemExit(1)
