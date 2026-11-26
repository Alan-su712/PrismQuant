"""三阶段盲测 LLM 超级预测员 + 贝叶斯概率校准 + 二元 1/4 凯利公式下注器。"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import atomic_write_json
from quant_system.paths import PREDICTION_SCAN_PATH
from quant_system.prediction.polymarket_client import PolymarketClient
from quant_system.runtime_config import load_runtime_config


def binary_fractional_kelly(
    *,
    calibrated_prob: float,
    market_price: float,
    kelly_fraction: float = 0.25,
    max_event_cap: float = 0.05,
) -> float:
    """标准二元预测合约分数凯利公式 f* = k * max(0, (p - m)/(1 - m))，严格封顶单事件 5% 资金池。"""
    p = max(0.01, min(0.99, float(calibrated_prob)))
    m = max(0.01, min(0.98, float(market_price)))
    if p <= m or m >= 0.99:
        return 0.0
    full_kelly = (p - m) / (1.0 - m)
    scaled = max(0.0, min(float(max_event_cap), full_kelly * max(0.05, min(0.50, float(kelly_fraction)))))
    return round(scaled, 4)


def _deterministic_blind_prior(market: dict[str, Any]) -> tuple[float, str]:
    """$0 盲测先验估计（刻意不看市场隐含概率 m，消除盘口锚定偏见，结合到期时间与流动性衰减回归均值）。"""
    q = str(market.get("question") or "").lower()
    days = float(market.get("days_to_expiry") or 30.0)
    # 基础结构先验：高门槛极端预测（如 "reach $200k" / "cut > 50bps"）先验较低；短到期现状延续事件先验略偏低
    base = 0.42
    note = "中性基准先验(均值回归+到期惩罚)"
    if any(k in q for k in ("cut", "lower", "rate", "fed", "fomc", "recession", "war", "default")):
        base = 0.34 if days <= 45 else 0.41
        note = "宏观政策/尾部事件保守先验(防止市场短期情绪高估)"
    elif any(k in q for k in ("etf", "approve", "ipo", "launch", "hit", "above", "reach", "all time high")):
        base = 0.36 if days <= 30 else 0.44
        note = "单边里程碑事件基准率先验(考虑时间衰减)"
    elif any(k in q for k in ("win", "election", "nominee", "champion")):
        base = 0.46
        note = "多候选竞争基准率先验"
    # 极端窄流动性盘口向 0.50 进行贝叶斯保守收缩，降低噪音误判
    liq = float(market.get("liquidity_usd") or 0.0)
    if liq < 10_000.0:
        base = 0.5 * base + 0.5 * 0.50
    return round(max(0.05, min(0.95, base)), 4), note


def _llm_superforecast_blind(
    market: dict[str, Any],
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict[str, Any] | None:
    """三阶段盲测 LLM 超级预测：刻意隐去市场报价 m，要求先给出先验，再作正反辩论并校准出 p_hat。"""
    try:
        from quant_system.llm.provider_gateway import call_chat_completion, resolve_llm_runtime

        rt = load_runtime_config(runtime_config_path)
        if not rt.llm_enabled:
            return None
        resolved = resolve_llm_runtime(cfg=rt, secrets_path=secrets_path)
        if not resolved.get("ready"):
            return None

        # 注意：绝不把 market_prob_yes 传给 LLM，彻底杜绝“抄市场报价”的锚定幻觉
        prompt = (
            "你是 Philip Tetlock 体系的超级预测员（Superforecaster）。你现在处于【盲测模式】，"
            "我刻意隐藏了 Polymarket 当前赔率，请仅凭事实基准率、事件结算规则与时间约束独立给出严谨概率。\n"
            f"事件问题：{market.get('question')}\n"
            f"所属分类：{market.get('category')} | 距结算剩余天数：{market.get('days_to_expiry')} 天\n"
            f"结算规则摘要：{str(market.get('description') or '')[:320]}\n"
            "请严格只输出一行 JSON：\n"
            '{"blind_prior": 0.05..0.95, "pro_case": "<=25字YES硬证据", "con_case": "<=25字NO反方证据", "calibrated_prob_yes": 0.05..0.95, "confidence": "HIGH|MEDIUM|LOW"}'
        )
        res = call_chat_completion(
            messages=[{"role": "user", "content": prompt}],
            cfg=rt,
            secrets_path=secrets_path,
            max_tokens=420,
            temperature=0.1,
        )
        txt = str(res.get("content") or "").strip()
        if "{" in txt and "}" in txt:
            txt = txt[txt.find("{") : txt.rfind("}") + 1]
        data = json.loads(txt)
        if not isinstance(data, dict):
            return None
        p_cal = float(data.get("calibrated_prob_yes", 0.5))
        p_prior = float(data.get("blind_prior", p_cal))
        return {
            "blind_prior": round(max(0.03, min(0.97, p_prior)), 4),
            "calibrated_prob_yes": round(max(0.03, min(0.97, p_cal)), 4),
            "pro_case": str(data.get("pro_case") or "")[:60],
            "con_case": str(data.get("con_case") or "")[:60],
            "confidence": str(data.get("confidence") or "MEDIUM").upper(),
            "source": "LLM_BLIND_DEBATE",
        }
    except Exception:  # noqa: BLE001
        return None


def evaluate_prediction_market(
    market: dict[str, Any],
    *,
    bankroll_usd: float = 1000.0,
    min_edge_pct: float = 6.0,
    kelly_fraction: float = 0.25,
    use_llm: bool = False,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict[str, Any]:
    """对单条 Polymarket 市场完成 盲测先验 -> 贝叶斯收缩校准 -> 定价差 Edge 过滤 -> 1/4 凯利定容。"""
    m_yes = float(market.get("market_prob_yes") or 0.5)
    m_no = float(market.get("market_prob_no") or (1.0 - m_yes))
    spread = float(market.get("spread_prob") or 0.015)

    llm_res = (
        _llm_superforecast_blind(market, runtime_config_path=runtime_config_path, secrets_path=secrets_path)
        if use_llm
        else None
    )
    if llm_res is not None:
        blind_p0 = llm_res["blind_prior"]
        raw_p = llm_res["calibrated_prob_yes"]
        # 贝叶斯向盘口温和收缩 25%，防止孤立模型过度自信；保留 75% 独立超级预测信号
        calibrated_yes = round(max(0.02, min(0.98, 0.75 * raw_p + 0.25 * m_yes)), 4)
        pro_case = llm_res["pro_case"] or "LLM 正方支持事件落地"
        con_case = llm_res["con_case"] or "LLM 反方警示时间窗口阻力"
        model_src = llm_res["source"]
    else:
        blind_p0, prior_note = _deterministic_blind_prior(market)
        # 无 LLM 时采用量化均值回归+尾部极端报价纠偏模型（市场极度狂热或极度恐慌时温和回拉）
        longshot_correction = 0.0
        if m_yes <= 0.18:
            longshot_correction = -0.02  # 彩票型小概率通常被散户高估，倾向反手看空
        elif m_yes >= 0.80:
            longshot_correction = -0.04  # 极端一边倒盘口若存在突发黑天鹅，留 4% 尾险折扣
        calibrated_yes = round(max(0.02, min(0.98, 0.45 * blind_p0 + 0.55 * m_yes + longshot_correction)), 4)
        pro_case = prior_note
        con_case = f"市场隐含概率 {m_yes*100:.1f}% · 价差摩擦 {spread*100:.1f}%"
        model_src = "BAYES_QUANT_FALLBACK"

    calibrated_no = round(1.0 - calibrated_yes, 4)
    edge_yes_pct = (calibrated_yes - m_yes - spread * 0.5) * 100.0
    edge_no_pct = (calibrated_no - m_no - spread * 0.5) * 100.0

    if edge_yes_pct >= edge_no_pct and edge_yes_pct >= float(min_edge_pct):
        action = "BET_YES"
        chosen_edge_pct = round(edge_yes_pct, 2)
        kelly_w = binary_fractional_kelly(
            calibrated_prob=calibrated_yes,
            market_price=m_yes,
            kelly_fraction=kelly_fraction,
        )
        entry_prob = m_yes
    elif edge_no_pct > edge_yes_pct and edge_no_pct >= float(min_edge_pct):
        action = "BET_NO"
        chosen_edge_pct = round(edge_no_pct, 2)
        kelly_w = binary_fractional_kelly(
            calibrated_prob=calibrated_no,
            market_price=m_no,
            kelly_fraction=kelly_fraction,
        )
        entry_prob = m_no
    else:
        action = "PASS"
        chosen_edge_pct = round(max(edge_yes_pct, edge_no_pct), 2)
        kelly_w = 0.0
        entry_prob = m_yes

    suggested_stake_usd = round(max(0.0, float(bankroll_usd)) * kelly_w, 2)
    return {
        **market,
        "blind_prior_yes": blind_p0,
        "calibrated_prob_yes": calibrated_yes,
        "calibrated_prob_no": calibrated_no,
        "net_edge_pct": chosen_edge_pct,
        "action": action,
        "entry_price_prob": round(entry_prob, 4),
        "kelly_weight_pct": round(kelly_w * 100.0, 2),
        "suggested_stake_usd": suggested_stake_usd,
        "pro_case": pro_case,
        "con_case": con_case,
        "model_source": model_src,
    }


def scan_prediction_opportunities(
    *,
    limit: int = 12,
    use_llm: bool = False,
    save_path: Path | None = PREDICTION_SCAN_PATH,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    client: PolymarketClient | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """全自动扫描 Polymarket 活跃市场，执行三阶段贝叶斯校准与凯利排序。"""
    ref_now = now or datetime.now(timezone.utc)
    rt_cfg = load_runtime_config(runtime_config_path)
    pclient = client or PolymarketClient.from_runtime(
        secrets_path=secrets_path,
        timeout=float(rt_cfg.api_timeout_seconds),
    )
    raw_markets = pclient.fetch_active_markets(limit=max(4, min(20, int(limit))), now=ref_now)
    scored: list[dict[str, Any]] = []
    for idx, mk in enumerate(raw_markets):
        # 若开启 LLM，只对前 5 大成交量事件触发盲测对话以精准控制 Token 成本
        allow_llm = bool(use_llm and idx < 5)
        scored.append(
            evaluate_prediction_market(
                mk,
                bankroll_usd=rt_cfg.prediction_paper_capital_usd,
                min_edge_pct=rt_cfg.prediction_min_edge_pct,
                kelly_fraction=rt_cfg.prediction_kelly_fraction,
                use_llm=allow_llm,
                runtime_config_path=runtime_config_path,
                secrets_path=secrets_path,
            )
        )
    scored.sort(key=lambda x: (-1 if x["action"] != "PASS" else 0, -x["net_edge_pct"], -x["volume_usd"]), reverse=False)
    # Re-sort explicitly: actionable bets first, highest edge first
    scored.sort(key=lambda x: (0 if x["action"] != "PASS" else 1, -x["net_edge_pct"], -x["volume_usd"]))

    actionable = [x for x in scored if x["action"] != "PASS"]
    out = {
        "generated_utc": ref_now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "venue": "polymarket",
        "llm_used": any(x["model_source"] == "LLM_BLIND_DEBATE" for x in scored),
        "bankroll_usd": rt_cfg.prediction_paper_capital_usd,
        "min_edge_pct": rt_cfg.prediction_min_edge_pct,
        "kelly_fraction": rt_cfg.prediction_kelly_fraction,
        "total_scanned": len(scored),
        "actionable_count": len(actionable),
        "rows": scored,
    }
    if save_path is not None:
        atomic_write_json(save_path, out)
    return out
