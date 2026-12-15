"""EDFS Phase 4 薄适配层：对接 PrismQuant 现有 AST 安全扫描、因子体检与 DSR/参数高原门禁。

安全边界：
- L1/L2/L3 适配器仅接受不可变纯数据描述符 `SandboxEvaluatorSpec`（拒绝任意 Python 函数/闭包/对象）；
- 不可信评估器源码或白名单模块入口绝不在父进程导入或执行，必须经 `AppContainerTrialSession` 在 OS 隔离进程运行；
- 所有量化门禁判定（1.5x 摩擦、参数高原评分、高阶矩与 DSR 计算）统一在可信父进程执行。
"""

from __future__ import annotations

import ast
import math
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence

import numpy as np

from quant_system.paths import ROOT
from quant_system.research_os.edfs.breakers import CircuitBreakers, VerifiedDataset
from quant_system.research_os.edfs.ledger import AppendOnlyTrialLedger
from quant_system.research_os.edfs.models import (
    FunnelStage,
    HoldoutAirGapError,
    HypothesisTask,
    SandboxEvaluatorSpec,
    StageResult,
    _safe_type_name,
)
from quant_system.research_os.edfs.policy import DEFAULT_POLICY_PATH, EDFSPolicy, load_edfs_policy
from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio, score_parameter_plateau

if TYPE_CHECKING:
    from quant_system.research_os.edfs.scheduler import EDFSScheduler

_FORBIDDEN_CALLS = frozenset({"eval", "exec", "compile", "__import__", "open", "system", "popen"})
_FORBIDDEN_LOOKAHEAD_ATTRS = frozenset({"bfill", "backfill", "lookahead"})
_RESERVED_PARAM_PREFIXES = ("_l1_", "_l2_", "_l3_")


def _require_optional_spec(spec: Any, *, field_name: str) -> SandboxEvaluatorSpec | None:
    """零魔术方法校验：适配器仅允许 None 或原生 SandboxEvaluatorSpec，彻底拒绝任意 callable/对象。"""
    if spec is None:
        return None
    if type(spec) is not SandboxEvaluatorSpec:
        raise HoldoutAirGapError(
            f"{field_name} 仅允许传入 SandboxEvaluatorSpec 或 None，拒绝任意 Python 对象类型 {_safe_type_name(spec)}"
        )
    return spec


def _eval_static_numeric_const(expr: ast.AST) -> float | None:
    """严格静态常量折叠（仅允许纯数字字面量与基础算术）；任何动态变量/调用返回 None。"""
    if isinstance(expr, ast.Constant):
        if isinstance(expr.value, bool) or not isinstance(expr.value, (int, float)):
            return None
        val = float(expr.value)
        return val if math.isfinite(val) else None
    if isinstance(expr, ast.UnaryOp):
        inner = _eval_static_numeric_const(expr.operand)
        if inner is None:
            return None
        if isinstance(expr.op, ast.UAdd):
            return +inner
        if isinstance(expr.op, ast.USub):
            return -inner
        return None
    if isinstance(expr, ast.BinOp):
        left = _eval_static_numeric_const(expr.left)
        right = _eval_static_numeric_const(expr.right)
        if left is None or right is None:
            return None
        try:
            if isinstance(expr.op, ast.Add):
                res = left + right
            elif isinstance(expr.op, ast.Sub):
                res = left - right
            elif isinstance(expr.op, ast.Mult):
                res = left * right
            elif isinstance(expr.op, ast.Div):
                if right == 0.0:
                    return None
                res = left / right
            elif isinstance(expr.op, ast.FloorDiv):
                if right == 0.0:
                    return None
                res = left // right
            elif isinstance(expr.op, ast.Mod):
                if right == 0.0:
                    return None
                res = left % right
            elif isinstance(expr.op, ast.Pow):
                if abs(right) > 10.0 or (left == 0.0 and right < 0.0):
                    return None
                res = left ** right
            else:
                return None
        except Exception:  # noqa: BLE001
            return None
        return float(res) if isinstance(res, (int, float)) and math.isfinite(float(res)) else None
    return None


def _check_shift_call_pit_safe(call_node: ast.Call) -> tuple[bool, str]:
    """校验 shift(...) 位置参数、periods= 关键字与 **kwargs；无法静态证明为非负常量一律拒绝。"""
    for kw in call_node.keywords:
        if kw.arg is None:
            return False, "检测到 shift(**kwargs) 动态参数，无法证明无未来平移"

    periods_kws = [kw for kw in call_node.keywords if kw.arg == "periods"]
    if call_node.args and periods_kws:
        return False, "检测到 shift() 同时传入位置与 periods 关键字参数，拒绝歧义调用"

    periods_expr: ast.AST | None = None
    if call_node.args:
        periods_expr = call_node.args[0]
    elif periods_kws:
        periods_expr = periods_kws[0].value
    else:
        # 裸 df.shift() 默认 periods=1（严格滞后，安全）
        return True, ""

    val = _eval_static_numeric_const(periods_expr)
    if val is None:
        return False, "检测到 shift() 使用动态/非字面量 periods，无法静态证明非负"
    if val < 0.0:
        return False, f"检测到 shift({val}) 负数未来平移（未来函数）"
    return True, ""


def _moments_from_returns(returns: Sequence[float]) -> tuple[int, float, float] | None:
    """从真实收益序列计算 (n_obs, skewness, raw_kurtosis [正态=3.0])；样本不足返回 None。"""
    arr = np.asarray(
        [
            float(x)
            for x in returns
            if type(x) in (int, float) and math.isfinite(float(x))
        ],
        dtype=np.float64,
    )
    n = int(arr.size)
    if n < 4:
        return None
    mu = float(np.mean(arr))
    centered = arr - mu
    var = float(np.mean(centered ** 2))
    if var <= 1e-18:
        return None
    std = math.sqrt(var)
    skew = float(np.mean((centered / std) ** 3))
    kurt = float(np.mean((centered / std) ** 4))
    if not (math.isfinite(skew) and math.isfinite(kurt) and kurt >= 1.0):
        return None
    return n, skew, kurt


class PrismQuantL0Adapter:
    """L0 静态物理门禁（纯 CPU · 0 LLM Token）：保留前缀拦截 + 自由参数上限 + AST 防未来函数与危险调用扫描。"""

    __slots__ = ()

    def run(self, task: HypothesisTask, max_free_params: int) -> StageResult:
        if type(task.params) is not dict:
            raise HoldoutAirGapError("HypothesisTask.params 必须为原生 dict")
        # P0-1: 在最早阶段拒绝任何不可信 payload 注入保留评估前缀 _l1_* / _l2_* / _l3_*
        for k in dict.keys(task.params):
            if type(k) is not str:
                raise HoldoutAirGapError(f"HypothesisTask.params 键必须为原生 str，拒绝类型 {_safe_type_name(k)}")
            low_k = k.strip().lower()
            if any(low_k.startswith(pfx) for pfx in _RESERVED_PARAM_PREFIXES):
                return StageResult(
                    stage=FunnelStage.L0_STATIC,
                    passed=False,
                    kill_reason_code="FORBIDDEN_RESERVED_PARAMS",
                    detail=f"禁止在 task.params 中注入保留评估字段: {k!r}",
                )

        if len(task.params) > max_free_params:
            return StageResult(
                stage=FunnelStage.L0_STATIC,
                passed=False,
                kill_reason_code="TOO_MANY_FREE_PARAMS",
                detail=f"自由参数数量 {len(task.params)} 超过硬上限 {max_free_params}",
            )

        if type(task.strategy_code) is not str:
            raise HoldoutAirGapError("HypothesisTask.strategy_code 必须为原生 str")
        src = task.strategy_code.strip()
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
                # P0-2: 严查 shift(...) 位置参数、periods= 关键字、常量折叠负值与动态表达式
                if fn_name == "shift":
                    ok_shift, shift_msg = _check_shift_call_pit_safe(node)
                    if not ok_shift:
                        return StageResult(FunnelStage.L0_STATIC, False, "PIT_VIOLATION", detail=shift_msg)

        return StageResult(FunnelStage.L0_STATIC, True, detail="L0 静态与防未来函数门禁通过")


class PrismQuantL1Adapter:
    """L1 极速粗筛（纯 CPU · 0 LLM Token）：仅接受不可变 SandboxEvaluatorSpec，父进程独占门禁校验。"""

    __slots__ = ("_evaluator_spec",)

    def __init__(self, evaluator: SandboxEvaluatorSpec | None = None) -> None:
        spec = _require_optional_spec(evaluator, field_name="PrismQuantL1Adapter.evaluator")
        object.__setattr__(self, "_evaluator_spec", spec)

    def __setattr__(self, name: str, value: Any) -> None:
        raise HoldoutAirGapError(f"PrismQuantL1Adapter 不可变，禁止构造后篡改属性 {name!r}")

    def __delattr__(self, name: str) -> None:
        raise HoldoutAirGapError(f"PrismQuantL1Adapter 不可变，禁止删除属性 {name!r}")

    @property
    def evaluator_spec(self) -> SandboxEvaluatorSpec | None:
        return object.__getattribute__(self, "_evaluator_spec")

    def evaluate_raw_output(self, raw_metrics: Mapping[str, Any], min_trades: int) -> StageResult:
        """在可信父进程对沙箱返回的纯 JSON L1 指标执行 1.5x 摩擦与最小交易笔数硬门禁。"""
        if type(raw_metrics) is not dict:
            return StageResult(
                stage=FunnelStage.L1_FAST_SCREEN,
                passed=False,
                kill_reason_code="L1_INVALID_METRICS",
                detail="L1 评估器未返回有效 dict 指标",
            )
        clean_metrics: dict[str, float] = {}
        for k, v in dict.items(raw_metrics):
            if k == "metadata":
                continue
            if type(k) is str and type(v) in (int, float) and math.isfinite(float(v)):
                clean_metrics[k] = float(v)

        for req_k in ("trades", "net_bps_after_fee", "sharpe_raw"):
            val = raw_metrics.get(req_k)
            if val is None or type(val) not in (int, float) or not math.isfinite(float(val)):
                return StageResult(
                    stage=FunnelStage.L1_FAST_SCREEN,
                    passed=False,
                    kill_reason_code="L1_INVALID_METRICS",
                    metrics=clean_metrics,
                    detail=f"L1 评估器缺少有效数值字段: {req_k}",
                )

        trades = int(clean_metrics["trades"])
        net_bps = float(clean_metrics["net_bps_after_fee"])
        sharpe_raw = float(clean_metrics["sharpe_raw"])
        if trades < min_trades:
            return StageResult(FunnelStage.L1_FAST_SCREEN, False, "INSUFFICIENT_TRADES", metrics=clean_metrics)
        if net_bps <= 0.0 or sharpe_raw <= 0.0:
            return StageResult(FunnelStage.L1_FAST_SCREEN, False, "FEE_DRAG", metrics=clean_metrics)
        return StageResult(FunnelStage.L1_FAST_SCREEN, True, metrics=clean_metrics, detail="L1 1.5x 摩擦粗筛通过")

    def run(
        self,
        task: HypothesisTask,
        fee_multiplier: float,
        min_trades: int,
        *,
        dataset: VerifiedDataset | None = None,
    ) -> StageResult:
        if self.evaluator_spec is None:
            return StageResult(
                stage=FunnelStage.L1_FAST_SCREEN,
                passed=False,
                kill_reason_code="L1_EVALUATOR_MISSING",
                detail="未注入可信 L1 回测评估器，fail-closed 拒绝从 task.params 自证",
            )
        raise HoldoutAirGapError(
            "禁止在父进程直接调用 PrismQuantL1Adapter.run 执行评估器，必须通过 AppContainerTrialSession 隔离执行"
        )


class PrismQuantL2Adapter:
    """L2 参数高原稳健性评估：仅接受不可变 SandboxEvaluatorSpec，彻底移除默认好区间与 task.params 自证。"""

    __slots__ = ("_perturbation_spec", "_min_plateau_score")

    def __init__(
        self,
        perturbation_fn: SandboxEvaluatorSpec | None = None,
        min_plateau_score: float = 55.0,
    ) -> None:
        spec = _require_optional_spec(perturbation_fn, field_name="PrismQuantL2Adapter.perturbation_fn")
        if type(min_plateau_score) not in (int, float) or not math.isfinite(float(min_plateau_score)):
            raise HoldoutAirGapError("min_plateau_score 必须为有限数值")
        object.__setattr__(self, "_perturbation_spec", spec)
        object.__setattr__(self, "_min_plateau_score", float(min_plateau_score))

    def __setattr__(self, name: str, value: Any) -> None:
        raise HoldoutAirGapError(f"PrismQuantL2Adapter 不可变，禁止构造后篡改属性 {name!r}")

    def __delattr__(self, name: str) -> None:
        raise HoldoutAirGapError(f"PrismQuantL2Adapter 不可变，禁止删除属性 {name!r}")

    @property
    def perturbation_spec(self) -> SandboxEvaluatorSpec | None:
        return object.__getattribute__(self, "_perturbation_spec")

    def evaluate_raw_output(self, raw_vals: Any, *, max_token_budget: int = -1) -> StageResult:
        """在可信父进程对沙箱返回的纯 JSON 邻域夏普列表（或含 token_cost 的白名单 dict）计算参数高原评分。"""
        token_cost = 0
        sharpe_seq: Any = raw_vals
        if type(raw_vals) is dict:
            allowed_l2_keys = {"neighbor_sharpes", "token_cost"}
            unknown_keys = set(dict.keys(raw_vals)) - allowed_l2_keys
            if unknown_keys or "neighbor_sharpes" not in raw_vals:
                return StageResult(
                    stage=FunnelStage.L2_ROBUSTNESS,
                    passed=False,
                    kill_reason_code="L2_INVALID_PERTURBATION",
                    token_cost=0,
                    detail=f"L2 扰动评估器返回非法字典键（禁止伪造 passed/门禁结果）: {sorted(unknown_keys)}",
                )
            raw_tc = raw_vals.get("token_cost", 0)
            if type(raw_tc) is not int or raw_tc < 0:
                return StageResult(
                    stage=FunnelStage.L2_ROBUSTNESS,
                    passed=False,
                    kill_reason_code="L2_INVALID_PERTURBATION",
                    token_cost=0,
                    detail="L2 扰动评估器 token_cost 必须为非负原生 int",
                )
            token_cost = raw_tc
            sharpe_seq = raw_vals["neighbor_sharpes"]

        if max_token_budget >= 0 and token_cost > max_token_budget:
            return StageResult(
                stage=FunnelStage.L2_ROBUSTNESS,
                passed=False,
                kill_reason_code="TOKEN_BUDGET_EXCEEDED",
                token_cost=token_cost,
                detail=f"L2 评估器 Token 消耗 ({token_cost}) 超过阶段预算 ({max_token_budget})",
            )

        if type(sharpe_seq) is not list:
            return StageResult(
                stage=FunnelStage.L2_ROBUSTNESS,
                passed=False,
                kill_reason_code="L2_INVALID_PERTURBATION",
                token_cost=token_cost,
                detail="L2 扰动评估器未返回有效夏普序列",
            )
        sharpes = [float(x) for x in sharpe_seq if type(x) in (int, float) and math.isfinite(float(x))]
        if len(sharpes) < 3 or len(sharpes) != len(sharpe_seq):
            return StageResult(
                stage=FunnelStage.L2_ROBUSTNESS,
                passed=False,
                kill_reason_code="L2_INVALID_PERTURBATION",
                token_cost=token_cost,
                detail=f"L2 邻域扰动有效点数不足或含非法值 (valid={len(sharpes)})",
            )

        plateau = score_parameter_plateau(sharpes, center_index=len(sharpes) // 2)
        score = float(plateau.get("plateau_score", 0.0))
        min_score = object.__getattribute__(self, "_min_plateau_score")
        passed = score >= min_score and str(plateau.get("status")) != "FRAGILE_CLIFF"
        return StageResult(
            stage=FunnelStage.L2_ROBUSTNESS,
            passed=passed,
            kill_reason_code=None if passed else "PARAM_ISLAND",
            metrics={"plateau_score": score, "sharpe_raw": float(sharpes[len(sharpes) // 2])},
            token_cost=token_cost,
            detail=f"plateau_score={score:.1f} ({plateau.get('status')}; tokens={token_cost})",
        )

    def run(
        self,
        task: HypothesisTask,
        perturbation_pct: float,
        max_token_budget: int,
        *,
        dataset: VerifiedDataset | None = None,
    ) -> StageResult:
        if self.perturbation_spec is None:
            return StageResult(
                stage=FunnelStage.L2_ROBUSTNESS,
                passed=False,
                kill_reason_code="L2_PERTURBATION_FN_MISSING",
                token_cost=0,
                detail="未注入可信 L2 参数邻域扰动评估器，fail-closed 拒绝默认放行",
            )
        raise HoldoutAirGapError(
            "禁止在父进程直接调用 PrismQuantL2Adapter.run 执行评估器，必须通过 AppContainerTrialSession 隔离执行"
        )


class PrismQuantL3Adapter:
    """L3 重型红队酷刑：仅接受不可变 SandboxEvaluatorSpec，父进程独占真实高阶矩与全局 DSR 门禁。"""

    __slots__ = ("_evaluator_spec", "_min_dsr", "_market", "_periods_per_year")

    def __init__(
        self,
        evaluator: SandboxEvaluatorSpec | None = None,
        *,
        min_dsr: float = 0.90,
        market: str | None = None,
        periods_per_year: float | None = None,
    ) -> None:
        spec = _require_optional_spec(evaluator, field_name="PrismQuantL3Adapter.evaluator")
        if type(min_dsr) not in (int, float) or not math.isfinite(float(min_dsr)):
            raise HoldoutAirGapError("min_dsr 必须为有限数值")
        if market is not None and (type(market) is not str or not market.strip() or len(market) > 64):
            raise HoldoutAirGapError("market 必须为非空短原生 str 或 None")
        if periods_per_year is not None and (
            type(periods_per_year) not in (int, float)
            or not math.isfinite(float(periods_per_year))
            or float(periods_per_year) <= 0.0
        ):
            raise HoldoutAirGapError("periods_per_year 必须为正有限数值或 None")
        object.__setattr__(self, "_evaluator_spec", spec)
        object.__setattr__(self, "_min_dsr", float(min_dsr))
        object.__setattr__(self, "_market", market.strip() if market is not None else None)
        object.__setattr__(
            self,
            "_periods_per_year",
            float(periods_per_year) if periods_per_year is not None else None,
        )

    def __setattr__(self, name: str, value: Any) -> None:
        raise HoldoutAirGapError(f"PrismQuantL3Adapter 不可变，禁止构造后篡改属性 {name!r}")

    def __delattr__(self, name: str) -> None:
        raise HoldoutAirGapError(f"PrismQuantL3Adapter 不可变，禁止删除属性 {name!r}")

    @property
    def evaluator_spec(self) -> SandboxEvaluatorSpec | None:
        return object.__getattribute__(self, "_evaluator_spec")

    def evaluate_raw_output(
        self,
        raw_ev: Mapping[str, Any],
        *,
        cumulative_effective_n: float,
        slippage_multiplier: float,
        max_token_budget: int,
    ) -> StageResult:
        """在可信父进程对沙箱返回的纯 JSON L3 统计量计算全局 DSR 与全部红队硬门禁。"""
        if type(raw_ev) is not dict:
            return StageResult(
                stage=FunnelStage.L3_REDTEAM,
                passed=False,
                kill_reason_code="L3_MISSING_STATS",
                token_cost=0,
                detail="L3 评估结果非有效 dict",
            )
        ev = raw_ev
        raw_tc = ev.get("token_cost", 0)
        token_cost = max(0, int(raw_tc)) if type(raw_tc) is int else 0
        if max_token_budget >= 0 and token_cost > max_token_budget:
            return StageResult(
                stage=FunnelStage.L3_REDTEAM,
                passed=False,
                kill_reason_code="TOKEN_BUDGET_EXCEEDED",
                token_cost=token_cost,
                detail=f"L3 评估器 Token 消耗 ({token_cost}) 超过阶段预算 ({max_token_budget})",
            )

        # 1) 真实 2x 滑点后夏普（绝不从 task.params 读取）
        sr_val = ev.get("sharpe_after_2x_slip", ev.get("sharpe_raw"))
        if sr_val is None or type(sr_val) not in (int, float) or not math.isfinite(float(sr_val)):
            return StageResult(
                stage=FunnelStage.L3_REDTEAM,
                passed=False,
                kill_reason_code="L3_MISSING_STATS",
                token_cost=token_cost,
                detail="L3 评估结果缺少有效 2x 滑点夏普 sharpe_after_2x_slip / sharpe_raw",
            )
        raw_sr = float(sr_val)

        # 2) 真实观测数、偏度、原始峰度（支持从 returns 序列计算或显式提供，严禁回退正态缺省）
        n_obs_val = ev.get("n_obs")
        skew_val = ev.get("skewness")
        kurt_val = ev.get("kurtosis")
        raw_rets = ev.get("returns")
        if type(raw_rets) is list:
            mom = _moments_from_returns(raw_rets)
            if mom is not None:
                ret_n, ret_skew, ret_kurt = mom
                if n_obs_val is None:
                    n_obs_val = ret_n
                if skew_val is None:
                    skew_val = ret_skew
                if kurt_val is None:
                    kurt_val = ret_kurt

        if n_obs_val is None or type(n_obs_val) is not int:
            return StageResult(
                stage=FunnelStage.L3_REDTEAM,
                passed=False,
                kill_reason_code="L3_MISSING_OBS",
                metrics={"sharpe_raw": raw_sr},
                token_cost=token_cost,
                detail="L3 缺少真实观测样本数 n_obs，禁止缺省放行",
            )
        n_obs = int(n_obs_val)
        if n_obs < 2:
            return StageResult(
                stage=FunnelStage.L3_REDTEAM,
                passed=False,
                kill_reason_code="L3_INSUFFICIENT_OBS",
                metrics={"sharpe_raw": raw_sr},
                token_cost=token_cost,
                detail=f"L3 真实观测样本数不足 (n_obs={n_obs} < 2)",
            )

        if (
            skew_val is None
            or kurt_val is None
            or type(skew_val) not in (int, float)
            or type(kurt_val) not in (int, float)
            or not math.isfinite(float(skew_val))
            or not math.isfinite(float(kurt_val))
            or float(kurt_val) < 1.0
        ):
            return StageResult(
                stage=FunnelStage.L3_REDTEAM,
                passed=False,
                kill_reason_code="L3_MISSING_MOMENTS",
                metrics={"sharpe_raw": raw_sr},
                token_cost=token_cost,
                detail="L3 缺少真实收益偏度 skewness 或原始峰度 kurtosis (>=1.0)，禁止以正态缺省(0, 3)放行",
            )
        skewness = float(skew_val)
        kurtosis = float(kurt_val)

        # 3) 真实试验夏普离散度 trials_sharpe_std（严禁使用固定 0.45 冒充真实分布）
        std_val = ev.get("trials_sharpe_std")
        raw_t_srs = ev.get("trial_sharpes")
        if std_val is None and type(raw_t_srs) is list:
            t_srs = [float(x) for x in raw_t_srs if type(x) in (int, float) and math.isfinite(float(x))]
            if len(t_srs) >= 2:
                std_val = float(np.std(t_srs, ddof=1))
        if std_val is None or type(std_val) not in (int, float) or not math.isfinite(float(std_val)) or float(std_val) <= 0.0:
            return StageResult(
                stage=FunnelStage.L3_REDTEAM,
                passed=False,
                kill_reason_code="L3_MISSING_TRIAL_STD",
                metrics={"sharpe_raw": raw_sr},
                token_cost=token_cost,
                detail="L3 缺少真实 trials_sharpe_std（或 >=2 条 trial_sharpes 分布），禁止使用固定 0.45 放行",
            )
        trials_sr_std = float(std_val)

        # 4) 跨市场盲测标记必须来自受信任评估结果且显式为 True，缺失即失败
        blind_ok = ev.get("cross_market_passed") is True

        n_trials_eff = max(1, int(math.ceil(max(1.0, float(cumulative_effective_n)))))
        eff_market: str | None = object.__getattribute__(self, "_market")
        eff_ppy: float | None = object.__getattribute__(self, "_periods_per_year")
        if eff_market is None:
            raw_mkt = ev.get("market")
            if type(raw_mkt) is str and raw_mkt.strip() and len(raw_mkt) <= 64:
                eff_market = raw_mkt.strip()
        if eff_ppy is None:
            raw_ppy = ev.get("periods_per_year")
            if type(raw_ppy) in (int, float) and math.isfinite(float(raw_ppy)) and float(raw_ppy) > 0.0:
                eff_ppy = float(raw_ppy)
        dsr_out = compute_deflated_sharpe_ratio(
            raw_sr,
            n_obs=n_obs,
            n_trials=n_trials_eff,
            trials_sharpe_std=trials_sr_std,
            skewness=skewness,
            kurtosis=kurtosis,
            periods_per_year=eff_ppy,
            market=eff_market,
        )
        dsr_prob = float(dsr_out.get("dsr_prob", 0.0))
        min_dsr = object.__getattribute__(self, "_min_dsr")
        passed = bool(blind_ok and raw_sr > 0.0 and dsr_prob >= min_dsr)
        reason = None if passed else ("CROSS_MARKET_FAIL" if not blind_ok else "DSR_FAIL")
        return StageResult(
            stage=FunnelStage.L3_REDTEAM,
            passed=passed,
            kill_reason_code=reason,
            metrics={
                "sharpe_raw": raw_sr,
                "dsr_score": round(dsr_prob, 4),
                "effective_n_used": float(n_trials_eff),
                "n_obs": float(n_obs),
                "periods_per_year": float(dsr_out.get("periods_per_year", 252.0)),
                "skewness": round(skewness, 4),
                "kurtosis": round(kurtosis, 4),
                "trials_sharpe_std": round(trials_sr_std, 4),
            },
            token_cost=token_cost,
            detail=f"DSR={dsr_prob:.4f} (N_eff={n_trials_eff}, n_obs={n_obs}, ppy={dsr_out.get('periods_per_year')}, skew={skewness:.2f}, kurt={kurtosis:.2f}, slip={slippage_multiplier}x)",
        )

    def run(
        self,
        task: HypothesisTask,
        cumulative_effective_n: float,
        slippage_multiplier: float,
        max_token_budget: int,
        *,
        dataset: VerifiedDataset | None = None,
    ) -> StageResult:
        if self.evaluator_spec is None:
            return StageResult(
                stage=FunnelStage.L3_REDTEAM,
                passed=False,
                kill_reason_code="L3_EVALUATOR_MISSING",
                token_cost=0,
                detail="未注入可信 L3 红队评估器，fail-closed 拒绝从 task.params 自证",
            )
        raise HoldoutAirGapError(
            "禁止在父进程直接调用 PrismQuantL3Adapter.run 执行评估器，必须通过 AppContainerTrialSession 隔离执行"
        )


def _resolve_repo_path(rel_or_abs: str, root: Path) -> Path:
    p = Path(rel_or_abs)
    return p if p.is_absolute() else (root / p)


def create_default_edfs_scheduler(
    *,
    policy_path: Path | str | None = None,
    repo_root: Path | None = None,
    policy: EDFSPolicy | None = None,
    l1_evaluator: SandboxEvaluatorSpec | None = None,
    l2_perturbation_fn: SandboxEvaluatorSpec | None = None,
    l3_evaluator: SandboxEvaluatorSpec | None = None,
    data_evidence: VerifiedDataset | None = None,
) -> EDFSScheduler:
    """构建标准可运行 EDFS 状态机实例（未注入 SandboxEvaluatorSpec 或无实数据气隙证明时一律 fail-closed）。"""
    from quant_system.research_os.edfs.funnel import FalsificationFunnel
    from quant_system.research_os.edfs.scheduler import EDFSScheduler

    root = Path(repo_root) if repo_root is not None else ROOT
    root_policy_yaml = root / "configs" / "scheduler_policy.yaml"
    resolved_policy_path = (
        policy_path
        if policy_path is not None
        else (root_policy_yaml if root_policy_yaml.exists() else DEFAULT_POLICY_PATH)
    )
    pol = policy or load_edfs_policy(resolved_policy_path)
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
        l1_runner=PrismQuantL1Adapter(evaluator=l1_evaluator),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_perturbation_fn),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_evaluator),
        data_evidence=data_evidence,
    )
    return EDFSScheduler(policy=pol, ledger=ledger, breakers=breakers, funnel=funnel)
