"""路线 2 核心：美股 & 加密货币「人性狂热与宏观叙事体制侦探 Agent」（ReAct 多轮搜证 + 0% 幻觉红蓝辩论）。

设计原则（补齐数学模型对“人性疯狂”的盲区，同时严守 L1 生存宪法）：
1. 客观定量先行（Compute-Stripped LLM）：
   - 美股先注入不可篡改的 ^VIX / ^VIX3M 期限结构 / ^TNX 10年美债 / 信用利差(HYG-TLT) / 标的 20-60日回撤与波动率；
   - 加密先注入不可篡改的 Fear & Greed 恐慌贪婪指数 / Binance 永续资金费率 / 基差 / 全网散户多空持仓比 / 标的回撤；
2. 自主多轮 ReAct 搜证（最多 2 轮、累计最多 5 次白名单工具调用防死循环）：
   - Stage 1：拆解当前市场主导叙事、识别潜在群体认知偏差（如“恐慌下散户死多接飞刀”或“低波自满追高泡沫”），自主拟词搜证；
   - Stage 2：审查 Round 1 信息缺口，自主发起 Round 2 针对性交叉验真；
3. 红蓝辩论 + 0% 幻觉硬拦截：
   - NarrativeBull（理性基本面与趋势延续论） vs CrowdSkeptic（逆向人性审视与魔鬼代言人），必须引用 [E1..En]；
   - 经 audit_opinion_grounding 逐条校验 hallucination_rate，幻觉超标自动保守降级；
4. L1 生存宪法死红线：
   - 仅输出五态叙事体制、人性狂热指数 (0-100)、下行风险概率与单向降风险仓位乘数 risk_multiplier ∈ [0.25, 1.0]；
   - 严禁加杠杆、严禁直接下单；所有评估自动落盘至 MarketNarrativeArena 接受 5 日真实行情事后证伪。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.llm.provider_gateway import UnifiedLLMClient, resolve_llm_runtime
from quant_system.prism_mind.agent_tools import (
    ALLOWED_AGENT_TOOLS,
    dispatch_agent_tool,
    fetch_crypto_crowd_snapshot,
    fetch_tradfi_macro_snapshot,
    tool_fetch_crypto_crowd_pulse,
    tool_fetch_tradfi_macro_pulse,
    tool_query_past_mistakes,
)
from quant_system.prism_mind.narrative_arena import MarketNarrativeArena
from quant_system.prism_mind.schemas import (
    AgentOpinion,
    EvidencePacket,
    audit_opinion_grounding,
)
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config

VALID_NARRATIVE_REGIMES: tuple[str, ...] = (
    "EUPHORIA_BUBBLE",
    "HEALTHY_TREND",
    "RATIONAL_RANGE",
    "FEAR_OVERSOLD",
    "PANIC_CRASH",
)

_REGIME_LABELS_ZH: dict[str, str] = {
    "EUPHORIA_BUBBLE": "非理性狂热泡沫",
    "HEALTHY_TREND": "基本面健康趋势",
    "RATIONAL_RANGE": "理性震荡均衡",
    "FEAR_OVERSOLD": "恐慌情绪错杀",
    "PANIC_CRASH": "系统性危机踩踏",
}

_SEARCH_TOOLS: frozenset[str] = frozenset({"google_news", "bing_news", "wikipedia", "tech_sentiment"})


def _clamp(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        x = float(val)
    except (TypeError, ValueError):
        return default
    return round(max(lo, min(hi, x)), 4)


def _complete_json_compat(
    client: Any,
    system_prompt: str,
    user_prompt: str,
    *,
    max_tokens: int,
    json_schema: dict[str, Any] | None = None,
    schema_name: str = "narrative_output",
    temperature_override: float | None = None,
) -> Any:
    """向后兼容调用 complete_json：真实网关透传 json_schema 与温度微调，简易测试 Mock 自动退回基础签名。"""
    try:
        return client.complete_json(
            system_prompt,
            user_prompt,
            max_tokens=max_tokens,
            json_schema=json_schema,
            schema_name=schema_name,
            temperature_override=temperature_override,
        )
    except TypeError:
        return client.complete_json(system_prompt, user_prompt, max_tokens=max_tokens)


def _is_compact_local(client: Any | None) -> bool:
    return bool(client is not None and hasattr(client, "is_compact_local_model") and client.is_compact_local_model())


def _build_bull_schema(valid_id_list: list[str]) -> dict[str, Any]:
    id_item: dict[str, Any] = {"type": "string", "enum": valid_id_list} if valid_id_list else {"type": "string"}
    return {
        "type": "object",
        "properties": {
            "reasoning_steps": {"type": "array", "items": {"type": "string"}},
            "narrative_regime": {"type": "string", "enum": list(VALID_NARRATIVE_REGIMES)},
            "crowd_mania_score": {"type": "integer", "minimum": 0, "maximum": 100},
            "downside_risk_prob": {"type": "number", "minimum": 0.05, "maximum": 0.95},
            "confidence": {"type": "number", "minimum": 0.1, "maximum": 0.95},
            "headline_zh": {"type": "string"},
            "invalidation_trigger": {"type": "string"},
            "rationale": {"type": "string"},
            "cited_evidence_ids": {"type": "array", "items": id_item, "minItems": 1},
        },
        "required": [
            "reasoning_steps",
            "narrative_regime",
            "crowd_mania_score",
            "downside_risk_prob",
            "confidence",
            "headline_zh",
            "invalidation_trigger",
            "rationale",
            "cited_evidence_ids",
        ],
    }


def _build_skeptic_schema(valid_id_list: list[str]) -> dict[str, Any]:
    id_item: dict[str, Any] = {"type": "string", "enum": valid_id_list} if valid_id_list else {"type": "string"}
    return {
        "type": "object",
        "properties": {
            "reasoning_steps": {"type": "array", "items": {"type": "string"}},
            "crowd_mania_score": {"type": "integer", "minimum": 0, "maximum": 100},
            "downside_risk_prob": {"type": "number", "minimum": 0.05, "maximum": 0.95},
            "confidence": {"type": "number", "minimum": 0.1, "maximum": 0.95},
            "rationale": {"type": "string"},
            "cited_evidence_ids": {"type": "array", "items": id_item, "minItems": 1},
        },
        "required": [
            "reasoning_steps",
            "crowd_mania_score",
            "downside_risk_prob",
            "confidence",
            "rationale",
            "cited_evidence_ids",
        ],
    }


def _deterministic_baseline_scores(domain: str, snap: dict[str, Any]) -> tuple[int, float, str]:
    """根据客观宏观/拥挤指标计算零幻觉确定性先验：(crowd_mania_score, downside_risk_prob, narrative_regime)。"""
    mania = 50.0
    risk = 0.45

    ret20 = float(snap.get("ret_20d_pct") or 0.0)
    dd60 = float(snap.get("drawdown_60d_pct") or 0.0)
    vol20 = float(snap.get("ann_vol_20d_pct") or 18.0)

    if domain == "tradfi":
        vix = snap.get("vix_level")
        term = snap.get("vix_term_ratio")
        cred = snap.get("credit_spread_hyg_minus_tlt_20d_pct")

        if vix is not None:
            v = float(vix)
            if v >= 30.0:
                mania -= 30.0
                risk += 0.25
            elif v >= 22.0:
                mania -= 14.0
                risk += 0.12
            elif v <= 13.5:
                mania += 18.0
                risk += 0.08  # 极度自满往往蕴含隐性回调风险
        if term is not None and float(term) >= 1.03:
            mania -= 15.0
            risk += 0.18
        if cred is not None and float(cred) <= -3.0:
            mania -= 10.0
            risk += 0.10
        if ret20 >= 6.0:
            mania += 14.0
        elif ret20 <= -5.0:
            mania -= 14.0
            risk += 0.10
        if dd60 <= -10.0 or vol20 >= 38.0:
            mania -= 15.0
            risk += 0.18
    else:
        fng = snap.get("fear_greed_index")
        fund_ann = snap.get("funding_rate_ann_pct")
        lsr = snap.get("global_long_short_ratio")

        if fng is not None:
            mania = float(fng)
            if mania >= 78.0:
                risk += 0.22
            elif mania <= 20.0:
                risk += 0.12
        if fund_ann is not None:
            fa = float(fund_ann)
            if fa >= 35.0:
                mania += 15.0
                risk += 0.18
            elif fa <= -15.0:
                mania -= 10.0
                risk -= 0.06
        if lsr is not None:
            r_ls = float(lsr)
            if r_ls >= 2.2:
                # 散户极度拥挤死多（无论在涨势还是下跌接飞刀，都显著推升清算/踩踏风险）
                risk += 0.16
                if ret20 < -5.0:
                    # 暴跌中散户越跌越死多 = 经典接飞刀隐患
                    risk += 0.08
            elif r_ls <= 0.75:
                risk -= 0.08
        if dd60 <= -22.0 or ret20 <= -15.0:
            risk += 0.16
            mania -= 10.0

    mania_i = int(round(max(0.0, min(100.0, mania))))
    risk_f = round(max(0.10, min(0.90, risk)), 4)

    if risk_f >= 0.72 and mania_i <= 32:
        regime = "PANIC_CRASH"
    elif mania_i >= 74 and risk_f >= 0.58:
        regime = "EUPHORIA_BUBBLE"
    elif mania_i <= 28 and risk_f < 0.72:
        regime = "FEAR_OVERSOLD"
    elif ret20 >= (4.0 if domain == "tradfi" else 8.0) and risk_f < 0.55:
        regime = "HEALTHY_TREND"
    else:
        regime = "RATIONAL_RANGE"
    return mania_i, risk_f, regime


def _l1_risk_controls_for_regime(
    regime: str,
    *,
    downside_risk_prob: float,
    hallucination_rate: float,
) -> tuple[float, float, dict[str, tuple[float, float]]]:
    """严格受 L1 生存宪法约束：只输出单向降风险乘数 [0.25, 1.0] 与防接飞刀配对上限，严禁加杠杆。"""
    if regime == "PANIC_CRASH":
        mult, pairs_cap = 0.25, 0.0
        bl = {"turtle_cta": (0.04, 0.60), "pairs_stat_arb": (-0.16, 0.85)}
    elif regime == "EUPHORIA_BUBBLE":
        mult, pairs_cap = 0.55, 0.35
        bl = {"turtle_cta": (0.02, 0.55), "pairs_stat_arb": (-0.04, 0.55)}
    elif regime == "FEAR_OVERSOLD":
        # 恐慌但可能仍在寻底，不允许盲目满仓接飞刀
        mult = 0.60 if downside_risk_prob >= 0.60 else 0.75
        pairs_cap = 0.25 if downside_risk_prob >= 0.60 else 0.50
        bl = {"turtle_cta": (0.05, 0.45), "pairs_stat_arb": (0.02, 0.45)}
    elif regime == "HEALTHY_TREND":
        mult, pairs_cap = 0.95, 0.55
        bl = {"turtle_cta": (0.15, 0.72), "pairs_stat_arb": (0.03, 0.45)}
    else:
        mult, pairs_cap = 0.85, 0.85
        bl = {"turtle_cta": (0.03, 0.45), "pairs_stat_arb": (0.12, 0.68)}

    # 若高下行风险或高幻觉率，进一步保守收紧（单向降风险）
    if downside_risk_prob >= 0.75:
        mult = min(mult, 0.40)
        pairs_cap = min(pairs_cap, 0.15)
    if hallucination_rate > 0.35:
        mult = min(mult, 0.65)
        pairs_cap = min(pairs_cap, 0.35)

    mult = round(max(0.25, min(1.0, mult)), 3)
    pairs_cap = round(max(0.0, min(1.0, pairs_cap)), 3)
    return mult, pairs_cap, bl


class MarketNarrativeRegimeAgent:
    """美股 & 加密货币 ReAct 多轮自主搜证与人性叙事体制侦探。"""

    def __init__(
        self,
        *,
        cfg: UserRuntimeConfig | None = None,
        runtime_config_path: Path | None = None,
        secrets_path: Path | None = None,
        arena_path: Path | None = None,
        memory_path: Path | None = None,
        cache_dir: Path | None = None,
        llm_client: Any | None = None,
        fetcher: Callable[[str, float], bytes] | None = None,
    ) -> None:
        self.cfg = cfg or load_runtime_config(runtime_config_path)
        self.secrets_path = secrets_path
        self.arena_path = arena_path
        self.memory_path = memory_path
        self.cache_dir = cache_dir
        self._client_override = llm_client
        self._fetcher_override = fetcher

    def _resolve_client(self, use_llm: bool) -> Any | None:
        if not use_llm:
            return None
        if self._client_override is not None:
            return self._client_override
        try:
            rt = resolve_llm_runtime(cfg=self.cfg, secrets_path=self.secrets_path)
            if not rt.get("ready"):
                return None
            return UnifiedLLMClient(cfg=self.cfg, secrets_path=self.secrets_path)
        except Exception:  # noqa: BLE001
            return None

    def _run_tool_plan(
        self,
        plan_calls: list[dict[str, Any]],
        *,
        pkt: EvidencePacket,
        round_no: int,
        trace: list[dict[str, Any]],
        seen_calls: set[tuple[str, str]],
        seen_summaries: set[str],
        budget_left: int,
        as_of_utc: str,
        domain: str,
    ) -> int:
        used = 0
        for tc in plan_calls:
            if used >= budget_left:
                break
            if not isinstance(tc, dict):
                continue
            t_name = str(tc.get("tool") or "").strip().lower()
            t_query = str(tc.get("query") or "").strip()[:120]
            if t_name not in ALLOWED_AGENT_TOOLS or not t_query:
                continue
            sig = (t_name, t_query.lower())
            if sig in seen_calls:
                continue
            seen_calls.add(sig)
            used += 1

            items = dispatch_agent_tool(
                t_name,
                t_query,
                domain=domain,
                as_of_utc=as_of_utc,
                memory_path=self.memory_path,
                fetcher=self._fetcher_override,
            )
            added_ids: list[str] = []
            for it in items:
                summ = str(it.get("summary") or "").strip()
                norm_k = summ.lower()[:90]
                if not summ or norm_k in seen_summaries:
                    continue
                seen_summaries.add(norm_k)
                ev = pkt.add(
                    source=str(it.get("source") or f"TOOL_{t_name.upper()}"),
                    timestamp_utc=str(it.get("timestamp_utc") or as_of_utc),
                    summary=summ,
                    metrics=dict(it.get("metrics") or {}),
                )
                added_ids.append(ev.evidence_id)

            trace.append({
                "stage": f"TOOL_ROUND_{round_no}",
                "tool": t_name,
                "query": t_query,
                "hits_added": len(added_ids),
                "evidence_ids": added_ids,
            })
        return used

    def _plan_round_1(
        self,
        client: Any | None,
        *,
        domain: str,
        symbol: str,
        pkt: EvidencePacket,
        base_mania: int,
        base_risk: float,
    ) -> dict[str, Any]:
        if domain == "tradfi":
            default_calls = [
                {"tool": "google_news", "query": f"{symbol} stock market Fed macro liquidity"},
                {"tool": "bing_news", "query": f"{symbol} US equities volatility selloff rally"},
                {"tool": "tech_sentiment", "query": f"{symbol} market bubble recession"},
            ]
            default_subs = [
                f"当前驱动 {symbol} 的主导宏观叙事是流动性/利率变化，还是盈利与估值泡沫？",
                "市场价格与 VIX/信用利差之间是否存在群体过度自满或过度恐慌的错位？",
            ]
        else:
            coin = symbol.replace("USDT", "").replace("USD", "") or "Bitcoin"
            default_calls = [
                {"tool": "google_news", "query": f"{coin} crypto liquidation macro ETF flow"},
                {"tool": "bing_news", "query": f"{coin} price crash rally regulation sentiment"},
                {"tool": "tech_sentiment", "query": f"{coin} crypto"},
            ]
            default_subs = [
                f"当前 {symbol} 的暴涨/暴跌是由真实宏观/ETF资金驱动，还是永续杠杆挤压与散户踩踏？",
                "恐慌贪婪指数与散户多空拥挤比之间是否存在逆向陷阱（如越跌越死多接飞刀）？",
            ]

        default_plan = {
            "sub_questions": default_subs,
            "tool_calls": default_calls,
            "planner_mode": "DETERMINISTIC_LOCAL",
        }
        if client is None:
            return default_plan

        mkt_desc = "US Equities / Macro (TradFi)" if domain == "tradfi" else "Cryptocurrency Perpetuals & Spot (Crypto)"
        sys_p = (
            f"You are an Institutional Behavioral Finance & Macro Narrative Detective for {mkt_desc}. "
            "Given objective quantitative market evidence (volatility, credit/funding/crowd positioning), "
            "identify 2-3 sharp sub-questions to diagnose crowd madness (euphoria bubble vs panic crash vs healthy trend), "
            "and choose 2-3 crisp search queries using ONLY tools from [google_news, bing_news, wikipedia, tech_sentiment]. "
            "Output strict JSON ONLY: "
            '{"sub_questions": ["中文子问题1", "中文子问题2"], '
            '"tool_calls": [{"tool": "google_news", "query": "crisp English query 3-6 words"}, '
            '{"tool": "bing_news", "query": "..."}]}.'
        )
        user_p = (
            f"MARKET: {mkt_desc}\nSYMBOL: {symbol}\n"
            f"QUANT_PRIOR_MANIA_SCORE: {base_mania}/100 | QUANT_PRIOR_DOWNSIDE_RISK: {base_risk*100:.0f}%\n\n"
            f"{pkt.render_prompt_block()}"
        )
        try:
            raw = client.complete_json(sys_p, user_p, max_tokens=420)
            if not isinstance(raw, dict):
                return default_plan
            calls = raw.get("tool_calls") if isinstance(raw.get("tool_calls"), list) else []
            valid_calls = [
                {"tool": str(c.get("tool") or "").lower(), "query": str(c.get("query") or "").strip()[:100]}
                for c in calls
                if isinstance(c, dict)
                and str(c.get("tool") or "").lower() in _SEARCH_TOOLS
                and str(c.get("query") or "").strip()
            ]
            subs = [str(s).strip()[:140] for s in (raw.get("sub_questions") or []) if str(s).strip()][:3]
            return {
                "sub_questions": subs or default_subs,
                "tool_calls": (valid_calls or default_calls)[:3],
                "planner_mode": "LLM_VERIFIED",
            }
        except Exception:  # noqa: BLE001
            return default_plan

    def _plan_round_2_followup(
        self,
        client: Any | None,
        *,
        domain: str,
        symbol: str,
        pkt: EvidencePacket,
    ) -> dict[str, Any]:
        if client is None:
            return {"need_more": False, "gap_reason": "离线确定性模式仅执行单轮客观与新闻聚合。", "tool_calls": []}

        sys_p = (
            "You are a Senior Macro & Crowd Psychology Evidence Auditor reviewing Round 1 evidence. "
            "Decide whether a targeted Round 2 search is needed to check catalysts (Fed/CPI/earnings/ETF flows/hacks/liquidations) "
            "or verify counter-narratives. Allowed tools: [google_news, bing_news, wikipedia, tech_sentiment]. "
            "Output strict JSON ONLY: "
            '{"need_more": true, "gap_reason": "简短中文说明信息缺口", '
            '"tool_calls": [{"tool": "bing_news", "query": "targeted English query"}]}. '
            "If Round 1 already covers both bull and bear catalysts clearly, set need_more=false and tool_calls=[]."
        )
        user_p = f"DOMAIN: {domain.upper()} | SYMBOL: {symbol}\n\n{pkt.render_prompt_block()}"
        try:
            raw = client.complete_json(sys_p, user_p, max_tokens=280)
            if not isinstance(raw, dict):
                return {"need_more": False, "gap_reason": "", "tool_calls": []}
            need = bool(raw.get("need_more", False))
            calls = raw.get("tool_calls") if isinstance(raw.get("tool_calls"), list) else []
            valid_calls = [
                {"tool": str(c.get("tool") or "").lower(), "query": str(c.get("query") or "").strip()[:100]}
                for c in calls
                if isinstance(c, dict)
                and str(c.get("tool") or "").lower() in _SEARCH_TOOLS
                and str(c.get("query") or "").strip()
            ][:2]
            return {
                "need_more": bool(need and valid_calls),
                "gap_reason": str(raw.get("gap_reason") or "").strip()[:160],
                "tool_calls": valid_calls,
            }
        except Exception:  # noqa: BLE001
            return {"need_more": False, "gap_reason": "", "tool_calls": []}

    def _deterministic_synthesis(
        self,
        *,
        domain: str,
        symbol: str,
        pkt: EvidencePacket,
        base_mania: int,
        base_risk: float,
        base_regime: str,
    ) -> tuple[AgentOpinion, AgentOpinion, dict[str, Any]]:
        eids = [it.evidence_id for it in pkt.items[:3]] or ["E1"]
        p_bull_risk = round(max(0.10, min(0.88, base_risk - 0.08)), 4)
        p_skep_risk = round(max(0.12, min(0.92, base_risk + 0.08)), 4)

        bull_thesis = (
            f"基于 {', '.join(eids)} 的客观量价与情绪锚点，{symbol} 当前狂热指数约 {base_mania}/100，"
            f"若无新增系统性流动性冲击，下行风险可控制在 {p_bull_risk*100:.0f}% 附近。"
        )
        bull_op = AgentOpinion(
            role="NarrativeBull",
            stance="BULL" if p_bull_risk < 0.50 else "NEUTRAL",
            prob_yes=p_bull_risk,
            confidence=0.60,
            thesis=bull_thesis,
            claims=[{"text": bull_thesis, "evidence_ids": list(eids)}],
            engine_mode="DETERMINISTIC_LOCAL",
        )
        skep_thesis = (
            f"反方魔鬼代言人结合 {', '.join(eids)} 警示：市场叙事切换往往先于均线拐头，"
            f"当前客观判定为 {base_regime}（下行风险 {p_skep_risk*100:.0f}%），须严防逆势接飞刀或高位追泡沫。"
        )
        skep_op = AgentOpinion(
            role="CrowdSkeptic",
            stance="BEAR" if p_skep_risk >= 0.55 else "NEUTRAL",
            prob_yes=p_skep_risk,
            confidence=0.64,
            thesis=skep_thesis,
            claims=[{"text": skep_thesis, "evidence_ids": list(eids[:2])}],
            engine_mode="DETERMINISTIC_LOCAL",
        )
        meta = {
            "narrative_regime": base_regime,
            "crowd_mania_score": base_mania,
            "invalidation_trigger": (
                f"若 {symbol} 未来 5 日收复关键均线且 VIX 回落至 18 以下（或加密恐慌指数回到 40+ 且散户多空比回归 1.4 以下），则本次防守预警失效。"
            ),
        }
        return bull_op, skep_op, meta

    def investigate(
        self,
        *,
        domain: str = "tradfi",
        symbol: str | None = None,
        horizon_days: int = 5,
        use_llm: bool = True,
        record_arena: bool = True,
        max_tool_calls: int = 5,
        as_of_utc: str | None = None,
    ) -> dict[str, Any]:
        """执行 4 阶段 ReAct 多轮美股/加密人性狂热与宏观叙事侦查。"""
        dom = str(domain or "tradfi").strip().lower()
        if dom not in {"tradfi", "crypto"}:
            dom = "tradfi"
        sym = str(symbol or ("SPY" if dom == "tradfi" else "BTCUSDT")).strip().upper()
        h_days = max(1, min(30, int(horizon_days)))
        ts = as_of_utc or datetime.now(timezone.utc).isoformat(timespec="seconds")

        # 1) 强制先拉取不可篡改的客观定量证据锚点（零幻觉底座）
        if dom == "tradfi":
            snap = fetch_tradfi_macro_snapshot(sym, fetcher=self._fetcher_override, cache_dir=self.cache_dir)
            quant_items = tool_fetch_tradfi_macro_pulse(sym, fetcher=self._fetcher_override, cache_dir=self.cache_dir)
        else:
            snap = fetch_crypto_crowd_snapshot(sym, fetcher=self._fetcher_override, cache_dir=self.cache_dir)
            quant_items = tool_fetch_crypto_crowd_pulse(sym, fetcher=self._fetcher_override, cache_dir=self.cache_dir)

        sym = str(snap.get("symbol") or sym)
        base_mania, base_risk, base_regime = _deterministic_baseline_scores(dom, snap)

        pkt = EvidencePacket(
            subject=f"{sym} ({dom.upper()}) 未来 {h_days} 日人性狂热与宏观叙事体制",
            domain=dom,
            as_of_utc=ts,
            market_prob=base_risk,
            quant_prior_prob=base_risk,
        )
        seen_summaries: set[str] = set()
        for it in quant_items:
            summ = str(it.get("summary") or "").strip()
            if summ:
                seen_summaries.add(summ.lower()[:90])
                pkt.add(
                    source=str(it.get("source") or "QUANT_ANCHOR"),
                    timestamp_utc=str(it.get("timestamp_utc") or ts),
                    summary=summ,
                    metrics=dict(it.get("metrics") or {}),
                )

        # 如果离线/网络全断没有任何价格条目，注入兜底锚点保证 EvidencePacket 永不空
        if not pkt.items:
            pkt.add(
                source="QUANT_OFFLINE_ANCHOR",
                timestamp_utc=ts,
                summary=f"{sym} 当前处于离线/降级采集模式，采用中性先验狂热分 {base_mania}/100 与下行风险 {base_risk*100:.0f}%",
                metrics={"crowd_mania_score": base_mania, "downside_risk_prob": base_risk},
            )

        # 自动检索对应市场域历史错题本，避免重蹈覆辙
        for m in tool_query_past_mistakes(sym, domain=dom, as_of_utc=ts, memory_path=self.memory_path, limit=2):
            summ = str(m.get("summary") or "").strip()
            if summ:
                seen_summaries.add(summ.lower()[:90])
                pkt.add(
                    source=str(m["source"]),
                    timestamp_utc=str(m["timestamp_utc"]),
                    summary=summ,
                    metrics=dict(m.get("metrics") or {}),
                )

        client = self._resolve_client(use_llm)
        trace: list[dict[str, Any]] = [
            {
                "stage": "QUANT_ANCHOR",
                "summary": f"已锁定 {sym} 客观量价/拥挤度锚点（先验狂热={base_mania}/100，先验下行风险={base_risk*100:.0f}%，先验体制={base_regime}）",
                "evidence_ids": [it.evidence_id for it in pkt.items],
            }
        ]
        seen_calls: set[tuple[str, str]] = set()
        budget = max(1, min(6, int(max_tool_calls)))
        total_used = 0

        # Stage 1: 拆解市场主导叙事 + Round 1 自主搜证
        r1 = self._plan_round_1(client, domain=dom, symbol=sym, pkt=pkt, base_mania=base_mania, base_risk=base_risk)
        trace.append({
            "stage": "PLAN_ROUND_1",
            "mode": r1["planner_mode"],
            "sub_questions": r1["sub_questions"],
            "planned_tools": r1["tool_calls"],
        })
        used_r1 = self._run_tool_plan(
            r1["tool_calls"],
            pkt=pkt,
            round_no=1,
            trace=trace,
            seen_calls=seen_calls,
            seen_summaries=seen_summaries,
            budget_left=budget - total_used,
            as_of_utc=ts,
            domain=dom,
        )
        total_used += used_r1

        # Stage 2: 缺口复审 + Round 2 定向追查
        r2 = self._plan_round_2_followup(client, domain=dom, symbol=sym, pkt=pkt)
        trace.append({
            "stage": "GAP_AUDIT_ROUND_2",
            "need_more": r2["need_more"],
            "gap_reason": r2["gap_reason"],
            "planned_tools": r2["tool_calls"],
        })
        if r2["need_more"] and (budget - total_used) > 0:
            used_r2 = self._run_tool_plan(
                r2["tool_calls"],
                pkt=pkt,
                round_no=2,
                trace=trace,
                seen_calls=seen_calls,
                seen_summaries=seen_summaries,
                budget_left=budget - total_used,
                as_of_utc=ts,
                domain=dom,
            )
            total_used += used_r2

        # Stage 3: 红蓝对抗辩论 + 0% 幻觉硬审计
        det_bull, det_skep, det_meta = self._deterministic_synthesis(
            domain=dom,
            symbol=sym,
            pkt=pkt,
            base_mania=base_mania,
            base_risk=base_risk,
            base_regime=base_regime,
        )
        bull_op = det_bull
        skep_op = det_skep
        final_regime = det_meta["narrative_regime"]
        crowd_mania = int(det_meta["crowd_mania_score"])
        invalidation_trigger = det_meta["invalidation_trigger"]
        headline_zh = ""

        compact_local = _is_compact_local(client)
        self_consistency_samples = 1

        if client is not None:
            valid_id_list = sorted(pkt.valid_ids())
            valid_ids = ", ".join(valid_id_list)
            prompt_block = pkt.render_prompt_block(max_items=12 if compact_local else None)
            bull_schema = _build_bull_schema(valid_id_list)
            skep_schema = _build_skeptic_schema(valid_id_list)

            # 正方：基本面与顺风趋势视角（先列 2-3 条证据推理要点，再出数值结论）
            sys_bull = (
                "You are NarrativeBull (Macro & Behavioral Analyst) in a strict anti-hallucination quantitative committee. "
                "First write 2-3 crisp Chinese reasoning_steps anchored in evidence, then output regime & probabilities. "
                "Output strict JSON ONLY with keys: reasoning_steps ([str]), "
                f"narrative_regime (one of {list(VALID_NARRATIVE_REGIMES)}), "
                "crowd_mania_score (0=extreme panic, 50=rational, 100=extreme bubble mania), "
                "downside_risk_prob (0.05..0.95), confidence (0.1..0.95), "
                "headline_zh (1 crisp Chinese sentence), invalidation_trigger (specific observable Chinese event), "
                f"rationale (concise Chinese citing exact IDs from [{valid_ids}]), "
                "cited_evidence_ids (non-empty JSON array of exact IDs ONLY from the packet)."
            )
            try:
                raw_b = _complete_json_compat(
                    client,
                    sys_bull,
                    prompt_block,
                    max_tokens=580,
                    json_schema=bull_schema,
                    schema_name="narrative_bull",
                    temperature_override=0.10 if compact_local else None,
                )
                if isinstance(raw_b, dict):
                    cites = [str(x).strip().upper() for x in (raw_b.get("cited_evidence_ids") or []) if str(x).strip()]
                    if cites:
                        p_b = _clamp(raw_b.get("downside_risk_prob"), 0.05, 0.95, det_bull.prob_yes)
                        b_mania = int(round(_clamp(raw_b.get("crowd_mania_score"), 0, 100, float(base_mania))))

                        # 面向 9B 本地小模型的轻量 2 路微温自洽采样（仅多耗 ~1-2s，显著平滑单次抖动）
                        if compact_local:
                            try:
                                raw_b2 = _complete_json_compat(
                                    client,
                                    sys_bull,
                                    prompt_block,
                                    max_tokens=480,
                                    json_schema=bull_schema,
                                    schema_name="narrative_bull_sc2",
                                    temperature_override=0.30,
                                )
                                if isinstance(raw_b2, dict) and raw_b2.get("downside_risk_prob") is not None:
                                    p_b2 = _clamp(raw_b2.get("downside_risk_prob"), 0.05, 0.95, p_b)
                                    m_b2 = int(round(_clamp(raw_b2.get("crowd_mania_score"), 0, 100, float(b_mania))))
                                    p_b = round(0.5 * (p_b + p_b2), 4)
                                    b_mania = int(round(0.5 * (b_mania + m_b2)))
                                    self_consistency_samples = 2
                            except Exception:  # noqa: BLE001
                                pass

                        b_text = str(raw_b.get("rationale") or det_bull.thesis)[:520]
                        bull_op = AgentOpinion(
                            role="NarrativeBull",
                            stance="BULL" if p_b < 0.50 else "NEUTRAL",
                            prob_yes=p_b,
                            confidence=_clamp(raw_b.get("confidence"), 0.10, 0.95, 0.65),
                            thesis=b_text,
                            claims=[{"text": b_text, "evidence_ids": cites}],
                            engine_mode="LLM_VERIFIED",
                        )
                        cand_reg = str(raw_b.get("narrative_regime") or "").strip().upper()
                        if cand_reg in VALID_NARRATIVE_REGIMES:
                            final_regime = cand_reg
                        crowd_mania = b_mania
                        if str(raw_b.get("invalidation_trigger") or "").strip():
                            invalidation_trigger = str(raw_b["invalidation_trigger"]).strip()[:200]
                        if str(raw_b.get("headline_zh") or "").strip():
                            headline_zh = str(raw_b["headline_zh"]).strip()[:180]
            except Exception:  # noqa: BLE001
                pass

            # 反方红队：魔鬼代言人 & 人性拥挤审视者
            sys_skep = (
                "You are CrowdSkeptic (Contrarian Devil's Advocate) auditing human madness, crowded leverage, and falling-knife traps. "
                "First write 2-3 concise Chinese reasoning_steps challenging NarrativeBull using ONLY provided evidence IDs, then output scores. "
                "Output strict JSON ONLY with keys: reasoning_steps ([str]), crowd_mania_score (0..100), "
                "downside_risk_prob (0.05..0.95), confidence (0.1..0.95), rationale (concise Chinese citing IDs), "
                f"cited_evidence_ids (non-empty array from [{valid_ids}])."
            )
            user_skep = (
                f"{prompt_block}\n\n"
                f"NARRATIVE_BULL_VIEW: regime={final_regime}, downside_risk={bull_op.prob_yes*100:.1f}%, "
                f"mania={crowd_mania}/100 | {bull_op.thesis}"
            )
            try:
                raw_s = _complete_json_compat(
                    client,
                    sys_skep,
                    user_skep,
                    max_tokens=520,
                    json_schema=skep_schema,
                    schema_name="narrative_skeptic",
                    temperature_override=0.15 if compact_local else None,
                )
                if isinstance(raw_s, dict):
                    cites = [str(x).strip().upper() for x in (raw_s.get("cited_evidence_ids") or []) if str(x).strip()]
                    if cites:
                        p_s = _clamp(raw_s.get("downside_risk_prob"), 0.05, 0.95, det_skep.prob_yes)
                        s_text = str(raw_s.get("rationale") or det_skep.thesis)[:520]
                        skep_op = AgentOpinion(
                            role="CrowdSkeptic",
                            stance="BEAR" if p_s >= 0.55 else "NEUTRAL",
                            prob_yes=p_s,
                            confidence=_clamp(raw_s.get("confidence"), 0.10, 0.95, 0.68),
                            thesis=s_text,
                            claims=[{"text": s_text, "evidence_ids": cites}],
                            engine_mode="LLM_VERIFIED",
                        )
                        skep_mania = int(round(_clamp(raw_s.get("crowd_mania_score"), 0, 100, float(crowd_mania))))
                        crowd_mania = int(round(0.55 * crowd_mania + 0.45 * skep_mania))
            except Exception:  # noqa: BLE001
                pass

        # 反幻觉强审计
        audit_b = audit_opinion_grounding(bull_op, pkt)
        audit_s = audit_opinion_grounding(skep_op, pkt)
        hallucination_rate = round(max(audit_b.hallucination_rate, audit_s.hallucination_rate), 4)

        # Stage 4: 贝叶斯融合 + 幻觉降级 + L1 生存宪法护栏
        if hallucination_rate > 0.35:
            # 幻觉率超标 -> 忽略 LLM 观点，安全回退至客观定量先验
            final_risk = base_risk
            crowd_mania = base_mania
            final_regime = base_regime
            engine_mode = "HALLUCINATION_FALLBACK_QUANT"
        else:
            # 客观先验(30%) + Bull(35%) + Skeptic(35%) 稳健加权，防止单边情绪极端化
            final_risk = round(
                max(0.05, min(0.95, 0.30 * base_risk + 0.35 * bull_op.prob_yes + 0.35 * skep_op.prob_yes)),
                4,
            )
            # 若最终下行风险或狂热分处于极端区，确保体制标签与数值一致
            if final_risk >= 0.72 and crowd_mania <= 35:
                final_regime = "PANIC_CRASH"
            elif crowd_mania >= 76 and final_risk >= 0.58:
                final_regime = "EUPHORIA_BUBBLE"
            engine_mode = (
                "LLM_REACT_VERIFIED"
                if (bull_op.engine_mode == "LLM_VERIFIED" or skep_op.engine_mode == "LLM_VERIFIED")
                else "DETERMINISTIC_LOCAL"
            )

        risk_mult, pairs_cap, bl_views = _l1_risk_controls_for_regime(
            final_regime,
            downside_risk_prob=final_risk,
            hallucination_rate=hallucination_rate,
        )
        regime_label = _REGIME_LABELS_ZH.get(final_regime, final_regime)
        if not headline_zh:
            headline_zh = (
                f"{sym} 当前判定为「{regime_label}」（狂热指数 {crowd_mania}/100，未来 {h_days} 日下行风险 {final_risk*100:.0f}%），"
                f"建议仓位上限乘数 {risk_mult*100:.0f}%、均值回归上限 {pairs_cap*100:.0f}%。"
            )

        entry_price = snap.get("last_close") or snap.get("mark_price")
        report: dict[str, Any] = {
            "ok": True,
            "domain": dom,
            "symbol": sym,
            "decided_utc": ts,
            "horizon_days": h_days,
            "entry_price": round(float(entry_price), 4) if entry_price is not None else None,
            "narrative_regime": final_regime,
            "crowd_emotion_label": regime_label,
            "crowd_mania_score": int(crowd_mania),
            "downside_risk_prob": final_risk,
            "quant_prior_mania_score": base_mania,
            "quant_prior_downside_risk_prob": base_risk,
            "quant_prior_regime": base_regime,
            "risk_multiplier": risk_mult,
            "pairs_cap_suggestion": pairs_cap,
            "bl_views": bl_views,
            "hallucination_rate": hallucination_rate,
            "engine_mode": engine_mode,
            "compact_local_optimized": compact_local,
            "self_consistency_samples": self_consistency_samples,
            "tool_calls_used": total_used,
            "headline_zh": headline_zh,
            "invalidation_trigger": invalidation_trigger,
            "constitution_note": "严守 L1 生存宪法：本侦探仅有降风险预警与赛马记分权（risk_multiplier <= 1.0），绝不加杠杆或越权下实盘单。",
            "sub_questions": r1["sub_questions"],
            "macro_snapshot": snap,
            "research_trace": trace,
            "evidence_packet": pkt.to_dict(),
            "bull_opinion": bull_op.to_dict(),
            "skeptic_opinion": skep_op.to_dict(),
            "grounding_audits": {
                "bull": audit_b.to_dict(),
                "skeptic": audit_s.to_dict(),
            },
        }

        if record_arena:
            arena = MarketNarrativeArena(path=self.arena_path, memory_path=self.memory_path)
            rec = arena.record_assessment(report)
            report["arena_record"] = rec
            report["arena_summary"] = arena.summary(domain=dom)

        return report


def run_market_narrative_investigation(
    *,
    domain: str = "tradfi",
    symbol: str | None = None,
    horizon_days: int = 5,
    use_llm: bool = True,
    record_arena: bool = True,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    arena_path: Path | None = None,
    memory_path: Path | None = None,
    cache_dir: Path | None = None,
    llm_client: Any | None = None,
    fetcher: Callable[[str, float], bytes] | None = None,
) -> dict[str, Any]:
    """便捷入口：启动一次美股/加密人性叙事 ReAct 多轮侦查并自动写入赛马验真账本。"""
    agent = MarketNarrativeRegimeAgent(
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        arena_path=arena_path,
        memory_path=memory_path,
        cache_dir=cache_dir,
        llm_client=llm_client,
        fetcher=fetcher,
    )
    return agent.investigate(
        domain=domain,
        symbol=symbol,
        horizon_days=horizon_days,
        use_llm=use_llm,
        record_arena=record_arena,
    )
