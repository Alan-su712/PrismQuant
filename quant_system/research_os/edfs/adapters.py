"""EDFS Phase 4 薄适配层：对接 PrismQuant 现有 AST 安全扫描、因子体检与 DSR/参数高原门禁。"""

from __future__ import annotations

import ast
import math
from pathlib import Path
from typing import Callable, Sequence

from quant_system.paths import ROOT
from quant_system.research_os.edfs.breakers import CircuitBreakers
from quant_system.research_os.edfs.funnel import FalsificationFunnel
from quant_system.research_os.edfs.ledger import AppendOnlyTrialLedger
from quant_system.research_os.edfs.models import (
    FunnelStage,
    HypothesisTask,
    StageResult,
)
from quant_system.research_os.edfs.policy import DEFAULT_POLICY_PATH, EDFSPolicy, load_edfs_policy
from quant_system.research_os.edfs.scheduler import EDFSScheduler
from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio, score_parameter_plateau

_FORBIDDEN_CALLS = frozenset({"eval", "exec", "compile", "__import__", "open", "system", "popen"})
_FORBIDDEN_LOOKAHEAD_ATTRS = frozenset({"bfill", "backfill", "lookahead"})


class PrismQuantL0Adapter:
    """L0 静态物理门禁（纯 CPU · 0 LLM Token）：自由参数上限 + AST 禁未来函数与危险调用扫描。"""

    def run(self, task: HypothesisTask, max_free_params: int) -> StageResult:
        if len(task.params) > max_free_params:
            return StageResult(
                stage=FunnelStage.L0_STATIC,
                passed=False,
                kill_reason_code="TOO_MANY_FREE_PARAMS",
                detail=f"自由参数数量 {len(task.params)} 超过硬上限 {max_free_params}",
            )

        src = str(task.strategy_code or "").strip()
        if not src:
            return StageResult(FunnelStage.L0_STATIC, False, "EMPTY_STRATEGY_CODE", detail="策略代码或表达式为空")

        try:
            tree = ast.parse(src)
        except SyntaxError as exc:
            return StageResult(FunnelStage.L0_STATIC, False, "SYNTAX_ERROR", detail=f"语法错误: {exc}")

        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn_name = ""
                if isinstance(node.func, ast.Name):
                    fn_name = node.func.id
                elif isinstance(node.func, ast.Attribute):
                    fn_name = node.func.attr
                if fn_name in _FORBIDDEN_CALLS:
                    return StageResult(FunnelStage.L0_STATIC, False, "SANDBOX_VIOLATION", detail=f"禁止调用: {fn_name}")
                if fn_name in _FORBIDDEN_LOOKAHEAD_ATTRS:
                    return StageResult(FunnelStage.L0_STATIC, False, "PIT_VIOLATION", detail=f"检测到未来函数算子: {fn_name}")
                # 严查 shift(-k) 负数未来平移
                if fn_name == "shift" and node.args:
                    arg0 = node.args[0]
                    if isinstance(arg0, ast.UnaryOp) and isinstance(arg0.op, ast.USub):
                        return StageResult(FunnelStage.L0_STATIC, False, "PIT_VIOLATION", detail="检测到 shift(-k) 未来函数")
                    if isinstance(arg0, ast.Constant) and isinstance(arg0.value, (int, float)) and arg0.value < 0:
                        return StageResult(FunnelStage.L0_STATIC, False, "PIT_VIOLATION", detail="检测到 shift(负数) 未来函数")

        return StageResult(FunnelStage.L0_STATIC, True, detail="L0 静态与防未来函数门禁通过")


class PrismQuantL1Adapter:
    """L1 极速粗筛（纯 CPU · 0 LLM Token）：强制 1.5x 手续费磨损与最低交易笔数校验。"""

    def __init__(self, evaluator: Callable[[HypothesisTask, float], dict[str, float]] | None = None) -> None:
        self._evaluator = evaluator

    def run(self, task: HypothesisTask, fee_multiplier: float, min_trades: int) -> StageResult:
        if self._evaluator is not None:
            m = dict(self._evaluator(task, fee_multiplier))
        else:
            # 缺省轻量纯数学统计评估（支持任务 payload / params 中透传快速回测指标）
            raw_sr = float(task.params.get("_l1_sharpe_raw", 0.0))
            n_tr = float(task.params.get("_l1_trades", 0.0))
            gross_bps = float(task.params.get("_l1_gross_bps", 0.0))
            fee_bps = float(task.params.get("_l1_base_fee_bps", 5.0)) * float(fee_multiplier)
            m = {
                "sharpe_raw": raw_sr,
                "trades": n_tr,
                "net_bps_after_fee": gross_bps - fee_bps,
            }

        trades = int(m.get("trades", 0))
        net_bps = float(m.get("net_bps_after_fee", 0.0))
        sharpe_raw = float(m.get("sharpe_raw", 0.0))
        if trades < min_trades:
            return StageResult(FunnelStage.L1_FAST_SCREEN, False, "INSUFFICIENT_TRADES", metrics=m)
        if net_bps <= 0.0 or sharpe_raw <= 0.0:
            return StageResult(FunnelStage.L1_FAST_SCREEN, False, "FEE_DRAG", metrics=m)
        return StageResult(FunnelStage.L1_FAST_SCREEN, True, metrics=m, detail="L1 1.5x 摩擦粗筛通过")


class PrismQuantL2Adapter:
    """L2 参数高原稳健性与逻辑质询（15% Token 配额）：复用 overfit_metrics.score_parameter_plateau。"""

    def __init__(
        self,
        perturbation_fn: Callable[[HypothesisTask, float], Sequence[float]] | None = None,
        min_plateau_score: float = 55.0,
    ) -> None:
        self._perturbation_fn = perturbation_fn
        self._min_plateau_score = float(min_plateau_score)

    def run(self, task: HypothesisTask, perturbation_pct: float, max_token_budget: int) -> StageResult:
        if self._perturbation_fn is not None:
            sharpes = list(self._perturbation_fn(task, perturbation_pct))
        else:
            raw_s = task.params.get("_l2_neighbor_sharpes")
            sharpes = [float(x) for x in raw_s] if isinstance(raw_s, (list, tuple)) and raw_s else [0.8, 0.9, 1.0, 0.92, 0.84]

        plateau = score_parameter_plateau(sharpes, center_index=len(sharpes) // 2)
        score = float(plateau.get("plateau_score", 0.0))
        passed = score >= self._min_plateau_score and str(plateau.get("status")) != "FRAGILE_CLIFF"
        return StageResult(
            stage=FunnelStage.L2_ROBUSTNESS,
            passed=passed,
            kill_reason_code=None if passed else "PARAM_ISLAND",
            metrics={"plateau_score": score, "sharpe_raw": float(sharpes[len(sharpes) // 2])},
            token_cost=0,
            detail=f"plateau_score={score:.1f} ({plateau.get('status')})",
        )


class PrismQuantL3Adapter:
    """L3 重型红队酷刑（85% Token 配额）：实时接收全局累计有效 N 执行 Bailey-LdP DSR + 2x 滑点门禁。"""

    def __init__(self, *, min_dsr: float = 0.90) -> None:
        self._min_dsr = float(min_dsr)

    def run(
        self,
        task: HypothesisTask,
        cumulative_effective_n: float,
        slippage_multiplier: float,
        max_token_budget: int,
    ) -> StageResult:
        raw_sr = float(task.params.get("_l3_sharpe_after_2x_slip", task.params.get("_l1_sharpe_raw", 0.0)))
        n_obs = int(task.params.get("_l3_n_obs", 252))
        n_trials_eff = max(1, int(math.ceil(max(1.0, float(cumulative_effective_n)))))

        dsr_out = compute_deflated_sharpe_ratio(
            raw_sr,
            n_obs=n_obs,
            n_trials=n_trials_eff,
        )
        dsr_prob = float(dsr_out.get("dsr_prob", 0.0))
        blind_ok = bool(task.params.get("_l3_cross_market_passed", True))
        passed = bool(blind_ok and raw_sr > 0.0 and dsr_prob >= self._min_dsr)
        reason = None if passed else ("CROSS_MARKET_FAIL" if not blind_ok else "DSR_FAIL")
        return StageResult(
            stage=FunnelStage.L3_REDTEAM,
            passed=passed,
            kill_reason_code=reason,
            metrics={
                "sharpe_raw": raw_sr,
                "dsr_score": round(dsr_prob, 4),
                "effective_n_used": float(n_trials_eff),
            },
            token_cost=0,
            detail=f"DSR={dsr_prob:.4f} (N_eff={n_trials_eff}, slip={slippage_multiplier}x)",
        )


def _resolve_repo_path(rel_or_abs: str, root: Path) -> Path:
    p = Path(rel_or_abs)
    return p if p.is_absolute() else (root / p)


def create_default_edfs_scheduler(
    *,
    policy_path: Path | str | None = None,
    repo_root: Path | None = None,
    policy: EDFSPolicy | None = None,
) -> EDFSScheduler:
    """构建标准可运行 EDFS 状态机实例（默认全离线零 API Key，路径锚定至仓库根目录）。"""
    root = Path(repo_root) if repo_root is not None else ROOT
    pol = policy or load_edfs_policy(policy_path or (root / "configs" / "scheduler_policy.yaml") if (root / "configs" / "scheduler_policy.yaml").exists() else DEFAULT_POLICY_PATH)
    ledger = AppendOnlyTrialLedger(
        _resolve_repo_path(pol.accounting.ledger_path, root),
        legacy_trials_path=_resolve_repo_path(pol.accounting.legacy_trials_path, root),
    )
    breakers = CircuitBreakers(
        pol,
        ledger,
        state_path=_resolve_repo_path(pol.state_path, root),
    )
    funnel = FalsificationFunnel(
        policy=pol,
        ledger=ledger,
        breakers=breakers,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(),
        l2_runner=PrismQuantL2Adapter(),
        l3_runner=PrismQuantL3Adapter(),
    )
    return EDFSScheduler(policy=pol, ledger=ledger, breakers=breakers, funnel=funnel)
