"""在嘉信本地日线缓存上运行 QuantDinger 因子研究组件。"""

from __future__ import annotations

import bisect
import csv
import importlib.util
import json
import math
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import mean
from typing import Any

import vibe_factor_adapter

ROOT = Path(__file__).resolve().parents[1]
QD_BACKEND = ROOT / "QuantDinger" / "backend_api_python"
QD_FACTORS = QD_BACKEND / "app" / "services" / "factors"
QD_BENCHMARK = QD_BACKEND / "app" / "services" / "strategy_v2" / "factor_benchmark.py"
RESULT_PATH = ROOT / "research" / "results" / "quantdinger_factor_benchmark.json"
HOLDING_PERIOD = 21
RESEARCH_YEARS = 5
GROUPS = 5
COMMISSION = 0.0005
SLIPPAGE = 0.0005
MIN_PRICE = 5.0
MIN_AVERAGE_DOLLAR_VOLUME = 5_000_000.0
MAX_CLEAN_PRICE_RATIO = 11.0
FACTOR_SPECS = (
    ("momentum", {"period": 60}),
    ("rsi", {"period": 14}),
    ("macd", {"fast_period": 12, "slow_period": 26, "signal_period": 9, "output": "histogram"}),
    ("realized_volatility", {"period": 20}),
    ("mean_reversion_zscore", {"period": 20}),
    ("volume_ratio", {"period": 20}),
)


def live_volume_ratio_snapshot(tickers: list[str]) -> dict[str, Any]:
    """按 QuantDinger 因子注册表计算候选股最新嘉信日线量比。"""
    import pandas as pd
    import us_largecap_model

    symbols = list(dict.fromkeys(str(ticker).upper() for ticker in tickers if ticker))[:25]
    adjustment_mode = us_largecap_model._schwab_adjustment_mode()
    if adjustment_mode not in {"raw", "split_adjusted", "total_return_adjusted"}:
        return {"as_of": "", "scores": {}, "reason": "嘉信日线复权口径不可用"}

    cache_keys: dict[str, str] = {}
    try:
        with us_largecap_model.STOCK_UNIVERSE_PATH.open("r", newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                symbol = str(row.get("symbol") or "").strip().upper()
                cache_key = str(row.get("cache_key") or "").strip().upper()
                if symbol and cache_key:
                    cache_keys[symbol] = cache_key
    except OSError:
        return {"as_of": "", "scores": {}, "reason": "嘉信个股代码映射不可用"}

    latest = us_largecap_model._load_latest_quote_cache(adjustment_mode)
    benchmark_days = latest.get("SPY", {})
    as_of = max(benchmark_days) if benchmark_days else None
    registry = _load_module("quantdinger_live_factor_registry", QD_FACTORS / "registry.py") if as_of else None
    scores = {}
    vibe_scores = {}
    today = datetime.now(timezone.utc).date()

    for symbol in symbols:
        cache_key = cache_keys.get(symbol)
        if not cache_key:
            continue
        path = us_largecap_model.SCHWAB_DAILY / f"{cache_key.lower()}.csv"
        if not path.is_file():
            continue
        rows = us_largecap_model._load_schwab_csv(path, symbol, adjustment_mode)
        by_date = {row["date"]: row for row in rows}
        by_date.update(latest.get(symbol, {}))
        ordered_rows = [by_date[day] for day in sorted(by_date)]
        symbol_as_of = max(by_date, default=None)
        if symbol_as_of and 0 <= (today - symbol_as_of).days <= 7:
            vibe_factors = vibe_factor_adapter.snapshot(ordered_rows)
            if vibe_factors and vibe_factors.get("as_of") == symbol_as_of.isoformat():
                vibe_scores[symbol] = vibe_factors
        if not as_of or symbol_as_of != as_of or (today - as_of).days > 7:
            continue
        frame = pd.DataFrame(
            ordered_rows[-21:],
            columns=("date", "open", "high", "low", "close", "volume", "source"),
        )
        if len(frame) < registry.factor_warmup_bars("volume_ratio", {"period": 20}):
            continue
        try:
            value = registry.compute_factor("volume_ratio", frame, {"period": 20})
        except registry.FactorError:
            continue
        if math.isfinite(value):
            scores[symbol] = {"value": float(value), "as_of": as_of.isoformat()}

    return {
        "as_of": as_of.isoformat() if as_of else "",
        "scores": scores,
        "candidate_count": len(symbols),
        "available_count": len(scores),
        "vibe_factors": vibe_scores,
        "vibe_factor_count": len(vibe_scores),
        "vibe_factor_source": "Vibe-Trading/Qlib 因子思路的本地 OHLCV 适配，仅供风险审阅",
        "reason": "" if scores else "嘉信最新 SPY 日线日期不可用" if not as_of else "候选股缺少与 SPY 同日的有效嘉信日线",
    }


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载 QuantDinger 组件：{path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_qd_components():
    registry = _load_module("quantdinger_factor_registry", QD_FACTORS / "registry.py")
    diagnostics = _load_module("quantdinger_factor_diagnostics", QD_FACTORS / "research.py")
    benchmark_module = _load_module("quantdinger_factor_benchmark", QD_BENCHMARK)
    return registry, diagnostics, benchmark_module.FactorBenchmarkEngine


def _turnover(previous: dict[str, float], current: dict[str, float]) -> float:
    symbols = previous.keys() | current.keys()
    return sum(abs(current.get(symbol, 0.0) - previous.get(symbol, 0.0)) for symbol in symbols) / 2.0


def _equal_weights(symbols: list[str]) -> dict[str, float]:
    if not symbols:
        return {}
    weight = 1.0 / len(symbols)
    return {symbol: weight for symbol in symbols}


def _factor_result(
    *,
    factor_id: str,
    params: dict[str, Any],
    frames: dict[str, Any],
    sample_days: list[date],
    registry: Any,
    diagnostics: Any,
) -> dict[str, Any]:
    ic_series = []
    period_returns = []
    previous_long: dict[str, float] = {}
    previous_short: dict[str, float] = {}
    turnover_values = []
    coverage_values = []
    monotonicities = []
    cross_sections = []
    data_quality_exclusions = 0
    liquidity_exclusions = 0
    warmup = registry.factor_warmup_bars(factor_id, params)

    for day in sample_days:
        timestamp = datetime.combine(day, datetime.min.time())
        scores: dict[str, float] = {}
        forward: dict[str, float] = {}
        for symbol, frame in frames.items():
            position = int(frame.index.searchsorted(timestamp, side="left"))
            if position >= len(frame) or frame.index[position] != timestamp:
                continue
            if position < warmup:
                continue
            exit_position = position + HOLDING_PERIOD + 1
            if exit_position >= len(frame):
                continue
            row = frame.iloc[position]
            if float(row["close"]) < MIN_PRICE:
                liquidity_exclusions += 1
                continue
            if float(row["_average_dollar_volume_20"]) < MIN_AVERAGE_DOLLAR_VOLUME:
                liquidity_exclusions += 1
                continue
            if bool(row["_bad_jump_60"]):
                data_quality_exclusions += 1
                continue
            bad_jumps = frame.attrs["_bad_jump_prefix"]
            if bad_jumps[exit_position] > bad_jumps[position]:
                data_quality_exclusions += 1
                continue
            entry = float(frame.iloc[position + 1]["open"])
            exit_price = float(frame.iloc[exit_position]["open"])
            if not math.isfinite(entry) or not math.isfinite(exit_price) or entry <= 0 or exit_price <= 0:
                continue
            try:
                score = registry.compute_factor(factor_id, frame.iloc[:position + 1], params)
            except registry.FactorError:
                continue
            if math.isfinite(score):
                scores[symbol] = float(score)
                forward[symbol] = exit_price / entry - 1.0

        if len(scores) < GROUPS * 3:
            continue
        cross_sections.append(len(scores))
        statistics = diagnostics.information_coefficient(scores, forward)
        ic_series.append({"time": day.isoformat(), "value": statistics["rank_ic"]})
        coverage_values.append(statistics["coverage"])
        quantiles = diagnostics.quantile_returns(scores, forward, quantiles=GROUPS)
        if len(quantiles) < 2:
            continue

        ranked = sorted(scores, key=lambda symbol: (scores[symbol], symbol))
        bucket_members: dict[int, list[str]] = {number: [] for number in range(1, GROUPS + 1)}
        for rank, symbol in enumerate(ranked):
            bucket = min(GROUPS, int(rank * GROUPS / len(ranked)) + 1)
            bucket_members[bucket].append(symbol)
        low = bucket_members[1]
        high = bucket_members[max(bucket_members)]
        if not low or not high:
            continue

        current_long = _equal_weights(high)
        current_short = _equal_weights(low)
        long_turnover = _turnover(previous_long, current_long)
        short_turnover = _turnover(previous_short, current_short)
        is_initial = not previous_long and not previous_short
        cost_multiplier = 1.0 if is_initial else 2.0
        cost = (long_turnover + short_turnover) * cost_multiplier * (COMMISSION + SLIPPAGE)
        gross = mean(forward[symbol] for symbol in high) - mean(forward[symbol] for symbol in low)
        period_returns.append(gross - cost)
        turnover_values.append((long_turnover + short_turnover) / 2.0)
        previous_long = current_long
        previous_short = current_short

        quantile_scores = {str(item["quantile"]): float(item["quantile"]) for item in quantiles}
        quantile_forward = {str(item["quantile"]): float(item["mean_return"]) for item in quantiles}
        monotonicities.append(diagnostics.information_coefficient(quantile_scores, quantile_forward)["rank_ic"])

    net_growth = 1.0
    for value in period_returns:
        net_growth *= max(0.0, 1.0 + value)
    return {
        "factorId": factor_id,
        "factorParams": params,
        "icSeries": ic_series,
        "coverage": mean(coverage_values) if coverage_values else 0.0,
        "averageTurnover": mean(turnover_values) if turnover_values else 0.0,
        "netLongShortReturn": net_growth - 1.0,
        "monotonicity": mean(monotonicities) if monotonicities else 0.0,
        "medianCrossSection": int(sorted(cross_sections)[len(cross_sections) // 2]) if cross_sections else 0,
        "minimumCrossSection": min(cross_sections) if cross_sections else 0,
        "dataQualityExclusions": data_quality_exclusions,
        "liquidityExclusions": liquidity_exclusions,
        "pointInTimeUniverseApplied": False,
        "executionAssumptions": {
            "signal": "收盘后已知数据",
            "entry": "下一交易日开盘",
            "exit": f"{HOLDING_PERIOD + 1} 个交易日后的开盘",
            "commission": COMMISSION,
            "slippage": SLIPPAGE,
            "periodsPerYear": 252.0 / HOLDING_PERIOD,
        },
    }


def evaluate() -> dict[str, Any]:
    import pandas as pd

    if not QD_FACTORS.is_dir() or not QD_BENCHMARK.is_file():
        raise RuntimeError("QuantDinger 本地源码不完整，无法运行因子研究")

    import us_largecap_model

    market, source_counts = us_largecap_model.load_market()
    calendar = [row["date"] for row in market["SPY"]]
    if len(calendar) < 300:
        raise RuntimeError("嘉信本地日线不足，不能运行因子研究")
    end_day = calendar[-1]
    cutoff = end_day - timedelta(days=365 * RESEARCH_YEARS)
    start_index = max(100, bisect.bisect_left(calendar, cutoff))
    sample_indices = list(range(start_index, len(calendar) - HOLDING_PERIOD - 1, HOLDING_PERIOD))
    if len(sample_indices) < 20:
        raise RuntimeError("有效月度样本不足 20 个，不能评估因子稳定性")
    sample_days = [calendar[index] for index in sample_indices]
    data_start = sample_days[0] - timedelta(days=180)

    frames = {}
    for symbol, rows in market.items():
        if symbol in {"SPY", "QQQ"}:
            continue
        selected = [row for row in rows if row["date"] >= data_start]
        if len(selected) < 80:
            continue
        frame = pd.DataFrame(selected, columns=("date", "open", "high", "low", "close", "volume", "source"))
        frame = frame.set_index(pd.to_datetime(frame.pop("date"))).loc[:, ["open", "high", "low", "close", "volume"]]
        price_ratio = frame["close"] / frame["close"].shift(1)
        bad_jump = price_ratio.gt(MAX_CLEAN_PRICE_RATIO) | price_ratio.lt(1.0 / MAX_CLEAN_PRICE_RATIO)
        frame["_average_dollar_volume_20"] = (frame["close"] * frame["volume"]).rolling(20, min_periods=20).mean()
        frame["_bad_jump_60"] = bad_jump.rolling(60, min_periods=1).max().fillna(0).astype(bool)
        frame["_bad_jump_prefix"] = bad_jump.fillna(False).astype(int).cumsum()
        frame.attrs["_bad_jump_prefix"] = frame["_bad_jump_prefix"].to_numpy(copy=False)
        frames[symbol] = frame
    if not frames:
        raise RuntimeError("嘉信行情缓存没有可用个股")
    del market, rows, selected

    registry, diagnostics, benchmark_type = _load_qd_components()
    results = [
        _factor_result(
            factor_id=factor_id,
            params=params,
            frames=frames,
            sample_days=sample_days,
            registry=registry,
            diagnostics=diagnostics,
        )
        for factor_id, params in FACTOR_SPECS
    ]
    benchmark = benchmark_type().run(
        results,
        train_fraction=0.6,
        false_discovery_rate=0.1,
        minimum_oos_observations=8,
        minimum_abs_oos_ic=0.01,
        minimum_coverage=0.5,
        holding_period=HOLDING_PERIOD,
    )
    report = {
        "available": True,
        "status": "探索性因子研究；未使用历史成分股与退市回报校正；不直接生成交易信号",
        "source": "AI Quant 嘉信官方日线缓存",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "period": {"start": sample_days[0].isoformat(), "end": sample_days[-1].isoformat()},
        "universe": {"symbol_count": len(frames), "historical_membership": False},
        "sample_count": len(sample_days),
        "cost": {"commission_bps_per_side": COMMISSION * 10000, "slippage_bps_per_side": SLIPPAGE * 10000},
        "eligibility": {
            "minimum_price": MIN_PRICE,
            "minimum_20_day_average_dollar_volume": MIN_AVERAGE_DOLLAR_VOLUME,
            "split_or_price_jump_guard": MAX_CLEAN_PRICE_RATIO,
        },
        "median_investable_cross_section": results[0]["medianCrossSection"],
        "minimum_investable_cross_section": results[0]["minimumCrossSection"],
        "data_source_counts": source_counts,
        "benchmark": benchmark,
        "research_candidates": results,
        "signal_usage": "disabled_until_separate_out_of_sample_review",
    }
    RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = RESULT_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(RESULT_PATH)
    return report


def latest_result() -> dict[str, Any] | None:
    try:
        return json.loads(RESULT_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
