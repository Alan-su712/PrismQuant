"""EDFS L0-L3 四级漏斗早停执行器（L0/L1 物理零 LLM，零 Pickle 严格沙箱，finally 铁血无偏记账）。"""

from __future__ import annotations

import math
import threading
from datetime import datetime, timezone
from typing import Any, Protocol

from quant_system.research_os.edfs.adapters import (
    PrismQuantL0Adapter,
    PrismQuantL1Adapter,
    PrismQuantL2Adapter,
    PrismQuantL3Adapter,
)
from quant_system.research_os.edfs.breakers import CircuitBreakers, VerifiedDataset
from quant_system.research_os.edfs.ledger import TrialLedgerStore, compute_effective_n_weight
from quant_system.research_os.edfs.models import (
    CircuitBreakerTrippedError,
    DuplicateTrialIdError,
    FunnelStage,
    HoldoutAirGapError,
    HypothesisTask,
    SandboxProtocolError,
    SandboxRuntimeError,
    StageResult,
    TrialRecord,
    TrialStatus,
    _safe_type_name,
    validate_hypothesis_task_strict,
)
from quant_system.research_os.edfs.policy import EDFSPolicy
from quant_system.research_os.edfs.sandbox import AppContainerTrialSession


class L0StaticGateRunner(Protocol):
    """纯 CPU，0 LLM Token：AST 零未来函数扫描与自由参数数量硬限制。"""

    def run(self, task: HypothesisTask, max_free_params: int) -> StageResult: ...


class L1FastScreenRunner(Protocol):
    """纯 CPU，0 LLM Token：本地快速回测，强制 1.5x 手续费与最小交易笔数校验。"""

    def run(self, task: HypothesisTask, fee_multiplier: float, min_trades: int) -> StageResult: ...


class L2RobustnessRunner(Protocol):
    """轻量模型（15% Token 配额）：参数邻域扰动 +/-20% 与经济学假设一致性核查。"""

    def run(self, task: HypothesisTask, perturbation_pct: float, max_token_budget: int) -> StageResult: ...


class L3RedTeamRunner(Protocol):
    """旗舰模型（85% Token 配额）：退市股 PIT 重算、2x 滑点、跨市场盲测与全局 DSR 门禁。"""

    def run(
        self,
        task: HypothesisTask,
        cumulative_effective_n: float,
        slippage_multiplier: float,
        max_token_budget: int,
    ) -> StageResult: ...


def _validate_funnel_runners(
    l0_runner: Any,
    l1_runner: Any,
    l2_runner: Any,
    l3_runner: Any,
) -> None:
    """零魔术方法精确类型校验：仅允许原生 PrismQuantL0/L1/L2/L3Adapter，彻底禁止绕过父进程门禁与 DSR 的任意 runner。"""
    if type(l0_runner) is not PrismQuantL0Adapter:
        raise HoldoutAirGapError(
            f"FalsificationFunnel.l0_runner 必须为原生 PrismQuantL0Adapter，拒绝类型 {_safe_type_name(l0_runner)}"
        )

    for expected_adapter, runner, name in (
        (PrismQuantL1Adapter, l1_runner, "l1_runner"),
        (PrismQuantL2Adapter, l2_runner, "l2_runner"),
        (PrismQuantL3Adapter, l3_runner, "l3_runner"),
    ):
        if type(runner) is not expected_adapter:
            raise HoldoutAirGapError(
                f"FalsificationFunnel.{name} 仅允许原生 {expected_adapter.__name__}（禁止绕过父进程门禁），"
                f"拒绝类型 {_safe_type_name(runner)}"
            )


def _runner_needs_sandbox(runner: Any) -> bool:
    tr = type(runner)
    if tr is PrismQuantL1Adapter:
        return runner.evaluator_spec is not None
    if tr is PrismQuantL2Adapter:
        return runner.perturbation_spec is not None
    if tr is PrismQuantL3Adapter:
        return runner.evaluator_spec is not None
    return False


class FalsificationFunnel:
    """四级不公平漏斗执行器：90% 假货在 0 Token 的 L0/L1 秒杀，85% 重算力倾泻于 L3 红队酷刑。"""

    def __init__(
        self,
        *,
        policy: EDFSPolicy,
        ledger: TrialLedgerStore,
        breakers: CircuitBreakers,
        l0_runner: L0StaticGateRunner,
        l1_runner: L1FastScreenRunner,
        l2_runner: L2RobustnessRunner,
        l3_runner: L3RedTeamRunner,
        data_evidence: VerifiedDataset | None = None,
    ) -> None:
        _validate_funnel_runners(l0_runner, l1_runner, l2_runner, l3_runner)
        self.policy = policy
        self.ledger = ledger
        self.breakers = breakers
        self.l0_runner = l0_runner
        self.l1_runner = l1_runner
        self.l2_runner = l2_runner
        self.l3_runner = l3_runner
        self.data_evidence = data_evidence

        # 父进程独占线程安全观测字段（彻底取代旧闭包回写机制）
        self._obs_lock = threading.Lock()
        self.stage_call_counts: dict[FunnelStage, int] = {
            FunnelStage.L0_STATIC: 0,
            FunnelStage.L1_FAST_SCREEN: 0,
            FunnelStage.L2_ROBUSTNESS: 0,
            FunnelStage.L3_REDTEAM: 0,
        }
        self.seen_l3_cumulative_n: list[float] = []
        self.last_stage_results: dict[FunnelStage, StageResult] = {}
        self.last_stage_metadata: dict[FunnelStage, dict[str, Any]] = {}

    def _record_stage_call(self, stage: FunnelStage) -> None:
        with self._obs_lock:
            self.stage_call_counts[stage] = self.stage_call_counts.get(stage, 0) + 1

    def _record_stage_outcome(self, stage: FunnelStage, res: StageResult, meta: dict[str, Any]) -> None:
        with self._obs_lock:
            self.last_stage_results[stage] = res
            if meta:
                self.last_stage_metadata[stage] = dict(meta)

    def execute(
        self,
        task: HypothesisTask,
        *,
        now_utc: datetime | None = None,
        data_evidence: VerifiedDataset | None = None,
    ) -> TrialRecord:
        # 0a) 零魔术方法前置校验（早于任何磁盘锁、预占、状态修改，防构造后属性篡改与恶意 task/params）
        _validate_funnel_runners(self.l0_runner, self.l1_runner, self.l2_runner, self.l3_runner)
        clean_params = validate_hypothesis_task_strict(task, allow_none_params=True)

        now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ts_iso = now.isoformat(timespec="seconds").replace("+00:00", "Z")
        today_str = now.strftime("%Y-%m-%d")
        eff_evidence = data_evidence if data_evidence is not None else self.data_evidence

        if not hasattr(self.ledger, "commit_and_release_reservation"):
            raise CircuitBreakerTrippedError("账本实现缺失原子提交与预占释放契约，fail-closed 拒绝执行")

        # 0b) 执行前气隙锁（始终强制实数据校验并绑定唯一 VerifiedDataset）+ 防重放 + 跨进程原子配额与权重 intent 预占 + 全谱系防换皮追认
        eff_hid, eff_depth, code_fp, bound_dataset = self.breakers.check_pre_execution_with_dataset(
            task,
            now_utc=now,
            data_evidence=eff_evidence,
            require_verified_data=True,
            reserve_quota=True,
        )
        if bound_dataset is None:
            try:
                self.ledger.release_reservation(task.trial_id)
            except Exception:  # noqa: BLE001
                pass
            raise HoldoutAirGapError("缺少绑定的 VerifiedDataset 句柄，fail-closed 拒绝进入执行漏斗")

        with self._obs_lock:
            self.last_stage_results.clear()
            self.last_stage_metadata.clear()

        # 一旦获取预占槽位，立刻进入受保护区域，绝不允许任何异常导致 .reservations.json 泄漏！
        max_stage = FunnelStage.L0_STATIC
        final_status = TrialStatus.ABORTED_ERROR
        kill_code = ""
        sharpe_raw: float | None = None
        dsr_score: float | None = None
        total_tokens = 0
        caught_exc: BaseException | None = None
        budget_tripped = False
        skip_commit_duplicate = False
        rethrow_exc: BaseException | None = None
        sandbox_session: AppContainerTrialSession | None = None

        fq = self.policy.funnel
        acc = self.policy.accounting
        max_daily_tokens = int(self.policy.breakers.max_daily_tokens)
        eff_task: HypothesisTask | None = None

        def _reserve_tokens(share_pct: float) -> tuple[int, int]:
            return self.ledger.reserve_stage_tokens(
                task.trial_id,
                today_str,
                share_pct=share_pct,
                max_daily_tokens=max_daily_tokens,
                spent_so_far=total_tokens,
            )

        def _check_post_stage_token_budget(stage_name: str, stage_spent: int, stage_cap: int) -> bool:
            """单阶段落账前即时硬校验：超阶段配额或超日硬上限立即熔断，禁止继续或晋级。"""
            nonlocal budget_tripped
            daily_committed = self.ledger.get_daily_token_cost(today_str)
            exceeds_stage = stage_spent > stage_cap and stage_spent > 0
            exceeds_daily = (daily_committed + total_tokens) > max_daily_tokens
            if exceeds_stage or exceeds_daily:
                budget_tripped = True
                self.breakers.trip(
                    f"{stage_name}_token_budget_exceeded("
                    f"stage_spent={stage_spent}, stage_cap={stage_cap}, "
                    f"daily_total={daily_committed + total_tokens}/{max_daily_tokens})"
                )
                return False
            return True

        def _cumulative_n_including_current() -> float:
            # P1-1 / Final-3: 纳入历史落账 + 历史旧账 + 其他活跃/硬中断未落账 trial intent 权重，并排除本 trial_id 严防双计
            try:
                hist_n = float(
                    self.ledger.get_cumulative_effective_n(
                        include_legacy_count=True,
                        exclude_trial_id=task.trial_id,
                    )
                )
            except TypeError:
                try:
                    hist_n = float(self.ledger.get_cumulative_effective_n(include_legacy_count=True))
                except TypeError:
                    hist_n = float(self.ledger.get_cumulative_effective_n())
            current_w = compute_effective_n_weight(
                max_stage_reached=FunnelStage.L3_REDTEAM,
                status=TrialStatus.CANDIDATE_PAPER,
                mutation_depth=eff_depth,
                weight_l0_killed=acc.weight_l0_killed,
                weight_l1_plus=acc.weight_l1_plus,
                adaptive_mutation_penalty=acc.adaptive_mutation_penalty,
            )
            return round(hist_n + float(current_w), 4)

        def _reverify_dataset(active_task: HypothesisTask) -> VerifiedDataset:
            rebound = self.breakers.check_holdout_air_gap(
                active_task,
                now_utc=now,
                data_evidence=bound_dataset,
                require_verified_data=True,
            )
            if rebound is None:
                raise HoldoutAirGapError("执行阶段复检未返回有效 VerifiedDataset 句柄")
            return rebound

        def _run_isolated_stage(
            stage: FunnelStage,
            runner: Any,
            active_task: HypothesisTask,
            live_ds: VerifiedDataset,
            *stage_args: Any,
        ) -> tuple[StageResult, dict[str, Any]]:
            nonlocal sandbox_session
            if not _runner_needs_sandbox(runner):
                # 无评估器 spec 的默认适配器在父进程直接 fail-closed，无需拉起子进程
                if type(runner) is PrismQuantL1Adapter:
                    return runner.run(active_task, float(stage_args[0]), int(stage_args[1])), {}
                if type(runner) is PrismQuantL2Adapter:
                    return runner.run(active_task, float(stage_args[0]), int(stage_args[1])), {}
                if type(runner) is PrismQuantL3Adapter:
                    return runner.run(active_task, float(stage_args[0]), float(stage_args[1]), int(stage_args[2])), {}
            if sandbox_session is None:
                sandbox_session = AppContainerTrialSession(live_ds)
            return sandbox_session.run_stage(stage, runner, active_task, *stage_args)

        try:
            if clean_params is None:
                raise TypeError("HypothesisTask.params 必须为 dict")
            eff_task = HypothesisTask(
                trial_id=task.trial_id,
                batch_id=task.batch_id,
                hypothesis_id=eff_hid,
                trigger_event=task.trigger_event,
                strategy_code=task.strategy_code,
                params=clean_params,
                data_end_date=task.data_end_date,
                parent_trial_id=task.parent_trial_id,
                mutation_depth=eff_depth,
                air_gap_mode=task.air_gap_mode,
                data_path=task.data_path,
                reference_now_date=task.reference_now_date,
                actual_data_max_date=task.actual_data_max_date,
            )

            # --- L0: 静态物理门禁（物理零 LLM，受信任父进程纯 AST 校验） ---
            self._record_stage_call(FunnelStage.L0_STATIC)
            r0 = self.l0_runner.run(eff_task, fq.l0_max_free_params)
            self._record_stage_outcome(FunnelStage.L0_STATIC, r0, {})
            l0_spent = max(0, int(r0.token_cost))
            total_tokens += l0_spent
            if l0_spent > 0 and not fq.l0_allow_llm:
                budget_tripped = True
                self.breakers.trip(f"l0_forbidden_token_spend(spent={l0_spent})")
                final_status = TrialStatus.KILLED_L0
                kill_code = "TOKEN_BUDGET_EXCEEDED"
            elif not r0.passed:
                final_status = TrialStatus.KILLED_L0
                kill_code = r0.kill_reason_code or "L0_STATIC_REJECT"
            else:
                # --- L1: 极速粗糙筛选（物理零 LLM；父进程复检并在 Windows AppContainer 隔离进程执行） ---
                live_ds = _reverify_dataset(eff_task)
                max_stage = FunnelStage.L1_FAST_SCREEN
                self._record_stage_call(FunnelStage.L1_FAST_SCREEN)
                r1, meta1 = _run_isolated_stage(
                    FunnelStage.L1_FAST_SCREEN,
                    self.l1_runner,
                    eff_task,
                    live_ds,
                    fq.l1_fee_multiplier,
                    fq.l1_min_trades,
                )
                self._record_stage_outcome(FunnelStage.L1_FAST_SCREEN, r1, meta1)
                l1_spent = max(0, int(r1.token_cost))
                total_tokens += l1_spent
                if "sharpe_raw" in r1.metrics:
                    sharpe_raw = float(r1.metrics["sharpe_raw"])
                if l1_spent > 0 and not fq.l1_allow_llm:
                    budget_tripped = True
                    self.breakers.trip(f"l1_forbidden_token_spend(spent={l1_spent})")
                    final_status = TrialStatus.KILLED_L1
                    kill_code = "TOKEN_BUDGET_EXCEEDED"
                elif not r1.passed:
                    final_status = TrialStatus.KILLED_L1
                    kill_code = r1.kill_reason_code or "L1_FAST_SCREEN_FAIL"
                else:
                    # --- L2: 参数稳健性与逻辑质询（15% Token 配额，父进程跨进程原子预留 + 气隙复检，在隔离进程内执行） ---
                    live_ds2 = _reverify_dataset(eff_task)
                    max_stage = FunnelStage.L2_ROBUSTNESS
                    rem_tok, l2_cap = _reserve_tokens(fq.l2_token_share_pct)
                    if fq.l2_allow_llm and rem_tok <= 0:
                        self.breakers.trip("daily_token_budget_exhausted_before_l2")
                        raise CircuitBreakerTrippedError(self.breakers.trip_reason)
                    self._record_stage_call(FunnelStage.L2_ROBUSTNESS)
                    r2, meta2 = _run_isolated_stage(
                        FunnelStage.L2_ROBUSTNESS,
                        self.l2_runner,
                        eff_task,
                        live_ds2,
                        fq.l2_param_perturbation_pct,
                        l2_cap,
                    )
                    self._record_stage_outcome(FunnelStage.L2_ROBUSTNESS, r2, meta2)
                    l2_spent = max(0, int(r2.token_cost))
                    total_tokens += l2_spent
                    if "sharpe_raw" in r2.metrics:
                        sharpe_raw = float(r2.metrics["sharpe_raw"])
                    if not _check_post_stage_token_budget("l2", l2_spent, l2_cap):
                        final_status = TrialStatus.KILLED_L2
                        kill_code = "TOKEN_BUDGET_EXCEEDED"
                    elif not r2.passed:
                        final_status = TrialStatus.KILLED_L2
                        kill_code = r2.kill_reason_code or "L2_ROBUSTNESS_FAIL"
                    else:
                        # --- L3: 重型红队酷刑（85% Token 配额 + 含当前试验/硬中断残留/旧账的全局有效 N + 父进程气隙复检，在隔离进程内执行） ---
                        live_ds3 = _reverify_dataset(eff_task)
                        max_stage = FunnelStage.L3_REDTEAM
                        rem_tok_l3, l3_cap = _reserve_tokens(fq.l3_token_share_pct)
                        if fq.l3_allow_llm and rem_tok_l3 <= 0:
                            self.breakers.trip("daily_token_budget_exhausted_before_l3")
                            raise CircuitBreakerTrippedError(self.breakers.trip_reason)
                        cum_n = _cumulative_n_including_current()
                        with self._obs_lock:
                            self.seen_l3_cumulative_n.append(cum_n)
                        self._record_stage_call(FunnelStage.L3_REDTEAM)
                        r3, meta3 = _run_isolated_stage(
                            FunnelStage.L3_REDTEAM,
                            self.l3_runner,
                            eff_task,
                            live_ds3,
                            cum_n,
                            fq.l3_slippage_multiplier,
                            l3_cap,
                        )
                        self._record_stage_outcome(FunnelStage.L3_REDTEAM, r3, meta3)
                        l3_spent = max(0, int(r3.token_cost))
                        total_tokens += l3_spent
                        if "sharpe_raw" in r3.metrics:
                            sharpe_raw = float(r3.metrics["sharpe_raw"])
                        if "dsr_score" in r3.metrics:
                            dsr_score = float(r3.metrics["dsr_score"])
                        if not _check_post_stage_token_budget("l3", l3_spent, l3_cap):
                            final_status = TrialStatus.KILLED_L3
                            kill_code = "TOKEN_BUDGET_EXCEEDED"
                        elif not r3.passed:
                            final_status = TrialStatus.KILLED_L3
                            kill_code = r3.kill_reason_code or "L3_REDTEAM_FAIL"
                        else:
                            if dsr_score is None or not math.isfinite(dsr_score):
                                raise HoldoutAirGapError(
                                    "L3 缺少父进程计算的合法 DSR 评分，严禁无 DSR 晋级 CANDIDATE_PAPER"
                                )
                            final_status = TrialStatus.CANDIDATE_PAPER
                            kill_code = ""

            if not budget_tripped:
                self.breakers.record_success()
            # 变异深度已达上限仍未通过 L3 -> 自动冻结家族防无限循环
            if (
                eff_depth >= self.policy.breakers.max_mutation_depth
                and final_status in {TrialStatus.KILLED_L1, TrialStatus.KILLED_L2, TrialStatus.KILLED_L3}
            ):
                self.breakers.freeze_family(eff_hid)
        except DuplicateTrialIdError as exc:
            skip_commit_duplicate = True
            rethrow_exc = exc
        except HoldoutAirGapError as exc:
            final_status = TrialStatus.ABORTED_ERROR
            kill_code = f"AIR_GAP:{str(exc)[:80]}"
            violation_tag = (
                "sandbox_protocol_violation"
                if isinstance(exc, SandboxProtocolError)
                else "holdout_air_gap_violation"
            )
            trip_reason = f"{violation_tag}({type(exc).__name__}): {str(exc)[:200]}"
            try:
                self.breakers.trip(trip_reason)
                self.breakers.record_error(trip_reason)
            except Exception:  # noqa: BLE001
                pass
            rethrow_exc = exc
        except CircuitBreakerTrippedError as exc:
            final_status = TrialStatus.ABORTED_ERROR
            kill_code = f"CIRCUIT_BREAKER:{str(exc)[:80]}"
            rethrow_exc = exc
        except Exception as exc:
            caught_exc = exc
            # 仅从经过严格 JSON Schema 校验的 SandboxRuntimeError 结算异常前已消耗 Token（零反射）
            partial_tok = exc.token_cost if type(exc) is SandboxRuntimeError else 0
            if partial_tok > 0:
                total_tokens += partial_tok
                daily_committed = self.ledger.get_daily_token_cost(today_str)
                if daily_committed + total_tokens > max_daily_tokens:
                    budget_tripped = True
                    self.breakers.trip(
                        f"error_partial_token_budget_exceeded(daily_total={daily_committed + total_tokens}/{max_daily_tokens})"
                    )
            final_status = TrialStatus.ABORTED_ERROR
            kill_code = f"RUNTIME_ERROR:{type(exc).__name__}"
        finally:
            if sandbox_session is not None:
                try:
                    sandbox_session.close()
                except Exception:  # noqa: BLE001
                    pass
            if skip_commit_duplicate:
                try:
                    self.ledger.release_reservation(task.trial_id)
                except Exception:  # noqa: BLE001
                    pass
                committed_ok = False
                record = None  # type: ignore[assignment]
            else:
                # 铁律：无论在哪一级结束或异常，只要进入漏斗都必须原子落账并释放并发预占！
                eff_w = compute_effective_n_weight(
                    max_stage_reached=max_stage,
                    status=final_status,
                    mutation_depth=eff_depth,
                    weight_l0_killed=acc.weight_l0_killed,
                    weight_l1_plus=acc.weight_l1_plus,
                    adaptive_mutation_penalty=acc.adaptive_mutation_penalty,
                )
                record = TrialRecord(
                    trial_id=task.trial_id,
                    batch_id=task.batch_id,
                    trigger_event=task.trigger_event.value,
                    hypothesis_id=eff_hid,
                    parent_trial_id=task.parent_trial_id or "",
                    mutation_depth=eff_depth,
                    max_stage_reached=max_stage.value,
                    status=final_status.value,
                    kill_reason_code=kill_code,
                    effective_n_weight=eff_w,
                    sharpe_raw=sharpe_raw,
                    dsr_score=dsr_score,
                    token_cost=total_tokens,
                    timestamp_utc=ts_iso,
                    code_fingerprint=code_fp,
                )
                committed_ok = bool(self.ledger.commit_and_release_reservation(record))

        if rethrow_exc is not None:
            raise rethrow_exc

        if not committed_ok:
            raise DuplicateTrialIdError(
                f"trial_id 重复提交未被账本插入（no-op 禁止当作成功返回）: {task.trial_id}"
            )

        if caught_exc is not None:
            # 连续异常计数满 3 次自动熔断锁死 TRIPPED
            self.breakers.record_error(str(caught_exc))
        return record
