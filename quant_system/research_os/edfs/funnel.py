"""EDFS L0-L3 四级漏斗早停执行器（L0/L1 物理零 LLM，finally 铁血无偏记账）。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Protocol

from quant_system.research_os.edfs.breakers import CircuitBreakers
from quant_system.research_os.edfs.ledger import TrialLedgerStore, compute_effective_n_weight
from quant_system.research_os.edfs.models import (
    CircuitBreakerTrippedError,
    FunnelStage,
    HypothesisTask,
    StageResult,
    TrialRecord,
    TrialStatus,
)
from quant_system.research_os.edfs.policy import EDFSPolicy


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
    ) -> None:
        self.policy = policy
        self.ledger = ledger
        self.breakers = breakers
        self.l0_runner = l0_runner
        self.l1_runner = l1_runner
        self.l2_runner = l2_runner
        self.l3_runner = l3_runner

    def execute(self, task: HypothesisTask, *, now_utc: datetime | None = None) -> TrialRecord:
        now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
        ts_iso = now.isoformat(timespec="seconds").replace("+00:00", "Z")

        # 0) 执行前气隙锁 + 熔断检查 + 语义指纹防换皮追认（违规直接抛 HoldoutAirGapError / CircuitBreakerTrippedError）
        eff_hid, eff_depth, code_fp = self.breakers.check_pre_execution(task, now_utc=now)
        eff_task = HypothesisTask(
            trial_id=task.trial_id,
            batch_id=task.batch_id,
            hypothesis_id=eff_hid,
            trigger_event=task.trigger_event,
            strategy_code=task.strategy_code,
            params=dict(task.params),
            data_end_date=task.data_end_date,
            parent_trial_id=task.parent_trial_id,
            mutation_depth=eff_depth,
            air_gap_mode=task.air_gap_mode,
            data_path=task.data_path,
            reference_now_date=task.reference_now_date,
        )

        max_stage = FunnelStage.L0_STATIC
        final_status = TrialStatus.ABORTED_ERROR
        kill_code = ""
        sharpe_raw: float | None = None
        dsr_score: float | None = None
        total_tokens = 0
        caught_exc: BaseException | None = None

        fq = self.policy.funnel
        acc = self.policy.accounting

        try:
            # --- L0: 静态物理门禁（物理零 LLM） ---
            r0 = self.l0_runner.run(eff_task, fq.l0_max_free_params)
            if not r0.passed:
                final_status = TrialStatus.KILLED_L0
                kill_code = r0.kill_reason_code or "L0_STATIC_REJECT"
            else:
                # --- L1: 极速粗糙筛选（物理零 LLM） ---
                max_stage = FunnelStage.L1_FAST_SCREEN
                r1 = self.l1_runner.run(eff_task, fq.l1_fee_multiplier, fq.l1_min_trades)
                if "sharpe_raw" in r1.metrics:
                    sharpe_raw = float(r1.metrics["sharpe_raw"])
                if not r1.passed:
                    final_status = TrialStatus.KILLED_L1
                    kill_code = r1.kill_reason_code or "L1_FAST_SCREEN_FAIL"
                else:
                    # --- L2: 参数稳健性与逻辑质询（15% Token 配额） ---
                    max_stage = FunnelStage.L2_ROBUSTNESS
                    rem_tok = self.breakers.remaining_token_budget(now_utc=now)
                    l2_cap = int(rem_tok * (fq.l2_token_share_pct / 100.0))
                    if fq.l2_allow_llm and rem_tok <= 0:
                        self.breakers.trip("daily_token_budget_exhausted_before_l2")
                        raise CircuitBreakerTrippedError(self.breakers.trip_reason)
                    r2 = self.l2_runner.run(eff_task, fq.l2_param_perturbation_pct, l2_cap)
                    total_tokens += max(0, int(r2.token_cost))
                    if "sharpe_raw" in r2.metrics:
                        sharpe_raw = float(r2.metrics["sharpe_raw"])
                    if not r2.passed:
                        final_status = TrialStatus.KILLED_L2
                        kill_code = r2.kill_reason_code or "L2_ROBUSTNESS_FAIL"
                    else:
                        # --- L3: 重型红队酷刑（85% Token 配额 + 实时全局累计有效 N） ---
                        max_stage = FunnelStage.L3_REDTEAM
                        rem_tok_l3 = max(0, self.breakers.remaining_token_budget(now_utc=now) - total_tokens)
                        l3_cap = int(rem_tok_l3 * (fq.l3_token_share_pct / 100.0)) if rem_tok_l3 > 0 else 0
                        if fq.l3_allow_llm and rem_tok_l3 <= 0:
                            self.breakers.trip("daily_token_budget_exhausted_before_l3")
                            raise CircuitBreakerTrippedError(self.breakers.trip_reason)
                        cum_n = self.ledger.get_cumulative_effective_n()
                        r3 = self.l3_runner.run(
                            eff_task,
                            cum_n,
                            fq.l3_slippage_multiplier,
                            l3_cap,
                        )
                        total_tokens += max(0, int(r3.token_cost))
                        if "sharpe_raw" in r3.metrics:
                            sharpe_raw = float(r3.metrics["sharpe_raw"])
                        if "dsr_score" in r3.metrics:
                            dsr_score = float(r3.metrics["dsr_score"])
                        if not r3.passed:
                            final_status = TrialStatus.KILLED_L3
                            kill_code = r3.kill_reason_code or "L3_REDTEAM_FAIL"
                        else:
                            final_status = TrialStatus.CANDIDATE_PAPER
                            kill_code = ""

            self.breakers.record_success()
            # 变异深度已达上限仍未通过 L3 -> 自动冻结家族防无限循环
            if (
                eff_depth >= self.policy.breakers.max_mutation_depth
                and final_status in {TrialStatus.KILLED_L1, TrialStatus.KILLED_L2, TrialStatus.KILLED_L3}
            ):
                self.breakers.freeze_family(eff_hid)
        except CircuitBreakerTrippedError:
            raise
        except Exception as exc:
            caught_exc = exc
            final_status = TrialStatus.ABORTED_ERROR
            kill_code = f"RUNTIME_ERROR:{type(exc).__name__}"
        finally:
            # 铁律：无论在哪一级结束或异常，只要进入漏斗都必须强制 Append-Only 落账！
            eff_w = compute_effective_n_weight(
                max_stage_reached=max_stage,
                status=final_status,
                mutation_depth=eff_depth,
                weight_l0_killed=acc.weight_l0_killed,
                weight_l1_plus=acc.weight_l1_plus,
                adaptive_mutation_penalty=acc.adaptive_mutation_penalty,
            )
            record = TrialRecord(
                trial_id=eff_task.trial_id,
                batch_id=eff_task.batch_id,
                trigger_event=eff_task.trigger_event.value,
                hypothesis_id=eff_hid,
                parent_trial_id=eff_task.parent_trial_id or "",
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
            self.ledger.append(record)

        if caught_exc is not None:
            # 连续异常计数满 3 次自动熔断锁死 TRIPPED
            self.breakers.record_error(str(caught_exc))
        return record
