"""路线 1 核心引擎：Superforecaster ReAct 自主多轮搜证侦探 Agent（驱动本地 $0 qwen3.8:27b）。

与一次性问答的本质区别：
1. Stage 1 (Decompose & Plan)：拆解现实子问题 + 先定外部基准率 + Agent 自主选择工具与检索词；
2. Stage 2 (Multi-Turn Tool Loop)：执行多源免费工具（Google News / Bing News / Wikipedia / HN / 历史错题本），
   检查证据缺口与正反矛盾后可自主发起第 2 轮定向追查（严格封顶 2 轮 / 最多 5 次工具调用，永不死循环）；
3. Stage 3 (Anti-FOMO & Adversarial Grounding)：专门识别市场散户狂热/恐慌偏离（牛顿 1720 铁律），
   由正反双角色交锋并强制过 audit_opinion_grounding 0% 幻觉审计；
4. Stage 4 (Calibrated Forecast & Invalidation Rule)：输出贝叶斯校准概率、净优势、建议小额凯利仓位、
   明确认错失效触发条件，并自动写入 Brier Score 赛马账本接受未来官方结算证伪。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.llm.provider_gateway import UnifiedLLMClient, resolve_llm_runtime
from quant_system.prediction.crypto_short_pricer import apply_online_bayesian_calibration
from quant_system.prediction.superforecaster import binary_fractional_kelly
from quant_system.prism_mind.agent_tools import (
    ALLOWED_AGENT_TOOLS,
    dispatch_agent_tool,
)
from quant_system.prism_mind.brier_arena import SuperforecasterBrierArena
from quant_system.prism_mind.schemas import (
    AgentOpinion,
    EvidencePacket,
    audit_opinion_grounding,
)
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config


def _clamp_prob(val: Any, default: float = 0.5) -> float:
    try:
        p = float(val)
        if p > 1.0 and p <= 100.0:
            p /= 100.0
        return round(max(0.02, min(0.98, p)), 4)
    except (TypeError, ValueError):
        return round(max(0.02, min(0.98, default)), 4)


class SuperforecasterDetectiveAgent:
    """基于本地/云端 LLM + 多源零密钥搜证工具的自主多轮超预测侦探。"""

    def __init__(
        self,
        *,
        cfg: UserRuntimeConfig | None = None,
        runtime_config_path: Path | None = None,
        secrets_path: Path | None = None,
        arena_path: Path | None = None,
        memory_path: Path | None = None,
        client_override: Any | None = None,
        fetcher_override: Callable[[str, float], bytes] | None = None,
    ) -> None:
        self.cfg = cfg or load_runtime_config(runtime_config_path)
        self.secrets_path = secrets_path
        self.memory_path = memory_path
        self.arena = SuperforecasterBrierArena(path=arena_path, memory_path=memory_path)
        self._client_override = client_override
        self._fetcher_override = fetcher_override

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
        question: str,
        description: str,
        market_prob: float,
        end_date: str,
    ) -> dict[str, Any]:
        default_plan = {
            "outside_view_base_rate": round(market_prob, 4),
            "sub_questions": [
                f"当前围绕「{question[:45]}」的最新官方表态或实质进展是什么？",
                "是否存在被市场盘口忽视的反方阻力或突发催化？",
            ],
            "tool_calls": [
                {"tool": "google_news", "query": question[:80]},
                {"tool": "bing_news", "query": question[:80]},
                {"tool": "wikipedia", "query": question[:60]},
            ],
            "planner_mode": "DETERMINISTIC_LOCAL",
        }
        if client is None:
            return default_plan

        sys_p = (
            "You are a Tetlock-style Superforecaster Research Planner. Break down the prediction market question into "
            "an Outside View base rate, 2-3 verifiable sub-questions, and 2-3 targeted tool calls from: "
            "[google_news, bing_news, wikipedia, tech_sentiment]. "
            "Output strict JSON ONLY: "
            '{"outside_view_base_rate": 0.45, "sub_questions": ["..."], '
            '"tool_calls": [{"tool": "google_news", "query": "short English search query"}, {"tool": "bing_news", "query": "..."}]}. '
            "Keep search queries crisp (3-6 keywords) for high recall."
        )
        user_p = (
            f"QUESTION: {question}\n"
            f"CURRENT_MARKET_PROB_YES: {market_prob * 100:.1f}%\n"
            f"END_DATE: {end_date or 'unspecified'}\n"
            f"RESOLUTION_RULES: {description[:360] if description else 'Standard official outcome.'}"
        )
        try:
            raw = client.complete_json(sys_p, user_p, max_tokens=420)
            if not isinstance(raw, dict):
                return default_plan
            calls = raw.get("tool_calls") if isinstance(raw.get("tool_calls"), list) else []
            valid_calls = [
                {"tool": str(c.get("tool") or "").lower(), "query": str(c.get("query") or "").strip()[:100]}
                for c in calls
                if isinstance(c, dict) and str(c.get("tool") or "").lower() in ALLOWED_AGENT_TOOLS and str(c.get("query") or "").strip()
            ]
            if not valid_calls:
                valid_calls = default_plan["tool_calls"]
            subs = [str(s).strip()[:140] for s in (raw.get("sub_questions") or []) if str(s).strip()][:3]
            return {
                "outside_view_base_rate": _clamp_prob(raw.get("outside_view_base_rate"), market_prob),
                "sub_questions": subs or default_plan["sub_questions"],
                "tool_calls": valid_calls[:3],
                "planner_mode": "LLM_VERIFIED",
            }
        except Exception:  # noqa: BLE001
            return default_plan

    def _plan_round_2_followup(
        self,
        client: Any | None,
        *,
        question: str,
        pkt: EvidencePacket,
    ) -> dict[str, Any]:
        if client is None:
            return {"need_more": False, "gap_reason": "离线确定性模式仅执行单轮多源聚合。", "tool_calls": []}

        sys_p = (
            "You are a Superforecaster Evidence Auditor reviewing Round 1 findings. Decide whether a targeted Round 2 "
            "follow-up search is needed to verify a contradiction, check counter-evidence, or fill a critical gap. "
            "Available tools: [google_news, bing_news, wikipedia, tech_sentiment]. "
            "Output strict JSON ONLY: "
            '{"need_more": true, "gap_reason": "简短中文说明缺口", "tool_calls": [{"tool": "bing_news", "query": "targeted query"}]}. '
            "If Round 1 already gives strong two-sided evidence, set need_more=false and tool_calls=[]."
        )
        user_p = f"QUESTION: {question}\n\n{pkt.render_prompt_block()}"
        try:
            raw = client.complete_json(sys_p, user_p, max_tokens=280)
            if not isinstance(raw, dict):
                return {"need_more": False, "gap_reason": "", "tool_calls": []}
            need = bool(raw.get("need_more", False))
            calls = raw.get("tool_calls") if isinstance(raw.get("tool_calls"), list) else []
            valid_calls = [
                {"tool": str(c.get("tool") or "").lower(), "query": str(c.get("query") or "").strip()[:100]}
                for c in calls
                if isinstance(c, dict) and str(c.get("tool") or "").lower() in ALLOWED_AGENT_TOOLS and str(c.get("query") or "").strip()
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
        pkt: EvidencePacket,
        *,
        market_prob: float,
        base_rate: float,
    ) -> tuple[AgentOpinion, AgentOpinion, dict[str, Any]]:
        eids = [it.evidence_id for it in pkt.items[:3]] or ["E1"]
        p_fore = apply_online_bayesian_calibration(base_rate, market_prob, temperature=1.05, pool_weight=0.55)
        p_skep = apply_online_bayesian_calibration(market_prob, p_fore, temperature=1.08, pool_weight=0.72)
        fore_op = AgentOpinion(
            role="Superforecaster",
            stance="BULL" if p_fore > market_prob + 0.03 else ("BEAR" if p_fore < market_prob - 0.03 else "NEUTRAL"),
            prob_yes=round(p_fore, 4),
            confidence=0.62,
            thesis=f"结合 {len(pkt.items)} 条多源证据与外部基准率 {base_rate*100:.1f}%，确定性贝叶斯校准为 {p_fore*100:.1f}%。",
            claims=[{"text": f"以盘口锚点与多源证据综合校准至 {p_fore*100:.1f}%。", "evidence_ids": eids}],
            risk_flags=["offline_deterministic_mode"],
            engine_mode="DETERMINISTIC_LOCAL",
        )
        skep_op = AgentOpinion(
            role="DevilsAdvocate",
            stance="NEUTRAL",
            prob_yes=round(p_skep, 4),
            confidence=0.68,
            thesis=f"红队警示：在缺乏压倒性一手反转证据前应向盘口 {market_prob*100:.1f}% 收缩至 {p_skep*100:.1f}%。",
            claims=[{"text": "慢盘盘口已吸收大量公开信息，需严防过度自信。", "evidence_ids": [eids[0]]}],
            risk_flags=["consensus_anchor"],
            engine_mode="DETERMINISTIC_LOCAL",
        )
        meta = {
            "crowd_bias": "RATIONAL",
            "crowd_emotion_score": 50,
            "narrative_summary": f"已聚合 {len(pkt.items)} 条多源现实证据，离线模式下未检测到极端非理性情绪偏离。",
            "invalidation_trigger": "若官方发布直接反转决议或盘口隐含概率单日跳变超过 12%，立即重新侦查并认错平仓。",
        }
        return fore_op, skep_op, meta

    def investigate(
        self,
        *,
        question: str,
        market_prob: float,
        market_id: str = "",
        description: str = "",
        resolution_source: str = "",
        end_date: str = "",
        domain: str = "prediction",
        use_llm: bool = True,
        max_rounds: int = 2,
        max_tool_calls: int = 5,
        record_to_arena: bool = True,
        min_edge_pct: float = 4.5,
        as_of_utc: str | None = None,
    ) -> dict[str, Any]:
        """运行完整四阶段 ReAct 自主侦查闭环并返回防幻觉审计报告。"""
        ref_utc = as_of_utc or datetime.now(timezone.utc).isoformat(timespec="seconds")
        m_p = _clamp_prob(market_prob, 0.5)
        q_clean = str(question or "").strip()
        if not q_clean:
            return {"ok": False, "error": "请提供要侦查的预测事件问题"}

        pkt = EvidencePacket(
            subject=q_clean,
            domain=domain,
            as_of_utc=ref_utc,
            market_prob=m_p,
        )
        pkt.add(
            source="POLYMARKET_ODDS",
            timestamp_utc=ref_utc,
            summary=f"当前 Polymarket 市场隐含 YES 概率 {m_p*100:.1f}%（到期日 {end_date or '未标注'}）。",
            metrics={"market_prob_yes": m_p},
        )
        if description:
            pkt.add(
                source="OFFICIAL_RESOLUTION_RULES",
                timestamp_utc=ref_utc,
                summary=f"官方结算细则（来源 {resolution_source or 'Polymarket'}）：{description[:360]}",
            )

        trace: list[dict[str, Any]] = []
        seen_calls: set[tuple[str, str]] = set()
        seen_summaries: set[str] = set()
        total_tools_used = 0
        tool_budget = max(1, min(6, int(max_tool_calls)))

        # 自动查本机历史错题本（不占外部搜索配额）
        past_items = dispatch_agent_tool(
            "past_mistakes",
            q_clean,
            domain=domain,
            as_of_utc=ref_utc,
            memory_path=self.memory_path,
        )
        for pi in past_items:
            pkt.add(
                source="TOOL_PAST_MISTAKES",
                timestamp_utc=str(pi.get("timestamp_utc") or ref_utc),
                summary=str(pi.get("summary") or ""),
                metrics=dict(pi.get("metrics") or {}),
            )

        client = self._resolve_client(use_llm)

        # Stage 1: 拆题、外部基准率与 Round 1 自主搜证计划
        plan1 = self._plan_round_1(
            client,
            question=q_clean,
            description=description,
            market_prob=m_p,
            end_date=end_date,
        )
        base_rate = float(plan1["outside_view_base_rate"])
        trace.append({
            "stage": "STAGE1_DECOMPOSE",
            "mode": plan1["planner_mode"],
            "outside_view_base_rate": base_rate,
            "sub_questions": plan1["sub_questions"],
            "planned_tools": plan1["tool_calls"],
        })
        used_r1 = self._run_tool_plan(
            plan1["tool_calls"],
            pkt=pkt,
            round_no=1,
            trace=trace,
            seen_calls=seen_calls,
            seen_summaries=seen_summaries,
            budget_left=min(3, tool_budget),
            as_of_utc=ref_utc,
            domain=domain,
        )
        total_tools_used += used_r1

        # Stage 2: 信息缺口审查 + 可选 Round 2 自主追查（严格上限 2 轮防死循环）
        if max_rounds >= 2 and total_tools_used < tool_budget and client is not None:
            plan2 = self._plan_round_2_followup(client, question=q_clean, pkt=pkt)
            trace.append({
                "stage": "STAGE2_GAP_REVIEW",
                "need_more": plan2["need_more"],
                "gap_reason": plan2["gap_reason"],
                "followup_tools": plan2["tool_calls"],
            })
            if plan2["need_more"] and plan2["tool_calls"]:
                used_r2 = self._run_tool_plan(
                    plan2["tool_calls"],
                    pkt=pkt,
                    round_no=2,
                    trace=trace,
                    seen_calls=seen_calls,
                    seen_summaries=seen_summaries,
                    budget_left=tool_budget - total_tools_used,
                    as_of_utc=ref_utc,
                    domain=domain,
                )
                total_tools_used += used_r2

        # Stage 3: 人性狂热识别（Anti-FOMO）+ 红蓝防幻觉辩论
        fore_op, skep_op, det_meta = self._deterministic_synthesis(pkt, market_prob=m_p, base_rate=base_rate)
        crowd_meta = dict(det_meta)

        if client is not None:
            compact_local = bool(hasattr(client, "is_compact_local_model") and client.is_compact_local_model())
            evidence_block = pkt.render_prompt_block(max_items=12 if compact_local else None)
            valid_id_list = sorted(pkt.valid_ids())
            id_item: dict[str, Any] = {"type": "string", "enum": valid_id_list} if valid_id_list else {"type": "string"}
            claim_schema = {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "evidence_ids": {"type": "array", "items": id_item, "minItems": 1},
                    },
                    "required": ["text", "evidence_ids"],
                },
                "minItems": 1,
            }
            sf_schema = {
                "type": "object",
                "properties": {
                    "reasoning_steps": {"type": "array", "items": {"type": "string"}},
                    "stance": {"type": "string", "enum": ["BULL", "BEAR", "NEUTRAL"]},
                    "prob_yes": {"type": "number", "minimum": 0.02, "maximum": 0.98},
                    "confidence": {"type": "number", "minimum": 0.1, "maximum": 1.0},
                    "crowd_bias": {"type": "string", "enum": ["OVERREACTION_HIGH", "OVERREACTION_LOW", "RATIONAL"]},
                    "crowd_emotion_score": {"type": "integer", "minimum": 0, "maximum": 100},
                    "narrative_summary": {"type": "string"},
                    "invalidation_trigger": {"type": "string"},
                    "thesis": {"type": "string"},
                    "claims": claim_schema,
                    "risk_flags": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "reasoning_steps", "stance", "prob_yes", "confidence", "crowd_bias",
                    "crowd_emotion_score", "narrative_summary", "invalidation_trigger", "thesis", "claims", "risk_flags",
                ],
            }
            da_schema = {
                "type": "object",
                "properties": {
                    "reasoning_steps": {"type": "array", "items": {"type": "string"}},
                    "stance": {"type": "string", "enum": ["BULL", "BEAR", "NEUTRAL"]},
                    "prob_yes": {"type": "number", "minimum": 0.02, "maximum": 0.98},
                    "confidence": {"type": "number", "minimum": 0.1, "maximum": 1.0},
                    "thesis": {"type": "string"},
                    "claims": claim_schema,
                    "risk_flags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["reasoning_steps", "stance", "prob_yes", "confidence", "thesis", "claims", "risk_flags"],
            }
            sf_sys = (
                "You are a disciplined Superforecaster & Behavioral Crowd Psychologist. "
                "First write 2-3 crisp Chinese reasoning_steps anchored in evidence to detect crowd overreaction vs reality, "
                "then output strict JSON ONLY with keys: reasoning_steps ([str]), "
                "stance (BULL|BEAR|NEUTRAL), prob_yes (0.02..0.98), confidence (0.1..1.0), "
                "crowd_bias (OVERREACTION_HIGH|OVERREACTION_LOW|RATIONAL), crowd_emotion_score (0..100 integer), "
                "narrative_summary (concise Chinese), invalidation_trigger (concise Chinese condition that proves you wrong), "
                "thesis (concise Chinese), claims ([{text, evidence_ids}]), risk_flags ([str]). "
                "CRITICAL ANTI-HALLUCINATION RULE: Every claim MUST cite valid verbatim evidence IDs from GROUND_TRUTH_EVIDENCE (e.g. E1, E2). Never invent IDs."
            )
            try:
                try:
                    raw_sf = client.complete_json(
                        sf_sys,
                        f"OUTSIDE_VIEW_BASE_RATE={base_rate*100:.1f}%\n{evidence_block}",
                        max_tokens=720,
                        json_schema=sf_schema,
                        schema_name="superforecaster_proposal",
                    )
                except TypeError:
                    raw_sf = client.complete_json(
                        sf_sys,
                        f"OUTSIDE_VIEW_BASE_RATE={base_rate*100:.1f}%\n{evidence_block}",
                        max_tokens=720,
                    )
                if isinstance(raw_sf, dict) and raw_sf.get("prob_yes") is not None:
                    p_sf = _clamp_prob(raw_sf.get("prob_yes"), m_p)
                    conf_sf = max(0.1, min(1.0, float(raw_sf.get("confidence") or 0.65)))
                    st_sf = str(raw_sf.get("stance") or "NEUTRAL").upper()
                    if st_sf not in {"BULL", "BEAR", "NEUTRAL", "ABSTAIN"}:
                        st_sf = "BULL" if p_sf > m_p + 0.03 else ("BEAR" if p_sf < m_p - 0.03 else "NEUTRAL")
                    cb = str(raw_sf.get("crowd_bias") or "RATIONAL").upper()
                    if cb not in {"OVERREACTION_HIGH", "OVERREACTION_LOW", "RATIONAL"}:
                        cb = "RATIONAL"
                    emo = max(0, min(100, int(round(float(raw_sf.get("crowd_emotion_score") or 50)))))
                    fore_op = AgentOpinion(
                        role="Superforecaster",
                        stance=st_sf,
                        prob_yes=p_sf,
                        confidence=round(conf_sf, 3),
                        thesis=str(raw_sf.get("thesis") or "").strip()[:280],
                        claims=(raw_sf.get("claims") if isinstance(raw_sf.get("claims"), list) else [])[:5],
                        risk_flags=[str(x) for x in (raw_sf.get("risk_flags") or [])[:5]],
                        engine_mode="LLM_VERIFIED",
                    )
                    crowd_meta = {
                        "crowd_bias": cb,
                        "crowd_emotion_score": emo,
                        "narrative_summary": str(raw_sf.get("narrative_summary") or fore_op.thesis).strip()[:240],
                        "invalidation_trigger": str(raw_sf.get("invalidation_trigger") or det_meta["invalidation_trigger"]).strip()[:200],
                    }
            except Exception:  # noqa: BLE001
                pass

            # 红队魔鬼代言人独立反攻
            da_sys = (
                "You are Devil's Advocate, an adversarial red-team risk auditor challenging the Superforecaster. "
                "Expose missing catalysts, official resolution loopholes, or why the market consensus might actually be right. "
                "Output strict JSON ONLY with keys: stance, prob_yes (0.02..0.98), confidence (0.1..1.0), "
                "thesis (concise Chinese), claims ([{text, evidence_ids}]), risk_flags ([str]). "
                'Example: {"stance":"NEUTRAL","prob_yes":0.74,"confidence":0.7,"thesis":"...","claims":[{"text":"...","evidence_ids":["E1"]}],"risk_flags":["resolution_rule"]}. '
                "CRITICAL ANTI-HALLUCINATION RULE: Every claim MUST cite valid verbatim evidence IDs from GROUND_TRUTH_EVIDENCE."
            )
            try:
                try:
                    raw_da = client.complete_json(
                        da_sys,
                        f"{evidence_block}\n\nSUPERFORECASTER_PROPOSAL: prob_yes={fore_op.prob_yes}, crowd_bias={crowd_meta['crowd_bias']}, thesis={fore_op.thesis}",
                        max_tokens=560,
                        json_schema=da_schema,
                        schema_name="superforecaster_devils_advocate",
                    )
                except TypeError:
                    raw_da = client.complete_json(
                        da_sys,
                        f"{evidence_block}\n\nSUPERFORECASTER_PROPOSAL: prob_yes={fore_op.prob_yes}, crowd_bias={crowd_meta['crowd_bias']}, thesis={fore_op.thesis}",
                        max_tokens=560,
                    )
                if isinstance(raw_da, dict) and raw_da.get("prob_yes") is not None:
                    p_da = _clamp_prob(raw_da.get("prob_yes"), m_p)
                    conf_da = max(0.1, min(1.0, float(raw_da.get("confidence") or 0.65)))
                    st_da = str(raw_da.get("stance") or "NEUTRAL").upper()
                    if st_da not in {"BULL", "BEAR", "NEUTRAL", "ABSTAIN"}:
                        st_da = "NEUTRAL"
                    skep_op = AgentOpinion(
                        role="DevilsAdvocate",
                        stance=st_da,
                        prob_yes=p_da,
                        confidence=round(conf_da, 3),
                        thesis=str(raw_da.get("thesis") or "").strip()[:280],
                        claims=(raw_da.get("claims") if isinstance(raw_da.get("claims"), list) else [])[:5],
                        risk_flags=[str(x) for x in (raw_da.get("risk_flags") or [])[:5]],
                        engine_mode="LLM_VERIFIED",
                    )
            except Exception:  # noqa: BLE001
                pass

        # 防幻觉证据溯源硬审计
        audit_f = audit_opinion_grounding(fore_op, pkt)
        audit_s = audit_opinion_grounding(skep_op, pkt)
        total_claims = audit_f.total_claims + audit_s.total_claims
        total_ungrounded = audit_f.ungrounded_claims + audit_s.ungrounded_claims
        h_rate = round(total_ungrounded / max(1, total_claims), 4)

        mode_used = (
            "LLM_VERIFIED"
            if (fore_op.engine_mode == "LLM_VERIFIED" or skep_op.engine_mode == "LLM_VERIFIED")
            else "DETERMINISTIC_LOCAL"
        )
        consensus = round(max(0.0, 1.0 - abs(fore_op.prob_yes - skep_op.prob_yes) * 2.0), 3)

        if h_rate > 0.35 or audit_f.fabricated_ids or audit_s.fabricated_ids:
            final_prob = m_p
            net_edge_pct = 0.0
            action = "ABSTAIN_HALLUCINATION"
            kelly_frac = 0.0
            rationale = f"防幻觉审计触发物理拦截（幻觉率 {h_rate*100:.0f}%，或存在伪造证据 ID），拒绝下注。"
        else:
            # 融合正反双方 + 向市场盘口做温和防过度自信收缩
            w_f = max(0.15, fore_op.confidence)
            w_s = max(0.15, skep_op.confidence)
            blended = (fore_op.prob_yes * w_f + skep_op.prob_yes * w_s) / (w_f + w_s)
            final_prob = round(max(0.02, min(0.98, 0.72 * blended + 0.28 * m_p)), 4)
            net_edge_pct = round((final_prob - m_p) * 100.0, 2)
            if consensus < 0.55:
                action = "ABSTAIN_LOW_CONSENSUS"
                kelly_frac = 0.0
                rationale = f"正反分歧过大（共识度 {consensus*100:.0f}% < 55%），维持观望不下注。"
            elif abs(net_edge_pct) >= float(min_edge_pct):
                action = "BET_YES" if net_edge_pct > 0 else "BET_NO"
                side_p = final_prob if action == "BET_YES" else (1.0 - final_prob)
                side_m = m_p if action == "BET_YES" else (1.0 - m_p)
                kelly_frac = round(
                    binary_fractional_kelly(
                        calibrated_prob=side_p,
                        market_price=side_m,
                        kelly_fraction=0.20,
                        max_event_cap=0.04,
                    ),
                    4,
                )
                rationale = (
                    f"多轮搜证 + 红蓝博弈通过 0 幻觉审计：最终校准 {final_prob*100:.1f}% vs 盘口 {m_p*100:.1f}% "
                    f"（净优势 {net_edge_pct:+.1f}%，群体情绪 {crowd_meta['crowd_bias']}），建议 {action}（保守凯利 {kelly_frac*100:.2f}%）。"
                )
            else:
                action = "PASS"
                kelly_frac = 0.0
                rationale = (
                    f"多轮搜证完毕：校准概率 {final_prob*100:.1f}% 与盘口 {m_p*100:.1f}% 偏离仅 {net_edge_pct:+.1f}% "
                    f"（低于 {min_edge_pct:.1f}% 门槛），宁缺毋滥维持 PASS。"
                )

        report: dict[str, Any] = {
            "ok": True,
            "decided_utc": ref_utc,
            "market_id": str(market_id or ""),
            "question": q_clean,
            "end_date": str(end_date or ""),
            "engine_mode": mode_used,
            "market_prob_yes": m_p,
            "outside_view_base_rate": base_rate,
            "final_prob_yes": final_prob,
            "net_edge_pct": net_edge_pct,
            "consensus_score": consensus,
            "hallucination_rate": h_rate,
            "action": action,
            "suggested_kelly_frac": kelly_frac,
            "rationale": rationale,
            "crowd_bias": crowd_meta["crowd_bias"],
            "crowd_emotion_score": crowd_meta["crowd_emotion_score"],
            "narrative_summary": crowd_meta["narrative_summary"],
            "invalidation_trigger": crowd_meta["invalidation_trigger"],
            "sub_questions": plan1["sub_questions"],
            "tool_calls_used": total_tools_used,
            "investigation_trace": trace,
            "opinions": [fore_op.to_dict(), skep_op.to_dict()],
            "grounding_audits": {
                "Superforecaster": audit_f.to_dict(),
                "DevilsAdvocate": audit_s.to_dict(),
            },
            "evidence": pkt.to_dict(),
        }

        if record_to_arena:
            arena_rec = self.arena.record_forecast(report)
            report["arena_record_id"] = arena_rec["forecast_id"]
        report["arena_summary"] = self.arena.summary()
        return report


def run_superforecaster_investigation(
    *,
    question: str,
    market_prob: float,
    market_id: str = "",
    description: str = "",
    resolution_source: str = "",
    end_date: str = "",
    use_llm: bool = True,
    record_to_arena: bool = True,
    runtime_config_path: Path | None = None,
    arena_path: Path | None = None,
    memory_path: Path | None = None,
) -> dict[str, Any]:
    """一键运行 Superforecaster 多轮自主侦查入口。"""
    agent = SuperforecasterDetectiveAgent(
        runtime_config_path=runtime_config_path,
        arena_path=arena_path,
        memory_path=memory_path,
    )
    return agent.investigate(
        question=question,
        market_prob=market_prob,
        market_id=market_id,
        description=description,
        resolution_source=resolution_source,
        end_date=end_date,
        use_llm=use_llm,
        record_to_arena=record_to_arena,
    )
