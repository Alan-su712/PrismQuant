"""PrismQuant Research OS 2.0 — 告别裸 K 的纯数学 CTA + 截面/动量双引擎 + DuckDB 富数据仓 + LLM 只读科研审稿官。"""

from __future__ import annotations

from quant_system.research_os.ai_central_dispatcher import ResearchCentralDispatcher, get_research_dispatcher
from quant_system.research_os.cross_sectional import CS_FACTOR_SPECS, run_cross_sectional_momentum_analysis
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.data_warehouse import (
    CRYPTO_RICH_UNIVERSE,
    DEFAULT_WAREHOUSE_PATH,
    TRADFI_BROAD_50_UNIVERSE,
    TRADFI_RICH_UNIVERSE,
    assess_data_richness,
    get_warehouse_status,
    load_rich_bars_from_warehouse,
    maintain_warehouse,
    split_in_out_sample,
    sync_rich_universe_to_warehouse,
    upsert_rich_bars,
)
from quant_system.research_os.shadow_paper_bridge import ShadowPaperBridge, get_shadow_paper_bridge
from quant_system.research_os.tradfi_alt_factors import compute_tradfi_alt_overlay
from quant_system.research_os.factor_lab import (
    PRESET_FACTORS,
    compute_factor_correlation_matrix,
    delete_saved_factor_run,
    evaluate_factor_expression,
    evaluate_factor_library_with_tree,
    list_saved_factor_runs,
    save_factor_run,
)
from quant_system.research_os.footprint_engine import (
    build_footprint_and_va_migration,
    run_footprint_analysis_service,
)
from quant_system.research_os.hmm_regime import REGIME_LABELS, REGIME_META, decompose_strategy_by_regime, fit_hmm_regimes
from quant_system.research_os.llm_analyst import diagnose_research_snapshot
from quant_system.research_os.orderflow_features import (
    FEATURE_CATALOG,
    compute_extended_volume_profile,
    extract_microstructure_features,
    run_tree_feature_research,
)
from quant_system.research_os.service import (
    compute_kline_regime_overlay,
    get_research_overview,
    run_cross_sectional_service,
    run_factor_correlation_service,
    run_factor_lab_service,
    run_factor_library_tree_service,
    run_features_research_service,
    run_footprint_service,
    run_llm_diagnose_service,
    run_pure_math_cta_service,
    run_regime_analysis_service,
    run_two_stage_simulation_service,
    run_warehouse_sync_service,
)
from quant_system.research_os.two_stage_sim import run_two_stage_simulation

__all__ = [
    "CRYPTO_RICH_UNIVERSE",
    "CS_FACTOR_SPECS",
    "DEFAULT_WAREHOUSE_PATH",
    "FEATURE_CATALOG",
    "PRESET_FACTORS",
    "REGIME_LABELS",
    "REGIME_META",
    "ResearchCentralDispatcher",
    "ShadowPaperBridge",
    "TRADFI_BROAD_50_UNIVERSE",
    "TRADFI_RICH_UNIVERSE",
    "assess_data_richness",
    "build_footprint_and_va_migration",
    "compute_extended_volume_profile",
    "compute_factor_correlation_matrix",
    "compute_kline_regime_overlay",
    "compute_tradfi_alt_overlay",
    "decompose_strategy_by_regime",
    "delete_saved_factor_run",
    "diagnose_research_snapshot",
    "evaluate_factor_expression",
    "evaluate_factor_library_with_tree",
    "extract_microstructure_features",
    "fit_hmm_regimes",
    "get_research_dispatcher",
    "get_research_overview",
    "get_shadow_paper_bridge",
    "get_warehouse_status",
    "list_saved_factor_runs",
    "load_rich_bars_from_warehouse",
    "maintain_warehouse",
    "run_cross_sectional_momentum_analysis",
    "run_cross_sectional_service",
    "run_factor_correlation_service",
    "run_factor_lab_service",
    "run_factor_library_tree_service",
    "run_features_research_service",
    "run_footprint_analysis_service",
    "run_footprint_service",
    "run_llm_diagnose_service",
    "run_pure_math_cta_pipeline",
    "run_pure_math_cta_service",
    "run_regime_analysis_service",
    "run_tree_feature_research",
    "run_two_stage_simulation",
    "run_two_stage_simulation_service",
    "run_warehouse_sync_service",
    "save_factor_run",
    "split_in_out_sample",
    "sync_rich_universe_to_warehouse",
    "upsert_rich_bars",
]
