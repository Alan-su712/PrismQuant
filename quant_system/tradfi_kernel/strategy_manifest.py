"""PrismFlow-TradFi 统一可执行策略契约与双模式（回测/实盘）执行内核。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.data.bars import Bar
from quant_system.tradfi_kernel.ast_engine import (
    ExprNode,
    PanelTensorContext,
    bars_dict_to_panel,
    compile_expression,
)
from quant_system.tradfi_kernel.manifold_allocator import SpectralManifoldAllocator


@dataclass(frozen=True)
class TradFiStrategyManifest:
    """统一可执行传统金融策略契约，同时驱动历史向量化回测与在线目标权重生成。"""

    manifest_id: str
    name: str
    description: str
    alpha_expressions: tuple[tuple[str, float], ...]
    rebalance_every_n_bars: int = 5
    top_k: int = 5
    max_weight: float = 0.30
    gross_exposure: float = 1.0
    cost_bps: float = 5.0
    use_rmt_denoising: bool = True
    turnover_penalty: float = 0.15
    vol_lookback: int = 60

    def __post_init__(self) -> None:
        if not self.manifest_id or not self.name:
            raise ValueError("manifest_id and name must be non-empty")
        if not self.alpha_expressions:
            raise ValueError("alpha_expressions must contain at least one (formula, weight)")
        if self.rebalance_every_n_bars < 1:
            raise ValueError("rebalance_every_n_bars must be >= 1")
        if self.top_k < 1:
            raise ValueError("top_k must be >= 1")
        if self.max_weight <= 0.0:
            raise ValueError("max_weight must be > 0")
        if self.gross_exposure <= 0.0:
            raise ValueError("gross_exposure must be > 0")
        if self.cost_bps < 0.0:
            raise ValueError("cost_bps must be >= 0")
        if self.vol_lookback < 2:
            raise ValueError("vol_lookback must be >= 2")


PRESET_MANIFESTS: dict[str, TradFiStrategyManifest] = {
    "prismflow_qvm_momentum": TradFiStrategyManifest(
        manifest_id="prismflow_qvm_momentum",
        name="PrismFlow QVM Momentum",
        description="PitGate 因果守卫下的多周期动量、线性斜率趋势与短期过热反转复合策略",
        alpha_expressions=(
            ("PitGate(CSZScore(Ret($close, 10)), lag_bars=1)", 0.50),
            ("PitGate(CSRank(Slope($close, 15)), lag_bars=1)", 0.30),
            ("-PitGate(CSZScore(Ret($close, 2)), lag_bars=1)", 0.20),
        ),
        rebalance_every_n_bars=5,
        top_k=5,
        max_weight=0.30,
        gross_exposure=1.0,
        cost_bps=5.0,
        use_rmt_denoising=True,
    ),
    "prismflow_lowvol_efficiency": TradFiStrategyManifest(
        manifest_id="prismflow_lowvol_efficiency",
        name="PrismFlow Low-Vol Efficiency",
        description="Kaufman 路径效率比、低波动防御与 WilderRSI 动量协同的稳健组合",
        alpha_expressions=(
            ("PitGate(CSRank(KaufmanER($close, 12)), lag_bars=1)", 0.45),
            ("-PitGate(CSZScore(Std(Ret($close, 1), 20)), lag_bars=1)", 0.35),
            ("PitGate(CSZScore(WilderRSI($close, 14)), lag_bars=1)", 0.20),
        ),
        rebalance_every_n_bars=5,
        top_k=5,
        max_weight=0.30,
        gross_exposure=1.0,
        cost_bps=5.0,
        use_rmt_denoising=True,
    ),
}


def _average_ranks_1d(vals: np.ndarray) -> np.ndarray:
    n = vals.size
    order = np.argsort(vals, kind="mergesort")
    sorted_vals = vals[order]
    ranks = np.empty(n, dtype=np.float64)
    i = 0
    while i < n:
        j = i + 1
        while j < n and sorted_vals[j] == sorted_vals[i]:
            j += 1
        avg = 0.5 * float(i + j - 1)
        ranks[order[i:j]] = avg
        i = j
    return ranks


def _spearman_rank_ic(scores_row: np.ndarray, next_ret_row: np.ndarray) -> float | None:
    mask = np.isfinite(scores_row) & np.isfinite(next_ret_row)
    if int(mask.sum()) < 2:
        return None
    s_rank = _average_ranks_1d(scores_row[mask])
    r_rank = _average_ranks_1d(next_ret_row[mask])
    ds = s_rank - float(np.mean(s_rank))
    dr = r_rank - float(np.mean(r_rank))
    denom = float(np.sqrt(np.sum(ds * ds) * np.sum(dr * dr)))
    if denom < 1e-12:
        return None
    return float(np.clip(np.sum(ds * dr) / denom, -1.0, 1.0))


class PrismFlowKernel:
    """PrismFlow-TradFi 统一量化策略编译、向量化回测与在线权重推理内核。"""

    def __init__(
        self,
        allocator: SpectralManifoldAllocator | None = None,
    ) -> None:
        self.allocator = allocator or SpectralManifoldAllocator()

    @staticmethod
    def resolve_manifest(
        manifest: TradFiStrategyManifest | str,
    ) -> TradFiStrategyManifest:
        if isinstance(manifest, TradFiStrategyManifest):
            return manifest
        if isinstance(manifest, str) and manifest in PRESET_MANIFESTS:
            return PRESET_MANIFESTS[manifest]
        raise ValueError(f"Unknown TradFiStrategyManifest: {manifest!r}")

    @staticmethod
    def _compile_and_score_panel(
        ctx: PanelTensorContext,
        manifest: TradFiStrategyManifest,
    ) -> tuple[np.ndarray, int]:
        compiled: list[tuple[ExprNode, float]] = [
            (compile_expression(formula), float(weight))
            for formula, weight in manifest.alpha_expressions
        ]
        required_lookback = max(
            (node.required_lookback for node, _ in compiled),
            default=1,
        )
        t_len, n_assets = ctx.shape
        weighted_sum = np.zeros((t_len, n_assets), dtype=np.float64)
        abs_weight_sum = np.zeros((t_len, n_assets), dtype=np.float64)

        for node, weight in compiled:
            mat = ctx.eval_node(node)
            fin = np.isfinite(mat)
            weighted_sum = np.where(fin, weighted_sum + weight * mat, weighted_sum)
            abs_weight_sum = np.where(fin, abs_weight_sum + abs(weight), abs_weight_sum)

        alpha_scores = np.full((t_len, n_assets), np.nan, dtype=np.float64)
        valid = abs_weight_sum > 1e-12
        np.divide(weighted_sum, abs_weight_sum, out=alpha_scores, where=valid)
        return alpha_scores, required_lookback

    @staticmethod
    def _compute_asset_returns(close_mat: np.ndarray) -> np.ndarray:
        t_len, n_assets = close_mat.shape
        ret = np.full((t_len, n_assets), np.nan, dtype=np.float64)
        if t_len < 2:
            return ret
        prev = close_mat[:-1]
        curr = close_mat[1:]
        valid = np.isfinite(prev) & np.isfinite(curr) & (np.abs(prev) >= 1e-12)
        np.divide(curr - prev, prev, out=ret[1:], where=valid)
        return ret

    @staticmethod
    def _align_current_weights(
        current_weights: Mapping[str, float] | Sequence[float] | np.ndarray | None,
        symbols: tuple[str, ...],
    ) -> np.ndarray | None:
        if current_weights is None:
            return None
        if isinstance(current_weights, Mapping):
            return np.asarray(
                [float(current_weights.get(sym, 0.0)) for sym in symbols],
                dtype=np.float64,
            )
        arr = np.asarray(current_weights, dtype=np.float64).reshape(-1)
        if arr.shape[0] != len(symbols):
            raise ValueError(
                f"current_weights length {arr.shape[0]} != symbols count {len(symbols)}"
            )
        return arr

    def _allocate_at_index(
        self,
        t_idx: int,
        alpha_scores: np.ndarray,
        asset_returns: np.ndarray,
        manifest: TradFiStrategyManifest,
        current_weights: np.ndarray | None,
    ) -> np.ndarray:
        win_start = max(1, t_idx - manifest.vol_lookback + 1)
        ret_win = (
            asset_returns[win_start : t_idx + 1]
            if t_idx >= 1
            else None
        )
        return self.allocator.allocate_weights(
            alpha_scores[t_idx],
            ret_win,
            current_weights=current_weights,
            top_k=manifest.top_k,
            max_weight=manifest.max_weight,
            gross_exposure=manifest.gross_exposure,
            turnover_penalty=manifest.turnover_penalty,
            use_rmt=manifest.use_rmt_denoising,
        )

    def evaluate_live_targets(
        self,
        bars_by_sym: Mapping[str, Sequence[Bar]],
        *,
        manifest: TradFiStrategyManifest | str,
        current_weights: Mapping[str, float] | Sequence[float] | np.ndarray | None = None,
    ) -> dict[str, Any]:
        """根据最新收盘面板实时生成目标组合权重与 DAG 诊断信息。"""
        cfg = self.resolve_manifest(manifest)
        ctx = bars_dict_to_panel(bars_by_sym)
        alpha_scores, required_lookback = self._compile_and_score_panel(ctx, cfg)
        asset_returns = self._compute_asset_returns(ctx.fields["close"])
        curr_vec = self._align_current_weights(current_weights, ctx.symbols)

        last_idx = ctx.shape[0] - 1
        if ctx.shape[0] < required_lookback:
            target_vec = np.zeros(len(ctx.symbols), dtype=np.float64)
        else:
            target_vec = self._allocate_at_index(
                last_idx,
                alpha_scores,
                asset_returns,
                cfg,
                curr_vec,
            )

        last_scores = alpha_scores[last_idx]
        return {
            "target_weights": {
                sym: float(target_vec[idx]) for idx, sym in enumerate(ctx.symbols)
            },
            "alpha_scores": {
                sym: (float(last_scores[idx]) if np.isfinite(last_scores[idx]) else float("nan"))
                for idx, sym in enumerate(ctx.symbols)
            },
            "required_lookback": int(required_lookback),
            "dag_cache_hits": int(ctx.cache_hits),
            "symbols": ctx.symbols,
        }

    def run_vectorized_backtest(
        self,
        bars_by_sym: Mapping[str, Sequence[Bar]],
        *,
        manifest: TradFiStrategyManifest | str,
        initial_capital: float = 10_000.0,
        periods_per_year: float = 252.0,
    ) -> dict[str, Any]:
        """执行严格因果向量化回测（t 收盘决策权重吃 t->t+1 收益并扣双边成本）。"""
        if initial_capital <= 0.0:
            raise ValueError("initial_capital must be > 0")
        cfg = self.resolve_manifest(manifest)
        ctx = bars_dict_to_panel(bars_by_sym)
        alpha_scores, required_lookback = self._compile_and_score_panel(ctx, cfg)
        asset_returns = self._compute_asset_returns(ctx.fields["close"])

        t_len, n_assets = ctx.shape
        start_idx = max(1, required_lookback - 1)
        equity = float(initial_capital)
        w_drifted = np.zeros(n_assets, dtype=np.float64)
        equity_curve = [equity]
        active_returns: list[float] = []
        active_equities: list[float] = []
        turnovers: list[float] = []
        rank_ics: list[float] = []

        cost_rate = float(cfg.cost_bps) / 10_000.0
        latest_weights_vec = np.zeros(n_assets, dtype=np.float64)

        for t in range(t_len):
            is_active = t >= start_idx
            is_rebalance = is_active and ((t - start_idx) % cfg.rebalance_every_n_bars == 0)

            if is_rebalance:
                w_target = self._allocate_at_index(
                    t,
                    alpha_scores,
                    asset_returns,
                    cfg,
                    w_drifted,
                )
            else:
                w_target = w_drifted.copy()

            if t == t_len - 1:
                latest_weights_vec = w_target.copy()
                break

            turnover_t = float(np.sum(np.abs(w_target - w_drifted))) if is_rebalance else 0.0
            cost_t = turnover_t * cost_rate

            next_ret_raw = asset_returns[t + 1]
            next_ret = np.where(np.isfinite(next_ret_raw), next_ret_raw, 0.0)
            gross_ret = float(np.sum(w_target * next_ret))
            net_ret = (1.0 - cost_t) * (1.0 + gross_ret) - 1.0

            equity *= max(1.0 + net_ret, 0.0)
            equity_curve.append(equity)

            if is_active:
                active_returns.append(net_ret)
                active_equities.append(equity)
                turnovers.append(turnover_t)
                ic = _spearman_rank_ic(alpha_scores[t], next_ret_raw)
                if ic is not None:
                    rank_ics.append(ic)

            # 仓位随 t -> t+1 资产收益自然漂移到 t+1 收盘
            gross_base = 1.0 + gross_ret
            if gross_base > 1e-12:
                w_drifted = np.maximum(w_target * (1.0 + next_ret) / gross_base, 0.0)
            else:
                w_drifted = np.zeros(n_assets, dtype=np.float64)

        n_active = len(active_returns)
        if n_active > 0:
            act_arr = np.asarray(active_returns, dtype=np.float64)
            eq_arr = np.asarray(
                [initial_capital, *active_equities], dtype=np.float64
            )
            total_growth = float(eq_arr[-1] / initial_capital)
            years = float(n_active) / float(periods_per_year)
            if total_growth > 0.0 and years > 0.0:
                cagr_pct = float((total_growth ** (1.0 / years) - 1.0) * 100.0)
            else:
                cagr_pct = -100.0

            if n_active >= 2:
                std_r = float(np.std(act_arr, ddof=1))
                sharpe = (
                    float((np.mean(act_arr) / std_r) * np.sqrt(periods_per_year))
                    if std_r >= 1e-12
                    else 0.0
                )
            else:
                sharpe = 0.0

            peaks = np.maximum.accumulate(eq_arr)
            drawdowns = (eq_arr - peaks) / np.maximum(peaks, 1e-12)
            max_drawdown_pct = float(abs(np.min(drawdowns)) * 100.0)
            calmar = (
                float(cagr_pct / max_drawdown_pct)
                if max_drawdown_pct > 1e-6
                else 0.0
            )
            annualized_turnover = float(np.mean(turnovers) * periods_per_year)
        else:
            cagr_pct = 0.0
            sharpe = 0.0
            max_drawdown_pct = 0.0
            calmar = 0.0
            annualized_turnover = 0.0

        if rank_ics:
            ic_arr = np.asarray(rank_ics, dtype=np.float64)
            mean_rank_ic = float(np.mean(ic_arr))
            if ic_arr.size >= 2:
                ic_std = float(np.std(ic_arr, ddof=1))
                ic_ir = float(mean_rank_ic / ic_std) if ic_std >= 1e-12 else 0.0
            else:
                ic_ir = 0.0
        else:
            mean_rank_ic = 0.0
            ic_ir = 0.0

        return {
            "cagr_pct": cagr_pct,
            "sharpe": sharpe,
            "max_drawdown_pct": max_drawdown_pct,
            "calmar": calmar,
            "mean_rank_ic": mean_rank_ic,
            "ic_ir": ic_ir,
            "annualized_turnover": annualized_turnover,
            "final_equity": float(equity),
            "latest_weights": {
                sym: float(latest_weights_vec[idx])
                for idx, sym in enumerate(ctx.symbols)
            },
            "required_lookback": int(required_lookback),
            "dag_cache_hits": int(ctx.cache_hits),
            "equity_curve": equity_curve,
        }
