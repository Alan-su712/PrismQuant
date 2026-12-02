"""PrismQuant 工业级量化工程底座（L2–L4）：延迟压测、正交双体制 Ensemble、低频 Regime 守门人与本地知识库研究流水线。

为彻底避免与 prism_mind 的模块加载期循环依赖，顶层仅急切导出零外部包依赖的纯算子，
高层编排函数通过 __getattr__ 按需懒加载。
"""

from __future__ import annotations

from typing import Any

from quant_system.industrial.latency_gate import (
    DEFAULT_LATENCY_LADDER_MS,
    infer_bar_seconds_for_domain,
    run_latency_sensitivity_gate,
)
from quant_system.industrial.orthogonal_ensemble import (
    optimize_orthogonal_ensemble,
    run_pairs_stat_arb_engine,
    run_turtle_cta_engine,
)
from quant_system.industrial.regime_gate import (
    DEFAULT_KNOWLEDGE_VAULT_DIR,
    DEFAULT_REGIME_AUDIT_LOG,
    ensure_knowledge_vault,
    evaluate_regime_gate,
    load_recent_regime_history,
    retrieve_knowledge_evidence,
)

__all__ = [
    "DEFAULT_KNOWLEDGE_VAULT_DIR",
    "DEFAULT_LATENCY_LADDER_MS",
    "DEFAULT_REGIME_AUDIT_LOG",
    "build_industrial_overview",
    "ensure_knowledge_vault",
    "evaluate_regime_gate",
    "infer_bar_seconds_for_domain",
    "ingest_note_and_research",
    "list_knowledge_notes",
    "load_recent_regime_history",
    "optimize_orthogonal_ensemble",
    "retrieve_knowledge_evidence",
    "run_latency_sensitivity_gate",
    "run_pairs_stat_arb_engine",
    "run_turtle_cta_engine",
    "run_vault_batch_audit",
    "sync_cross_asset_daily_history",
]


def __getattr__(name: str) -> Any:
    if name == "build_industrial_overview":
        from quant_system.industrial.industrial_service import build_industrial_overview
        return build_industrial_overview
    if name == "sync_cross_asset_daily_history":
        from quant_system.industrial.cross_asset_data import sync_cross_asset_daily_history
        return sync_cross_asset_daily_history
    if name in {"ingest_note_and_research", "list_knowledge_notes", "run_vault_batch_audit"}:
        from quant_system.industrial import knowledge_research
        return getattr(knowledge_research, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
