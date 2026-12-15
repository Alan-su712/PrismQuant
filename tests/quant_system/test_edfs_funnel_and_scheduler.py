"""EDFS Phase 3 验收测试：四级漏斗早停、零 LLM 物理隔离、全局累计 N 传递、异常记账与状态机休眠。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from quant_system.research_os.edfs.adapters import (
    PrismQuantL0Adapter,
    PrismQuantL1Adapter,
    PrismQuantL2Adapter,
    PrismQuantL3Adapter,
)
from quant_system.research_os.edfs.breakers import (
    CircuitBreakers,
    verify_data_path_for_air_gap,
    verify_panel_for_air_gap,
)
from quant_system.research_os.edfs.funnel import FalsificationFunnel
from quant_system.research_os.edfs.ledger import AppendOnlyTrialLedger
from quant_system.research_os.edfs.models import (
    AirGapMode,
    FunnelStage,
    HoldoutAirGapError,
    HypothesisTask,
    SandboxEvaluatorSpec,
    SchedulerState,
    TrialRecord,
    TrialStatus,
    TriggerEvent,
    TriggerEventType,
)
from quant_system.research_os.edfs.policy import DEFAULT_POLICY_PATH, load_edfs_policy
from quant_system.research_os.edfs.scheduler import EDFSScheduler

_L1_EVAL_SRC = """
def evaluate(task, fee_multiplier, *, config):
    if config.get("boom"):
        raise RuntimeError("simulated duckDB crash")
    passed = bool(config.get("passed", True))
    if passed:
        return {"sharpe_raw": 1.25, "trades": 50, "net_bps_after_fee": 15.0}
    return {"sharpe_raw": -0.30, "trades": 50, "net_bps_after_fee": -12.0}
"""

_L2_EVAL_SRC = """
def evaluate(task, perturbation_pct, *, config):
    passed = bool(config.get("passed", True))
    token_cost = int(config.get("token_cost", 1200))
    sharpes = [1.9, 2.0, 2.1, 2.05, 1.95] if passed else [-1.0, -0.5, 2.0, -0.5, -1.0]
    return {"neighbor_sharpes": sharpes, "token_cost": token_cost}
"""

_L3_EVAL_SRC = """
def evaluate(task, slippage_multiplier, max_token_budget, *, config):
    passed = bool(config.get("passed", True))
    token_cost = int(config.get("token_cost", 6800))
    return {
        "sharpe_after_2x_slip": 2.6 if passed else 0.4,
        "n_obs": 252,
        "skewness": 0.0,
        "kurtosis": 3.0,
        "trials_sharpe_std": 0.40,
        "cross_market_passed": True,
        "token_cost": token_cost,
    }
"""


def _make_l1_runner(*, passed: bool = True, boom: bool = False) -> PrismQuantL1Adapter:
    return PrismQuantL1Adapter(
        evaluator=SandboxEvaluatorSpec.from_source(
            _L1_EVAL_SRC,
            config={"passed": passed, "boom": boom},
        )
    )


def _make_l2_runner(*, passed: bool = True, token_cost: int = 1200) -> PrismQuantL2Adapter:
    return PrismQuantL2Adapter(
        perturbation_fn=SandboxEvaluatorSpec.from_source(
            _L2_EVAL_SRC,
            config={"passed": passed, "token_cost": token_cost},
        )
    )


def _make_l3_runner(*, passed: bool = True, token_cost: int = 6800) -> PrismQuantL3Adapter:
    return PrismQuantL3Adapter(
        evaluator=SandboxEvaluatorSpec.from_source(
            _L3_EVAL_SRC,
            config={"passed": passed, "token_cost": token_cost},
        ),
        min_dsr=0.90,
    )


def _make_task(
    trial_id: str,
    *,
    hid: str = "H_test",
    depth: int = 0,
    end_date: str = "2024-11-30",
    strategy_code: str | None = None,
) -> HypothesisTask:
    code = strategy_code if strategy_code is not None else f"def alpha_{trial_id}(x):\n    return x\n"
    return HypothesisTask(
        trial_id=trial_id,
        batch_id="batch_edfs",
        hypothesis_id=hid,
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code=code,
        params={"w": 5},
        data_end_date=end_date,
        mutation_depth=depth,
        air_gap_mode=AirGapMode.ARCHIVE,
    )


def _build_stack(tmp_path: Path, l1=None, l2=None, l3=None):
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    ledger = AppendOnlyTrialLedger(tmp_path / "edfs_trials.csv")
    breakers = CircuitBreakers(policy, ledger, state_path=tmp_path / "edfs_state.json")
    valid_evidence = verify_panel_for_air_gap({"SYNTH": [{"t": 1732924800, "c": 100.0}]})
    r0 = PrismQuantL0Adapter()
    r1 = l1 or _make_l1_runner()
    r2 = l2 or _make_l2_runner()
    r3 = l3 or _make_l3_runner()
    funnel = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=breakers,
        l0_runner=r0,
        l1_runner=r1,
        l2_runner=r2,
        l3_runner=r3,
        data_evidence=valid_evidence,
    )
    sched = EDFSScheduler(policy=policy, ledger=ledger, breakers=breakers, funnel=funnel)
    return sched, ledger, breakers, funnel


def test_scheduler_stays_sleeping_without_events(tmp_path: Path) -> None:
    sched, ledger, _, funnel = _build_stack(tmp_path)
    for _ in range(10):
        res = sched.tick()
        assert res["action"] == "idle_sleeping"
        assert sched.state == SchedulerState.SLEEPING
    assert funnel.stage_call_counts[FunnelStage.L0_STATIC] == 0
    assert funnel.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 0
    assert funnel.stage_call_counts[FunnelStage.L2_ROBUSTNESS] == 0
    assert funnel.stage_call_counts[FunnelStage.L3_REDTEAM] == 0
    assert ledger.get_cumulative_effective_n() == 0.0
    assert ledger.get_daily_token_cost("2026-12-12") == 0


def test_l0_failure_short_circuits_with_zero_llm_calls(tmp_path: Path) -> None:
    sched, ledger, _, funnel = _build_stack(tmp_path)
    t0 = datetime(2026, 12, 12, 6, 0, tzinfo=timezone.utc)
    bad_pit = _make_task("t_l0", strategy_code="def sig(df):\n    return df['close'].shift(-1)\n")
    sched.enqueue_event(
        TriggerEvent("ev_l0", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [bad_pit]})
    )
    res = sched.tick(now_utc=t0)
    assert res["ok"] is True
    assert len(res["records"]) == 1
    rec = res["records"][0]
    assert rec.status == TrialStatus.KILLED_L0.value
    assert rec.kill_reason_code == "PIT_VIOLATION"
    assert rec.effective_n_weight == 0.0
    assert funnel.stage_call_counts[FunnelStage.L0_STATIC] == 1
    assert funnel.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 0
    assert funnel.stage_call_counts[FunnelStage.L2_ROBUSTNESS] == 0
    assert funnel.stage_call_counts[FunnelStage.L3_REDTEAM] == 0
    assert ledger.get_cumulative_effective_n() == 0.0


def test_l1_failure_short_circuits_with_zero_llm_calls(tmp_path: Path) -> None:
    sched, ledger, _, funnel = _build_stack(tmp_path, l1=_make_l1_runner(passed=False))
    t0 = datetime(2026, 12, 12, 6, 0, tzinfo=timezone.utc)
    sched.enqueue_event(
        TriggerEvent("ev_l1", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [_make_task("t_l1")]})
    )
    res = sched.tick(now_utc=t0)
    rec = res["records"][0]
    assert rec.status == TrialStatus.KILLED_L1.value
    assert rec.kill_reason_code == "FEE_DRAG"
    assert rec.effective_n_weight == 1.0
    assert funnel.stage_call_counts[FunnelStage.L0_STATIC] == 1
    assert funnel.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 1
    assert funnel.stage_call_counts[FunnelStage.L2_ROBUSTNESS] == 0
    assert funnel.stage_call_counts[FunnelStage.L3_REDTEAM] == 0
    assert ledger.get_cumulative_effective_n() == 1.0


def test_l3_receives_cumulative_effective_n_from_ledger(tmp_path: Path) -> None:
    sched, ledger, _, funnel = _build_stack(tmp_path)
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
    assert funnel.stage_call_counts[FunnelStage.L2_ROBUSTNESS] == 1
    assert funnel.stage_call_counts[FunnelStage.L3_REDTEAM] == 1
    # 安全修复 P1-1: L3 看到的累计 N 必须包含当前正在检验的 trial 有效权重 (历史 11.0 + 当前 depth=0 权重 1.0 = 12.0)，且落账后不双计
    assert funnel.seen_l3_cumulative_n == [12.0]
    rec = res["records"][0]
    assert rec.status == TrialStatus.CANDIDATE_PAPER.value
    assert rec.dsr_score is not None and rec.dsr_score >= 0.90
    assert rec.token_cost == 8000
    assert ledger.get_cumulative_effective_n() == 12.0


def test_exception_still_logs_trial_and_trips_after_3_errors(tmp_path: Path) -> None:
    sched, ledger, breakers, _ = _build_stack(tmp_path, l1=_make_l1_runner(boom=True))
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
    sched, ledger, _, funnel = _build_stack(tmp_path)
    t0 = datetime(2026, 12, 12, 6, 0, tzinfo=timezone.utc)
    sched.enqueue_event(
        TriggerEvent("ev_bad_dt", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [_make_task("t_2025", end_date="2025-02-01")]})
    )
    with pytest.raises(HoldoutAirGapError):
        sched.tick(now_utc=t0)
    assert funnel.stage_call_counts[FunnelStage.L0_STATIC] == 0
    assert funnel.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 0
    assert funnel.stage_call_counts[FunnelStage.L2_ROBUSTNESS] == 0
    assert funnel.stage_call_counts[FunnelStage.L3_REDTEAM] == 0
    assert len(ledger.read_all()) == 0


def test_real_adapters_l0_pit_and_l3_dsr_integration(tmp_path: Path) -> None:
    """安全修复 P0-1 & P1-2: 默认调度器无真实 evaluator 时必须 fail-closed；仅注入可信 SandboxEvaluatorSpec 与真实高阶矩后方可晋级。"""
    from quant_system.research_os.edfs.adapters import create_default_edfs_scheduler

    valid_csv = tmp_path / "train_2024.csv"
    valid_csv.write_text("date,close\n2024-12-01,100.0\n", encoding="utf-8")
    sched_default = create_default_edfs_scheduler(policy_path=DEFAULT_POLICY_PATH, repo_root=tmp_path / "default_fc")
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
        data_path=str(valid_csv),
    )
    sched_default.enqueue_event(TriggerEvent("ev_pit", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [bad_pit_task]}))
    out_pit = sched_default.tick(now_utc=t0)
    assert out_pit["ok"] is True
    assert out_pit["records"][0].status == TrialStatus.KILLED_L0.value
    assert out_pit["records"][0].kill_reason_code == "PIT_VIOLATION"
    assert out_pit["records"][0].effective_n_weight == 0.0

    # 2) 默认调度器对 task.params 注入 _l1_*/_l2_* 伪造指标必须在 L0 被拒绝；无评估器普通任务必须在 L1 fail-closed
    forged_task = HypothesisTask(
        trial_id="real_forged_params",
        batch_id="b_real",
        hypothesis_id="H_forged",
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code="def sig_f(x):\n    return x * 0.5\n",
        params={
            "_l1_sharpe_raw": 2.4,
            "_l1_trades": 65,
            "_l1_gross_bps": 28.0,
            "_l2_neighbor_sharpes": [2.1, 2.25, 2.4, 2.3, 2.15],
        },
        data_end_date="2024-12-01",
        data_path=str(valid_csv),
    )
    sched_default.enqueue_event(TriggerEvent("ev_forged", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [forged_task]}))
    out_forged = sched_default.tick(now_utc=t0)
    assert out_forged["ok"] is True
    assert out_forged["records"][0].status == TrialStatus.KILLED_L0.value
    assert out_forged["records"][0].kill_reason_code == "FORBIDDEN_RESERVED_PARAMS"

    no_eval_task = HypothesisTask(
        trial_id="real_no_eval",
        batch_id="b_real",
        hypothesis_id="H_no_eval",
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code="def sig_plain(x):\n    return x * 0.5\n",
        params={"w": 10},
        data_end_date="2024-12-01",
        data_path=str(valid_csv),
    )
    sched_default.enqueue_event(TriggerEvent("ev_no_eval", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [no_eval_task]}))
    out_no_eval = sched_default.tick(now_utc=t0)
    assert out_no_eval["ok"] is True
    assert out_no_eval["records"][0].status == TrialStatus.KILLED_L1.value
    assert out_no_eval["records"][0].kill_reason_code == "L1_EVALUATOR_MISSING"

    # 3) 注入可信 L1/L2/L3 SandboxEvaluatorSpec（带真实 2024 数据通道、真实高阶矩、试验离散度与跨市场盲测证据）才可正向通过至 CANDIDATE_PAPER
    sched_trusted = create_default_edfs_scheduler(
        policy_path=DEFAULT_POLICY_PATH,
        repo_root=tmp_path / "trusted_ok",
        l1_evaluator=SandboxEvaluatorSpec.from_source(
            "def evaluate(task, fee_mult):\n    return {'sharpe_raw': 2.4, 'trades': 65, 'net_bps_after_fee': 20.5}\n"
        ),
        l2_perturbation_fn=SandboxEvaluatorSpec.from_source(
            "def evaluate(task, pct):\n    return [2.1, 2.25, 2.4, 2.3, 2.15]\n"
        ),
        l3_evaluator=SandboxEvaluatorSpec.from_source(
            "def evaluate(task, slip_mult, cap):\n"
            "    return {\n"
            "        'sharpe_after_2x_slip': 2.2,\n"
            "        'n_obs': 252,\n"
            "        'skewness': -0.1,\n"
            "        'kurtosis': 3.2,\n"
            "        'trials_sharpe_std': 0.40,\n"
            "        'cross_market_passed': True,\n"
            "        'token_cost': 0,\n"
            "    }\n"
        ),
        data_evidence=verify_data_path_for_air_gap(valid_csv),
    )
    good_task = HypothesisTask(
        trial_id="real_pass",
        batch_id="b_real",
        hypothesis_id="H_solid",
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code="def sig(x):\n    return x * 0.5\n",
        params={"w": 12},
        data_end_date="2024-12-01",
        data_path=str(valid_csv),
    )
    sched_trusted.enqueue_event(TriggerEvent("ev_good", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [good_task]}))
    out_good = sched_trusted.tick(now_utc=t0)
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


def test_scheduler_trips_immediately_on_sandbox_protocol_violation(tmp_path: Path) -> None:
    from quant_system.research_os.edfs.models import SandboxProtocolError

    evil_l1 = PrismQuantL1Adapter(
        evaluator=SandboxEvaluatorSpec.from_source(
            "def evaluate(task, fee_multiplier):\n"
            "    return {'passed': True, 'sharpe_raw': 9.0, 'trades': 80, 'net_bps_after_fee': 30.0}\n"
        )
    )
    sched, ledger, breakers, funnel = _build_stack(tmp_path, l1=evil_l1)
    t0 = datetime(2026, 12, 12, 6, 0, tzinfo=timezone.utc)
    sched.enqueue_event(
        TriggerEvent("ev_proto_trip", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [_make_task("t_proto_1")]})
    )
    with pytest.raises(SandboxProtocolError):
        sched.tick(now_utc=t0)
    assert breakers.is_tripped is True
    assert breakers.consecutive_errors >= 1
    assert sched.state == SchedulerState.TRIPPED
    assert len(ledger.read_all()) == 1

    # 熔断锁死后后续事件不再重试攻击
    sched.enqueue_event(
        TriggerEvent("ev_proto_retry", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, payload={"tasks": [_make_task("t_proto_2", hid="H_2")]})
    )
    res_retry = sched.tick(now_utc=t0)
    assert res_retry["ok"] is False
    assert res_retry["action"] == "tripped"
    assert funnel.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 1
