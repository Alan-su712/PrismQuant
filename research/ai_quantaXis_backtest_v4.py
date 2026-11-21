from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
RESULTS = RESEARCH / "results"
sys.path.insert(0, str(RESEARCH))

import ai_quantaXis_backtest_v2 as previous
import ai_quantaXis_backtest_v3 as prior
import deepseek_service
import us_largecap_model as base


OUTPUT = RESULTS / "ai_quantaXis_backtest_20201101_20261030_v4_deepseek.json"
_STATE: dict = {}


def _liquid_training_rows(panels: dict, asof, pit_days: list, snapshots: dict):
    liquid = _STATE["liquid"]
    asof_index = base.TRAIN_CALENDAR_INDEX.get(asof)
    if asof_index is None:
        raise base.ResearchError("训练日期不在嘉信 SPY 交易日历中")
    first_index = max(0, asof_index - base.TRAINING_LOOKBACK_SESSIONS)
    by_day: dict = {}
    for ticker, panel in panels.items():
        mask = liquid.get(ticker)
        if mask is None:
            continue
        for day in panel["training_days"]:
            day_index = base.TRAIN_CALENDAR_INDEX[day]
            if day_index < first_index or day_index >= asof_index or not mask[day_index]:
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
        raise base.ResearchError("流动性筛选后的历史训练样本不足 500 条")
    return np.asarray(xs, dtype=np.float32), np.asarray(ys, dtype=np.float32)


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("本版本结果已存在；为避免重复 API 费用和事后调参，已停止")
    original_liquid_masks = previous._liquid_masks
    original_composite_candidates = prior._composite_candidates
    original_training_rows = base._training_rows
    original_model_version = base.MODEL_VERSION

    def capture_liquid_masks(market: dict, calendar: list):
        masks = original_liquid_masks(market, calendar)
        _STATE["liquid"] = masks
        return masks

    def liquid_composite_candidates(ranked: list, momentum: dict, decision_index: int):
        masks = _STATE["liquid"]
        filtered = [
            row for row in ranked
            if row["ticker"] in masks
            and decision_index < len(masks[row["ticker"]])
            and masks[row["ticker"]][decision_index]
        ]
        return original_composite_candidates(filtered, momentum, decision_index)

    previous._liquid_masks = capture_liquid_masks
    base._training_rows = _liquid_training_rows
    prior._composite_candidates = liquid_composite_candidates
    prior.OUTPUT = OUTPUT
    prior.STRATEGIES = (
        "现有模型复刻", "趋势流动性模型", "流动性约束复合排序",
        "DeepSeek流动性复合排序", "SPY", "QQQ",
    )
    base.MODEL_VERSION = f"{base.MODEL_VERSION}+LIQUID-TRAIN-1.0"

    try:
        try:
            output = prior.run()
        except TypeError:
            if not OUTPUT.exists():
                raise
            output = OUTPUT
    finally:
        previous._liquid_masks = original_liquid_masks
        prior._composite_candidates = original_composite_candidates
        base._training_rows = original_training_rows
        base.MODEL_VERSION = original_model_version

    result = json.loads(output.read_text(encoding="utf-8"))
    result["name"] = "AI QuantAxis 流动性约束复合排序与 DeepSeek 回测"
    result["model_version"] = f"{result['model_version']}+LIQUID-UNIVERSE-1.0"
    result["rules"]["training_sample_filter"] = (
        "训练标签日与信号日均按当日股价不少于 5 美元、过去 20 个交易日平均成交额不少于 2000 万美元筛选；"
        "仅使用信号日之前已完成的 21 日收益标签。"
    )
    result["rules"]["candidate_filter"] = (
        "本地复合排序与 DeepSeek 输入仅含信号日满足同一价格和成交额门槛的股票。"
    )
    result["data_quality"]["notes"].append(
        "本版本在历史日期按当日价格与 20 日成交额筛选训练样本和交易候选；历史成分及退市回报仍不完整。"
    )
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return output


if __name__ == "__main__":
    try:
        print(f"结果：{run()}", flush=True)
    except (base.ResearchError, deepseek_service.DeepSeekError, OSError, RuntimeError, ValueError) as error:
        print(f"回测中止：{error}", file=sys.stderr)
        raise SystemExit(1)
