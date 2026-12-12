"""EDFS Phase 3 验收测试：四级漏斗早停、零 LLM 物理隔离、全局累计 N 传递、异常记账与状态机休眠。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from quant_system.research_os.edfs.breakers import CircuitBreakers
from quant_system.research_os.edfs.funnel import FalsificationFunnel
from quant_system.research_os.edfs.ledger import AppendOnlyTrialLedger
from quant_system.research_os.edfs.models import (
    AirGapMode,
    FunnelStage,
    HoldoutAirGapError,
    HypothesisTask,
    SchedulerState,
    StageResult,
    TrialRecord,
    TrialStatus,
    TriggerEvent,
    TriggerEventType,
)
from quant_system.research_os.edfs.policy import DEFAULT_POLICY_PATH, load_edfs_policy
from quant_system.research_os.edfs.scheduler import EDFSScheduler


class _MockL0:
    def __init__(self, passed: bool = True, reason: str = "PIT_VIOLATION") -> None:
        self.passed = passed
        self.reason = reason
        self.calls = 0

    def run(self, task: HypothesisTask, max_free_params: int) -> StageResult:
        self.calls += 1
        return StageResult(FunnelStage.L0_STATIC, self.passed, None if self.passed else self.reason)


class _MockL1:
    def __init__(self, passed: bool = True, reason: str = "FEE_DRAG", boom: bool = False) -> None:
        self.passed = passed
        self.reason = reason
        self.boom = boom
        self.calls = 0

    def run(self, task: HypothesisTask, fee_multiplier: float, min_trades: int) -> StageResult:
        self.calls += 1
        if self.boom:
            raise RuntimeError("simulated duckDB crash")
        return StageResult(
            FunnelStage.L1_FAST_SCREEN,
            self.passed,
            None if self.passed else self.reason,
            metrics={"sharpe_raw": 1.25 if self.passed else -0.30},
        )


class _MockL2:
    def __init__(self, passed: bool = True, token_cost: int = 1200) -> None:
        self.passed = passed
        self.token_cost = token_cost
        self.calls = 0

    def run(self, task: HypothesisTask, perturbation_pct: float, max_token_budget: int) -> StageResult:
        self.calls += 1
        return StageResult(
            FunnelStage.L2_ROBUSTNESS,
            self.passed,
            None if self.passed else "PARAM_ISLAND",
            token_cost=self.token_cost,
        )


class _MockL3:
    def __init__(self, passed: bool = True, token_cost: int = 6800) -> None:
        self.passed = passed
        self.token_cost = token_cost
        self.calls = 0
        self.seen_cumulative_n: list[float] = []

    def run(
        self,
        task: HypothesisTask,
        cumulative_effective_n: float,
        slippage_multiplier: float,
        max_token_budget: int,
    ) -> StageResult:
        self.calls += 1
        self.seen_cumulative_n.append(cumulative_effective_n)
        return StageResult(
            FunnelStage.L3_REDTEAM,
            self.passed,
            None if self.passed else "DSR_FAIL",
            metrics={"sharpe_raw": 1.42, "dsr_score": 0.96 if self.passed else 0.42},
            token_cost=self.token_cost,
        )


def _make_task(trial_id: str, *, hid: str = "H_test", depth: int = 0, end_date: str = "2024-11-30") -> HypothesisTask:
    return HypothesisTask(
        trial_id=trial_id,
        batch_id="batch_edfs",
        hypothesis_id=hid,
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code=f"def alpha_{trial_id}(x):\n    return x\n",
        params={"w": 5},
        data_end_date=end_date,
        mutation_depth=depth,
        air_gap_mode=AirGapMode.ARCHIVE,
    )


def _build_stack(tmp_path: Path, l0=None, l1=None, l2=None, l3=None):
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    ledger = AppendOnlyTrialLedger(tmp_path / "edfs_trials.csv")
    breakers = CircuitBreakers(policy, ledger, state_path=tmp_path / "edfs_state.json")
    m0 = l0 or _MockL0()
    m1 = l1 or _MockL1()
    m2 = l2 or _MockL2()
    m3 = l3 or _MockL3()
    funnel = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=breakers,
        l0_runner=m0,
        l1_runner=m1,
        l2_runner=m2,
        l3_runner=m3,
    )
    sched = EDFSScheduler(policy=policy, ledger=ledger, breakers=breakers, funnel=funnel)
    return sched, ledger, breakers, (m0, m1, m2, m3)


def test_scheduler_stays_sleeping_without_events(tmp_path: Path) -> None:
    sched, ledger, _, (m0, m1, m2, m3) = _build_stack(tmp_path)
    for _ in range(10):
        res = sched.tick()
        assert res["action"] == "idle_sleeping"
        assert sched.state == SchedulerState.SLEEPING
    assert m0.calls == m1.calls == m2.calls == m3.calls == 0
    assert ledger.get_cumulative_effective_n() == 0.0
    assert ledger.get_daily_token_cost("2026-12-12") == 0


def test_l0_failure_short_circuits_with_zero_llm_calls(tmp_path: Path) -> None:
    sched, ledger, _, (m0, m1, m2, m3) = _build_stack(tmp_path, l0=_MockL0(passed=False, reason="PIT_VIOLATION"))
    t0 = datetime(2026, 12, 12, 6, 0, tzinfo=timezone.utc)
    sched.enqueue_event(
        TriggerEvent("ev_l0", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [_make_task("t_l0")]})
    )
    res = sched.tick(now_utc=t0)
    assert res["ok"] is True
    assert len(res["records"]) == 1
    rec = res["records"][0]
    assert rec.status == TrialStatus.KILLED_L0.value
    assert rec.effective_n_weight == 0.0
    assert m0.calls == 1 and m1.calls == 0 and m2.calls == 0 and m3.calls == 0
    assert ledger.get_cumulative_effective_n() == 0.0


def test_l1_failure_short_circuits_with_zero_llm_calls(tmp_path: Path) -> None:
    sched, ledger, _, (m0, m1, m2, m3) = _build_stack(tmp_path, l1=_MockL1(passed=False, reason="FEE_DRAG"))
    t0 = datetime(2026, 12, 12, 6, 0, tzinfo=timezone.utc)
    sched.enqueue_event(
        TriggerEvent("ev_l1", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [_make_task("t_l1")]})
    )
    res = sched.tick(now_utc=t0)
    rec = res["records"][0]
    assert rec.status == TrialStatus.KILLED_L1.value
    assert rec.effective_n_weight == 1.0
    assert m0.calls == 1 and m1.calls == 1 and m2.calls == 0 and m3.calls == 0
    assert ledger.get_cumulative_effective_n() == 1.0


def test_l3_receives_cumulative_effective_n_from_ledger(tmp_path: Path) -> None:
    sched, ledger, _, (_, _, m2, m3) = _build_stack(tmp_path)
    # 预先写入 10 条历史 KILLED_L1（其中 8 条 depth=0 权重 1.0，2 条 depth=1 权重 1.5 -> 历史总权重 = 11.0）
    for i in range(10):
        d = 1 if i >= 8 else 0
        w = 1.5 if d >= 1 else 1.0
        ledger.append(
            TrialRecord(
                trial_id=f"hist_{i}",
                batch_id="b0",
                trigger_event="DATA_INGESTED",
                hypothesis_id=f"H_old_{i}",
                parent_trial_id="",
                mutation_depth=d,
                max_stage_reached="L1",
                status=TrialStatus.KILLED_L1.value,
                kill_reason_code="FEE_DRAG",
                effective_n_weight=w,
                sharpe_raw=0.1,
                dsr_score=None,
                token_cost=0,
                timestamp_utc="2026-12-10T00:00:00Z",
            )
        )
    assert ledger.get_cumulative_effective_n() == 11.0

    t0 = datetime(2026, 12, 12, 6, 0, tzinfo=timezone.utc)
    sched.enqueue_event(
        TriggerEvent("ev_l3", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [_make_task("t_win", hid="H_new")]})
    )
    res = sched.tick(now_utc=t0)
    assert res["ok"] is True
    assert m2.calls == 1 and m3.calls == 1
    assert m3.seen_cumulative_n == [11.0]
    assert res["records"][0].status == TrialStatus.CANDIDATE_PAPER.value
    assert ledger.get_cumulative_effective_n() == 12.0


def test_exception_still_logs_trial_and_trips_after_3_errors(tmp_path: Path) -> None:
    sched, ledger, breakers, _ = _build_stack(tmp_path, l1=_MockL1(boom=True))
    t0 = datetime(2026, 12, 12, 6, 0, tzinfo=timezone.utc)
    for i in range(3):
        sched.enqueue_event(
            TriggerEvent(f"ev_err_{i}", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [_make_task(f"t_err_{i}", hid=f"H_e_{i}")]})
        )
        out = sched.tick(now_utc=t0)
        if i < 2:
            assert out["ok"] is True
            assert out["records"][0].status == TrialStatus.ABORTED_ERROR.value
        else:
            assert out["ok"] is False
            assert out["action"] == "tripped"
            assert sched.state == SchedulerState.TRIPPED
    # 3 次异常全部强制落账（零漏记）
    assert len(ledger.read_all()) == 3
    assert breakers.is_tripped is True


def test_air_gap_error_blocks_funnel_before_l0(tmp_path: Path) -> None:
    sched, ledger, _, (m0, m1, m2, m3) = _build_stack(tmp_path)
    t0 = datetime(2026, 12, 12, 6, 0, tzinfo=timezone.utc)
    sched.enqueue_event(
        TriggerEvent("ev_bad_dt", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [_make_task("t_2025", end_date="2025-02-01")]})
    )
    with pytest.raises(HoldoutAirGapError):
        sched.tick(now_utc=t0)
    assert m0.calls == m1.calls == m2.calls == m3.calls == 0
    assert len(ledger.read_all()) == 0


def test_real_adapters_l0_pit_and_l3_dsr_integration(tmp_path: Path) -> None:
    from quant_system.research_os.edfs.adapters import create_default_edfs_scheduler

    sched = create_default_edfs_scheduler(policy_path=DEFAULT_POLICY_PATH, repo_root=tmp_path)
    t0 = datetime(2026, 12, 12, 7, 0, tzinfo=timezone.utc)

    # 1) 真实 L0 适配器拦截 shift(-1) 未来函数 -> KILLED_L0 且权重 0.0
    bad_pit_task = HypothesisTask(
        trial_id="real_l0_pit",
        batch_id="b_real",
        hypothesis_id="H_pit",
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code="def sig(df):\n    return df['close'].shift(-1)\n",
        params={"w": 5},
        data_end_date="2024-12-01",
    )
    sched.enqueue_event(TriggerEvent("ev_pit", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [bad_pit_task]}))
    out_pit = sched.tick(now_utc=t0)
    assert out_pit["ok"] is True
    assert out_pit["records"][0].status == TrialStatus.KILLED_L0.value
    assert out_pit["records"][0].kill_reason_code == "PIT_VIOLATION"
    assert out_pit["records"][0].effective_n_weight == 0.0

    # 2) 真实 L0 -> L1 -> L2 -> L3 全通高夏普稳健策略 -> CANDIDATE_PAPER
    good_task = HypothesisTask(
        trial_id="real_pass",
        batch_id="b_real",
        hypothesis_id="H_solid",
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code="def sig(x):\n    return x * 0.5\n",
        params={
            "_l1_sharpe_raw": 2.4,
            "_l1_trades": 65,
            "_l1_gross_bps": 28.0,
            "_l2_neighbor_sharpes": [2.1, 2.25, 2.4, 2.3, 2.15],
        },
        data_end_date="2024-12-01",
    )
    sched.enqueue_event(TriggerEvent("ev_good", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [good_task]}))
    out_good = sched.tick(now_utc=t0)
    assert out_good["ok"] is True
    rec_g = out_good["records"][0]
    assert rec_g.status == TrialStatus.CANDIDATE_PAPER.value
    assert rec_g.dsr_score is not None and rec_g.dsr_score >= 0.90
    assert rec_g.effective_n_weight == 1.0


def test_cli_scheduler_status_and_tick_dry_run_and_existing_evidence(capsys) -> None:
    from quant_system.__main__ import main

    rc_st = main(["scheduler", "status", "--json"])
    assert rc_st == 0
    out_st = capsys.readouterr().out
    assert '"state": "SLEEPING"' in out_st or '"state": "TRIPPED"' in out_st

    rc_tk = main(["scheduler", "tick", "--dry-run", "--json"])
    assert rc_tk == 0
    out_tk = capsys.readouterr().out
    assert '"idle_sleeping"' in out_tk or '"dry_run_triaged"' in out_tk

    # 确认现有 pquant evidence 命令零破坏
    rc_ev = main(["evidence", "--json"])
    assert rc_ev == 0
    out_ev = capsys.readouterr().out
    assert '"hypotheses_total": 35' in out_ev

