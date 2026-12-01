"""PrismFlow-TradFi V2 自研符号因子遗传进化挖掘引擎与 DSR 防过拟合门禁。

提供：
1. ``EvolvedAlphaCandidate``：样本内外 IC、ICIR、t-stat、Sharpe 与 Deflated Sharpe 门禁结果契约。
2. ``compute_dsr_probability``：基于 Bailey & López de Prado (2014) 期望最大伪夏普基准的概率化 DSR 计算。
3. ``SymbolicAlphaEvolver``：
   - 语法安全 AST 遗传算子（``mutate_window``、``mutate_operator``、``crossover_blend`` 等）；
   - 严格时间切分（``[0, split_idx)`` 训练集 + ``purge_bars`` 隔离带 + ``[split_idx + purge_bars, T - 1)`` OOS）；
   - 零 OOS 泄漏进化筛选、DSR 门禁排序、自适应 ``TradFiStrategyManifest`` 融合与最新目标权重推理。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from statistics import NormalDist
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.data.bars import Bar
from quant_system.tradfi_kernel.ast_engine import (
    _OPERATOR_SPECS,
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
from quant_system.tradfi_kernel.manifold_allocator import SpectralManifoldAllocator
from quant_system.tradfi_kernel.strategy_manifest import (
    PrismFlowKernel,
    TradFiStrategyManifest,
    _spearman_rank_ic,
)

_EULER_GAMMA = 0.5772156649015329
_STD_NORMAL = NormalDist(0.0, 1.0)
_SAFE_EPS = 1e-12

# 同元数且参数语义兼容的算子替换族
_UNARY_WINDOW_OP_GROUPS: tuple[tuple[str, ...], ...] = (
    ("Mean", "EMA", "DecayLinear"),
    ("TsMax", "TsMin", "Mean", "DecayLinear"),
    ("Ret", "Delta"),
    ("Std", "KaufmanER", "WilderRSI", "Slope"),
)
_CS_OP_GROUP: tuple[str, ...] = ("CSRank", "CSZScore", "CSDemean")

SEED_FORMULAS: tuple[str, ...] = (
    "PitGate(CSZScore(Ret($close, 10)), 1)",
    "-PitGate(CSZScore(Ret($close, 3)), 1)",
    "PitGate(CSZScore(DecayLinear(Ret($close, 1), 10)), 1)",
    "PitGate(CSZScore(CSNeutralize(Ret($close, 15), Std(Ret($close, 1), 15))), 1)",
    "PitGate(CSRank(Slope($close, 12)), 1)",
    "PitGate(CSRank(KaufmanER($close, 10)), 1)",
    "-PitGate(CSZScore(Std(Ret($close, 1), 15)), 1)",
    "PitGate(CSZScore(EMA($close, 5) / EMA($close, 20) - 1), 1)",
    "PitGate(CSZScore(DecayLinear(($close - $vwap) / ($high - $low + 1e-6), 8)), 1)",
    "PitGate(CSZScore(RollingCorr($close, $volume, 10)), 1)",
    "PitGate(CSZScore(WilderRSI($close, 14)), 1)",
    "-PitGate(CSZScore(CSNeutralize($close / Mean($close, 10) - 1, Std(Ret($close, 1), 10))), 1)",
    "PitGate(CSZScore(Delta($close, 5) / (Std($close, 10) + 1e-6)), 1)",
    "PitGate(CSZScore(CSNeutralize(DecayLinear(Ret($close, 1), 12), $volume / Mean($volume, 12))), 1)",
)


@dataclass(frozen=True)
class EvolvedAlphaCandidate:
    """进化挖掘产出的单条 Alpha 因子评估与 DSR 门禁结果。"""

    formula: str
    complexity: int
    required_lookback: int
    is_mean_ic: float
    oos_mean_ic: float
    oos_ic_ir: float
    oos_ic_tstat: float
    oos_sharpe: float
    deflated_sharpe_prob: float
    passed_gate: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "formula": self.formula,
            "complexity": int(self.complexity),
            "required_lookback": int(self.required_lookback),
            "is_mean_ic": float(self.is_mean_ic),
            "oos_mean_ic": float(self.oos_mean_ic),
            "oos_ic_ir": float(self.oos_ic_ir),
            "oos_ic_tstat": float(self.oos_ic_tstat),
            "oos_sharpe": float(self.oos_sharpe),
            "deflated_sharpe_prob": float(self.deflated_sharpe_prob),
            "passed_gate": bool(self.passed_gate),
        }


def compute_dsr_probability(
    oos_sharpe: float,
    n_obs: int,
    total_trials: int,
    trials_sharpe_std: float = 0.5,
    *,
    periods_per_year: float = 252.0,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
) -> float:
    """计算 Bailey & López de Prado (2014) 概率化 Deflated Sharpe Ratio (DSR)。

    将年化 ``oos_sharpe`` 与年化 ``trials_sharpe_std`` 统一按 ``sqrt(periods_per_year)``
    还原为单期（每根 K 线）夏普量纲，利用 Euler-Mascheroni 极值近似估算 ``total_trials``
    次独立试验下的期望最大零假设夏普 ``sr0_per_bar``，并结合高阶矩方差修正评估置信概率。
    """
    if not math.isfinite(oos_sharpe) or n_obs <= 1:
        return 0.0

    ann_factor = max(1.0, float(periods_per_year) if math.isfinite(periods_per_year) else 252.0)
    sqrt_ann = math.sqrt(ann_factor)
    sr_d = float(oos_sharpe) / sqrt_ann

    trials = max(int(total_trials), 1)
    sigma_sr_ann = (
        float(trials_sharpe_std)
        if math.isfinite(trials_sharpe_std) and trials_sharpe_std > 0.0
        else 0.0
    )
    sigma_sr_d = sigma_sr_ann / sqrt_ann

    if trials <= 1 or sigma_sr_d <= 0.0:
        sr0_d = 0.0
    else:
        p1 = min(max(1.0 - 1.0 / float(trials), 1e-12), 1.0 - 1e-12)
        p2 = min(max(1.0 - 1.0 / (float(trials) * math.e), 1e-12), 1.0 - 1e-12)
        z1 = _STD_NORMAL.inv_cdf(p1)
        z2 = _STD_NORMAL.inv_cdf(p2)
        sr0_d = sigma_sr_d * ((1.0 - _EULER_GAMMA) * z1 + _EULER_GAMMA * z2)

    sk = float(skewness) if math.isfinite(float(skewness)) else 0.0
    ku = float(kurtosis) if (math.isfinite(float(kurtosis)) and float(kurtosis) >= 1.0) else 3.0
    var_adj = max(_SAFE_EPS, 1.0 - sk * sr_d + ((ku - 1.0) / 4.0) * (sr_d * sr_d))
    z_stat = ((sr_d - sr0_d) * math.sqrt(float(n_obs - 1))) / math.sqrt(var_adj)
    prob = 0.5 * (1.0 + math.erf(z_stat / math.sqrt(2.0)))
    return float(min(max(prob, 0.0), 1.0))


# ---------------------------------------------------------------------------
# AST 遍历、序列化与语法安全遗传变换辅助函数
# ---------------------------------------------------------------------------


def _expr_complexity(node: ExprNode) -> int:
    if isinstance(node, (ConstNode, FieldNode)):
        return 1
    if isinstance(node, UnaryOpNode):
        return 1 + _expr_complexity(node.operand)
    if isinstance(node, BinOpNode):
        return 1 + _expr_complexity(node.left) + _expr_complexity(node.right)
    if isinstance(node, OperatorNode):
        return 1 + sum(_expr_complexity(arg) for arg in node.expr_args)
    return 1


def _expr_to_formula(node: ExprNode) -> str:
    if isinstance(node, ConstNode):
        return f"{node.value:g}"
    if isinstance(node, FieldNode):
        return f"${node.field_name}"
    if isinstance(node, UnaryOpNode):
        inner = _expr_to_formula(node.operand)
        if node.op == "neg":
            if isinstance(node.operand, (FieldNode, OperatorNode, ConstNode)):
                return f"-{inner}"
            return f"-({inner})"
        return inner
    if isinstance(node, BinOpNode):
        left = _expr_to_formula(node.left)
        right = _expr_to_formula(node.right)
        return f"({left} {node.op} {right})"
    if isinstance(node, OperatorNode):
        spec = _OPERATOR_SPECS[node.op_name]
        parts = [_expr_to_formula(arg) for arg in node.expr_args]
        for val, ptype in zip(node.scalar_params, spec.param_types):
            if ptype is int:
                parts.append(str(int(val)))
            else:
                parts.append(f"{float(val):g}")
        return f"{node.op_name}({', '.join(parts)})"
    raise ValueError(f"Unsupported ExprNode type: {type(node).__name__}")


def _unwrap_outer_pit_gate(node: ExprNode) -> tuple[ExprNode, bool]:
    """若根节点或最外层负号内部是 PitGate，则剥离外层 PitGate 并记录是否存在负号。"""
    if isinstance(node, UnaryOpNode) and node.op == "neg":
        if isinstance(node.operand, OperatorNode) and node.operand.op_name == "PitGate":
            return UnaryOpNode("neg", node.operand.expr_args[0]), True
    if isinstance(node, OperatorNode) and node.op_name == "PitGate":
        return node.expr_args[0], True
    return node, False


def _ensure_pit_gate(node: ExprNode, lag_bars: int = 1) -> ExprNode:
    """确保表达式根部具备 PitGate(..., lag_bars) 因果守卫，避免重复嵌套。"""
    if isinstance(node, UnaryOpNode) and node.op == "neg":
        if (
            isinstance(node.operand, OperatorNode)
            and node.operand.op_name == "PitGate"
            and int(node.operand.scalar_params[0]) >= lag_bars
        ):
            return node
        return UnaryOpNode("neg", _ensure_pit_gate(node.operand, lag_bars=lag_bars))
    if (
        isinstance(node, OperatorNode)
        and node.op_name == "PitGate"
        and int(node.scalar_params[0]) >= lag_bars
    ):
        return node
    return OperatorNode("PitGate", (node,), (int(lag_bars),))


def _unwrap_outer_cs_norm(node: ExprNode) -> ExprNode:
    """剥离冗余的外层横截面标准化，防止组合时产生 CSZScore(CSZScore(...)) 嵌套。"""
    if isinstance(node, OperatorNode) and node.op_name in _CS_OP_GROUP:
        return node.expr_args[0]
    return node


def _collect_operator_paths(
    node: ExprNode,
    prefix: tuple[int, ...] = (),
) -> list[tuple[tuple[int, ...], OperatorNode]]:
    found: list[tuple[tuple[int, ...], OperatorNode]] = []
    if isinstance(node, UnaryOpNode):
        found.extend(_collect_operator_paths(node.operand, (*prefix, 0)))
    elif isinstance(node, BinOpNode):
        found.extend(_collect_operator_paths(node.left, (*prefix, 0)))
        found.extend(_collect_operator_paths(node.right, (*prefix, 1)))
    elif isinstance(node, OperatorNode):
        found.append((prefix, node))
        for idx, arg in enumerate(node.expr_args):
            found.extend(_collect_operator_paths(arg, (*prefix, idx)))
    return found


def _replace_at_path(
    node: ExprNode,
    path: tuple[int, ...],
    replacement: ExprNode,
) -> ExprNode:
    if not path:
        return replacement
    head, tail = path[0], path[1:]
    if isinstance(node, UnaryOpNode):
        return UnaryOpNode(node.op, _replace_at_path(node.operand, tail, replacement))
    if isinstance(node, BinOpNode):
        if head == 0:
            return BinOpNode(node.op, _replace_at_path(node.left, tail, replacement), node.right)
        return BinOpNode(node.op, node.left, _replace_at_path(node.right, tail, replacement))
    if isinstance(node, OperatorNode):
        new_args = list(node.expr_args)
        new_args[head] = _replace_at_path(new_args[head], tail, replacement)
        return OperatorNode(node.op_name, tuple(new_args), node.scalar_params)
    raise ValueError(f"Invalid AST path {path} on {type(node).__name__}")


def _compatible_ops(op_name: str, scalar_params: tuple[int | float, ...]) -> list[str]:
    if op_name == "PitGate":
        return []
    if op_name in _CS_OP_GROUP:
        return [cand for cand in _CS_OP_GROUP if cand != op_name]

    candidates: set[str] = set()
    for grp in _UNARY_WINDOW_OP_GROUPS:
        if op_name in grp:
            for cand in grp:
                if cand == op_name:
                    continue
                spec = _OPERATOR_SPECS[cand]
                if (
                    spec.arg_count == 1
                    and len(spec.param_types) == len(scalar_params) == 1
                    and int(scalar_params[0]) >= int(spec.min_values[0])
                ):
                    candidates.add(cand)
    return sorted(candidates)


# ---------------------------------------------------------------------------
# 向量化快速评估内核（无 OOS 泄漏、零 RuntimeWarning）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _PrecomputedPanelStats:
    asset_returns: np.ndarray
    ret_all_finite: np.ndarray
    ret_no_ties: np.ndarray
    ret_rank_unit: np.ndarray


def _precompute_panel_stats(close_mat: np.ndarray) -> _PrecomputedPanelStats:
    t_len, n_assets = close_mat.shape
    asset_returns = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    if t_len >= 2:
        prev = close_mat[:-1]
        curr = close_mat[1:]
        valid = np.isfinite(prev) & np.isfinite(curr) & (np.abs(prev) >= _SAFE_EPS)
        np.divide(curr - prev, prev, out=asset_returns[1:], where=valid)

    ret_all_finite = np.isfinite(asset_returns).all(axis=1)
    ret_no_ties = np.zeros(t_len, dtype=bool)
    ret_rank_unit = np.zeros((t_len, n_assets), dtype=np.float64)

    if n_assets >= 2 and np.any(ret_all_finite):
        clean_idx = np.flatnonzero(ret_all_finite)
        sub = asset_returns[clean_idx]
        sorted_sub = np.sort(sub, axis=1)
        no_ties = (np.diff(sorted_sub, axis=1) > 0.0).all(axis=1)
        tie_free_idx = clean_idx[no_ties]
        ret_no_ties[tie_free_idx] = True

        if tie_free_idx.size > 0:
            ranks = np.argsort(
                np.argsort(asset_returns[tie_free_idx], axis=1), axis=1
            ).astype(np.float64)
            centered = ranks - 0.5 * float(n_assets - 1)
            norm = math.sqrt(float(n_assets * (n_assets * n_assets - 1)) / 12.0)
            ret_rank_unit[tie_free_idx] = centered / norm

    return _PrecomputedPanelStats(
        asset_returns=asset_returns,
        ret_all_finite=ret_all_finite,
        ret_no_ties=ret_no_ties,
        ret_rank_unit=ret_rank_unit,
    )


def _eval_slice_metrics(
    scores: np.ndarray,
    stats: _PrecomputedPanelStats,
    t_start: int,
    t_end: int,
    *,
    periods_per_year: float = 252.0,
) -> tuple[float, float, float, float, int]:
    """计算 ``[t_start, t_end)`` 上严格因果的 (mean_ic, ic_ir, ic_tstat, factor_sharpe, n_obs)。"""
    if t_end <= t_start:
        return 0.0, 0.0, 0.0, 0.0, 0

    s = scores[t_start:t_end]
    r = stats.asset_returns[t_start + 1 : t_end + 1]
    n_rows, n_assets = s.shape

    # 1. 向量化 Spearman Rank IC
    s_all_fin = np.isfinite(s).all(axis=1)
    r_all_fin = stats.ret_all_finite[t_start + 1 : t_end + 1]
    r_no_ties = stats.ret_no_ties[t_start + 1 : t_end + 1]
    fast_mask = s_all_fin & r_all_fin & r_no_ties

    ics: list[float] = []
    if n_assets >= 2 and np.any(fast_mask):
        fast_idx = np.flatnonzero(fast_mask)
        s_fast = s[fast_idx]
        s_sorted = np.sort(s_fast, axis=1)
        s_no_ties = (np.diff(s_sorted, axis=1) > 0.0).all(axis=1)

        vec_idx = fast_idx[s_no_ties]
        if vec_idx.size > 0:
            s_ranks = np.argsort(np.argsort(s[vec_idx], axis=1), axis=1).astype(np.float64)
            s_centered = s_ranks - 0.5 * float(n_assets - 1)
            s_norm = math.sqrt(float(n_assets * (n_assets * n_assets - 1)) / 12.0)
            r_unit = stats.ret_rank_unit[t_start + 1 + vec_idx]
            vec_ics = np.clip((s_centered / s_norm * r_unit).sum(axis=1), -1.0, 1.0)
            ics.extend(vec_ics.tolist())

        fallback_idx = fast_idx[~s_no_ties]
        for idx in fallback_idx.tolist():
            ic_val = _spearman_rank_ic(s[idx], r[idx])
            if ic_val is not None:
                ics.append(ic_val)

    slow_idx = np.flatnonzero(~fast_mask)
    for idx in slow_idx.tolist():
        ic_val = _spearman_rank_ic(s[idx], r[idx])
        if ic_val is not None:
            ics.append(ic_val)

    if ics:
        ic_arr = np.asarray(ics, dtype=np.float64)
        mean_ic = float(np.mean(ic_arr))
        if ic_arr.size >= 2:
            ic_std = float(np.std(ic_arr, ddof=1))
            ic_ir = float(mean_ic / ic_std) if ic_std >= _SAFE_EPS else 0.0
            ic_tstat = float(ic_ir * math.sqrt(float(ic_arr.size)))
        else:
            ic_ir = 0.0
            ic_tstat = 0.0
    else:
        mean_ic = 0.0
        ic_ir = 0.0
        ic_tstat = 0.0

    # 2. 向量化横截面美元中性多空因子组合 Sharpe（剥离市场 Beta 漂移）
    valid = np.isfinite(s) & np.isfinite(r)
    cnt = valid.sum(axis=1, keepdims=True)
    safe_s = np.where(valid, s, 0.0)
    row_mean = np.zeros((n_rows, 1), dtype=np.float64)
    np.divide(safe_s.sum(axis=1, keepdims=True), cnt, out=row_mean, where=cnt > 0)

    dm = np.where(valid, s - row_mean, 0.0)
    l1 = np.sum(np.abs(dm), axis=1, keepdims=True)
    good_row = (cnt[:, 0] >= 2) & (l1[:, 0] >= _SAFE_EPS)
    w = np.zeros_like(dm)
    np.divide(dm, l1, out=w, where=good_row[:, None])

    safe_r = np.where(valid, r, 0.0)
    port_rets = np.sum(w * safe_r, axis=1)[good_row]
    n_obs = int(port_rets.size)
    if n_obs >= 2:
        p_std = float(np.std(port_rets, ddof=1))
        sharpe = (
            float((np.mean(port_rets) / p_std) * math.sqrt(periods_per_year))
            if p_std >= _SAFE_EPS
            else 0.0
        )
    else:
        sharpe = 0.0

    return mean_ic, ic_ir, ic_tstat, sharpe, n_obs


@dataclass(frozen=True)
class _ISTrialRecord:
    formula: str
    node: ExprNode
    scores: np.ndarray
    complexity: int
    required_lookback: int
    is_mean_ic: float
    is_ic_ir: float
    is_sharpe: float
    is_fitness: float


class SymbolicAlphaEvolver:
    """PrismFlow-TradFi V2 符号因子遗传进化挖掘器与 DSR 防过拟合门禁引擎。"""

    def __init__(
        self,
        *,
        seed_formulas: Sequence[str] = SEED_FORMULAS,
        max_complexity: int = 22,
        max_window: int = 36,
        dsr_gate_threshold: float = 0.60,
        tstat_gate_threshold: float = 1.50,
        periods_per_year: float = 252.0,
        allocator: SpectralManifoldAllocator | None = None,
    ) -> None:
        if max_complexity < 4:
            raise ValueError("max_complexity must be >= 4")
        if max_window < 2:
            raise ValueError("max_window must be >= 2")
        self.seed_formulas = tuple(seed_formulas)
        self.max_complexity = int(max_complexity)
        self.max_window = int(max_window)
        self.dsr_gate_threshold = float(dsr_gate_threshold)
        self.tstat_gate_threshold = float(tstat_gate_threshold)
        self.periods_per_year = float(periods_per_year)
        self.allocator = allocator or SpectralManifoldAllocator()

    def mutate_window(
        self,
        formula: str,
        rng: np.random.Generator | None = None,
        *,
        wrap_pit_gate: bool = True,
        max_window: int | None = None,
    ) -> str:
        """语法安全地微调公式中的时间窗口参数，可选保留/包裹 ``PitGate(..., 1)``。"""
        gen = rng or np.random.default_rng()
        win_cap = self.max_window if max_window is None else max(int(max_window), 2)
        node = compile_expression(formula)

        candidates: list[tuple[tuple[int, ...], OperatorNode]] = []
        for path, op_node in _collect_operator_paths(node):
            if op_node.op_name == "PitGate":
                continue
            spec = _OPERATOR_SPECS[op_node.op_name]
            if len(spec.param_types) == 1 and spec.param_types[0] is int:
                candidates.append((path, op_node))

        if candidates:
            path, target = candidates[int(gen.integers(0, len(candidates)))]
            spec = _OPERATOR_SPECS[target.op_name]
            low = max(int(spec.min_values[0]), 2 if win_cap >= 2 else int(spec.min_values[0]))
            cur = int(target.scalar_params[0])
            deltas = [-5, -3, -2, -1, 1, 2, 3, 5]
            choices = sorted(
                {
                    min(max(cur + d, low), win_cap)
                    for d in deltas
                    if min(max(cur + d, low), win_cap) != cur
                }
            )
            if not choices:
                choices = [low] if cur != low else [min(low + 1, win_cap)]
            new_win = int(choices[int(gen.integers(0, len(choices)))])
            new_op = OperatorNode(target.op_name, target.expr_args, (new_win,))
            node = _replace_at_path(node, path, new_op)

        if wrap_pit_gate:
            node = _ensure_pit_gate(node, lag_bars=1)
        out_formula = _expr_to_formula(node)
        compile_expression(out_formula)
        return out_formula

    def mutate_operator(
        self,
        formula: str,
        rng: np.random.Generator | None = None,
        *,
        wrap_pit_gate: bool = True,
    ) -> str:
        """在同元数兼容算子族之间替换算子（如 ``Mean <-> EMA <-> DecayLinear``）。"""
        gen = rng or np.random.default_rng()
        node = compile_expression(formula)

        candidates: list[tuple[tuple[int, ...], OperatorNode, list[str]]] = []
        for path, op_node in _collect_operator_paths(node):
            alt_ops = _compatible_ops(op_node.op_name, op_node.scalar_params)
            if alt_ops:
                candidates.append((path, op_node, alt_ops))

        if candidates:
            path, target, alt_ops = candidates[int(gen.integers(0, len(candidates)))]
            new_op_name = alt_ops[int(gen.integers(0, len(alt_ops)))]
            new_op = OperatorNode(new_op_name, target.expr_args, target.scalar_params)
            node = _replace_at_path(node, path, new_op)
        else:
            node = UnaryOpNode("neg", node) if not isinstance(node, UnaryOpNode) else node.operand

        if wrap_pit_gate:
            node = _ensure_pit_gate(node, lag_bars=1)
        out_formula = _expr_to_formula(node)
        compile_expression(out_formula)
        return out_formula

    def mutate_negate(
        self,
        formula: str,
        *,
        wrap_pit_gate: bool = True,
    ) -> str:
        """翻转因子符号方向以自适应动量或均值回归体制。"""
        node = compile_expression(formula)
        if isinstance(node, UnaryOpNode) and node.op == "neg":
            node = node.operand
        else:
            node = UnaryOpNode("neg", node)
        if wrap_pit_gate:
            node = _ensure_pit_gate(node, lag_bars=1)
        out_formula = _expr_to_formula(node)
        compile_expression(out_formula)
        return out_formula

    def crossover_blend(
        self,
        formula_a: str,
        formula_b: str,
        rng: np.random.Generator | None = None,
        *,
        wrap_pit_gate: bool = True,
    ) -> str:
        """线性组合或横截面中性化组合两个父代公式，可选包裹 ``PitGate(..., 1)``。"""
        gen = rng or np.random.default_rng()
        raw_a, _ = _unwrap_outer_pit_gate(compile_expression(formula_a))
        raw_b, _ = _unwrap_outer_pit_gate(compile_expression(formula_b))
        core_a = _unwrap_outer_cs_norm(raw_a)
        core_b = _unwrap_outer_cs_norm(raw_b)

        mode = int(gen.integers(0, 3))
        if mode == 0:
            # 标准化线性融合
            weights = (0.3, 0.5, 0.7)
            w = float(weights[int(gen.integers(0, len(weights)))])
            z_a = OperatorNode("CSZScore", (core_a,), ())
            z_b = OperatorNode("CSZScore", (core_b,), ())
            lhs = BinOpNode("*", ConstNode(w), z_a)
            rhs = BinOpNode("*", ConstNode(round(1.0 - w, 2)), z_b)
            blended: ExprNode = OperatorNode("CSZScore", (BinOpNode("+", lhs, rhs),), ())
        elif mode == 1:
            # 横截面正交残差中性化组合
            neut = OperatorNode("CSNeutralize", (core_a, core_b), ())
            blended = OperatorNode("CSZScore", (neut,), ())
        else:
            # 标准化差值对比组合
            z_a = OperatorNode("CSZScore", (core_a,), ())
            z_b = OperatorNode("CSZScore", (core_b,), ())
            blended = OperatorNode("CSZScore", (BinOpNode("-", z_a, z_b),), ())

        if wrap_pit_gate:
            blended = _ensure_pit_gate(blended, lag_bars=1)
        out_formula = _expr_to_formula(blended)
        compile_expression(out_formula)
        return out_formula

    def _evaluate_is_candidate(
        self,
        formula: str,
        ctx: PanelTensorContext,
        stats: _PrecomputedPanelStats,
        split_idx: int,
        archive: dict[str, _ISTrialRecord],
    ) -> _ISTrialRecord | None:
        try:
            node = compile_expression(formula)
        except ValueError:
            return None

        key = node.canonical_key()
        existing = archive.get(key)
        if existing is not None:
            return existing

        complexity = _expr_complexity(node)
        req_lb = int(node.required_lookback)
        if complexity > self.max_complexity or req_lb >= split_idx - 3:
            return None

        scores = ctx.eval_node(node)
        t_start = max(1, req_lb - 1)
        # 严格保证 IS 预测期 t -> t+1 全部落在 [0, split_idx) 内（t+1 < split_idx）
        t_end = split_idx - 1
        if t_end <= t_start + 1:
            return None

        is_mean_ic, is_ic_ir, _, is_sharpe, _ = _eval_slice_metrics(
            scores,
            stats,
            t_start,
            t_end,
            periods_per_year=self.periods_per_year,
        )
        is_fitness = is_mean_ic + 0.25 * is_ic_ir - 0.002 * float(complexity)
        rec = _ISTrialRecord(
            formula=formula,
            node=node,
            scores=scores,
            complexity=complexity,
            required_lookback=req_lb,
            is_mean_ic=is_mean_ic,
            is_ic_ir=is_ic_ir,
            is_sharpe=is_sharpe,
            is_fitness=is_fitness,
        )
        archive[key] = rec
        return rec

    def _compute_recommended_weights(
        self,
        ctx: PanelTensorContext,
        stats: _PrecomputedPanelStats,
        manifest: TradFiStrategyManifest,
    ) -> dict[str, float]:
        t_len, n_assets = ctx.shape
        weighted_sum = np.zeros((t_len, n_assets), dtype=np.float64)
        abs_weight_sum = np.zeros((t_len, n_assets), dtype=np.float64)
        max_lb = 1

        for formula, weight in manifest.alpha_expressions:
            node = compile_expression(formula)
            max_lb = max(max_lb, int(node.required_lookback))
            mat = ctx.eval_node(node)
            fin = np.isfinite(mat)
            weighted_sum = np.where(fin, weighted_sum + float(weight) * mat, weighted_sum)
            abs_weight_sum = np.where(fin, abs_weight_sum + abs(float(weight)), abs_weight_sum)

        last_idx = t_len - 1
        if t_len < max_lb:
            target_vec = np.zeros(n_assets, dtype=np.float64)
        else:
            last_scores = np.full(n_assets, np.nan, dtype=np.float64)
            valid = abs_weight_sum[last_idx] > _SAFE_EPS
            np.divide(
                weighted_sum[last_idx],
                abs_weight_sum[last_idx],
                out=last_scores,
                where=valid,
            )
            win_start = max(1, last_idx - manifest.vol_lookback + 1)
            ret_win = stats.asset_returns[win_start : last_idx + 1] if last_idx >= 1 else None
            target_vec = self.allocator.allocate_weights(
                last_scores,
                ret_win,
                current_weights=None,
                top_k=manifest.top_k,
                max_weight=manifest.max_weight,
                gross_exposure=manifest.gross_exposure,
                turnover_penalty=manifest.turnover_penalty,
                use_rmt=manifest.use_rmt_denoising,
            )
        return {sym: float(target_vec[idx]) for idx, sym in enumerate(ctx.symbols)}

    def evolve(
        self,
        bars_by_sym: Mapping[str, Sequence[Bar]] | PanelTensorContext,
        *,
        generations: int = 3,
        population_size: int = 12,
        train_ratio: float = 0.65,
        purge_bars: int = 2,
        top_k: int = 5,
        seed: int = 42,
    ) -> dict[str, Any]:
        """在严格 IS/Purge/OOS 隔离下进化挖掘因子并执行 DSR 防过拟合门禁筛选。"""
        t0 = time.perf_counter()

        if generations < 1:
            raise ValueError("generations must be >= 1")
        if population_size < 2:
            raise ValueError("population_size must be >= 2")
        if not (0.15 <= train_ratio <= 0.90):
            raise ValueError("train_ratio must be within [0.15, 0.90]")
        if purge_bars < 0:
            raise ValueError("purge_bars must be >= 0")
        if top_k < 1:
            raise ValueError("top_k must be >= 1")

        if isinstance(bars_by_sym, PanelTensorContext):
            ctx = PanelTensorContext(
                fields=bars_by_sym.fields,
                timestamps=bars_by_sym.timestamps,
                symbols=bars_by_sym.symbols,
            )
        else:
            ctx = bars_dict_to_panel(bars_by_sym)

        t_len, n_assets = ctx.shape
        if n_assets < 2:
            raise ValueError("At least 2 assets are required for cross-sectional alpha evolution")

        split_idx = int(t_len * train_ratio)
        oos_start = split_idx + int(purge_bars)
        if split_idx < 15 or oos_start >= t_len - 3:
            raise ValueError(
                f"Panel length {t_len} too short for split_idx={split_idx}, oos_start={oos_start}"
            )

        rng = np.random.default_rng(seed)
        stats = _precompute_panel_stats(ctx.fields["close"])
        max_win_bound = min(self.max_window, max(6, split_idx // 3))

        # 1. 初始化评估种子池（仅使用训练集 [0, split_idx)）
        archive: dict[str, _ISTrialRecord] = {}
        for formula in self.seed_formulas:
            self._evaluate_is_candidate(formula, ctx, stats, split_idx, archive)

        if not archive:
            raise ValueError("No seed formulas could be evaluated on the given training split")

        # 2. 严格基于训练集适应度进行多代遗传进化
        population = sorted(archive.values(), key=lambda r: r.is_fitness, reverse=True)[
            :population_size
        ]
        elite_count = max(2, population_size // 3)

        for _ in range(generations):
            elites = population[:elite_count]
            parent_pool = population[: max(2, min(len(population), population_size // 2 + 2))]
            attempts = 0
            max_attempts = population_size * 5
            created = 0

            while created < population_size and attempts < max_attempts:
                attempts += 1
                p1 = parent_pool[int(rng.integers(0, len(parent_pool)))]
                roll = float(rng.random())

                if roll < 0.35:
                    cand_formula = self.mutate_window(
                        p1.formula, rng, wrap_pit_gate=True, max_window=max_win_bound
                    )
                elif roll < 0.65:
                    cand_formula = self.mutate_operator(p1.formula, rng, wrap_pit_gate=True)
                elif roll < 0.90 and len(parent_pool) >= 2:
                    idx2 = int(rng.integers(0, len(parent_pool)))
                    p2 = parent_pool[idx2]
                    if p2.formula == p1.formula:
                        p2 = parent_pool[(idx2 + 1) % len(parent_pool)]
                    cand_formula = self.crossover_blend(
                        p1.formula, p2.formula, rng, wrap_pit_gate=True
                    )
                else:
                    cand_formula = self.mutate_negate(p1.formula, wrap_pit_gate=True)

                before_size = len(archive)
                rec = self._evaluate_is_candidate(cand_formula, ctx, stats, split_idx, archive)
                if rec is not None and len(archive) > before_size:
                    created += 1

            # 保留精英并与全部探索池优胜劣汰
            all_sorted = sorted(archive.values(), key=lambda r: r.is_fitness, reverse=True)
            seen_keys = {e.node.canonical_key() for e in elites}
            next_pop = list(elites)
            for rec in all_sorted:
                key = rec.node.canonical_key()
                if key not in seen_keys:
                    seen_keys.add(key)
                    next_pop.append(rec)
                if len(next_pop) >= population_size:
                    break
            population = next_pop

        total_trials = len(archive)
        is_sharpes = [rec.is_sharpe for rec in archive.values() if math.isfinite(rec.is_sharpe)]
        if len(is_sharpes) >= 2:
            raw_std = float(np.std(np.asarray(is_sharpes, dtype=np.float64), ddof=1))
            trials_sharpe_std = max(0.05, raw_std)
        else:
            trials_sharpe_std = 0.50

        # 3. 进化完全结束后，仅在隔离后的 OOS 窗口 [split_idx + purge_bars, T - 1) 评估与门禁
        shortlist_n = max(top_k * 3, population_size)
        is_ranked = sorted(archive.values(), key=lambda r: r.is_fitness, reverse=True)[
            :shortlist_n
        ]

        oos_candidates: list[EvolvedAlphaCandidate] = []
        oos_end = t_len - 1
        for rec in is_ranked:
            eff_oos_start = max(oos_start, rec.required_lookback - 1)
            oos_ic, oos_ir, oos_tstat, oos_sharpe, n_oos_obs = _eval_slice_metrics(
                rec.scores,
                stats,
                eff_oos_start,
                oos_end,
                periods_per_year=self.periods_per_year,
            )
            dsr_prob = compute_dsr_probability(
                oos_sharpe=oos_sharpe,
                n_obs=n_oos_obs,
                total_trials=total_trials,
                trials_sharpe_std=trials_sharpe_std,
                periods_per_year=self.periods_per_year,
            )
            passed_gate = bool(
                oos_ic > 0.0
                and oos_tstat >= self.tstat_gate_threshold
                and oos_sharpe > 0.0
                and dsr_prob >= self.dsr_gate_threshold
            )
            oos_candidates.append(
                EvolvedAlphaCandidate(
                    formula=rec.formula,
                    complexity=rec.complexity,
                    required_lookback=rec.required_lookback,
                    is_mean_ic=rec.is_mean_ic,
                    oos_mean_ic=oos_ic,
                    oos_ic_ir=oos_ir,
                    oos_ic_tstat=oos_tstat,
                    oos_sharpe=oos_sharpe,
                    deflated_sharpe_prob=dsr_prob,
                    passed_gate=passed_gate,
                )
            )

        oos_candidates.sort(
            key=lambda c: (
                c.passed_gate,
                c.deflated_sharpe_prob,
                c.oos_ic_tstat,
                c.oos_mean_ic,
            ),
            reverse=True,
        )
        final_candidates = oos_candidates[:top_k]

        # 4. 构建最优融合 TradFiStrategyManifest 并推断最新目标权重
        passed_list = [c for c in final_candidates if c.passed_gate]
        selected_for_manifest = passed_list if passed_list else final_candidates[: min(3, len(final_candidates))]

        raw_weights = [
            max(c.deflated_sharpe_prob, 0.05) * max(c.oos_ic_tstat, 0.05)
            for c in selected_for_manifest
        ]
        w_sum = sum(raw_weights)
        if w_sum <= _SAFE_EPS:
            norm_weights = [1.0 / float(len(selected_for_manifest))] * len(selected_for_manifest)
        else:
            norm_weights = [w / w_sum for w in raw_weights]

        alpha_exprs = tuple(
            (cand.formula, float(round(w, 6)))
            for cand, w in zip(selected_for_manifest, norm_weights)
        )
        manifest_top_k = min(max(1, n_assets // 2), 5)
        manifest = TradFiStrategyManifest(
            manifest_id=f"prismflow_evolved_s{seed}_g{generations}",
            name="PrismFlow Evolved Alpha Ensemble",
            description=(
                f"Symbolic evolution ({total_trials} trials, split={split_idx}, "
                f"purge={purge_bars}, passed={len(passed_list)})"
            ),
            alpha_expressions=alpha_exprs,
            rebalance_every_n_bars=5,
            top_k=manifest_top_k,
            max_weight=min(0.45, max(0.30, 1.0 / float(manifest_top_k) + 0.10)),
            gross_exposure=1.0,
            cost_bps=5.0,
            use_rmt_denoising=True,
        )

        recommended_weights = self._compute_recommended_weights(ctx, stats, manifest)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        return {
            "candidates": final_candidates,
            "manifest": manifest,
            "recommended_weights": recommended_weights,
            "total_trials": int(total_trials),
            "trials_sharpe_std": float(trials_sharpe_std),
            "passed_count": int(sum(1 for c in oos_candidates if c.passed_gate)),
            "split_idx": int(split_idx),
            "oos_start": int(oos_start),
            "dag_cache_hits": int(ctx.cache_hits),
            "elapsed_ms": float(elapsed_ms),
        }
