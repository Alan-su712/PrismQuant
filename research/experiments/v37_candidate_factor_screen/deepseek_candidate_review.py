"""将匿名策略汇总交由DeepSeek审阅，不发送个股或账户数据。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "console"))

import deepseek_service


RESULT = Path(__file__).resolve().parent / "candidate_factor_dev_results.json"
OUTPUT = Path(__file__).resolve().parent / "deepseek_candidate_review.md"
LABELS = {
    "fundamental_momentum": "财务综合质量与12减1月动量",
    "fundamental_momentum_buffer": "财务动量与持仓缓冲",
    "fundamental_acceleration": "财务变化加速度与动量",
    "factor_ic_dynamic": "历史因子相关性动态加权",
    "factor_ic_groups_dynamic": "财务因子组动态加权",
    "quality_gate_momentum": "财务质量门槛与动量",
    "growth_replacement_momentum": "增长质量与动量",
    "gross_profitability_momentum": "毛利资产比与动量",
    "net_income_growth_momentum": "净利润增长与动量",
    "net_income_change_asset_momentum": "净利润变化资产比与动量",
    "accrual_quality_momentum": "应计质量与动量",
    "operating_asset_momentum": "经营利润资产比与动量",
    "ocf_asset_momentum": "经营现金流资产比与动量",
    "fcf_asset_momentum": "自由现金流资产比与动量",
    "low_asset_growth_momentum": "低资产增长与动量",
    "profitability_investment_momentum": "盈利能力与投资因子及动量",
    "independent_investment_momentum": "剔除动量后的投资因子与动量",
    "fundamental_only": "纯财务因子对照",
    "momentum_only": "纯动量因子对照",
    "ridge_dynamic": "扩展窗口岭回归排序",
    "hgb_factor_rank": "扩展窗口梯度提升排序",
}


def run() -> Path:
    if OUTPUT.exists():
        raise RuntimeError("匿名审阅文件已存在，为避免覆盖停止")
    result = json.loads(RESULT.read_text(encoding="utf-8"))
    usage = deepseek_service.usage()
    if not usage.get("configured"):
        raise RuntimeError("DeepSeek未配置，本次没有发送外部请求")

    candidates = {}
    for name, label in LABELS.items():
        candidates[label] = {
            period: {
                "5bp_each_side_net_cagr_pct": round(
                    result["candidate_results"][name][period]["5bp_each_side"]["cagr"] * 100, 2
                ),
                "20bp_each_side_net_cagr_pct": round(
                    result["candidate_results"][name][period]["20bp_each_side"]["cagr"] * 100, 2
                ),
                "5bp_max_drawdown_pct": round(
                    result["candidate_results"][name][period]["5bp_each_side"]["max_drawdown"] * 100, 2
                ),
            }
            for period in ("开发期一", "开发期二")
        }
    benchmarks = {
        symbol: {
            period: round(
                result["benchmarks"][symbol][period]["5bp_each_side"]["cagr"] * 100, 2
            )
            for period in ("开发期一", "开发期二")
        }
        for symbol in ("SPY", "QQQ")
    }
    prompt = (
        "请只审阅这份匿名量化研究摘要，提出最多三条新的、可证伪研究假设。"
        "不要调历史参数追收益，不要把已查看开发期称为样本外，不要给出交易信号或个股预测。"
        "每条假设需说明经济机制、需要的数据、时间顺序验证方法及预先固定的失败标准；"
        "若没有值得测试的新假设，请明确说没有。只用中文回答。\n"
        f"数据：嘉信拆股复权日线，2016年末至2023年底；SEC点时财务数据；"
        "约3066只可用历史股票、约467万根日线；没有完整历史成分股及退市回报，"
        "没有股息再投资，财务重述风险未完全排除。\n"
        "所有候选共用每月调仓、50只持仓上限、每只1.90%目标权重、1.99%硬限额，"
        "5/10/20基点每边成本；结果已被用于开发，只能诊断。\n"
        f"基准5基点成本后年化（百分比）：{json.dumps(benchmarks, ensure_ascii=False)}\n"
        f"匿名候选分段年化与回撤（百分比）：{json.dumps(candidates, ensure_ascii=False)}\n"
        "目标门槛为两个开发区间均净年化严格超过50%，并同时跑赢同期SPY和QQQ。"
    )
    response = deepseek_service.complete(
        prompt,
        "你是量化研究审阅助手，只能协助提出研究假设，不能修改模型或生成交易指令。",
        max_tokens=512,
        thinking_enabled=False,
    )
    OUTPUT.write_text(
        "# 匿名研究假设审阅\n\n"
        f"模型：{response['model']}\n\n"
        f"调用费用：{response['costUsd']:.6f} 美元\n\n"
        f"{response['text']}\n",
        encoding="utf-8",
    )
    usage_after = deepseek_service.usage()
    print(json.dumps({
        "review_path": str(OUTPUT),
        "model": response["model"],
        "cost_usd": response["costUsd"],
        "usage_after": {
            key: usage_after.get(key)
            for key in ("capUsd", "spentUsd", "reservedUsd", "remainingUsd")
        },
        "review": response["text"],
    }, ensure_ascii=False))
    return OUTPUT


if __name__ == "__main__":
    run()
