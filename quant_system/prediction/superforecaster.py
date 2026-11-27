"""三阶段盲测 LLM 超级预测员 + 贝叶斯概率校准 + 二元 1/4 凯利公式下注器。"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import atomic_write_json
from quant_system.paths import PREDICTION_SCAN_PATH
from quant_system.prediction.polymarket_client import PolymarketClient
from quant_system.runtime_config import load_runtime_config


_TERM_ZH_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    (r"\bUS Presidential Election\b", "美国总统大选"),
    (r"\bU\.S\. Presidential Election\b", "美国总统大选"),
    (r"\bpresidential election\b", "总统大选"),
    (r"\bDemocratic presidential nomination\b", "民主党总统候选人提名"),
    (r"\bRepublican presidential nomination\b", "共和党总统候选人提名"),
    (r"\bFederal Reserve\b|\bthe Fed\b|\bFed\b", "美联储"),
    (r"\binterest rates?\b", "基准利率"),
    (r"\bcut rates?\b|\bcut interest rates?\b", "降息"),
    (r"\braise rates?\b|\bhike rates?\b", "加息"),
    (r"\bBitcoin\b|\bBTC\b", "比特币 (BTC)"),
    (r"\bEthereum\b|\bETH\b", "以太坊 (ETH)"),
    (r"\bSolana\b|\bSOL\b", "Solana (SOL)"),
    (r"\bNvidia\b|\bNVDA\b", "英伟达 (NVDA)"),
    (r"\bTesla\b|\bTSLA\b", "特斯拉 (TSLA)"),
    (r"\bApple\b|\bAAPL\b", "苹果 (AAPL)"),
    (r"\bRecession\b|\brecession\b", "经济衰退"),
    (r"\binflation\b|\bCPI\b", "通胀/CPI"),
    (r"\bChampions League\b", "欧冠联赛"),
    (r"\bPremier League\b", "英超联赛"),
    (r"\bWorld Cup\b", "世界杯"),
    (r"\bSuper Bowl\b", "超级碗"),
    (r"\bNBA Finals\b", "NBA 总决赛"),
    (r"\bceasefire\b", "停火协议"),
    (r"\btariffs?\b", "关税"),
)


def translate_market_question_zh(market: dict[str, Any]) -> tuple[str, str]:
    """$0 离线智能翻译 Polymarket 英文预测问题为通俗中文标题与结算说明（LLM 模式下会由大模型进一步精译）。"""
    q = str(market.get("question") or market.get("event_title") or "").strip()
    days = float(market.get("days_to_expiry") or 30.0)
    end_d = str(market.get("end_date") or "")[:10]
    m_yes = float(market.get("market_prob_yes") or 0.5)
    cat = str(market.get("category") or "")

    def _sub_terms(text: str) -> str:
        out = text
        for pat, rep in _TERM_ZH_REPLACEMENTS:
            out = re.sub(pat, rep, out, flags=re.IGNORECASE)
        return out.strip()

    zh_q = ""
    m_win = re.match(r"^Will\s+(.+?)\s+win\s+(?:the\s+)?(.+?)\??$", q, flags=re.IGNORECASE)
    m_hit = re.match(r"^Will\s+(.+?)\s+(?:reach|hit|exceed|trade above|close above|be above)\s+(.+?)\??$", q, flags=re.IGNORECASE)
    m_drop = re.match(r"^Will\s+(.+?)\s+(?:dip|drop|fall|close below|be below)\s+(.+?)\??$", q, flags=re.IGNORECASE)
    m_will = re.match(r"^Will\s+(.+?)\s+(be|cut|raise|approve|launch|announce|sign|pass|happen|occur)\s+(.+?)\??$", q, flags=re.IGNORECASE)

    if m_win:
        subj, target = _sub_terms(m_win.group(1)), _sub_terms(m_win.group(2))
        zh_q = f"【竞猜胜者】{subj} 能否赢得「{target}」？"
    elif m_hit:
        subj, target = _sub_terms(m_hit.group(1)), _sub_terms(m_hit.group(2))
        zh_q = f"【看涨达标】{subj} 能否涨破 / 触及 {target}？"
    elif m_drop:
        subj, target = _sub_terms(m_drop.group(1)), _sub_terms(m_drop.group(2))
        zh_q = f"【下跌触发】{subj} 是否会跌破 {target}？"
    elif m_will:
        subj = _sub_terms(m_will.group(1))
        verb_map = {
            "be": "是否会成为/处于",
            "cut": "是否会下调",
            "raise": "是否会上调",
            "approve": "是否会批准",
            "launch": "是否会发布",
            "announce": "是否会宣布",
            "sign": "是否会签署",
            "pass": "是否会通过",
            "happen": "是否会发生",
            "occur": "是否会发生",
        }
        verb_zh = verb_map.get(m_will.group(2).lower(), "是否会")
        rest = _sub_terms(m_will.group(3))
        zh_q = f"【事件预测】{subj} {verb_zh} {rest}？"
    else:
        zh_q = f"【预测合约】{_sub_terms(q)}"

    time_txt = f"预计 {end_d} 结算（约 {days:.0f} 天后）" if end_d else f"距结算约 {days:.0f} 天"
    if days > 180:
        time_txt += " · 远期长锁仓盘"
    elif days <= 14:
        time_txt += " · 近期高波动事件"
    summary_zh = f"{time_txt} · 买 YES=赌事件成真(当前成本 {m_yes*100:.1f}¢/份，赢赚 $1)，买 NO=赌不会发生({(1-m_yes)*100:.1f}¢/份)"
    if cat:
        summary_zh = f"[{cat}] {summary_zh}"
    return zh_q, summary_zh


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
    """$0 盲测先验估计：区分多候选人互斥盘与二元单事件，彻底消除冷门候选人假 Edge。"""
    q = str(market.get("question") or "").lower()
    days = float(market.get("days_to_expiry") or 30.0)
    is_multi = bool(market.get("is_multi_outcome"))
    sib_cnt = max(1, int(market.get("sibling_count") or 1))
    m_yes = float(market.get("market_prob_yes") or 0.5)

    if is_multi and sib_cnt >= 3:
        # 多候选人互斥市场（如大选/冠军）：合理无信息先验应为 1/N，绝不能盲给 46% 制造假买多信号
        base = max(0.04, min(0.45, 1.0 / min(16, sib_cnt)))
        if m_yes < 0.15:
            base = min(base, m_yes * 1.05)
        note = f"多候选互斥基准率 (1/{sib_cnt})，防止冷门选项高估"
    else:
        base = 0.42
        note = "中性基准先验(均值回归+到期惩罚)"
        if any(k in q for k in ("cut", "lower", "rate", "fed", "fomc", "recession", "war", "default")):
            base = 0.34 if days <= 45 else 0.41
            note = "宏观政策/尾部事件保守先验(防止市场短期情绪高估)"
        elif any(k in q for k in ("etf", "approve", "ipo", "launch", "hit", "above", "reach", "all time high")):
            base = 0.36 if days <= 30 else 0.44
            note = "单边里程碑事件基准率先验(考虑时间衰减)"
        elif any(k in q for k in ("win", "election", "nominee", "champion")):
            base = 0.45 if m_yes >= 0.25 else max(0.06, m_yes * 1.08)
            note = "竞猜竞争基准率先验"

    liq = float(market.get("liquidity_usd") or 0.0)
    if liq < 10_000.0:
        base = 0.65 * base + 0.35 * m_yes
    return round(max(0.04, min(0.95, base)), 4), note


def _llm_superforecast_blind(
    market: dict[str, Any],
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict[str, Any] | None:
    """三阶段盲测 LLM 超级预测：隐去市场报价 m，输出精准中文翻译 + 正反证据 + 独立校准概率。"""
    try:
        from quant_system.llm.provider_gateway import call_chat_completion, resolve_llm_runtime

        rt = load_runtime_config(runtime_config_path)
        if not rt.llm_enabled:
            return None
        resolved = resolve_llm_runtime(cfg=rt, secrets_path=secrets_path)
        if not resolved.get("ready"):
            return None

        prompt = (
            "你是 Philip Tetlock 体系的超级预测员（Superforecaster）。你现在处于【盲测模式】，"
            "我刻意隐藏了 Polymarket 当前赔率，请仅凭事实基准率、事件结算规则与时间约束独立给出严谨概率，并把英文题译为通俗中文。\n"
            f"事件问题：{market.get('question')}\n"
            f"所属分类：{market.get('category')} | 距结算剩余天数：{market.get('days_to_expiry')} 天\n"
            f"结算规则摘要：{str(market.get('description') or '')[:320]}\n"
            "请严格只输出一行 JSON：\n"
            '{"question_zh": "<=30字通俗中文事件标题", "summary_zh": "<=40字白话说明该事件赌的是什么", '
            '"blind_prior": 0.05..0.95, "pro_case": "<=25字YES硬证据", "con_case": "<=25字NO反方证据", '
            '"calibrated_prob_yes": 0.05..0.95, "confidence": "HIGH|MEDIUM|LOW"}'
        )
        res = call_chat_completion(
            messages=[{"role": "user", "content": prompt}],
            cfg=rt,
            secrets_path=secrets_path,
            max_tokens=480,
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
            "question_zh": str(data.get("question_zh") or "")[:80],
            "summary_zh": str(data.get("summary_zh") or "")[:100],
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
    """对单条 Polymarket 市场完成 中文语义摘要 -> 盲测先验 -> 贝叶斯校准 -> Edge 过滤 -> 1/4 凯利定容。"""
    m_yes = float(market.get("market_prob_yes") or 0.5)
    m_no = float(market.get("market_prob_no") or (1.0 - m_yes))
    spread = float(market.get("spread_prob") or 0.015)
    fallback_q_zh, fallback_sum_zh = translate_market_question_zh(market)

    llm_res = (
        _llm_superforecast_blind(market, runtime_config_path=runtime_config_path, secrets_path=secrets_path)
        if use_llm
        else None
    )
    if llm_res is not None:
        blind_p0 = llm_res["blind_prior"]
        raw_p = llm_res["calibrated_prob_yes"]
        calibrated_yes = round(max(0.02, min(0.98, 0.75 * raw_p + 0.25 * m_yes)), 4)
        pro_case = llm_res["pro_case"] or "LLM 正方支持事件落地"
        con_case = llm_res["con_case"] or "LLM 反方警示时间窗口阻力"
        question_zh = llm_res["question_zh"] or fallback_q_zh
        summary_zh = llm_res["summary_zh"] or fallback_sum_zh
        model_src = llm_res["source"]
    else:
        blind_p0, prior_note = _deterministic_blind_prior(market)
        question_zh = fallback_q_zh
        summary_zh = fallback_sum_zh
        is_multi = bool(market.get("is_multi_outcome"))
        longshot_correction = 0.0
        if m_yes <= 0.18:
            longshot_correction = -0.02
        elif m_yes >= 0.80:
            longshot_correction = -0.04
        # 多候选人盘更加尊重市场隐含共识，避免离线规则产生系统性高估
        w_prior = 0.25 if is_multi else 0.45
        calibrated_yes = round(max(0.02, min(0.98, w_prior * blind_p0 + (1.0 - w_prior) * m_yes + longshot_correction)), 4)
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
        "question_zh": question_zh,
        "summary_zh": summary_zh,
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
    horizon: str = "near_60d",  # "near_60d" | "all"
    save_path: Path | None = PREDICTION_SCAN_PATH,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    client: PolymarketClient | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """全自动扫描 Polymarket 活跃市场，默认聚焦 60 天内结算高流动性事件并附中文说明。"""
    ref_now = now or datetime.now(timezone.utc)
    rt_cfg = load_runtime_config(runtime_config_path)
    pclient = client or PolymarketClient.from_runtime(
        secrets_path=secrets_path,
        timeout=float(rt_cfg.api_timeout_seconds),
    )
    max_days = None if str(horizon or "").lower() == "all" else 60.0
    raw_markets = pclient.fetch_active_markets(
        limit=max(4, min(20, int(limit))),
        max_days_to_expiry=max_days,
        max_per_event=2,
        now=ref_now,
    )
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
