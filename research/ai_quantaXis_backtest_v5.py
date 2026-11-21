from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
RESULTS = RESEARCH / "results"
sys.path.insert(0, str(RESEARCH))

import ai_quantaXis_backtest_v3 as prior
import ai_quantaXis_backtest_v4 as liquidity_study
import us_largecap_model as base


OUTPUT = RESULTS / "ai_quantaXis_backtest_20201101_20261030_v5_volume_deepseek.json"
MAX_CANDIDATES = 25


def _percentiles(values: dict[str, float]) -> dict[str, float]:
    ordered = sorted(values.items(), key=lambda row: (-row[1], row[0]))
    denominator = max(1, len(ordered) - 1)
    return {ticker: 1.0 - index / denominator for index, (ticker, _value) in enumerate(ordered)}


def _volume_ranked_composite(ranked: list[dict], momentum: dict[str, np.ndarray],
                             decision_index: int) -> list[dict]:
    model_scores = {row["ticker"]: float(row["score"]) for row in ranked}
    six_month, twelve_minus_one, volume_ratio = {}, {}, {}
    for row in ranked:
        ticker = row["ticker"]
        values = momentum.get(ticker)
        if values is None or decision_index >= len(values):
            continue
        m6, m12 = values[decision_index]
        features = np.asarray(row["features"], dtype=float)
        if (math.isfinite(float(m6)) and math.isfinite(float(m12))
                and len(features) > 8 and math.isfinite(float(features[8]))):
            six_month[ticker] = float(m6)
            twelve_minus_one[ticker] = float(m12)
            volume_ratio[ticker] = float(features[8])
    model_percentiles = _percentiles(model_scores)
    six_percentiles = _percentiles(six_month)
    twelve_percentiles = _percentiles(twelve_minus_one)
    volume_percentiles = _percentiles(volume_ratio)
    result = []
    for row in ranked:
        ticker = row["ticker"]
        if ticker not in volume_percentiles:
            continue
        m6, m12 = six_month[ticker], twelve_minus_one[ticker]
        if row["score"] <= 0 and m6 <= 0 and m12 <= 0:
            continue
        score = (
            0.40 * model_percentiles[ticker]
            + 0.20 * six_percentiles[ticker]
            + 0.20 * twelve_percentiles[ticker]
            + 0.20 * volume_percentiles[ticker]
        )
        result.append({
            "ticker": ticker,
            "score": float(score),
            "model_score": float(row["score"]),
            "momentum_6m": m6,
            "momentum_12_1": m12,
            "volatility": float(row["volatility"]),
            "features": np.append(np.asarray(row["features"], dtype=float), [m6, m12]),
        })
    result.sort(key=lambda item: (-item["score"], item["ticker"]))
    return result[:MAX_CANDIDATES]


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("本版本结果已存在；为避免重复 API 费用和事后调参，已停止")
    original = prior._composite_candidates
    prior._composite_candidates = _volume_ranked_composite
    liquidity_study.OUTPUT = OUTPUT
    try:
        output = liquidity_study.run()
    finally:
        prior._composite_candidates = original

    result = json.loads(output.read_text(encoding="utf-8"))
    result["name"] = "AI QuantAxis 流动性与成交量因子复合排序及 DeepSeek 回测"
    result["model_version"] = f"{result['model_version']}+VOLUME-RANK-0.2"
    result["rules"]["candidate_ranking"] = (
        "横截面百分位加权：本地监督模型40%、6个月动量20%、12减1个月动量20%、20日成交量比20%；"
        "每个调仓日按同一流动性候选池排序。"
    )
    result["data_quality"]["notes"].append(
        "成交量比权重固定为20%，依据 QuantDinger 因子研究在两个开发窗均为正的 Rank IC；该因子仍来自历史幸存者样本。"
    )
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return output


if __name__ == "__main__":
    try:
        print(run(), flush=True)
    except (base.ResearchError, OSError, RuntimeError, ValueError) as error:
        print(f"回测中止：{error}", file=sys.stderr)
        raise SystemExit(1)
