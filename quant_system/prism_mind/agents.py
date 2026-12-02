"""PrismMind 5-Agent 防幻觉协作研投状态机（Sentinel -> Quantist -> Skeptic -> GroundingAuditor -> RiskGate -> Critic）。

反幻觉与零未来函数核心创新（对标并超越 TradingAgents / FinRobot / QuantDinger）：
1. Compute-Stripped LLM：一切行情、概率先验、Brier 历史、新闻标题均由确定性 Python 后端先编成只读 EvidencePacket (E1..En)；
2. 强制 Claim-Evidence 绑定：Quantist 与 Skeptic 的每条论点必须绑定真实存在的 E-ID，GroundingAuditor 逐条核查并量化 hallucination_rate；
3. 选择性共识与主动弃权（TrustTrade Selective Consensus）：若幻觉率 > 35% 或正反方证据撕裂且无硬优势，RiskGate 强制输出 ABSTAIN / PASS；
4. 双模无缝运行：未配置 LLM API Key 或离线时自动使用内置 $0 确定性统计与新闻规则引擎，配置 DeepSeek/OpenAI/Gemini/OpenRouter/Ollama 后即启真 LLM 多智能体辩论。
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.prediction.crypto_short_pricer import apply_online_bayesian_calibration
from quant_system.prediction.superforecaster import binary_fractional_kelly
from quant_system.prism_mind.memory import EpisodicReflectionMemory
from quant_system.prism_mind.schemas import (
    AgentOpinion,
    DebateVerdict,
    EvidencePacket,
    audit_opinion_grounding,
)
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config


def _logit(p: float) -> float:
    pc = max(0.02, min(0.98, float(p)))
    return math.log(pc / (1.0 - pc))


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-max(-16.0, min(16.0, float(x)))))


class PrismMindOrchestrator:
    """5 角色防幻觉多智能体研投编排器。"""

    def __init__(
        self,
        *,
        cfg: UserRuntimeConfig | None = None,
        runtime_config_path: Path | None = None,
        secrets_path: Path | None = None,
        memory_path: Path | None = None,
        llm_client: Any | None = None,
    ) -> None:
        self.cfg = cfg or load_runtime_config(runtime_config_path)
        self.secrets_path = secrets_path
        self.memory = EpisodicReflectionMemory(path=memory_path)
        self._llm_client = llm_client

    def _resolve_llm_client(self, use_llm: bool) -> Any | None:
        if not use_llm:
            return None
        if self._llm_client is not None:
            return self._llm_client
        try:
            from quant_system.llm.provider_gateway import (
                UnifiedLLMClient,
                resolve_llm_runtime,
            )

            rt = resolve_llm_runtime(cfg=self.cfg, secrets_path=self.secrets_path)
            if rt.get("ready"):
                return UnifiedLLMClient(cfg=self.cfg, secrets_path=self.secrets_path)
        except Exception:  # noqa: BLE001
            return None
        return None

    def _build_evidence_packet(
        self,
        *,
        subject: str,
        domain: str,
        as_of_utc: str,
        market_prob: float,
        quant_prior_prob: float | None,
        extra_facts: list[dict[str, Any]] | None,
        fetch_news: bool,
    ) -> tuple[EvidencePacket, int]:
        """Role 1: Sentinel — 采集时点受控的客观证据（盘口 + 量化先验 + 因果记忆 + 可选实时新闻）。"""
        pkt = EvidencePacket(
            subject=subject,
            domain=domain,
            as_of_utc=as_of_utc,
            market_prob=round(market_prob, 4),
            quant_prior_prob=round(quant_prior_prob, 4) if quant_prior_prob is not None else None,
        )
        pkt.add(
            source="MARKET_CONSENSUS",
            timestamp_utc=as_of_utc,
            summary=f"当前市场隐含概率为 {market_prob * 100:.1f}%（对应赔率 {1.0 / max(0.02, market_prob):.2f}x）",
            metrics={"market_prob": round(market_prob, 4)},
        )
        if quant_prior_prob is not None:
            edge_raw = (quant_prior_prob - market_prob) * 100.0
            pkt.add(
                source="QUANT_MODEL_PRIOR",
                timestamp_utc=as_of_utc,
                summary=f"本地量化先验给出看涨/发生概率 {quant_prior_prob * 100:.1f}%（相对市场偏离 {edge_raw:+.1f}%）",
                metrics={"quant_prior_prob": round(quant_prior_prob, 4), "raw_edge_pct": round(edge_raw, 2)},
            )

        for ef in (extra_facts or [])[:8]:
            if isinstance(ef, dict) and ef.get("summary"):
                pkt.add(
                    source=str(ef.get("source") or "USER_CONTEXT"),
                    timestamp_utc=str(ef.get("timestamp_utc") or as_of_utc),
                    summary=str(ef.get("summary")),
                    metrics=dict(ef.get("metrics") or {}),
                )

        # 严格因果检索历史结算情景记忆（available_utc <= as_of_utc）
        mems = self.memory.query(subject, domain=domain, as_of_utc=as_of_utc, limit=3)
        for m in mems:
            pkt.add(
                source="CAUSAL_EPISODIC_MEMORY",
                timestamp_utc=m.available_utc,
                summary=f"历史相似案例「{m.subject[:36]}」结果={'YES' if m.outcome_yes else 'NO'}：{m.lesson}",
                metrics={"model_brier": m.model_brier, "market_brier": m.market_brier},
            )

        if fetch_news:
            try:
                from quant_system.llm.news import fetch_recent_headlines, fetch_topic_news

                items: list[dict[str, str]] = []
                clean_sub = str(subject or "").strip()
                # 纯标的代码优先走专业财经代码检索，自由预测事件/中英文句子直接走 Google News 话题检索
                if domain in {"equity", "crypto"} and len(clean_sub.split()) == 1 and len(clean_sub) <= 12:
                    items, _ = fetch_recent_headlines(clean_sub, max_items=4, hours=48, timeout=8.0)
                if not items:
                    items = fetch_topic_news(clean_sub, max_items=4, hours=72, timeout=8.0)
                for nw in (items or [])[:4]:
                    title = str(nw.get("title") or "").strip()
                    if title:
                        pkt.add(
                            source="REALTIME_NEWS",
                            timestamp_utc=str(nw.get("published_at") or as_of_utc),
                            summary=title[:160],
                        )
            except Exception:  # noqa: BLE001
                pass

        return pkt, len(mems)

    def _run_llm_agent(
        self,
        client: Any,
        *,
        role: str,
        system_prompt: str,
        user_prompt: str,
        fallback_fn: Any,
        max_tokens: int = 450,
    ) -> AgentOpinion:
        if client is None:
            return fallback_fn()
        try:
            raw = client.complete_json(system_prompt, user_prompt, max_tokens=max_tokens)
            if not isinstance(raw, dict):
                return fallback_fn()
            prob = float(raw.get("prob_yes", 0.5))
            if not (0.01 <= prob <= 0.99):
                return fallback_fn()
            conf = max(0.1, min(1.0, float(raw.get("confidence", 0.55))))
            stance = str(raw.get("stance") or "NEUTRAL").upper()
            if stance not in {"BULL", "BEAR", "NEUTRAL", "ABSTAIN"}:
                stance = "BULL" if prob > 0.53 else ("BEAR" if prob < 0.47 else "NEUTRAL")
            claims = raw.get("claims") if isinstance(raw.get("claims"), list) else []
            flags = [str(x) for x in (raw.get("risk_flags") or [])[:5]]
            return AgentOpinion(
                role=role,
                stance=stance,
                prob_yes=round(prob, 4),
                confidence=round(conf, 3),
                thesis=str(raw.get("thesis") or "").strip()[:260],
                claims=claims[:5],
                risk_flags=flags,
                engine_mode="LLM_VERIFIED",
            )
        except Exception:  # noqa: BLE001
            return fallback_fn()

    def _deterministic_quantist(self, pkt: EvidencePacket) -> AgentOpinion:
        m_p = pkt.market_prob if pkt.market_prob is not None else 0.5
        q_p = pkt.quant_prior_prob if pkt.quant_prior_prob is not None else m_p
        # 温和贝叶斯收缩作为正方量化估计
        p_est = apply_online_bayesian_calibration(q_p, m_p, temperature=1.08, pool_weight=0.68)
        eids = [it.evidence_id for it in pkt.items if it.source in {"MARKET_CONSENSUS", "QUANT_MODEL_PRIOR", "USER_CONTEXT"}]
        eids = eids or [pkt.items[0].evidence_id]
        edge = (p_est - m_p) * 100.0
        stance = "BULL" if edge >= 2.5 else ("BEAR" if edge <= -2.5 else "NEUTRAL")
        claims = [
            {
                "text": f"结合量化先验与市场隐含概率基准率，校准估计为 {p_est*100:.1f}%（相对盘口 {edge:+.1f}%）。",
                "evidence_ids": eids[:2],
            }
        ]
        if len(pkt.items) >= 3:
            claims.append({
                "text": f"综合最新补充情报与结构化证据支持当前方向判断。",
                "evidence_ids": [pkt.items[2].evidence_id],
            })
        return AgentOpinion(
            role="Quantist",
            stance=stance,
            prob_yes=round(p_est, 4),
            confidence=round(min(0.85, 0.45 + abs(edge) / 25.0), 3),
            thesis=f"基于 {','.join(eids[:2])} 量化基准率校准，估计概率 {p_est*100:.1f}%（净偏离 {edge:+.1f}%）。",
            claims=claims,
            risk_flags=[],
            engine_mode="DETERMINISTIC_LOCAL",
        )

    def _deterministic_skeptic(self, pkt: EvidencePacket, quantist: AgentOpinion) -> AgentOpinion:
        m_p = pkt.market_prob if pkt.market_prob is not None else 0.5
        # 红队反向压力测试：将正方相对市场的超额置信度向市场共识拉回 55%，并检验历史失败记忆
        mem_items = [it for it in pkt.items if it.source == "CAUSAL_EPISODIC_MEMORY"]
        bad_mem_penalty = sum(
            1 for it in mem_items if float(it.metrics.get("model_brier", 0.0)) > float(it.metrics.get("market_brier", 0.0)) + 0.02
        )
        shrink = min(0.75, 0.50 + 0.12 * bad_mem_penalty)
        l_skep = _logit(m_p) + (1.0 - shrink) * (_logit(quantist.prob_yes) - _logit(m_p))
        p_skep = _sigmoid(l_skep)

        flags: list[str] = []
        if abs(quantist.prob_yes - m_p) >= 0.14:
            flags.append("ADVERSE_SELECTION_DIVERGENCE")
        if bad_mem_penalty > 0:
            flags.append("HISTORICAL_BRIER_LAG_WARNING")
        if m_p >= 0.80 or m_p <= 0.20:
            flags.append("EXTREME_ODDS_ASYMMETRY")

        e1 = pkt.items[0].evidence_id
        claims = [
            {
                "text": f"市场共识 {m_p*100:.1f}% 已反映大量知情流动性，需防范逆向选择，保守压力测试概率为 {p_skep*100:.1f}%。",
                "evidence_ids": [e1],
            }
        ]
        if mem_items:
            claims.append({
                "text": f"检索到 {len(mem_items)} 条因果历史结算复盘（其中 {bad_mem_penalty} 条落后市场），须收紧过度自信。",
                "evidence_ids": [mem_items[0].evidence_id],
            })
        return AgentOpinion(
            role="Skeptic",
            stance="BEAR" if quantist.stance == "BULL" else ("BULL" if quantist.stance == "BEAR" else "NEUTRAL"),
            prob_yes=round(p_skep, 4),
            confidence=round(min(0.85, 0.52 + 0.10 * len(flags)), 3),
            thesis=f"红队压力测试提示防范逆向选择与极端赔率失衡，建议收缩至 {p_skep*100:.1f}%（依据 {e1}）。",
            claims=claims,
            risk_flags=flags,
            engine_mode="DETERMINISTIC_LOCAL",
        )

    def run_debate(
        self,
        *,
        subject: str,
        domain: str = "prediction",
        market_prob: float = 0.50,
        quant_prior_prob: float | None = None,
        extra_facts: list[dict[str, Any]] | None = None,
        as_of_utc: str | None = None,
        use_llm: bool = False,
        fetch_news: bool = False,
        deep_thinking: bool = False,
        min_edge_pct: float = 3.5,
    ) -> DebateVerdict:
        """运行完整 5-Agent 防幻觉辩论流程并返回强类型裁决。"""
        ref_utc = as_of_utc or datetime.now(timezone.utc).isoformat(timespec="seconds")
        m_p = max(0.02, min(0.98, float(market_prob)))
        pkt, mem_count = self._build_evidence_packet(
            subject=subject,
            domain=domain,
            as_of_utc=ref_utc,
            market_prob=m_p,
            quant_prior_prob=quant_prior_prob,
            extra_facts=extra_facts,
            fetch_news=fetch_news,
        )

        sentinel_op = AgentOpinion(
            role="Sentinel",
            stance="NEUTRAL",
            prob_yes=round(m_p, 4),
            confidence=1.0,
            thesis=f"已聚合 {len(pkt.items)} 条时点受控证据（含 {mem_count} 条因果情景记忆），锁定市场基线 {m_p*100:.1f}%。",
            claims=[{"text": it.summary, "evidence_ids": [it.evidence_id]} for it in pkt.items[:3]],
            engine_mode="DETERMINISTIC_LOCAL",
        )

        client = self._resolve_llm_client(use_llm)
        agent_max_tokens = 450
        if client is not None and deep_thinking and str(getattr(client, "provider", "")).lower() == "ollama":
            # 深度思考安全通道：打开 low 档思考链并自动放大 token 预算与超时，避免思考吃光正文 JSON
            client.ollama_reasoning_effort = "low"
            client.request_timeout = 120.0
            agent_max_tokens = 4096
        prompt_evidence = pkt.render_prompt_block()

        q_sys = (
            "You are Quantist, a quantitative modeling agent. Output strict JSON with keys: "
            "stance (BULL|BEAR|NEUTRAL), prob_yes (0.02..0.98), confidence (0.1..1.0), thesis (concise Chinese), "
            "claims ([{text, evidence_ids}]), risk_flags ([str]). "
            'Example: {"stance":"BULL","prob_yes":0.62,"confidence":0.7,"thesis":"...","claims":[{"text":"...","evidence_ids":["E1","E2"]}],"risk_flags":[]}. '
            "CRITICAL ANTI-HALLUCINATION RULE: Every item in claims MUST include non-empty evidence_ids copied verbatim from GROUND_TRUTH_EVIDENCE (e.g. E1, E2). "
            "Never invent prices, IDs, or numbers not present in the packet."
        )
        quantist_op = self._run_llm_agent(
            client,
            role="Quantist",
            system_prompt=q_sys,
            user_prompt=prompt_evidence,
            fallback_fn=lambda: self._deterministic_quantist(pkt),
            max_tokens=agent_max_tokens,
        )

        s_sys = (
            "You are Skeptic, a red-team adversarial risk agent. Challenge Quantist's thesis, expose hidden tail risks "
            "and adverse selection, and output strict JSON with keys: stance, prob_yes, confidence, thesis (concise Chinese), claims, risk_flags. "
            'Example: {"stance":"BEAR","prob_yes":0.45,"confidence":0.65,"thesis":"...","claims":[{"text":"...","evidence_ids":["E1"]}],"risk_flags":["tail_risk"]}. '
            "CRITICAL ANTI-HALLUCINATION RULE: Every item in claims MUST include non-empty evidence_ids copied verbatim from GROUND_TRUTH_EVIDENCE."
        )
        skeptic_op = self._run_llm_agent(
            client,
            role="Skeptic",
            system_prompt=s_sys,
            user_prompt=f"{prompt_evidence}\n\nQUANTIST_PROPOSAL: prob_yes={quantist_op.prob_yes}, thesis={quantist_op.thesis}",
            fallback_fn=lambda: self._deterministic_skeptic(pkt, quantist_op),
            max_tokens=agent_max_tokens,
        )

        # Role 4: 防幻觉证据溯源审计（逐条验真，量化幻觉率）
        audit_q = audit_opinion_grounding(quantist_op, pkt)
        audit_s = audit_opinion_grounding(skeptic_op, pkt)
        total_claims = audit_q.total_claims + audit_s.total_claims
        total_ungrounded = audit_q.ungrounded_claims + audit_s.ungrounded_claims
        overall_h_rate = round(total_ungrounded / max(1, total_claims), 4)

        # Role 5: RiskGate 选择性共识与主动弃权裁决
        grounding_audits = {
            "Quantist": audit_q.to_dict(),
            "Skeptic": audit_s.to_dict(),
        }
        all_flags = list(dict.fromkeys((quantist_op.risk_flags or []) + (skeptic_op.risk_flags or [])))
        mode_used = "LLM_VERIFIED" if (quantist_op.engine_mode == "LLM_VERIFIED" or skeptic_op.engine_mode == "LLM_VERIFIED") else "DETERMINISTIC_LOCAL"

        if overall_h_rate > 0.35 or audit_q.fabricated_ids or audit_s.fabricated_ids:
            # 防幻觉硬熔断：存在捏造证据 ID 或超 35% 论点无证据支撑 -> 强制弃权
            risk_op = AgentOpinion(
                role="RiskGate",
                stance="ABSTAIN",
                prob_yes=round(m_p, 4),
                confidence=0.0,
                thesis=f"防幻觉审计触发主动弃权：检测到未溯源/捏造证据论点（幻觉率 {overall_h_rate*100:.0f}%），物理拦截交易。",
                claims=[{"text": "幻觉率超限触发强制弃权保护。", "evidence_ids": [pkt.items[0].evidence_id]}],
                risk_flags=all_flags + ["HALLUCINATION_ABORT"],
                engine_mode="DETERMINISTIC_LOCAL",
            )
            return DebateVerdict(
                subject=subject,
                domain=domain,
                as_of_utc=ref_utc,
                action="ABSTAIN_HALLUCINATION",
                final_prob_yes=m_p,
                market_prob_yes=m_p,
                net_edge_pct=0.0,
                suggested_kelly_frac=0.0,
                hallucination_rate=overall_h_rate,
                consensus_score=0.0,
                engine_mode=mode_used,
                rationale=risk_op.thesis,
                opinions=[sentinel_op, quantist_op, skeptic_op, risk_op],
                grounding_audits=grounding_audits,
                evidence_count=len(pkt.items),
                memories_used=mem_count,
            )

        # 按证据通过率加权的 Log-Odds 选择性融合（高幻觉率发言自动降权）
        wq = max(0.15, (1.0 - audit_q.hallucination_rate) * quantist_op.confidence)
        ws = max(0.25, (1.0 - audit_s.hallucination_rate) * skeptic_op.confidence * 1.15)  # 红队赋予略高保守权重
        wm = 0.45  # 市场共识先验锚
        l_final = (wq * _logit(quantist_op.prob_yes) + ws * _logit(skeptic_op.prob_yes) + wm * _logit(m_p)) / (wq + ws + wm)
        final_p = _sigmoid(l_final)

        # 一致性评分：正反方分歧越小一致性越高
        disagreement = abs(quantist_op.prob_yes - skeptic_op.prob_yes)
        consensus_score = max(0.0, min(1.0, 1.0 - disagreement * 2.5))

        edge_yes_pct = (final_p - m_p) * 100.0
        edge_no_pct = ((1.0 - final_p) - (1.0 - m_p)) * 100.0
        if edge_yes_pct >= min_edge_pct and consensus_score >= 0.45:
            action = "BET_YES"
            net_edge = edge_yes_pct
            kelly_f = binary_fractional_kelly(
                calibrated_prob=final_p,
                market_price=m_p,
                kelly_fraction=self.cfg.prediction_kelly_fraction,
                max_event_cap=0.05,
            )
        elif edge_no_pct >= min_edge_pct and consensus_score >= 0.45:
            action = "BET_NO"
            net_edge = edge_no_pct
            kelly_f = binary_fractional_kelly(
                calibrated_prob=1.0 - final_p,
                market_price=1.0 - m_p,
                kelly_fraction=self.cfg.prediction_kelly_fraction,
                max_event_cap=0.05,
            )
        else:
            action = "PASS"
            net_edge = max(edge_yes_pct, edge_no_pct)
            kelly_f = 0.0

        rationale = (
            f"选择性贝叶斯融合后概率 {final_p*100:.1f}% vs 市场 {m_p*100:.1f}%（净优势 {net_edge:+.2f}% · "
            f"一致性 {consensus_score*100:.0f}% · 幻觉率 {overall_h_rate*100:.0f}%）-> 裁决 {action}。"
        )
        risk_op = AgentOpinion(
            role="RiskGate",
            stance="BULL" if action == "BET_YES" else ("BEAR" if action == "BET_NO" else "NEUTRAL"),
            prob_yes=round(final_p, 4),
            confidence=round(consensus_score, 3),
            thesis=rationale,
            claims=[{"text": rationale, "evidence_ids": [pkt.items[0].evidence_id]}],
            risk_flags=all_flags,
            engine_mode="DETERMINISTIC_LOCAL",
        )
        return DebateVerdict(
            subject=subject,
            domain=domain,
            as_of_utc=ref_utc,
            action=action,
            final_prob_yes=final_p,
            market_prob_yes=m_p,
            net_edge_pct=net_edge,
            suggested_kelly_frac=kelly_f,
            hallucination_rate=overall_h_rate,
            consensus_score=consensus_score,
            engine_mode=mode_used,
            rationale=rationale,
            opinions=[sentinel_op, quantist_op, skeptic_op, risk_op],
            grounding_audits=grounding_audits,
            evidence_count=len(pkt.items),
            memories_used=mem_count,
        )


def run_prism_mind_debate(
    subject: str,
    *,
    domain: str = "prediction",
    market_prob: float = 0.50,
    quant_prior_prob: float | None = None,
    extra_facts: list[dict[str, Any]] | None = None,
    as_of_utc: str | None = None,
    use_llm: bool = False,
    fetch_news: bool = False,
    deep_thinking: bool = False,
    runtime_config_path: Path | None = None,
    memory_path: Path | None = None,
) -> dict[str, Any]:
    orch = PrismMindOrchestrator(runtime_config_path=runtime_config_path, memory_path=memory_path)
    return orch.run_debate(
        subject=subject,
        domain=domain,
        market_prob=market_prob,
        quant_prior_prob=quant_prior_prob,
        extra_facts=extra_facts,
        as_of_utc=as_of_utc,
        use_llm=use_llm,
        fetch_news=fetch_news,
        deep_thinking=deep_thinking,
    ).to_dict()
