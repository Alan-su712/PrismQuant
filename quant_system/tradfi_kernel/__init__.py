"""PrismFlow-TradFi 传统金融底层向量化因子、谱去噪配置与统一策略内核。"""

from quant_system.tradfi_kernel.ast_engine import (
    BinOpNode,
    ConstNode,
    ExprNode,
    FieldNode,
    OperatorNode,
    PanelTensorContext,
    UnaryOpNode,
    bars_dict_to_panel,
    compile_expression,
)
from quant_system.tradfi_kernel.intraday_pulse_engine import (
    PulseExitDecision,
    PulseParams,
    PulseSnapshot,
    TickRingBuffer,
    compute_pulse_snapshot,
    evaluate_pulse_exit,
)
from quant_system.tradfi_kernel.manifold_allocator import SpectralManifoldAllocator
from quant_system.tradfi_kernel.strategy_manifest import (
    PRESET_MANIFESTS,
    PrismFlowKernel,
    TradFiStrategyManifest,
)
from quant_system.tradfi_kernel.symbolic_evolver import (
    EvolvedAlphaCandidate,
    SymbolicAlphaEvolver,
    compute_dsr_probability,
)

__all__ = [
    "BinOpNode",
    "ConstNode",
    "EvolvedAlphaCandidate",
    "ExprNode",
    "FieldNode",
    "OperatorNode",
    "PRESET_MANIFESTS",
    "PanelTensorContext",
    "PrismFlowKernel",
    "PulseExitDecision",
    "PulseParams",
    "PulseSnapshot",
    "SpectralManifoldAllocator",
    "SymbolicAlphaEvolver",
    "TickRingBuffer",
    "TradFiStrategyManifest",
    "UnaryOpNode",
    "bars_dict_to_panel",
    "compile_expression",
    "compute_dsr_probability",
    "compute_pulse_snapshot",
    "evaluate_pulse_exit",
]
