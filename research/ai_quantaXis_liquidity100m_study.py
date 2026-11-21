from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".research-python313"))
sys.path.insert(0, str(ROOT / "research"))
sys.path.insert(0, str(ROOT / "console"))
sys.argv = [sys.argv[0], "21", "0", "baseline", "21"]

import ai_quantaXis_label_horizon_study as study


OUTPUT = ROOT / "research" / "results" / "ai_quantaXis_liquidity100m_consistent_study_20201101_20261030.json"
ORIGINAL_COMPOSITE = study.backtest._composite_candidates


def _filter_candidates(ranked: list[dict], momentum: dict, decision_index: int):
    masks = study._LIQUID_MASKS
    eligible = [
        row for row in ranked
        if row["ticker"] in masks
        and decision_index < len(masks[row["ticker"]])
        and masks[row["ticker"]][decision_index]
    ]
    return ORIGINAL_COMPOSITE(eligible, momentum, decision_index)


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("100M 成交额门槛结果已存在，停止以免覆写")
    study.previous.MIN_AVERAGE_DOLLAR_VOLUME = 100_000_000.0
    study.OUTPUT = OUTPUT
    study.backtest._composite_candidates = _filter_candidates
    result_path = study.run()
    result = json.loads(result_path.read_text(encoding="utf-8"))
    result["minimum_average_dollar_volume"] = 100_000_000
    result["ranking"] += "；信号日之前20个交易日平均成交额至少1亿美元"
    result["data_quality"]["notes"].append(
        "本轮训练与候选池均要求信号日前20个交易日平均成交额至少1亿美元，以检验更高流动性是否减少短期噪声。"
    )
    result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"高流动性复算已保存：{result_path}", flush=True)
    return result_path


if __name__ == "__main__":
    run()
