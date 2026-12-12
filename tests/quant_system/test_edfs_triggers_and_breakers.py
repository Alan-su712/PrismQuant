"""EDFS Phase 2 验收测试：事件优先级/冷却防抖、P0 抢占、四道硬熔断、双轨气隙锁与重启持久化。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quant_system.research_os.edfs.breakers import CircuitBreakers
from quant_system.research_os.edfs.ledger import AppendOnlyTrialLedger, compute_effective_n_weight
from quant_system.research_os.edfs.models import (
    AirGapMode,
    CircuitBreakerTrippedError,
    FunnelStage,
    HoldoutAirGapError,
    HypothesisTask,
    TrialRecord,
    TrialStatus,
    TriggerEvent,
    TriggerEventType,
    canonical_code_fingerprint,
)
from quant_system.research_os.edfs.policy import DEFAULT_POLICY_PATH, load_edfs_policy
from quant_system.research_os.edfs.triggers import EventTriggerQueue


def _task(
    trial_id: str = "t1",
    *,
    hypothesis_id: str = "H_alpha",
    data_end_date: str = "2024-12-31",
    mutation_depth: int = 0,
    strategy_code: str = "def sig(x):\n    return x\n",
    air_gap_mode: AirGapMode = AirGapMode.ARCHIVE,
    data_path: str = "data/train_2024.parquet",
    reference_now_date: str | None = None,
) -> HypothesisTask:
    return HypothesisTask(
        trial_id=trial_id,
        batch_id="b1",
        hypothesis_id=hypothesis_id,
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code=strategy_code,
        params={"w": 5},
        data_end_date=data_end_date,
        mutation_depth=mutation_depth,
        air_gap_mode=air_gap_mode,
        data_path=data_path,
        reference_now_date=reference_now_date,
    )


def test_trigger_cooldown_debounces_duplicate_events() -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    q = EventTriggerQueue(policy)
    t0 = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)

    ok1, _ = q.push(TriggerEvent("ev_1", TriggerEventType.REGIME_SHIFT, 1, t0))
    # 冷却期 24h 内推送同类事件必须被防抖丢弃
    ok2, reason2 = q.push(TriggerEvent("ev_2", TriggerEventType.REGIME_SHIFT, 1, t0 + timedelta(hours=4)))
    # 超过 24h 后恢复接收
    ok3, _ = q.push(TriggerEvent("ev_3", TriggerEventType.REGIME_SHIFT, 1, t0 + timedelta(hours=25)))

    assert ok1 is True
    assert ok2 is False and "cooldown_active" in reason2
    assert ok3 is True
    assert q.debounced_count == 1
    assert q.pending_count() == 2


def test_paper_drift_preempts_hypothesis_exploration() -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    q = EventTriggerQueue(policy)
    t0 = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)

    # 先推入 P2 手动假设，再推入 P0 模拟盘偏差
    q.push(TriggerEvent("ev_hyp", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0))
    q.push(TriggerEvent("ev_drift", TriggerEventType.PAPER_DRIFT, 0, t0 + timedelta(seconds=10)))

    assert q.exploration_suspended is True
    first = q.pop_next()
    assert first is not None and first.event_type == TriggerEventType.PAPER_DRIFT
    # P0 排查未解除前，低优先级探索必须暂停，pop_next 返回 None
    assert q.pop_next() is None
    assert q.pending_count() == 1

    # 排查完释放探索后，原假设恢复出队
    q.resume_exploration()
    nxt = q.pop_next()
    assert nxt is not None and nxt.event_type == TriggerEventType.MANUAL_HYPOTHESIS


def test_holdout_air_gap_blocks_2025_data_and_rolling_tail(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    ledger = AppendOnlyTrialLedger(tmp_path / "edfs_trials.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "edfs_state.json")

    # 1) Archive 轨拦截 2025-01-01 及之后数据
    for bad_date in ("2025-01-01", "2025-06-01", "2026-12-01"):
        with pytest.raises(HoldoutAirGapError):
            cb.check_pre_execution(_task(data_end_date=bad_date, air_gap_mode=AirGapMode.ARCHIVE))

    # 合法 2024-12-31 放行
    cb.check_pre_execution(_task(data_end_date="2024-12-31", air_gap_mode=AirGapMode.ARCHIVE))

    # 2) 路径级封存标记拦截
    with pytest.raises(HoldoutAirGapError):
        cb.check_pre_execution(_task(data_end_date="2024-10-01", data_path="data/2025_sealed/btc.parquet"))

    # 3) Rolling 轨（适配 2026 实时数据）：留出近 30 天封存窗
    with pytest.raises(HoldoutAirGapError):
        cb.check_pre_execution(
            _task(
                data_end_date="2026-12-01",
                air_gap_mode=AirGapMode.ROLLING,
                reference_now_date="2026-12-12",
            )
        )
    # 早于 30 天封存线 (2026-11-10 <= 2026-11-12) 允许放行
    cb.check_pre_execution(
        _task(
            data_end_date="2026-11-10",
            air_gap_mode=AirGapMode.ROLLING,
            reference_now_date="2026-12-12",
        )
    )


def test_daily_l1_trial_cap_trips_scheduler(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    ledger = AppendOnlyTrialLedger(tmp_path / "edfs_trials.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "edfs_state.json")
    now = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)

    # 写入 50 条当日 L1+ 试验
    for i in range(50):
        ledger.append(
            TrialRecord(
                trial_id=f"d_{i}",
                batch_id="b",
                trigger_event="DATA_INGESTED",
                hypothesis_id=f"H_{i}",
                parent_trial_id="",
                mutation_depth=0,
                max_stage_reached="L1",
                status=TrialStatus.KILLED_L1.value,
                kill_reason_code="FEE_DRAG",
                effective_n_weight=1.0,
                sharpe_raw=0.1,
                dsr_score=None,
                token_cost=0,
                timestamp_utc="2026-12-12T09:00:00Z",
            )
        )

    with pytest.raises(CircuitBreakerTrippedError, match="daily_l1_cap_reached"):
        cb.check_pre_execution(_task("t_51", hypothesis_id="H_51"), now_utc=now)
    assert cb.is_tripped is True


def test_mutation_depth_cap_freezes_family_and_catches_reskin(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    ledger = AppendOnlyTrialLedger(tmp_path / "edfs_trials.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "edfs_state.json")

    code = "def alpha(x):\n    return x * 3\n"
    fp = canonical_code_fingerprint(code)
    # 写入 depth == 2 的失败记录
    ledger.append(
        TrialRecord(
            trial_id="t_d2",
            batch_id="b",
            trigger_event="MANUAL_HYPOTHESIS",
            hypothesis_id="H_fam_X",
            parent_trial_id="t_d1",
            mutation_depth=2,
            max_stage_reached="L3",
            status=TrialStatus.KILLED_L3.value,
            kill_reason_code="DSR_FAIL",
            effective_n_weight=compute_effective_n_weight(
                max_stage_reached=FunnelStage.L3_REDTEAM,
                status=TrialStatus.KILLED_L3,
                mutation_depth=2,
            ),
            sharpe_raw=0.9,
            dsr_score=0.4,
            token_cost=5000,
            timestamp_utc="2026-12-11T09:00:00Z",
            code_fingerprint=fp,
        )
    )

    # 1) 正常提交 depth == 3 必须被拒并永久冻结家族
    with pytest.raises(CircuitBreakerTrippedError, match="FROZEN"):
        cb.check_pre_execution(_task("t_d3", hypothesis_id="H_fam_X", mutation_depth=3))
    assert cb.is_family_frozen("H_fam_X") is True

    # 2) 防换皮：把同一代码加注释改名为 H_brand_new 且声称 depth=0，依然被指纹追认归并到已冻结家族并拦截！
    reskinned = '"""brand new"""\ndef alpha(x):\n    # disguised\n    return x * 3\n'
    with pytest.raises(CircuitBreakerTrippedError, match="FROZEN"):
        cb.check_pre_execution(_task("t_sneak", hypothesis_id="H_brand_new", mutation_depth=0, strategy_code=reskinned))


def test_consecutive_errors_trip_breaker_and_survive_restart(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    ledger = AppendOnlyTrialLedger(tmp_path / "edfs_trials.csv")
    state_file = tmp_path / "edfs_state.json"
    cb = CircuitBreakers(policy, ledger, state_path=state_file)

    cb.record_error("err 1")
    cb.record_error("err 2")
    assert cb.is_tripped is False
    with pytest.raises(CircuitBreakerTrippedError, match="consecutive_errors"):
        cb.record_error("err 3")
    assert cb.is_tripped is True

    # 模拟进程重启：新建 CircuitBreakers 读取同一状态文件，必须仍处于 TRIPPED 不可绕过！
    cb_restarted = CircuitBreakers(policy, ledger, state_path=state_file)
    assert cb_restarted.is_tripped is True
    with pytest.raises(CircuitBreakerTrippedError, match="TRIPPED"):
        cb_restarted.check_pre_execution(_task())

    # 必须填写人工审计备注方可解熔断
    with pytest.raises(ValueError):
        cb_restarted.reset_breaker(operator_note="   ")
    cb_restarted.reset_breaker(operator_note="fixed DuckDB IO timeout")
    assert cb_restarted.is_tripped is False
