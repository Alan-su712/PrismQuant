from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
CONSOLE = ROOT / "console"
RESULTS = RESEARCH / "results"
OUTPUT = RESULTS / "ai_quantaXis_liquidity100m_deepseek_backtest_20201101_20261030.json"
sys.path.insert(0, str(ROOT / ".research-python313"))
sys.path.insert(0, str(RESEARCH))
sys.path.insert(0, str(CONSOLE))

import ai_quantaXis_backtest_v2 as previous
import ai_quantaXis_backtest_v4 as backtest
import deepseek_service


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("本版DeepSeek结果已存在，停止以免覆写")
    if not deepseek_service.configured():
        raise RuntimeError("DeepSeek未配置，没有发起请求")
    usage_before = deepseek_service.usage()
    if usage_before.get("remainingUsd") is None or usage_before["remainingUsd"] <= 0:
        raise RuntimeError("DeepSeek费用余额不足，没有发起请求")

    previous.MIN_AVERAGE_DOLLAR_VOLUME = 100_000_000.0
    backtest.OUTPUT = OUTPUT
    output = backtest.run()
    result = json.loads(output.read_text(encoding="utf-8"))
    result["name"] = "AI QuantAxis 100M流动性本地复合策略与DeepSeek匿名选股回测"
    result["liquidity_filter"] = {
        "minimum_share_price_usd": 5.0,
        "minimum_average_dollar_volume_usd": 100_000_000,
        "lookback_sessions": 20,
        "applied_to": ["训练样本", "本地候选", "DeepSeek候选"],
    }
    result["rules"]["training_sample_filter"] = (
        "训练标签日与信号日均按当日股价至少5美元、过去20个交易日平均成交额至少1亿美元筛选。"
        "训练只使用信号日前已完成的21日收益标签。"
    )
    result["rules"]["candidate_filter"] = (
        "本地组合与匿名DeepSeek输入仅包括信号日满足同一股价与成交额条件的个股。"
    )
    result["data_quality"]["notes"].append(
        "100M美元流动性门槛同时应用于训练样本和本地、DeepSeek候选；历史普通股名单仍缺少完整历史成分与退市回报。"
    )
    local = result["metrics"]["全区间"]["流动性约束复合排序"]["5bp"]["cagr"]
    ai = result["metrics"]["全区间"]["DeepSeek流动性复合排序"]["5bp"]["cagr"]
    spy = result["metrics"]["全区间"]["SPY"]["5bp"]["cagr"]
    qqq = result["metrics"]["全区间"]["QQQ"]["5bp"]["cagr"]
    result["target_check"] = {
        "local_cagr_over_50_percent": local > 0.50,
        "deepseek_cagr_over_50_percent": ai > 0.50,
        "local_beats_spy_and_qqq": local > spy and local > qqq,
        "deepseek_beats_spy_and_qqq": ai > spy and ai > qqq,
        "all_requirements_met": (local > 0.50 and ai > 0.50 and local > spy and local > qqq and ai > spy and ai > qqq),
    }
    usage_after = deepseek_service.usage()
    result["deepseek"]["usage_before_usd"] = {
        "spent": usage_before.get("spentUsd"), "remaining": usage_before.get("remainingUsd")
    }
    result["deepseek"]["usage_after_usd"] = {
        "spent": usage_after.get("spentUsd"), "remaining": usage_after.get("remainingUsd")
    }
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"回测结果已保存：{output}", flush=True)
    print(f"本地模型年化 {local:.2%}；DeepSeek年化 {ai:.2%}；SPY {spy:.2%}；QQQ {qqq:.2%}。", flush=True)
    print(
        f"本次DeepSeek费用 ${result['deepseek']['run_cost_usd']:.4f}；"
        f"剩余额度 ${usage_after.get('remainingUsd'):.2f}。",
        flush=True,
    )
    return output


if __name__ == "__main__":
    try:
        run()
    except (deepseek_service.DeepSeekError, OSError, RuntimeError, ValueError) as error:
        print(f"回测中止：{error}", file=sys.stderr)
        raise SystemExit(1)
