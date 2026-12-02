"""PrismMind — 自研防幻觉 5-Agent 研投操作系统、因果情景记忆库、跨市场假设演化台账、隔离沙盒策略工坊与标准 MCP 桥接。"""

from quant_system.prism_mind.agents import PrismMindOrchestrator, run_prism_mind_debate
from quant_system.prism_mind.hypothesis_registry import HypothesisRecord, HypothesisRegistry
from quant_system.prism_mind.market_data_adapter import DomainMarketSpec, load_domain_market_spec
from quant_system.prism_mind.memory import EpisodicReflectionMemory
from quant_system.prism_mind.schemas import (
    AgentOpinion,
    DebateVerdict,
    EpisodicRecord,
    EvidenceItem,
    EvidencePacket,
    GroundingAuditResult,
)
from quant_system.prism_mind.strategy_forge import (
    audit_strategy_ast,
    compute_benchmark_zoo,
    execute_batches_in_isolated_sandbox,
    forge_and_audit_strategy,
    verify_prefix_invariance,
)

__all__ = [
    "AgentOpinion",
    "DebateVerdict",
    "DomainMarketSpec",
    "EpisodicRecord",
    "EpisodicReflectionMemory",
    "EvidenceItem",
    "EvidencePacket",
    "GroundingAuditResult",
    "HypothesisRecord",
    "HypothesisRegistry",
    "PrismMindOrchestrator",
    "audit_strategy_ast",
    "compute_benchmark_zoo",
    "execute_batches_in_isolated_sandbox",
    "forge_and_audit_strategy",
    "load_domain_market_spec",
    "run_prism_mind_debate",
    "verify_prefix_invariance",
]
