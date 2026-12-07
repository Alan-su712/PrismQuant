"""PrismQuant Research OS 2.0 — LLM 只读量化科研审稿官（绝不替代数学下买卖单）。

核心职责：
- 仅消费结构化的真实统计产物（数据富度级别 L1/L2/L3、样本量、截面/动量 IC & ICIR、
  纯数学 CTA 80% 样本内 vs 20% 盲测 OOS 对照、HMM 分体制盈亏、实盘损耗拆解）；
- 通过项目统一 LLM 网关（DeepSeek / OpenAI / Gemini / Ollama）生成通俗易懂的中文科研诊断书；
- 严禁生成任何买卖指令、具体点位或做多/做空建议；若未配置 LLM 或超时，自动无缝切至确定性统计规则审稿兜底。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from quant_system.llm.provider_gateway import call_chat_completion
from quant_system.runtime_config import load_runtime_config

_SYSTEM_PROMPT = """你是一位极度克制、坚持统计学与样本外验证的量化科研审稿官（非喊单分析师）。
你会收到一份由纯数学量化系统计算出的真实科研诊断快照（JSON），包含：
- 数据质量级别（L1 裸K / L2 真实订单流 / L3 完整订单流+持仓量+资金费率）与样本量；
- 多标的截面与动量因子表现（IS 80% vs OOS 20%）；
- 纯数学 CTA 策略在快速粗筛与高保真微结构仿真下的表现、样本外衰减与成本损耗拆解；
- HMM 4 种市场状态（上升/下跌/震荡/高波）下的盈亏拆账。

严格红线：
1. 严禁预测未来涨跌，严禁给出“现在买入/卖出/做多/做空某标的”或具体目标价建议。
2. 必须使用通俗、直白、一针见血的简体中文，像老量化研究员带新人那样讲清结论。
3. 必须严格输出合法 JSON 对象，且仅包含以下键：
{
  "grade": "PASS | CAUTION | REJECT",
  "headline": "一句话核心结论（不超过36字）",
  "data_audit": "点评当前数据是否裸K、样本量是否足以支撑统计训练",
  "edge_diagnosis": "解读核心预测力（截面/动量/微结构因子是否真有效，还是统计噪声）",
  "overfit_and_cost": "诊断 80% 样本内 vs 20% 盲测 OOS 衰退与滑点/手续费/资金费率瓶颈",
  "regime_advice": "解读 HMM 4 种状态下策略在哪些行情赚钱、哪些行情磨损",
  "next_math_hypotheses": ["可验证的纯数学改进假设1", "可验证的纯数学改进假设2", "可验证的纯数学改进假设3"]
}
"""


def _deterministic_rule_audit(snapshot: dict[str, Any]) -> dict[str, Any]:
    """无外网/无 LLM Key 时的确定性量化审稿兜底（完全基于真实数值，绝不编造）。"""
    rich = snapshot.get("data_richness") or {}
    cta = snapshot.get("cta_summary") or {}
    cs = snapshot.get("cross_sectional_summary") or {}

    level = str(rich.get("level") or "L1_NAKED_OHLCV")
    n_bars = int(rich.get("bar_count") or cta.get("total_bars") or 0)
    is_naked = bool(rich.get("is_naked_k", level == "L1_NAKED_OHLCV"))

    oos_sr = float((cta.get("stage_b_oos_20") or {}).get("sharpe") or cs.get("ls_sharpe_oos") or 0.0)
    is_sr = float((cta.get("stage_b_in_sample_80") or {}).get("sharpe") or cs.get("ls_sharpe_is") or 0.0)
    oos_mdd = float((cta.get("stage_b_oos_20") or {}).get("max_drawdown_pct") or 0.0)
    oos_ic = float(cs.get("oos_mean_ic") or 0.0)
    oos_icir = float(cs.get("oos_icir") or 0.0)
    retention = float((cta.get("oos_audit") or {}).get("sharpe_retention_pct") or 0.0)
    passed = bool((cta.get("oos_audit") or {}).get("passed_oos_gate", False))

    if is_naked or n_bars < 800:
        grade = "REJECT"
        headline = "数据级别或样本深度不足，当前结果不可用于实盘决策"
        headline_en = "Insufficient data richness or sample depth; not eligible for live execution"
    elif passed and oos_sr >= 0.8:
        grade = "PASS"
        headline = f"样本外盲测表现稳健（OOS 夏普 {oos_sr:.2f}），可送入纸盘前向验证"
        headline_en = f"Robust out-of-sample performance (OOS Sharpe {oos_sr:.2f}); cleared for paper forward validation"
    elif oos_sr > 0.1 or abs(oos_ic) >= 0.025:
        grade = "CAUTION"
        headline = f"存在温和统计边缘（OOS 夏普 {oos_sr:.2f}），需继续降换手与控摩擦"
        headline_en = f"Modest statistical edge (OOS Sharpe {oos_sr:.2f}); further turnover and friction reduction advised"
    else:
        grade = "REJECT"
        headline = f"20% 样本外盲测未过关（OOS 夏普 {oos_sr:.2f}），禁止进入实盘"
        headline_en = f"Failed 20% out-of-sample gate (OOS Sharpe {oos_sr:.2f}); live deployment blocked"

    data_audit = (
        f"当前数据评级为 {level}，有效样本 {n_bars} 根。"
        + ("检测到属于 L1 裸 K，缺失真实主动买卖额、逐笔笔数与持仓量，严禁跑微结构订单流策略，请先一键同步 Crypto 深度富数据仓。"
           if is_naked
           else "已接入真实非裸 K 订单流/衍生品字段，具备微结构研究基础。")
        + (" 样本量偏少（建议 ≥1500 根覆盖多轮体制切换）。" if n_bars < 1500 else " 样本深度已达标，覆盖多段市场周期。")
    )

    edge_diagnosis = (
        f"横截面与动量 20% 盲测区 Mean CS-RankIC = {oos_ic:+.4f}，CS-ICIR = {oos_icir:+.3f}。"
        + ("截面排序具有可观测统计显著性，可作为纯数学 CTA 选强弱过滤器。"
           if abs(oos_ic) >= 0.025
           else "单靠当前截面排序边缘偏薄，建议提高真实订单流（OFI）与多周期时序动量（TSMOM）权重并剔除高相关冗余因子。")
    )

    costs = cta.get("cost_breakdown") or []
    worst_cost = min(costs, key=lambda x: float(x.get("drag_pct", 0.0))) if costs else None
    cost_txt = f"最大摩擦损耗来自「{worst_cost['label_cn']}」（{worst_cost['drag_pct']}%）。" if worst_cost else ""
    overfit_and_cost = (
        f"80% 样本内夏普 {is_sr:.2f} → 20% 硬锁样本外夏普 {oos_sr:.2f}（保持率 {retention:.1f}%），样本外最大回撤 {oos_mdd:.2f}%。"
        + cost_txt
        + ("存在明显样本外衰退，警惕参数过拟合或换手过高。" if (is_sr - oos_sr) > 0.8 else "样本内外一致性尚可，继续严控调仓频率以压缩冲击滑点。")
    )

    reg_list = cta.get("regime_breakdown") or []
    best_r = max(reg_list, key=lambda x: float(x.get("cum_return_pct", 0.0))) if reg_list else None
    worst_r = min(reg_list, key=lambda x: float(x.get("cum_return_pct", 0.0))) if reg_list else None
    if best_r and worst_r:
        regime_advice = (
            f"策略在「{best_r.get('label_cn')}」表现最佳（收益 {best_r.get('cum_return_pct'):+.2f}%），"
            f"在「{worst_r.get('label_cn')}」磨损最大（收益 {worst_r.get('cum_return_pct'):+.2f}%）；"
            f"建议在该劣势体制下收紧入场 Z 阈值或主动降杠杆至 30% 以下。"
        )
    else:
        regime_advice = "尚未提供 HMM 分体制拆账，请先在 HMM 体制页运行四态拆账以识别震荡磨损区间。"

    hyps = [
        "拉长调仓周期（例如从 4 根提至 8~12 根）并引入换手缓冲区（exit_z < entry_z * 0.3），优先砍掉 40%+ 滑点与手续费磨损。",
        "对比「纯截面多空」与「截面排名前 20% + TSMOM 正向过滤」的纯数学 CTA，在震荡体制（range）中主动空仓避开反复打脸。",
        "用 DuckDB 同步至少 3,000~5,000 根 L3 真实订单流 + OI + 资金费率数据后，再做多因子相关性去重（只保留 |r| < 0.70 正交因子）。",
    ]
    hyps_en = [
        "Extend rebalance interval (e.g. from 4 to 8-12 bars) and add a no-trade buffer (exit_z < entry_z * 0.3) to cut 40%+ fee and slippage drag.",
        "Benchmark pure cross-sectional L/S against top-20% CS + positive TSMOM filter, staying flat in choppy range regimes to avoid whipsaws.",
        "Sync at least 3,000-5,000 L3 bars with real orderflow, OI, and funding rates in DuckDB before orthogonalizing factors (keep |r| < 0.70).",
    ]
    return {
        "grade": grade,
        "headline": headline,
        "headline_en": headline_en,
        "data_audit": data_audit,
        "edge_diagnosis": edge_diagnosis,
        "overfit_and_cost": overfit_and_cost,
        "regime_advice": regime_advice,
        "next_math_hypotheses": hyps,
        "next_math_hypotheses_en": hyps_en,
    }


def diagnose_research_snapshot(
    snapshot: dict[str, Any],
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    use_llm: bool = True,
    http_post: Any = None,
) -> dict[str, Any]:
    """调用已配置 LLM（或确定性专家兜底）生成只读中文科研诊断报告。"""
    compact_payload = {
        "market": snapshot.get("market"),
        "interval": snapshot.get("interval"),
        "data_richness": snapshot.get("data_richness"),
        "cross_sectional_summary": snapshot.get("cross_sectional_summary"),
        "cta_summary": snapshot.get("cta_summary"),
        "factor_summary": snapshot.get("factor_summary"),
    }

    if use_llm:
        try:
            cfg = load_runtime_config(runtime_config_path) if runtime_config_path else load_runtime_config()
            res = call_chat_completion(
                messages=[
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": "请审稿并诊断以下量化科研真实统计快照：\n" + json.dumps(compact_payload, ensure_ascii=False)},
                ],
                cfg=cfg,
                secrets_path=secrets_path,
                max_tokens=900,
                temperature=0.2,
                http_post=http_post,
            )
            parsed = res.get("parsed")
            if isinstance(parsed, dict) and parsed.get("headline"):
                hyps = parsed.get("next_math_hypotheses")
                if not isinstance(hyps, list):
                    hyps = []
                return {
                    "ok": True,
                    "mode": "llm",
                    "provider": str(res.get("provider") or ""),
                    "model": str(res.get("model") or ""),
                    "readonly_guard": "LLM 仅做只读科研复盘与风控提示，绝不生成买卖下单指令",
                    "report": {
                        "grade": str(parsed.get("grade") or "CAUTION").upper(),
                        "headline": str(parsed.get("headline") or ""),
                        "data_audit": str(parsed.get("data_audit") or ""),
                        "edge_diagnosis": str(parsed.get("edge_diagnosis") or ""),
                        "overfit_and_cost": str(parsed.get("overfit_and_cost") or ""),
                        "regime_advice": str(parsed.get("regime_advice") or ""),
                        "next_math_hypotheses": [str(x) for x in hyps[:4] if str(x).strip()],
                    },
                }
        except Exception as err:  # noqa: BLE001
            fallback = _deterministic_rule_audit(compact_payload)
            return {
                "ok": True,
                "mode": "rule_fallback",
                "provider": "deterministic_quant_auditor",
                "model": "rule_engine_v2",
                "llm_fallback_reason": f"{type(err).__name__}: {err}",
                "readonly_guard": "LLM 仅做只读科研复盘与风控提示，绝不生成买卖下单指令",
                "report": fallback,
            }

    return {
        "ok": True,
        "mode": "rule_fallback",
        "provider": "deterministic_quant_auditor",
        "model": "rule_engine_v2",
        "readonly_guard": "LLM 仅做只读科研复盘与风控提示，绝不生成买卖下单指令",
        "report": _deterministic_rule_audit(compact_payload),
    }
