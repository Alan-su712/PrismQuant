"""PrismMind 强类型数据契约与防幻觉证据溯源校验器（Compute-Stripped Grounding Layer）。"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class EvidenceItem:
    """不可篡改的单条确定性证据（由 Python 后端预先拉取/计算，LLM 只读不可编造）。"""

    evidence_id: str  # e.g. "E1", "E2"
    source: str       # e.g. "POLYMARKET_CLOB", "NEWS_FEED", "QUANT_PRIOR", "EPISODIC_MEMORY"
    timestamp_utc: str
    summary: str
    metrics: dict[str, float | str | bool] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class EvidencePacket:
    """传递给所有研投 Agent 的唯一事实源（Single Source of Truth）。"""

    subject: str
    domain: str  # "prediction" | "equity" | "crypto"
    as_of_utc: str
    market_prob: float | None = None
    quant_prior_prob: float | None = None
    items: list[EvidenceItem] = field(default_factory=list)

    def valid_ids(self) -> set[str]:
        return {it.evidence_id for it in self.items}

    def add(self, *, source: str, timestamp_utc: str, summary: str, metrics: dict[str, Any] | None = None) -> EvidenceItem:
        eid = f"E{len(self.items) + 1}"
        item = EvidenceItem(
            evidence_id=eid,
            source=source,
            timestamp_utc=timestamp_utc,
            summary=summary,
            metrics=dict(metrics or {}),
        )
        self.items.append(item)
        return item

    def render_prompt_block(self, *, max_items: int | None = None) -> str:
        items_to_show = list(self.items)
        pruned_count = 0
        if max_items is not None and max_items > 0 and len(items_to_show) > max_items:
            anchor_prefixes = (
                "MARKET_",
                "QUANT_",
                "TOOL_TRADFI_",
                "TOOL_CRYPTO_",
                "TOOL_PAST_MISTAKES",
                "POLYMARKET_",
                "RESOLUTION_",
            )
            anchors = [it for it in items_to_show if str(it.source or "").upper().startswith(anchor_prefixes)]
            others = [it for it in items_to_show if it not in anchors]

            subj_toks = {
                w.lower()
                for w in re.findall(r"[A-Za-z0-9]{2,}|[\u4e00-\u9fff]{2}", str(self.subject or ""))
            }

            def _score_item(it: EvidenceItem) -> tuple[int, str]:
                toks = {
                    w.lower()
                    for w in re.findall(r"[A-Za-z0-9]{2,}|[\u4e00-\u9fff]{2}", str(it.summary or ""))
                }
                overlap = len(subj_toks & toks)
                return (overlap, str(it.timestamp_utc or ""))

            keep_others_n = max(0, int(max_items) - len(anchors))
            top_others = sorted(others, key=_score_item, reverse=True)[:keep_others_n]
            chosen_ids = {it.evidence_id for it in anchors} | {it.evidence_id for it in top_others}
            items_to_show = [it for it in self.items if it.evidence_id in chosen_ids][: int(max_items)]
            pruned_count = max(0, len(self.items) - len(items_to_show))

        lines = [
            f"SUBJECT: {self.subject} | DOMAIN: {self.domain} | AS_OF_UTC: {self.as_of_utc}",
            f"MARKET_PROB: {self.market_prob if self.market_prob is not None else 'N/A'} | QUANT_PRIOR_PROB: {self.quant_prior_prob if self.quant_prior_prob is not None else 'N/A'}",
            "GROUND_TRUTH_EVIDENCE (You MUST cite only these IDs; inventing numbers or IDs triggers automatic rejection):",
        ]
        for it in items_to_show:
            m_txt = f" | metrics={it.metrics}" if it.metrics else ""
            lines.append(f"  [{it.evidence_id}] ({it.source} @ {it.timestamp_utc}): {it.summary}{m_txt}")
        if pruned_count > 0:
            lines.append(f"  (Compact-model focus mode: kept top {len(items_to_show)} highest-signal items, omitted {pruned_count} lower-relevance duplicates)")
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "domain": self.domain,
            "as_of_utc": self.as_of_utc,
            "market_prob": self.market_prob,
            "quant_prior_prob": self.quant_prior_prob,
            "items": [it.to_dict() for it in self.items],
        }


@dataclass
class AgentOpinion:
    role: str  # "Sentinel" | "Quantist" | "Skeptic" | "RiskGate"
    stance: str  # "BULL" | "BEAR" | "NEUTRAL" | "ABSTAIN"
    prob_yes: float
    confidence: float  # [0, 1]
    thesis: str
    claims: list[dict[str, Any]] = field(default_factory=list)  # [{"text": str, "evidence_ids": ["E1"]}]
    risk_flags: list[str] = field(default_factory=list)
    engine_mode: str = "DETERMINISTIC_LOCAL"  # "LLM_VERIFIED" | "DETERMINISTIC_LOCAL"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GroundingAuditResult:
    total_claims: int
    grounded_claims: int
    ungrounded_claims: int
    fabricated_ids: list[str]
    hallucination_rate: float  # [0.0, 1.0]
    passed: bool
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_EID_INLINE_RE = re.compile(r"\bE\d+\b")


def audit_opinion_grounding(opinion: AgentOpinion, packet: EvidencePacket) -> GroundingAuditResult:
    """防幻觉证据溯源审计器：逐条核查 Agent 论点是否绑定了真实存在的 EvidenceItem ID。

    - 任何缺失 `evidence_ids` 或引用不存在 ID（如捏造 `E99`）的论点均计为幻觉（ungrounded）；
    - 校验通过率过低（`hallucination_rate > 0.35`）将触发裁决官自动降权或强制 ABSTAIN。
    """
    valid = packet.valid_ids()
    claims = list(opinion.claims or [])
    if not claims:
        # 若未提供结构化 claims，尝试检查 thesis 中是否至少引用了有效证据 ID
        cited = set(_EID_INLINE_RE.findall(opinion.thesis or ""))
        if cited and cited.issubset(valid):
            return GroundingAuditResult(
                total_claims=1,
                grounded_claims=1,
                ungrounded_claims=0,
                fabricated_ids=[],
                hallucination_rate=0.0,
                passed=True,
                notes=["Thesis grounded via inline evidence citations"],
            )
        return GroundingAuditResult(
            total_claims=1,
            grounded_claims=0,
            ungrounded_claims=1,
            fabricated_ids=sorted(cited - valid),
            hallucination_rate=1.0,
            passed=False,
            notes=["Agent emitted thesis with zero valid evidence citations"],
        )

    grounded = 0
    ungrounded = 0
    fab_ids: set[str] = set()
    notes: list[str] = []

    for idx, cl in enumerate(claims, 1):
        if not isinstance(cl, dict):
            ungrounded += 1
            notes.append(f"Claim #{idx} malformed")
            continue
        raw_ids = cl.get("evidence_ids") or []
        cids = [str(x).strip().upper() for x in raw_ids if str(x).strip()]
        if not cids:
            # 允许从论点正文中提取 [E1] 引用
            cids = _EID_INLINE_RE.findall(str(cl.get("text") or ""))
        bad = [cid for cid in cids if cid not in valid]
        good = [cid for cid in cids if cid in valid]
        if bad:
            fab_ids.update(bad)
            ungrounded += 1
            notes.append(f"Claim #{idx} cited fabricated evidence ID(s): {bad}")
        elif not good:
            ungrounded += 1
            notes.append(f"Claim #{idx} lacked any evidence citation")
        else:
            grounded += 1

    total = max(1, grounded + ungrounded)
    h_rate = round(ungrounded / total, 4)
    return GroundingAuditResult(
        total_claims=total,
        grounded_claims=grounded,
        ungrounded_claims=ungrounded,
        fabricated_ids=sorted(fab_ids),
        hallucination_rate=h_rate,
        passed=(h_rate <= 0.35 and len(fab_ids) == 0),
        notes=notes,
    )


@dataclass
class DebateVerdict:
    subject: str
    domain: str
    as_of_utc: str
    action: str  # "BET_YES" | "BET_NO" | "PASS" | "ABSTAIN_HALLUCINATION"
    final_prob_yes: float
    market_prob_yes: float
    net_edge_pct: float
    suggested_kelly_frac: float
    hallucination_rate: float
    consensus_score: float
    engine_mode: str
    rationale: str
    opinions: list[AgentOpinion] = field(default_factory=list)
    grounding_audits: dict[str, dict[str, Any]] = field(default_factory=dict)
    evidence_count: int = 0
    memories_used: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "domain": self.domain,
            "as_of_utc": self.as_of_utc,
            "action": self.action,
            "final_prob_yes": round(self.final_prob_yes, 4),
            "market_prob_yes": round(self.market_prob_yes, 4),
            "net_edge_pct": round(self.net_edge_pct, 2),
            "suggested_kelly_frac": round(self.suggested_kelly_frac, 4),
            "hallucination_rate": round(self.hallucination_rate, 4),
            "consensus_score": round(self.consensus_score, 3),
            "engine_mode": self.engine_mode,
            "rationale": self.rationale,
            "opinions": [o.to_dict() for o in self.opinions],
            "grounding_audits": self.grounding_audits,
            "evidence_count": self.evidence_count,
            "memories_used": self.memories_used,
        }


@dataclass(frozen=True)
class EpisodicRecord:
    """到期结算后的事后归因情景记忆（强制携带 available_utc 防止时间穿越泄露）。"""

    record_id: str
    subject: str
    domain: str
    decided_utc: str
    available_utc: str  # 真实结算时刻；因果检索必须满足 available_utc <= query_as_of_utc
    predicted_prob: float
    market_prob: float
    outcome_yes: bool
    model_brier: float
    market_brier: float
    lesson: str
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
