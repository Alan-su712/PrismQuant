"""AI Quant V4.5 Experimental Mathematical Finance & Self-Evolving Suite.

Public exports for:
  - Group A (auto-bound when sibling modules are present):
      * ``rough_signature``
      * ``wasserstein_manifold``
      * ``hawkes_contagion``
      * ``tda_homology``
  - Group B (Spectral Dynamics & Robust Optimization):
      * ``koopman_dmd``
      * ``kalman_state_space``
      * ``entropic_wdro``
  - Group C (Proprietary Self-Evolving Engines):
      * ``conformal_eah`` (FACI-AdaHedge)
      * ``self_evolving_sym`` (SE-SymEvo)
      * ``csevo_meta_ledger`` (CSEvo)
  - Unified Batch & Streaming Orchestrator:
      * ``quantum_lab_pipeline``
"""

from __future__ import annotations

from quant_system.experimental.adversarial_ic_debate import (
    fuse_adversarial_probabilities,
    run_adversarial_ic_debate,
)
from quant_system.experimental.black_swan_sandbox import (
    BLACK_SWAN_SCENARIOS,
    list_crisis_scenarios,
    run_black_swan_sandbox,
)
from quant_system.experimental.conformal_eah import (
    DEFAULT_FACI_EXPERTS,
    FACIAdaHedgeEngine,
)
from quant_system.experimental.csevo_meta_ledger import (
    DEFAULT_CSEVO_POLICIES,
    DEFAULT_CSEVO_PRIORS,
    CounterfactualShadowLedgerAllocator,
)
from quant_system.experimental.dealer_gex_rnd import (
    analyze_dealer_gex_and_rnd,
    build_parametric_fallback_chain,
    compute_breeden_litzenberger_rnd,
    load_symbol_chain_or_synthetic,
)
from quant_system.experimental.entropic_wdro import (
    ledoit_wolf_shrinkage_corr,
    solve_entropic_wdro_weights,
)
from quant_system.experimental.kalman_state_space import (
    RobustStudentTKalman4D,
    compute_rolling_kalman_kinematics,
)
from quant_system.experimental.koopman_dmd import (
    compute_rolling_koopman_modes,
    svd_koopman_step,
)
from quant_system.experimental.quantum_lab_pipeline import (
    VALID_EXPERIMENTAL_MODES,
    ExperimentalV45Engine,
    compute_live_telemetry,
    precompute_experimental_feature_bank,
)
from quant_system.experimental.rmt_fisher_rao import (
    analyze_rmt_fisher_rao_regime,
    rmt_denoise_correlation,
    spd_fisher_rao_distance,
)
from quant_system.experimental.lab_service import (
    build_lab_overview,
    compute_lab_rmt_snapshot,
    run_lab_debate_request,
    run_lab_gex_request,
    run_lab_stress_request,
)
from quant_system.experimental.self_evolving_sym import (
    BASIS_FEATURES,
    OPERATORS,
    SelfEvolvingSymbolicEngine,
    SymbolicOrganism,
    spearman_rank_ic,
)

# Optional Group A sibling exports (seamlessly bound once merged onto master)
try:
    from quant_system.experimental.rough_signature import (
        compute_rolling_hermitian_impulse,
        compute_rolling_rough_hurst,
        estimate_rough_hurst,
        hermitian_lead_lag_step,
    )
except ImportError:
    from quant_system.experimental.quantum_lab_pipeline import (
        compute_rolling_hermitian_impulse,
        compute_rolling_rough_hurst,
        estimate_rough_hurst,
        hermitian_lead_lag_step,
    )

try:
    from quant_system.experimental.wasserstein_manifold import (
        compute_rolling_wasserstein_regime,
        sliced_wasserstein_2,
    )
except ImportError:
    from quant_system.experimental.quantum_lab_pipeline import (
        compute_rolling_wasserstein_regime,
        sliced_wasserstein_2,
    )

try:
    from quant_system.experimental.hawkes_contagion import (
        HawkesContagionFilter,
        compute_rolling_hawkes_criticality,
    )
except ImportError:
    from quant_system.experimental.quantum_lab_pipeline import (
        HawkesContagionFilter,
        compute_rolling_hawkes_criticality,
    )

try:
    from quant_system.experimental.tda_homology import (
        compute_rolling_tda_instability,
        vietoris_rips_h0_h1_persistence,
    )
except ImportError:
    from quant_system.experimental.quantum_lab_pipeline import (
        compute_rolling_tda_instability,
        vietoris_rips_h0_h1_persistence,
    )

__all__ = [
    # Group A
    "compute_rolling_hermitian_impulse",
    "compute_rolling_rough_hurst",
    "estimate_rough_hurst",
    "hermitian_lead_lag_step",
    "compute_rolling_wasserstein_regime",
    "sliced_wasserstein_2",
    "HawkesContagionFilter",
    "compute_rolling_hawkes_criticality",
    "compute_rolling_tda_instability",
    "vietoris_rips_h0_h1_persistence",
    # Group B
    "svd_koopman_step",
    "compute_rolling_koopman_modes",
    "RobustStudentTKalman4D",
    "compute_rolling_kalman_kinematics",
    "ledoit_wolf_shrinkage_corr",
    "solve_entropic_wdro_weights",
    # Group C
    "DEFAULT_FACI_EXPERTS",
    "FACIAdaHedgeEngine",
    "BASIS_FEATURES",
    "OPERATORS",
    "SymbolicOrganism",
    "SelfEvolvingSymbolicEngine",
    "spearman_rank_ic",
    "DEFAULT_CSEVO_POLICIES",
    "DEFAULT_CSEVO_PRIORS",
    "CounterfactualShadowLedgerAllocator",
    # Pipeline
    "VALID_EXPERIMENTAL_MODES",
    "precompute_experimental_feature_bank",
    "ExperimentalV45Engine",
    "compute_live_telemetry",
    # V5 Experimental Lab Extensions
    "BLACK_SWAN_SCENARIOS",
    "list_crisis_scenarios",
    "run_black_swan_sandbox",
    "analyze_dealer_gex_and_rnd",
    "build_parametric_fallback_chain",
    "compute_breeden_litzenberger_rnd",
    "load_symbol_chain_or_synthetic",
    "fuse_adversarial_probabilities",
    "run_adversarial_ic_debate",
    "rmt_denoise_correlation",
    "spd_fisher_rao_distance",
    "analyze_rmt_fisher_rao_regime",
    "build_lab_overview",
    "compute_lab_rmt_snapshot",
    "run_lab_debate_request",
    "run_lab_gex_request",
    "run_lab_stress_request",
]
