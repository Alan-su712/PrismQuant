from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".research-python313"))
sys.path.insert(0, str(ROOT / "research"))
sys.path.insert(0, str(ROOT / "console"))

import numpy as np

import ai_quantaXis_backtest_v2 as previous
import ai_quantaXis_backtest_v3 as backtest
import ai_quantaXis_backtest_v4 as liquidity
import us_largecap_model as base


RESULTS = ROOT / "research" / "results"
LABEL_HORIZON = int(sys.argv[1]) if len(sys.argv) > 1 else 63
TOP_N = int(sys.argv[2]) if len(sys.argv) > 2 else 0
SIGNAL_MODE = sys.argv[3] if len(sys.argv) > 3 else "baseline"
REBALANCE_HORIZON = int(sys.argv[4]) if len(sys.argv) > 4 else 21
if LABEL_HORIZON not in {21, 63, 126}:
    raise ValueError("标签期限只允许 21、63 或 126 个交易日")
if TOP_N < 0:
    raise ValueError("高流动性股票数量不能为负数")
if SIGNAL_MODE not in {"baseline", "high52"}:
    raise ValueError("信号模式只允许 baseline 或 high52")
if REBALANCE_HORIZON not in {21, 63}:
    raise ValueError("调仓周期只允许 21 或 63 个交易日")
suffix = (f"_top{TOP_N}" if TOP_N else "") + ("_high52" if SIGNAL_MODE == "high52" else "")
if REBALANCE_HORIZON != 21:
    suffix += f"_reb{REBALANCE_HORIZON}"
OUTPUT = RESULTS / f"ai_quantaXis_label_horizon_{LABEL_HORIZON}_study{suffix}.json"
STRATEGIES = (
    "现有模型复刻", "趋势流动性模型", "流动性约束复合排序",
    "DeepSeek流动性复合排序", "SPY", "QQQ",
)
_LIQUID_MASKS: dict[str, np.ndarray] = {}


def _no_external_ai(_day_number: int, _ranked: list[dict]):
    return {}, 0.0, 0.0, 0


def _top_dollar_volume_masks(market: dict, calendar: list[date], limit: int):
    symbols = sorted(market)
    scores = np.full((len(symbols), len(calendar)), np.nan, dtype=np.float32)
    calendar_index = base.TRAIN_CALENDAR_INDEX
    window = np.ones(20, dtype=np.float32)
    for row_index, ticker in enumerate(symbols):
        closes = np.full(len(calendar), np.nan, dtype=np.float32)
        volumes = np.full(len(calendar), np.nan, dtype=np.float32)
        for row in market[ticker]:
            index = calendar_index.get(row["date"])
            if index is not None:
                closes[index] = float(row["close"])
                volumes[index] = float(row["volume"])
        dollar_volume = closes * volumes
        valid = np.isfinite(dollar_volume) & (closes > 0) & (volumes > 0)
        rolling_sum = np.convolve(np.where(valid, dollar_volume, 0.0), window, mode="valid")
        rolling_count = np.convolve(valid.astype(np.float32), window, mode="valid")
        eligible = (rolling_count == 20) & (closes[19:] >= 5.0) & (rolling_sum / 20.0 >= 20_000_000.0)
        scores[row_index, 19:][eligible] = (rolling_sum[eligible] / 20.0).astype(np.float32)

    masks = {ticker: np.zeros(len(calendar), dtype=bool) for ticker in symbols}
    for day_index in range(19, len(calendar)):
        values = scores[:, day_index]
        eligible = np.flatnonzero(np.isfinite(values))
        if len(eligible) > limit:
            eligible = eligible[np.argpartition(values[eligible], -limit)[-limit:]]
        selected = sorted(eligible.tolist(), key=lambda i: (-float(values[i]), symbols[i]))
        for row_index in selected:
            masks[symbols[row_index]][day_index] = True
    return masks


def _add_52_week_high(momentum: dict, market: dict, calendar: list[date]):
    calendar_index = base.TRAIN_CALENDAR_INDEX
    length = len(calendar)
    for ticker, rows in market.items():
        existing = momentum.get(ticker)
        if existing is None:
            continue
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
            momentum.pop(ticker, None)
            continue
        windows = np.lib.stride_tricks.sliding_window_view(closes, 252)
        high52 = closes[indexes] / np.max(windows[indexes - 251], axis=1) - 1.0
        values = np.full((length, 3), np.nan, dtype=np.float32)
        values[:, :2] = existing
        values[indexes, 2] = high52.astype(np.float32)
        momentum[ticker] = values


def _high52_candidates(ranked: list[dict], momentum: dict, decision_index: int):
    liquid = [
        row for row in ranked
        if row["ticker"] in _LIQUID_MASKS
        and decision_index < len(_LIQUID_MASKS[row["ticker"]])
        and _LIQUID_MASKS[row["ticker"]][decision_index]
    ]
    model, six, twelve, high52 = {}, {}, {}, {}
    for row in liquid:
        values = momentum.get(row["ticker"])
        if values is None or decision_index >= len(values):
            continue
        m6, m12, h52 = values[decision_index]
        if np.isfinite([m6, m12, h52]).all():
            ticker = row["ticker"]
            model[ticker] = float(row["score"])
            six[ticker], twelve[ticker], high52[ticker] = float(m6), float(m12), float(h52)
    percentiles = [backtest._percentiles(factor) for factor in (model, six, twelve, high52)]
    selected = []
    for row in liquid:
        ticker = row["ticker"]
        if ticker not in high52:
            continue
        m6, m12, h52 = six[ticker], twelve[ticker], high52[ticker]
        if row["score"] <= 0 and m6 <= 0 and m12 <= 0:
            continue
        score = (
            0.40 * percentiles[0][ticker]
            + 0.20 * percentiles[1][ticker]
            + 0.20 * percentiles[2][ticker]
            + 0.20 * percentiles[3][ticker]
        )
        selected.append({
            "ticker": ticker,
            "score": float(score),
            "model_score": float(row["score"]),
            "momentum_6m": m6,
            "momentum_12_1": m12,
            "high52_proximity": h52,
            "volatility": float(row["volatility"]),
            "features": np.append(np.asarray(row["features"], dtype=float), [m6, m12]),
        })
    selected.sort(key=lambda row: (-row["score"], row["ticker"]))
    return selected[:previous.MAX_CANDIDATES]


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("该期限的研究结果已存在，避免覆盖")

    original_horizon = base.REBALANCE_DAYS
    original_rebalance = previous.REBALANCE_DAYS
    original_make_features = base.make_features
    original_training = base._training_rows
    original_deepseek = previous._deepseek_weights
    original_liquid_masks = previous._liquid_masks
    original_composite = backtest._composite_candidates
    original_feature_names = previous.FEATURE_NAMES
    original_strategies = backtest.STRATEGIES
    original_liquid_state = liquidity._STATE.get("liquid")
    try:
        base.REBALANCE_DAYS = LABEL_HORIZON
        previous.REBALANCE_DAYS = REBALANCE_HORIZON
        base.make_features = previous._fast_make_features
        backtest.STRATEGIES = STRATEGIES

        market, source_counts = base.load_market()
        full_calendar = base.TRAIN_CALENDAR
        calendar = [row["date"] for row in market["SPY"] if row["date"] >= previous.START]
        panels = base._make_panels(market)
        liquid_masks = (
            _top_dollar_volume_masks(market, full_calendar, TOP_N)
            if TOP_N
            else previous._liquid_masks(market, full_calendar)
        )
        liquidity._STATE["liquid"] = liquid_masks
        base._training_rows = liquidity._liquid_training_rows
        pit_days, snapshots = base._load_pit()
        momentum = backtest._long_momentum_features(market, full_calendar)
        global _LIQUID_MASKS
        _LIQUID_MASKS = liquid_masks
        if SIGNAL_MODE == "high52":
            _add_52_week_high(momentum, market, full_calendar)
            backtest._composite_candidates = _high52_candidates
        previous._deepseek_weights = _no_external_ai

        print(f"构造 {LABEL_HORIZON} 个交易日监督标签；不调用外部模型。", flush=True)
        simulation = backtest._run(
            market, panels, calendar, liquid_masks, pit_days, snapshots, momentum
        )
    finally:
        base.REBALANCE_DAYS = original_horizon
        previous.REBALANCE_DAYS = original_rebalance
        base.make_features = original_make_features
        base._training_rows = original_training
        previous._deepseek_weights = original_deepseek
        previous._liquid_masks = original_liquid_masks
        backtest._composite_candidates = original_composite
        if original_liquid_state is None:
            liquidity._STATE.pop("liquid", None)
        else:
            liquidity._STATE["liquid"] = original_liquid_state
        _LIQUID_MASKS = {}
        previous.FEATURE_NAMES = original_feature_names
        backtest.STRATEGIES = original_strategies

    end = calendar[-1]
    periods = {
        "全区间": (previous.START, end),
        "开发窗一": previous.DEVELOPMENT_WINDOWS[0],
        "开发窗二": previous.DEVELOPMENT_WINDOWS[1],
        "冻结留出诊断": (previous.HOLDOUT_START, end),
    }
    metrics = {}
    backtest.STRATEGIES = STRATEGIES
    try:
        for name, (start, stop) in periods.items():
            full = backtest._period_metrics(simulation, start, stop)
            metrics[name] = {
                strategy: full[strategy]
                for strategy in ("流动性约束复合排序", "SPY", "QQQ")
            }
    finally:
        backtest.STRATEGIES = original_strategies

    notes = [
        "冻结留出诊断区间已在此前版本查看，不是全新样本外验证。",
        "现有行情池缺少完整历史成分股和退市回报，存在幸存者偏差。",
    ]
    if SIGNAL_MODE == "high52":
        notes.append("复合排名将信号日收盘价相对过去 52 周最高收盘价的百分位设为 20%；其余权重为本地模型 40%、6 个月动量 20%、12 减 1 个月动量 20%。")
    if TOP_N:
        notes.append("高流动性前 N 筛选按每个交易日前 20 日成交额计算；最低股价 5 美元、最低平均成交额 2000 万美元。")
    result = {
        "name": f"AI QuantAxis {LABEL_HORIZON} 日标签期限研究",
        "label_horizon_sessions": LABEL_HORIZON,
        "liquid_universe_top_n": TOP_N or None,
        "rebalance_sessions": REBALANCE_HORIZON,
        "model_refit_sessions": previous.FIT_EVERY_DAYS,
        "ranking": (
            "本地模型 40%、6 个月动量 20%、12 减 1 个月动量 20%、52 周高点接近度 20%"
            if SIGNAL_MODE == "high52"
            else "本地模型 50%、6 个月动量 25%、12 减 1 个月动量 25%"
        ),
        "cost_bps_each_way": list(backtest.COST_BPS),
        "effective_period": {"start": calendar[0].isoformat(), "end": end.isoformat()},
        "universe_size": len(panels),
        "source_counts": source_counts,
        "deepseek": {"used": False, "reason": "先隔离评估监督标签期限，不发送外部请求"},
        "data_quality": {
            "point_in_time_universe_available": bool(pit_days),
            "delisted_returns_available": False,
            "dividends_included": False,
            "notes": notes,
        },
        "metrics": metrics,
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"研究结果：{OUTPUT}", flush=True)
    return OUTPUT


if __name__ == "__main__":
    run()
