"""EDFS / DSR / PIT 红队审计 12 项安全回归测试（P0-1 ~ P0-4, P1-1 ~ P1-8）。

所有测试严格使用 pytest tmp_path 隔离，绝不触碰真实 holdout/、research/edfs_trials.csv 或 runtime 状态。
"""

from __future__ import annotations

import ast
import os
import pickle
import subprocess
import sys
import threading
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb
import pytest

from quant_system.data.pit_guard import (
    OutOfRange,
    ensure_csv_dates,
    ensure_glob_max,
    ensure_parquet_max,
)
from quant_system.research_os.crypto_cta_experiments import run_crypto_cta_edfs_experiment
from quant_system.research_os.edfs.adapters import (
    PrismQuantL0Adapter,
    PrismQuantL1Adapter,
    PrismQuantL2Adapter,
    PrismQuantL3Adapter,
    create_default_edfs_scheduler,
)
from quant_system.research_os.edfs.breakers import (
    CircuitBreakers,
    VerifiedDataEvidence,
    VerifiedDataset,
    open_verified_dataset,
    scan_data_path_max_utc_date,
    verify_data_path_for_air_gap,
    verify_panel_for_air_gap,
)
from quant_system.research_os.edfs.funnel import FalsificationFunnel
from quant_system.research_os.edfs.ledger import LEDGER_COLUMNS, AppendOnlyTrialLedger
from quant_system.research_os.edfs.models import (
    AirGapMode,
    CircuitBreakerTrippedError,
    DuplicateTrialIdError,
    FunnelStage,
    HoldoutAirGapError,
    HypothesisTask,
    SandboxEvaluatorSpec,
    SandboxProtocolError,
    StageResult,
    TrialRecord,
    TrialStatus,
    TriggerEvent,
    TriggerEventType,
    air_gap_execution_guard,
    canonical_code_fingerprint,
)
from quant_system.research_os.edfs.policy import DEFAULT_POLICY_PATH, load_edfs_policy
from quant_system.research_os.edfs.sandbox import (
    AppContainerTrialSession,
    decode_strict_json_frame,
    validate_run_response_payload,
)
from quant_system.research_os.edfs.scheduler import EDFSScheduler
from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio


def _now() -> datetime:
    return datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)


def _mk_task(
    trial_id: str,
    *,
    hid: str = "H_sec",
    code: str = "def sig(x):\n    return x * 0.5\n",
    params: dict | None = None,
    end_date: str = "2024-12-01",
    depth: int = 0,
    parent_trial_id: str | None = None,
    air_gap_mode: AirGapMode = AirGapMode.ARCHIVE,
    data_path: str = "",
    reference_now_date: str | None = None,
    actual_data_max_date: str | None = None,
) -> HypothesisTask:
    return HypothesisTask(
        trial_id=trial_id,
        batch_id="b_sec",
        hypothesis_id=hid,
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code=code,
        params=dict(params) if params is not None else {"w": 10},
        data_end_date=end_date,
        parent_trial_id=parent_trial_id,
        mutation_depth=depth,
        air_gap_mode=air_gap_mode,
        data_path=data_path,
        reference_now_date=reference_now_date,
        actual_data_max_date=actual_data_max_date,
    )


def _make_panel_with_end_ts(end_ts_sec: int, *, n_bars: int = 200, as_ms: bool = False) -> dict[str, list[dict]]:
    mult = 1000 if as_ms else 1
    out: dict[str, list[dict]] = {}
    for idx, sym in enumerate(("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")):
        bars = []
        base = 100.0 + idx * 10.0
        for i in range(n_bars):
            t_sec = end_ts_sec - (n_bars - 1 - i) * 3600
            c = base + 0.05 * i + (0.2 if i % 2 == 0 else -0.1)
            bars.append({
                "t": t_sec * mult,
                "o": c - 0.05,
                "h": c + 0.15,
                "l": c - 0.15,
                "c": c,
                "v": 1500.0 + i,
                "funding_rate": 0.0001,
                "oi": 50000.0 + i * 10.0,
            })
        out[sym] = bars
    return out


def _make_valid_2024_csv(tmp_path: Path, name: str = "valid_2024.csv") -> Path:
    p = tmp_path / name
    p.write_text("date,close\n2024-11-30,100.0\n", encoding="utf-8")
    return p


def _spec_l1_const(
    sharpe_raw: float = 2.2,
    *,
    trades: int = 60,
    net_bps_after_fee: float = 20.0,
) -> SandboxEvaluatorSpec:
    return SandboxEvaluatorSpec.from_source(
        "def evaluate(task, fee_mult, *, config):\n    return dict(config)\n",
        config={
            "sharpe_raw": float(sharpe_raw),
            "trades": int(trades),
            "net_bps_after_fee": float(net_bps_after_fee),
        },
    )


def _spec_l2_const(sharpes: list[float] | None = None) -> SandboxEvaluatorSpec:
    vals = list(sharpes) if sharpes is not None else [2.0, 2.1, 2.2, 2.15, 2.05]
    return SandboxEvaluatorSpec.from_source(
        "def evaluate(task, pct, *, config):\n    return list(config['vals'])\n",
        config={"vals": vals},
    )


def _spec_l3_const(
    *,
    sharpe_after_2x_slip: float = 2.2,
    n_obs: int = 252,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    trials_sharpe_std: float = 0.40,
    cross_market_passed: bool = True,
    token_cost: int = 0,
) -> SandboxEvaluatorSpec:
    return SandboxEvaluatorSpec.from_source(
        "def evaluate(task, slip_mult, cap, *, config):\n    return dict(config)\n",
        config={
            "sharpe_after_2x_slip": float(sharpe_after_2x_slip),
            "n_obs": int(n_obs),
            "skewness": float(skewness),
            "kurtosis": float(kurtosis),
            "trials_sharpe_std": float(trials_sharpe_std),
            "cross_market_passed": bool(cross_market_passed),
            "token_cost": int(token_cost),
        },
    )


# =============================================================================
# P0-1: 默认 L1/L2/L3 禁止从 task.params 自证通过，缺评估器必须 fail-closed
# =============================================================================


def test_p0_1_default_scheduler_fail_closed_and_rejects_reserved_params(tmp_path: Path) -> None:
    valid_csv = _make_valid_2024_csv(tmp_path)
    sched = create_default_edfs_scheduler(policy_path=DEFAULT_POLICY_PATH, repo_root=tmp_path / "fc")
    t0 = _now()

    # 1) 注入 _l1_*/_l2_*/_l3_* 保留前缀 -> L0 直接拒绝
    for bad_key in ("_l1_sharpe_raw", "_l2_neighbor_sharpes", "_l3_cross_market_passed", "_L1_TRADES"):
        t_inj = _mk_task(f"t_inj_{bad_key}", hid=f"H_{bad_key}", params={bad_key: 9.9}, data_path=str(valid_csv))
        r0 = PrismQuantL0Adapter().run(t_inj, max_free_params=4)
        assert r0.passed is False
        assert r0.kill_reason_code == "FORBIDDEN_RESERVED_PARAMS"

    # 2) 默认调度器无真实 evaluator，即使策略与数据均合法也绝不可到达 CANDIDATE_PAPER
    t_plain = _mk_task("t_plain", hid="H_plain", params={"w": 12}, data_path=str(valid_csv))
    sched.enqueue_event(TriggerEvent("ev_plain", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, {"tasks": [t_plain]}))
    rec = sched.tick(now_utc=t0)["records"][0]
    assert rec.status == TrialStatus.KILLED_L1.value
    assert rec.kill_reason_code == "L1_EVALUATOR_MISSING"

    # 3) 独立校验 L1/L2/L3 缺 evaluator/perturbation_fn 一律 fail-closed（包括删除 L2 默认好区间与 L3 默认 blind_ok=True）
    r1_fc = PrismQuantL1Adapter().run(t_plain, fee_multiplier=1.5, min_trades=30)
    assert r1_fc.passed is False and r1_fc.kill_reason_code == "L1_EVALUATOR_MISSING"

    r2_fc = PrismQuantL2Adapter().run(t_plain, perturbation_pct=20.0, max_token_budget=100_000)
    assert r2_fc.passed is False and r2_fc.kill_reason_code == "L2_PERTURBATION_FN_MISSING"

    r3_fc = PrismQuantL3Adapter().run(t_plain, cumulative_effective_n=1.0, slippage_multiplier=2.0, max_token_budget=100_000)
    assert r3_fc.passed is False and r3_fc.kill_reason_code == "L3_EVALUATOR_MISSING"

    # L3 evaluator 未显式返回 cross_market_passed=True 时不得默认放行（同时验证直调非空 Adapter.run 必须 fail-closed）
    r3_no_blind = PrismQuantL3Adapter().evaluate_raw_output(
        {
            "sharpe_after_2x_slip": 2.5,
            "n_obs": 252,
            "skewness": 0.0,
            "kurtosis": 3.0,
            "trials_sharpe_std": 0.4,
        },
        cumulative_effective_n=1.0,
        slippage_multiplier=2.0,
        max_token_budget=100_000,
    )
    assert r3_no_blind.passed is False and r3_no_blind.kill_reason_code == "CROSS_MARKET_FAIL"
    with pytest.raises(HoldoutAirGapError):
        PrismQuantL3Adapter(evaluator=_spec_l3_const()).run(
            t_plain, cumulative_effective_n=1.0, slippage_multiplier=2.0, max_token_budget=100_000
        )

    # 4) 仅注入可信 L1/L2/L3 SandboxEvaluatorSpec 且通过合法 2024 实数据通道的正向链路才可通过至 CANDIDATE_PAPER
    sched_ok = create_default_edfs_scheduler(
        policy_path=DEFAULT_POLICY_PATH,
        repo_root=tmp_path / "ok",
        l1_evaluator=_spec_l1_const(2.1, trades=55, net_bps_after_fee=15.0),
        l2_perturbation_fn=_spec_l2_const([1.9, 2.0, 2.1, 2.05, 1.95]),
        l3_evaluator=_spec_l3_const(sharpe_after_2x_slip=2.0),
        data_evidence=verify_data_path_for_air_gap(valid_csv),
    )
    sched_ok.enqueue_event(
        TriggerEvent("ev_ok", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, {"tasks": [_mk_task("t_ok", data_path=str(valid_csv))]})
    )
    rec_ok = sched_ok.tick(now_utc=t0)["records"][0]
    assert rec_ok.status == TrialStatus.CANDIDATE_PAPER.value


# =============================================================================
# P0-2: L0 shift 必须覆盖位置参数、periods= 关键字、常量折叠与动态变量
# =============================================================================


@pytest.mark.parametrize(
    "code,expected_pass",
    [
        ("def f(df):\n    return df['close'].shift(-1)\n", False),
        ("def f(df):\n    return df['close'].shift(periods=-1)\n", False),
        ("def f(df):\n    return df['close'].shift(0 - 1)\n", False),
        ("def f(df):\n    return df['close'].shift(periods=1 - 3)\n", False),
        ("def f(df, k):\n    return df['close'].shift(k)\n", False),
        ("def f(df, k):\n    return df['close'].shift(periods=k)\n", False),
        ("def f(df, kw):\n    return df['close'].shift(**kw)\n", False),
        ("def f(df):\n    return df['close'].shift(1)\n", True),
        ("def f(df):\n    return df['close'].shift(periods=1)\n", True),
        ("def f(df):\n    return df['close'].shift(0)\n", True),
        ("def f(df):\n    return df['close'].shift()\n", True),
    ],
)
def test_p0_2_l0_shift_pit_guard(code: str, expected_pass: bool) -> None:
    res = PrismQuantL0Adapter().run(_mk_task("t_sh", code=code), max_free_params=4)
    assert res.passed is expected_pass
    if not expected_pass:
        assert res.kill_reason_code == "PIT_VIOLATION"


# =============================================================================
# P0-3: 气隙锁校验实际面板时间戳（含 4h 重采样前后）+ 拒绝未来 reference_now_date
# =============================================================================


def test_p0_3_air_gap_blocks_2025_panel_before_evaluator_and_future_rolling_ref(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import quant_system.research_os.crypto_cta_experiments as cce

    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    legacy_p = tmp_path / "legacy.csv"
    legacy_p.write_text("trial_id,v\n", encoding="utf-8")

    # 1) 面板包含 2025-06-01 毫秒 UTC 数据，却谎报 data_end_date="2024-12-31" -> 在启动任何沙箱或调用任何 pipeline 前必须拦截
    session_starts = 0
    orig_session_init = AppContainerTrialSession.__init__

    def _spy_session_init(self, *args, **kwargs):
        nonlocal session_starts
        session_starts += 1
        return orig_session_init(self, *args, **kwargs)

    def _forbid_parent_pipeline(*args, **kwargs):
        raise AssertionError("run_pure_math_cta_pipeline 绝不允许在父进程直接执行")

    monkeypatch.setattr(AppContainerTrialSession, "__init__", _spy_session_init)
    monkeypatch.setattr(cce, "run_pure_math_cta_pipeline", _forbid_parent_pipeline)
    ts_2025 = int(datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc).timestamp())
    panel_2025_ms = _make_panel_with_end_ts(ts_2025, n_bars=200, as_ms=True)

    for exp_k in ("exp_funding_oi_filter", "exp_4h_base_timeframe"):
        with pytest.raises(HoldoutAirGapError):
            run_crypto_cta_edfs_experiment(
                exp_k,
                panel_2025_ms,
                data_end_date="2024-12-31",
                policy=policy,
                ledger_path=tmp_path / "cta_ledger.csv",
                legacy_trials_path=legacy_p,
                breaker_state_path=tmp_path / "cta_state.json",
                now_utc=t0,
            )
    assert session_starts == 0
    assert len(AppendOnlyTrialLedger(tmp_path / "cta_ledger.csv").read_all()) == 0

    # 2) 合法 2024-12-15 面板可通过气隙锁并在 AppContainer 隔离进程内完成实验（父进程零执行）
    ts_2024 = int(datetime(2024, 12, 15, 12, 0, tzinfo=timezone.utc).timestamp())
    panel_2024 = _make_panel_with_end_ts(ts_2024, n_bars=200, as_ms=False)
    res_ok = run_crypto_cta_edfs_experiment(
        "exp_funding_oi_filter",
        panel_2024,
        data_end_date="2024-12-31",
        policy=policy,
        ledger_path=tmp_path / "cta_ledger.csv",
        legacy_trials_path=legacy_p,
        breaker_state_path=tmp_path / "cta_state.json",
        now_utc=t0,
    )
    assert res_ok["ok"] is True
    assert session_starts == 1
    assert res_ok["sharpe_raw"] is not None

    # 3) Rolling 模式拒绝调用方注入未来 reference_now_date=2099-01-01，且空 data_path 非豁免
    cb = CircuitBreakers(policy, AppendOnlyTrialLedger(tmp_path / "b.csv"), state_path=tmp_path / "b.json")
    with pytest.raises(HoldoutAirGapError, match="reference_now_date"):
        cb.check_holdout_air_gap(
            _mk_task(
                "t_roll_2099",
                end_date="2098-01-01",
                air_gap_mode=AirGapMode.ROLLING,
                data_path="",
                reference_now_date="2099-01-01",
            ),
            now_utc=t0,
        )
    with pytest.raises(HoldoutAirGapError):
        cb.check_holdout_air_gap(_mk_task("t_2025_empty_path", end_date="2025-01-01", data_path=""), now_utc=t0)

    # 4) 真实存在的本地 CSV 若含 2025 行，即使伪造 data_end_date="2024-12-31" 也必须被拦截
    sneaky_csv = tmp_path / "sneaky_bars.csv"
    sneaky_csv.write_text("date,close\n2024-12-30,100\n2025-06-01,120\n", encoding="utf-8")
    with pytest.raises(HoldoutAirGapError):
        cb.check_holdout_air_gap(
            _mk_task("t_sneaky_csv", end_date="2024-12-31", data_path=str(sneaky_csv)),
            now_utc=t0,
        )


# =============================================================================
# P0-4: 无条件谱系归并 + Alpha-Renaming + parent_trial_id 链 + 负深度拦截 + 1.5x 权重
# =============================================================================


def test_p0_4_lineage_alpha_rename_depth1_parent_chain_negative_and_1_5x_weight(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    ledger = AppendOnlyTrialLedger(tmp_path / "l_p04.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "s_p04.json")
    t0 = _now()

    code_orig = "def alpha(price):\n    tmp = price * 2 + 1\n    return tmp\n"
    code_renamed = "def alpha(close_px):\n    sig_val = close_px * 2 + 1\n    return sig_val\n"
    code_diff_const = "def alpha(price):\n    tmp = price * 5 + 1\n    return tmp\n"

    fp_orig = canonical_code_fingerprint(code_orig)
    fp_renamed = canonical_code_fingerprint(code_renamed)
    fp_diff_const = canonical_code_fingerprint(code_diff_const)
    assert fp_orig == fp_renamed
    assert fp_orig != fp_diff_const

    # 预置 H_family 已有 depth=2
    ledger.append(
        TrialRecord(
            trial_id="orig_d2",
            batch_id="b",
            trigger_event="MANUAL_HYPOTHESIS",
            hypothesis_id="H_family",
            parent_trial_id="orig_d1",
            mutation_depth=2,
            max_stage_reached="L1",
            status=TrialStatus.KILLED_L1.value,
            kill_reason_code="FEE_DRAG",
            effective_n_weight=1.5,
            sharpe_raw=0.2,
            dsr_score=None,
            token_cost=0,
            timestamp_utc="2026-12-10T00:00:00Z",
            code_fingerprint=fp_orig,
        )
    )

    # 1) 同代码 + depth=0 -> 归并 H_family (depth=3 > 2) 并冻结拒绝
    with pytest.raises(CircuitBreakerTrippedError, match="FROZEN"):
        cb.check_pre_execution(_mk_task("t_same_d0", hid="H_new_0", code=code_orig, depth=0), now_utc=t0)
    assert cb.is_family_frozen("H_family") is True

    # 2) 局部变量与形参改名 + 新 hypothesis_id + depth=0 -> 仍归并到已冻结 H_family 并拒绝
    cb2 = CircuitBreakers(policy, ledger, state_path=tmp_path / "s_p04_2.json")
    with pytest.raises(CircuitBreakerTrippedError, match="FROZEN"):
        cb2.check_pre_execution(_mk_task("t_rename_d0", hid="H_brand_new", code=code_renamed, depth=0), now_utc=t0)
    assert cb2.is_family_frozen("H_family") is True

    # 3) 原代码 + 新 hypothesis_id + 自报 depth=1（修前会跳过指纹）-> 仍查指纹归并原家族并冻结拒绝
    cb3 = CircuitBreakers(policy, ledger, state_path=tmp_path / "s_p04_3.json")
    with pytest.raises(CircuitBreakerTrippedError, match="FROZEN"):
        cb3.check_pre_execution(_mk_task("t_d1_sneak", hid="H_sneak_d1", code=code_orig, depth=1), now_utc=t0)
    assert cb3.is_family_frozen("H_family") is True

    # 4) 负数 mutation_depth=-1 被拒
    with pytest.raises(CircuitBreakerTrippedError, match="mutation_depth"):
        cb3.check_pre_execution(_mk_task("t_neg", hid="H_neg", code=code_diff_const, depth=-1), now_utc=t0)

    # 5) parent_trial_id 链推导深度 + depth>=1 权重严格为 1.5x
    l_chain = AppendOnlyTrialLedger(tmp_path / "l_chain.csv")
    cb_chain = CircuitBreakers(policy, l_chain, state_path=tmp_path / "s_chain.json")
    l_chain.append(
        TrialRecord(
            trial_id="p_root",
            batch_id="b",
            trigger_event="MANUAL_HYPOTHESIS",
            hypothesis_id="H_chain",
            parent_trial_id="",
            mutation_depth=0,
            max_stage_reached="L1",
            status=TrialStatus.KILLED_L1.value,
            kill_reason_code="FEE_DRAG",
            effective_n_weight=1.0,
            sharpe_raw=0.2,
            dsr_score=None,
            token_cost=0,
            timestamp_utc="2026-12-10T00:00:00Z",
            code_fingerprint="fp_root",
        )
    )
    valid_csv = _make_valid_2024_csv(tmp_path, "valid_p04.csv")
    funnel_chain = FalsificationFunnel(
        policy=policy,
        ledger=l_chain,
        breakers=cb_chain,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(-0.1, trades=40, net_bps_after_fee=-5.0)),
        l2_runner=PrismQuantL2Adapter(),
        l3_runner=PrismQuantL3Adapter(),
        data_evidence=verify_data_path_for_air_gap(valid_csv),
    )
    # 故意自报 mutation_depth=0 + 新 hypothesis_id，但 parent_trial_id="p_root" -> 自动推导出 H_chain, depth=1, 权重 1.5x
    rec_child = funnel_chain.execute(
        _mk_task("p_child1", hid="H_fake_new", code="def c1(a): return a + 99", depth=0, parent_trial_id="p_root", data_path=str(valid_csv)),
        now_utc=t0,
    )
    assert rec_child.hypothesis_id == "H_chain"
    assert rec_child.mutation_depth == 1
    assert rec_child.effective_n_weight == 1.5


# =============================================================================
# P1-1: L3 的 N 必须包含当前正在检验的试验权重（depth0=+1.0, depth1=+1.5）且无双计
# =============================================================================


def test_p1_1_l3_cumulative_n_includes_current_trial_weight(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    ledger = AppendOnlyTrialLedger(tmp_path / "l_p11.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "s_p11.json")
    t0 = _now()

    # 历史 1 条权重 1.0
    ledger.append(
        TrialRecord(
            trial_id="h_0",
            batch_id="b",
            trigger_event="DATA_INGESTED",
            hypothesis_id="H_hist",
            parent_trial_id="",
            mutation_depth=0,
            max_stage_reached="L1",
            status=TrialStatus.KILLED_L1.value,
            kill_reason_code="FEE_DRAG",
            effective_n_weight=1.0,
            sharpe_raw=0.2,
            dsr_score=None,
            token_cost=0,
            timestamp_utc="2026-12-10T00:00:00Z",
            code_fingerprint="fp_hist",
        )
    )

    valid_csv = _make_valid_2024_csv(tmp_path, "valid_p11.csv")
    funnel = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(1.4, trades=50, net_bps_after_fee=12.0)),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const([1.3, 1.35, 1.4, 1.36, 1.32])),
        l3_runner=PrismQuantL3Adapter(
            evaluator=_spec_l3_const(sharpe_after_2x_slip=1.4, trials_sharpe_std=0.45),
            min_dsr=0.90,
        ),
        data_evidence=verify_data_path_for_air_gap(valid_csv),
    )

    # depth=0: 历史 1.0 + 当前 1.0 = 2.0 -> SR=1.4, n_obs=252, N=2 得 DSR=0.8773 < 0.90 失败！
    rec_d0 = funnel.execute(_mk_task("cur_d0", hid="H_d0", code="def s0(x): return x + 1", depth=0, data_path=str(valid_csv)), now_utc=t0)
    assert funnel.seen_l3_cumulative_n[-1] == 2.0
    assert rec_d0.status == TrialStatus.KILLED_L3.value
    assert rec_d0.kill_reason_code == "DSR_FAIL"
    assert rec_d0.dsr_score is not None and abs(rec_d0.dsr_score - 0.8773) < 1e-3
    assert ledger.get_cumulative_effective_n() == 2.0  # 无双计

    # depth=1: 历史 2.0 + 当前 1.5 = 3.5 -> 落账后总 N = 3.5（无双计）
    rec_d1 = funnel.execute(_mk_task("cur_d1", hid="H_d1", code="def s1(x): return x + 2", depth=1, data_path=str(valid_csv)), now_utc=t0)
    assert funnel.seen_l3_cumulative_n[-1] == 3.5
    assert rec_d1.effective_n_weight == 1.5
    assert ledger.get_cumulative_effective_n() == 3.5


# =============================================================================
# P1-2: DSR 真实偏度/峰度/trial std 生效，删除 n_obs 向上抬高至 10
# =============================================================================


def test_p1_2_dsr_real_moments_trial_std_and_no_n_obs_inflation() -> None:
    # 1) 数学验证：SR=1.4, n_obs=252, N=1 时，正态(0,3)为 0.9184 >= 0.90，而真实厚尾负偏(-2,12)为 0.8991 < 0.90
    d_norm = compute_deflated_sharpe_ratio(1.4, n_obs=252, n_trials=1, trials_sharpe_std=0.45, skewness=0.0, kurtosis=3.0)
    d_fat = compute_deflated_sharpe_ratio(1.4, n_obs=252, n_trials=1, trials_sharpe_std=0.45, skewness=-2.0, kurtosis=12.0)
    assert d_norm["dsr_prob"] >= 0.918
    assert d_fat["dsr_prob"] < 0.90
    assert abs(d_fat["dsr_prob"] - 0.8991) < 1e-3

    # 2) n_obs < 2 必须报错而非抬高至 10；短样本 n_obs=5 严格低于 n_obs=10
    with pytest.raises(ValueError, match="n_obs"):
        compute_deflated_sharpe_ratio(1.4, n_obs=1, n_trials=1)
    d_n5 = compute_deflated_sharpe_ratio(1.4, n_obs=5, n_trials=1)
    d_n10 = compute_deflated_sharpe_ratio(1.4, n_obs=10, n_trials=1)
    assert d_n5["n_obs"] == 5 and d_n10["n_obs"] == 10
    assert d_n5["dsr_prob"] < d_n10["dsr_prob"]

    # 3) 经 L3 适配器父进程门禁路径：缺矩/缺 trial_std/n_obs<2 均 fail-closed；厚尾负偏真实跨过 0.90 被拒
    l3_gate = PrismQuantL3Adapter(min_dsr=0.90)
    r_no_mom = l3_gate.evaluate_raw_output(
        {"sharpe_after_2x_slip": 1.4, "n_obs": 252, "trials_sharpe_std": 0.45, "cross_market_passed": True},
        cumulative_effective_n=1.0,
        slippage_multiplier=2.0,
        max_token_budget=100_000,
    )
    assert r_no_mom.passed is False and r_no_mom.kill_reason_code == "L3_MISSING_MOMENTS"

    r_no_std = l3_gate.evaluate_raw_output(
        {"sharpe_after_2x_slip": 1.4, "n_obs": 252, "skewness": 0.0, "kurtosis": 3.0, "cross_market_passed": True},
        cumulative_effective_n=1.0,
        slippage_multiplier=2.0,
        max_token_budget=100_000,
    )
    assert r_no_std.passed is False and r_no_std.kill_reason_code == "L3_MISSING_TRIAL_STD"

    r_short = l3_gate.evaluate_raw_output(
        {"sharpe_after_2x_slip": 1.4, "n_obs": 1, "skewness": 0.0, "kurtosis": 3.0, "trials_sharpe_std": 0.45, "cross_market_passed": True},
        cumulative_effective_n=1.0,
        slippage_multiplier=2.0,
        max_token_budget=100_000,
    )
    assert r_short.passed is False and r_short.kill_reason_code == "L3_INSUFFICIENT_OBS"

    r_fat = l3_gate.evaluate_raw_output(
        {
            "sharpe_after_2x_slip": 1.4,
            "n_obs": 252,
            "skewness": -2.0,
            "kurtosis": 12.0,
            "trials_sharpe_std": 0.45,
            "cross_market_passed": True,
        },
        cumulative_effective_n=1.0,
        slippage_multiplier=2.0,
        max_token_budget=100_000,
    )
    assert r_fat.passed is False and r_fat.kill_reason_code == "DSR_FAIL"
    assert abs(r_fat.metrics["dsr_score"] - 0.8991) < 1e-3


# =============================================================================
# P1-3: 旧账 legacy trials 默认进入全局 N（只计一次、不重复累加）
# =============================================================================


def test_p1_3_legacy_trials_included_once_in_global_n(tmp_path: Path) -> None:
    legacy_csv = tmp_path / "research" / "trials.csv"
    legacy_csv.parent.mkdir(parents=True, exist_ok=True)
    legacy_csv.write_text("id,name\n1,old_a\n2,old_b\n", encoding="utf-8")

    ledger = AppendOnlyTrialLedger(tmp_path / "research" / "edfs_trials.csv", legacy_trials_path=legacy_csv)
    ledger.append(
        TrialRecord(
            trial_id="new_1",
            batch_id="b",
            trigger_event="DATA_INGESTED",
            hypothesis_id="H1",
            parent_trial_id="",
            mutation_depth=0,
            max_stage_reached="L1",
            status=TrialStatus.KILLED_L1.value,
            kill_reason_code="FEE_DRAG",
            effective_n_weight=1.0,
            sharpe_raw=0.2,
            dsr_score=None,
            token_cost=0,
            timestamp_utc="2026-12-12T00:00:00Z",
            code_fingerprint="fp1",
        )
    )
    assert ledger.get_cumulative_effective_n() == 3.0
    # 重复调用幂等，绝不重复累计
    assert ledger.get_cumulative_effective_n() == 3.0

    # 通过 create_default_edfs_scheduler 在 tmp_path 同样自动计入 legacy 2 条 + 新账本 1 条 + 当前 1 条 = 4.0
    valid_csv = _make_valid_2024_csv(tmp_path, "valid_p13.csv")
    sched = create_default_edfs_scheduler(
        policy_path=DEFAULT_POLICY_PATH,
        repo_root=tmp_path,
        l1_evaluator=_spec_l1_const(2.2, trades=50, net_bps_after_fee=15.0),
        l2_perturbation_fn=_spec_l2_const([2.0, 2.1, 2.2, 2.1, 2.0]),
        l3_evaluator=_spec_l3_const(sharpe_after_2x_slip=2.2),
        data_evidence=verify_data_path_for_air_gap(valid_csv),
    )
    t0 = _now()
    sched.enqueue_event(
        TriggerEvent("ev_leg", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, {"tasks": [_mk_task("new_2", hid="H2", data_path=str(valid_csv))]})
    )
    sched.tick(now_utc=t0)
    assert sched.funnel.seen_l3_cumulative_n == [4.0]
    assert sched.ledger.get_cumulative_effective_n() == 4.0


# =============================================================================
# P1-4: 并发日 50 次上限与 Token 预算零 TOCTOU 竞态
# =============================================================================


def test_p1_4_concurrent_daily_l1_cap_and_shared_token_budget(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()

    # 场景 A: 预置 49 条当日权重>0，两线程用 Barrier 同步竞争第 50 个名额 -> 至多 1 个进入，最终记账 == 50
    ledger_path = tmp_path / "race_l1.csv"
    state_path = tmp_path / "race_l1.json"
    l_setup = AppendOnlyTrialLedger(ledger_path)
    for i in range(49):
        l_setup.append(
            TrialRecord(
                trial_id=f"pre_{i}",
                batch_id="b",
                trigger_event="DATA_INGESTED",
                hypothesis_id=f"H_pre_{i}",
                parent_trial_id="",
                mutation_depth=0,
                max_stage_reached="L1",
                status=TrialStatus.KILLED_L1.value,
                kill_reason_code="FEE_DRAG",
                effective_n_weight=1.0,
                sharpe_raw=0.1,
                dsr_score=None,
                token_cost=0,
                timestamp_utc="2026-12-12T06:00:00Z",
                code_fingerprint=f"fp_pre_{i}",
            )
        )

    valid_csv = _make_valid_2024_csv(tmp_path, "valid_p14.csv")
    valid_ev = verify_data_path_for_air_gap(valid_csv)
    start_barrier = threading.Barrier(2)
    entered_l1 = []
    tripped_errs = []

    def _worker_l1(idx: int) -> None:
        # 故意构造两个独立实例模拟跨实例/跨进程并发竞争
        l_inst = AppendOnlyTrialLedger(ledger_path)
        cb_inst = CircuitBreakers(policy, l_inst, state_path=state_path)
        slow_l1_spec = SandboxEvaluatorSpec.from_source(
            "import time\n"
            "def evaluate(task, fee_mult):\n"
            "    time.sleep(0.08)\n"
            "    return {'sharpe_raw': -0.1, 'trades': 40, 'net_bps_after_fee': -5.0}\n"
        )
        fn = FalsificationFunnel(
            policy=policy,
            ledger=l_inst,
            breakers=cb_inst,
            l0_runner=PrismQuantL0Adapter(),
            l1_runner=PrismQuantL1Adapter(evaluator=slow_l1_spec),
            l2_runner=PrismQuantL2Adapter(),
            l3_runner=PrismQuantL3Adapter(),
            data_evidence=valid_ev,
        )
        start_barrier.wait(timeout=5.0)
        try:
            fn.execute(
                _mk_task(f"race_{idx}", hid=f"Hr_{idx}", code=f"def r{idx}(x): return x + {idx}", data_path=str(valid_csv)),
                now_utc=t0,
            )
            if fn.stage_call_counts[FunnelStage.L1_FAST_SCREEN] > 0:
                entered_l1.append(idx)
        except CircuitBreakerTrippedError as err:
            tripped_errs.append(err)

    threads = [threading.Thread(target=_worker_l1, args=(k,)) for k in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert len(entered_l1) == 1
    assert len(tripped_errs) == 1
    assert l_setup.get_daily_l1_count("2026-12-12") == 50

    # 场景 B: 当日仅剩 1,000,000 Token，两并发试验同时到 L2/L3，分配到的预算之和不得重复花费同一份剩余额度
    tok_ledger_path = tmp_path / "race_tok.csv"
    tok_state_path = tmp_path / "race_tok.json"
    lt_setup = AppendOnlyTrialLedger(tok_ledger_path)
    lt_setup.append(
        TrialRecord(
            trial_id="pre_tok",
            batch_id="b",
            trigger_event="DATA_INGESTED",
            hypothesis_id="H_pre_tok",
            parent_trial_id="",
            mutation_depth=0,
            max_stage_reached="L3",
            status=TrialStatus.KILLED_L3.value,
            kill_reason_code="DSR_FAIL",
            effective_n_weight=1.0,
            sharpe_raw=0.5,
            dsr_score=0.4,
            token_cost=4_000_000,
            timestamp_utc="2026-12-12T06:00:00Z",
            code_fingerprint="fp_tok0",
        )
    )

    l2_barrier = threading.Barrier(2)
    l3_barrier = threading.Barrier(2)
    observed_l3_caps: list[int] = []
    cap_lock = threading.Lock()

    def _worker_tok(idx: int) -> None:
        l_inst = AppendOnlyTrialLedger(tok_ledger_path)
        cb_inst = CircuitBreakers(policy, l_inst, state_path=tok_state_path)
        orig_reserve = l_inst.reserve_stage_tokens

        def _synced_reserve(*args, **kwargs):
            share_pct = float(kwargs.get("share_pct", 0.0))
            if share_pct < 50.0:
                l2_barrier.wait(timeout=10.0)
                return orig_reserve(*args, **kwargs)
            rem, cap = orig_reserve(*args, **kwargs)
            with cap_lock:
                observed_l3_caps.append(cap)
            l3_barrier.wait(timeout=10.0)
            return rem, cap

        l_inst.reserve_stage_tokens = _synced_reserve  # type: ignore[method-assign]

        sync_l2_spec = SandboxEvaluatorSpec.from_source(
            "def evaluate(task, pct, *, max_token_budget):\n"
            "    return {'neighbor_sharpes': [1.9, 2.0, 2.1, 2.05, 1.95], 'token_cost': min(max_token_budget, 50_000)}\n"
        )
        sync_l3_spec = SandboxEvaluatorSpec.from_source(
            "def evaluate(task, sm, cap):\n"
            "    return {\n"
            "        'sharpe_after_2x_slip': 0.4,\n"
            "        'n_obs': 252,\n"
            "        'skewness': 0.0,\n"
            "        'kurtosis': 3.0,\n"
            "        'trials_sharpe_std': 0.45,\n"
            "        'cross_market_passed': True,\n"
            "        'token_cost': cap,\n"
            "    }\n"
        )

        fn = FalsificationFunnel(
            policy=policy,
            ledger=l_inst,
            breakers=cb_inst,
            l0_runner=PrismQuantL0Adapter(),
            l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(1.8, trades=60, net_bps_after_fee=20.0)),
            l2_runner=PrismQuantL2Adapter(perturbation_fn=sync_l2_spec),
            l3_runner=PrismQuantL3Adapter(evaluator=sync_l3_spec),
            data_evidence=valid_ev,
        )
        fn.execute(
            _mk_task(f"tok_race_{idx}", hid=f"Htr_{idx}", code=f"def rt{idx}(x): return x + {idx + 10}", data_path=str(valid_csv)),
            now_utc=t0,
        )

    t_tok = [threading.Thread(target=_worker_tok, args=(k,)) for k in range(2)]
    for th in t_tok:
        th.start()
    for th in t_tok:
        th.join()

    assert len(observed_l3_caps) == 2
    # 两线程花掉的总 Token 加上预置 4,000,000 绝不能超过 5,000,000
    assert lt_setup.get_daily_token_cost("2026-12-12") <= 5_000_000


# =============================================================================
# P1-5: 熔断状态损坏 fail-closed、写盘失败抛错、陈旧实例 enqueue 不得覆盖 TRIPPED
# =============================================================================


def test_p1_5_corrupt_state_persist_failure_and_stale_instance_protection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()

    # 1) 损坏状态文件 -> 新实例必须 fail-closed 视为已熔断并拒绝执行
    st_corrupt = tmp_path / "corrupt_state.json"
    cb_1 = CircuitBreakers(policy, AppendOnlyTrialLedger(tmp_path / "c1.csv"), state_path=st_corrupt)
    cb_1.trip("real_trip")
    st_corrupt.write_text("{corrupt", encoding="utf-8")

    cb_reloaded = CircuitBreakers(policy, AppendOnlyTrialLedger(tmp_path / "c1.csv"), state_path=st_corrupt)
    assert cb_reloaded.is_tripped is True
    with pytest.raises(CircuitBreakerTrippedError):
        cb_reloaded.check_pre_execution(_mk_task("t_corrupt"), now_utc=t0)

    # 2) 写盘失败必须抛错并保持内存 TRIPPED
    st_ro = tmp_path / "ro_state.json"
    cb_ro = CircuitBreakers(policy, AppendOnlyTrialLedger(tmp_path / "c2.csv"), state_path=st_ro)

    def _boom_replace(src, dst):
        raise PermissionError("disk read-only")

    monkeypatch.setattr(os, "replace", _boom_replace)
    with pytest.raises(PermissionError, match="disk read-only"):
        cb_ro.trip("disk_fail_trip")
    assert cb_ro._tripped is True  # 内存保持熔断
    monkeypatch.undo()

    # 3) A、B 两调度器实例并发存在：A trip 后，陈旧实例 B enqueue_event 绝不能覆盖磁盘 TRIPPED
    shared_ledger = tmp_path / "shared_edfs.csv"
    shared_state = tmp_path / "shared_state.json"

    def _make_sched():
        l_s = AppendOnlyTrialLedger(shared_ledger)
        cb_s = CircuitBreakers(policy, l_s, state_path=shared_state)
        fn_s = FalsificationFunnel(
            policy=policy,
            ledger=l_s,
            breakers=cb_s,
            l0_runner=PrismQuantL0Adapter(),
            l1_runner=PrismQuantL1Adapter(),
            l2_runner=PrismQuantL2Adapter(),
            l3_runner=PrismQuantL3Adapter(),
        )
        return EDFSScheduler(policy=policy, ledger=l_s, breakers=cb_s, funnel=fn_s)

    sched_a = _make_sched()
    sched_b = _make_sched()
    sched_a.breakers.trip("a_tripped_hard")
    sched_a.breakers.freeze_family("H_frozen_by_a")

    # 陈旧实例 B 只调用 enqueue_event，绝不能把 TRIPPED 或 frozen_families 抹掉
    sched_b.enqueue_event(TriggerEvent("ev_b", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0))

    sched_c = _make_sched()
    assert sched_c.breakers.is_tripped is True
    assert sched_c.breakers.is_family_frozen("H_frozen_by_a") is True
    assert sched_b.breakers.is_tripped is True


# =============================================================================
# P1-6: Token 硬预算阶段内即时拦截，超额禁止 CANDIDATE_PAPER，异常已花 Token 入账
# =============================================================================


def test_p1_6_token_hard_budget_immediate_trip_and_exception_token_accounting(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "l_p16.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "s_p16.json")

    valid_csv_p16 = _make_valid_2024_csv(tmp_path, "valid_p16.csv")
    valid_ev = verify_data_path_for_air_gap(valid_csv_p16)
    fn = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(2.0, trades=60, net_bps_after_fee=20.0)),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const([1.9, 2.0, 2.1, 2.05, 1.95])),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const(sharpe_after_2x_slip=2.2, token_cost=5_000_001)),
        data_evidence=valid_ev,
    )
    rec = fn.execute(_mk_task("t_over", hid="H_over", data_path=str(valid_csv_p16)), now_utc=t0)
    assert cb.is_tripped is True
    assert rec.status != TrialStatus.CANDIDATE_PAPER.value
    assert rec.kill_reason_code == "TOKEN_BUDGET_EXCEEDED"
    assert rec.token_cost == 5_000_001
    assert ledger.get_daily_token_cost("2026-12-12") == 5_000_001

    # 次日/下一次 check_pre_execution 仍为 TRIPPED
    next_day = datetime(2026, 12, 13, 8, 0, tzinfo=timezone.utc)
    with pytest.raises(CircuitBreakerTrippedError, match="TRIPPED"):
        cb.check_pre_execution(_mk_task("t_next", hid="H_next"), now_utc=next_day)

    # 异常抛错的 runner 已花 Token 必须入账不丢失
    l2 = AppendOnlyTrialLedger(tmp_path / "l_p16_exc.csv")
    cb2 = CircuitBreakers(policy, l2, state_path=tmp_path / "s_p16_exc.json")

    boom_l2_spec = SandboxEvaluatorSpec.from_source(
        "class _PartialBoomErr(RuntimeError):\n"
        "    def __init__(self, msg, token_cost):\n"
        "        super().__init__(msg)\n"
        "        self.token_cost = token_cost\n"
        "def evaluate(task, pct):\n"
        "    raise _PartialBoomErr('upstream timeout after spending tokens', token_cost=320_000)\n"
    )

    fn2 = FalsificationFunnel(
        policy=policy,
        ledger=l2,
        breakers=cb2,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(2.0, trades=60, net_bps_after_fee=20.0)),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=boom_l2_spec),
        l3_runner=PrismQuantL3Adapter(),
        data_evidence=valid_ev,
    )
    rec_err = fn2.execute(_mk_task("t_boom_tok", hid="H_boom_tok", data_path=str(valid_csv_p16)), now_utc=t0)
    assert rec_err.status == TrialStatus.ABORTED_ERROR.value
    assert rec_err.token_cost == 320_000
    assert l2.get_daily_token_cost("2026-12-12") == 320_000


# =============================================================================
# P1-7: trial_id 全局唯一幂等去重，重复写入绝不重复计 N 与日次数
# =============================================================================


def test_p1_7_ledger_trial_id_dedup_idempotent(tmp_path: Path) -> None:
    p = tmp_path / "l_p17.csv"
    ledger = AppendOnlyTrialLedger(p)
    rec = TrialRecord(
        trial_id="dup_tid",
        batch_id="b",
        trigger_event="DATA_INGESTED",
        hypothesis_id="H1",
        parent_trial_id="",
        mutation_depth=0,
        max_stage_reached="L1",
        status=TrialStatus.KILLED_L1.value,
        kill_reason_code="FEE_DRAG",
        effective_n_weight=1.0,
        sharpe_raw=0.1,
        dsr_score=None,
        token_cost=100,
        timestamp_utc="2026-12-12T06:00:00Z",
        code_fingerprint="fp1",
    )
    ledger.append(rec)
    ledger.append(rec)
    # 跨实例重复写同一 trial_id 同样幂等
    AppendOnlyTrialLedger(p).append(rec)

    assert len(ledger.read_all()) == 1
    assert ledger.get_cumulative_effective_n() == 1.0
    assert ledger.get_daily_l1_count("2026-12-12") == 1
    assert ledger.get_daily_token_cost("2026-12-12") == 100


# =============================================================================
# P1-8: pit_guard 缓存感知 CSV/Parquet 修改及 glob 新增文件
# =============================================================================


def test_p1_8_pit_guard_cache_invalidates_on_csv_parquet_and_glob_changes(tmp_path: Path) -> None:
    # 1) CSV 首次 2024 通过 -> 追加 2025-06-02 -> 再次调用必须抛 OutOfRange
    csv_p = tmp_path / "prices.csv"
    csv_p.write_text("date,val\n2024-12-30,1\n", encoding="utf-8")
    ensure_csv_dates(csv_p, ("date",))
    with csv_p.open("a", encoding="utf-8") as fh:
        fh.write("2025-06-02,2\n")
    with pytest.raises(OutOfRange):
        ensure_csv_dates(csv_p, ("date",))

    # 2) Parquet 首次 2024 通过 -> 覆写 2025 数据 -> 再次调用必须抛 OutOfRange
    pq_dir = tmp_path / "pq"
    pq_dir.mkdir()
    pq_a = pq_dir / "a.parquet"
    con = duckdb.connect()
    try:
        con.execute(f"COPY (SELECT DATE '2024-12-20' AS date, 1.0 AS v) TO '{pq_a.as_posix()}' (FORMAT PARQUET)")
        ensure_parquet_max(pq_a, column="date")
        ensure_glob_max(str(pq_dir / "*.parquet"), column="date")

        # 3) Glob 目录新增 2025 文件 -> 必须抛 OutOfRange
        pq_b = pq_dir / "b.parquet"
        con.execute(f"COPY (SELECT DATE '2025-06-01' AS date, 2.0 AS v) TO '{pq_b.as_posix()}' (FORMAT PARQUET)")
        with pytest.raises(OutOfRange):
            ensure_glob_max(str(pq_dir / "*.parquet"), column="date")

        # 4) 单文件 Parquet 覆写为 2025 -> 必须抛 OutOfRange
        con.execute(f"COPY (SELECT DATE '2025-05-01' AS date, 3.0 AS v) TO '{pq_a.as_posix()}' (FORMAT PARQUET)")
        with pytest.raises(OutOfRange):
            ensure_parquet_max(pq_a, column="date")
    finally:
        con.close()


# =============================================================================
# R1 (P0-3 残留): 手动/直接 Funnel 气隙锁严禁通过非白名单 ts_ms、伪造 actual_data_max_date 或空路径绕过
# =============================================================================


def test_r1_funnel_air_gap_blocks_ts_ms_csv_forged_actual_missing_date_and_empty_path(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "r1_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "r1_state.json")

    funnel = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(2.3, trades=60, net_bps_after_fee=22.0)),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const([2.0, 2.1, 2.3, 2.15, 2.05])),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const(sharpe_after_2x_slip=2.1)),
    )

    # 1) 非白名单列名 ts_ms 含 2025-06-01 (1748779200000 ms)，data_end_date=2024-12-31, actual=None -> 必须在 evaluator 前抛错
    csv_2025_ms = tmp_path / "bars_2025_ms.csv"
    csv_2025_ms.write_text("ts_ms,close\n1748779200000,120.0\n", encoding="utf-8")
    with pytest.raises(HoldoutAirGapError):
        funnel.execute(
            _mk_task("r1_ts_ms_none", hid="H_r1_a", end_date="2024-12-31", data_path=str(csv_2025_ms), actual_data_max_date=None),
            now_utc=t0,
        )

    # 2) 同一 2025 CSV，调用方伪造 actual_data_max_date="2024-12-31" -> 仍必须在 evaluator 前拒绝
    with pytest.raises(HoldoutAirGapError):
        funnel.execute(
            _mk_task("r1_ts_ms_forged", hid="H_r1_b", end_date="2024-12-31", data_path=str(csv_2025_ms), actual_data_max_date="2024-12-31"),
            now_utc=t0,
        )

    # 3) 文件存在但无任何日期/时间戳列 -> fail-closed 拒绝，绝不静默跳过
    csv_no_date = tmp_path / "no_date_col.csv"
    csv_no_date.write_text("idx,close\n1,100.0\n2,101.0\n", encoding="utf-8")
    with pytest.raises(HoldoutAirGapError):
        funnel.execute(
            _mk_task("r1_no_date", hid="H_r1_c", end_date="2024-12-31", data_path=str(csv_no_date)),
            now_utc=t0,
        )

    # 4) Parquet 非白名单 ts_ms 含 2025-06-01 -> 必须扫描并拒绝
    pq_2025 = tmp_path / "bars_2025_ms.parquet"
    con = duckdb.connect()
    try:
        con.execute(f"COPY (SELECT 1748779200000::BIGINT AS ts_ms, 120.0 AS close) TO '{pq_2025.as_posix()}' (FORMAT PARQUET)")
    finally:
        con.close()
    with pytest.raises(HoldoutAirGapError):
        funnel.execute(
            _mk_task("r1_pq_ms", hid="H_r1_pq", end_date="2024-12-31", data_path=str(pq_2025), actual_data_max_date="2024-12-31"),
            now_utc=t0,
        )

    # 5) 空 data_path 且无可信 VerifiedDataEvidence -> 拒绝进入 evaluator；手工伪造 VerifiedDataEvidence 同样拒绝
    with pytest.raises(HoldoutAirGapError):
        funnel.execute(
            _mk_task("r1_empty_path", hid="H_r1_d", end_date="2024-12-31", data_path="", actual_data_max_date="2024-12-31"),
            now_utc=t0,
        )
    fake_ev = VerifiedDataEvidence(
        source_kind="panel",
        max_utc_date=date(2024, 12, 1),
        source_fingerprint="forged",
        data_path=None,
        _signature="0" * 64,
    )
    with pytest.raises(HoldoutAirGapError):
        funnel.execute(
            _mk_task("r1_fake_ev", hid="H_r1_e", end_date="2024-12-31", data_path=""),
            now_utc=t0,
            data_evidence=fake_ev,
        )

    # 所有攻击路径均发生在 evaluator 之前：0 次调用、账本/日次数/N 全部保持为 0
    assert funnel.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 0
    assert funnel.stage_call_counts[FunnelStage.L2_ROBUSTNESS] == 0
    assert funnel.stage_call_counts[FunnelStage.L3_REDTEAM] == 0
    assert len(ledger.read_all()) == 0
    assert ledger.get_daily_l1_count("2026-12-12") == 0
    assert ledger.get_cumulative_effective_n() == 0.0

    # 6) TOCTOU 防护：签发合法 2024 文件凭证后，磁盘文件被追加 2025 行 -> 执行前重扫必须拦截
    csv_toctou = tmp_path / "toctou_bars.csv"
    csv_toctou.write_text("ts_ms,close\n1732924800000,100.0\n", encoding="utf-8")  # 2024-11-30 UTC
    ev_before = verify_data_path_for_air_gap(csv_toctou)
    with csv_toctou.open("a", encoding="utf-8") as fh:
        fh.write("1748779200000,125.0\n")  # 追加 2025-06-01
    with pytest.raises(HoldoutAirGapError):
        funnel.execute(
            _mk_task("r1_toctou", hid="H_r1_t", end_date="2024-12-31", data_path=""),
            now_utc=t0,
            data_evidence=ev_before,
        )
    assert funnel.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 0
    assert funnel.stage_call_counts[FunnelStage.L2_ROBUSTNESS] == 0
    assert funnel.stage_call_counts[FunnelStage.L3_REDTEAM] == 0

    # 7) 正向链路：合法 2024 ts_ms CSV 与合法 2024 面板凭证均可顺利走到 CANDIDATE_PAPER
    csv_2024_ms = tmp_path / "ok_2024_ms.csv"
    csv_2024_ms.write_text("ts_ms,close\n1732924800000,100.0\n", encoding="utf-8")
    rec_csv = funnel.execute(
        _mk_task("r1_ok_csv", hid="H_r1_ok_csv", code="def s_csv(x):\n    return x + 1\n", end_date="2024-12-31", data_path=str(csv_2024_ms)),
        now_utc=t0,
    )
    assert rec_csv.status == TrialStatus.CANDIDATE_PAPER.value
    assert funnel.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 1
    assert funnel.stage_call_counts[FunnelStage.L2_ROBUSTNESS] == 1
    assert funnel.stage_call_counts[FunnelStage.L3_REDTEAM] == 1

    panel_2024 = _make_panel_with_end_ts(int(datetime(2024, 12, 10, 0, 0, tzinfo=timezone.utc).timestamp()), n_bars=40, as_ms=True)
    panel_ev = verify_panel_for_air_gap(panel_2024)
    rec_panel = funnel.execute(
        _mk_task("r1_ok_panel", hid="H_r1_ok_panel", code="def s_pan(x):\n    return x + 2\n", end_date="2024-12-31", data_path=""),
        now_utc=t0,
        data_evidence=panel_ev,
    )
    assert rec_panel.status == TrialStatus.CANDIDATE_PAPER.value
    assert funnel.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 2
    assert funnel.stage_call_counts[FunnelStage.L2_ROBUSTNESS] == 2
    assert funnel.stage_call_counts[FunnelStage.L3_REDTEAM] == 2


# =============================================================================
# R2 (P0-4 残留): 追加未使用顶层 helper 不得重置家族、深度或绕过 FROZEN
# =============================================================================


def test_r2_fingerprint_prunes_unused_top_level_helpers_and_blocks_frozen_bypass(tmp_path: Path) -> None:
    base = "def alpha(price):\n    tmp = price * 2 + 1\n    return tmp\n"
    clone_poc = base + "\n\ndef _unused_top_level_helper():\n    return None\n"
    clone_arbitrary_noop = base + "\n\ndef totally_random_name_noop(a, b):\n    pass\n"
    clone_leading_priv = "def _dead_cluster_a():\n    return _dead_cluster_b()\n\ndef _dead_cluster_b():\n    return 42\n\n" + base
    clone_priv_complex = base + "\n\ndef _sneaky_helper(z):\n    val = z * 999 + 7\n    return val\n"
    diff_semantic = "def alpha(price):\n    tmp = price * 2 + 1\n    return tmp + 1\n"

    fp_base = canonical_code_fingerprint(base)
    assert fp_base == canonical_code_fingerprint(clone_poc)
    assert fp_base == canonical_code_fingerprint(clone_arbitrary_noop)
    assert fp_base == canonical_code_fingerprint(clone_leading_priv)
    assert fp_base == canonical_code_fingerprint(clone_priv_complex)
    # 真正有语义改动的代码必须保持不同指纹
    assert fp_base != canonical_code_fingerprint(diff_semantic)

    # 完整复现路径：账本已有 H_family(depth=2, weight=1.5) 且 FROZEN，提交新 H_clone(depth=0, parent=None) 必须被拒且不调用 evaluator
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "r2_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "r2_state.json")
    ledger.append(
        TrialRecord(
            trial_id="r2_orig_d2",
            batch_id="b",
            trigger_event="MANUAL_HYPOTHESIS",
            hypothesis_id="H_family",
            parent_trial_id="r2_orig_d1",
            mutation_depth=2,
            max_stage_reached="L3",
            status=TrialStatus.KILLED_L3.value,
            kill_reason_code="DSR_FAIL",
            effective_n_weight=1.5,
            sharpe_raw=0.9,
            dsr_score=0.4,
            token_cost=0,
            timestamp_utc="2026-12-12T00:00:00Z",
            code_fingerprint=fp_base,
        )
    )
    cb.freeze_family("H_family")

    valid_csv = _make_valid_2024_csv(tmp_path, "valid_r2.csv")
    funnel = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(2.2, trades=60, net_bps_after_fee=20.0)),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const([1.9, 2.0, 2.1, 2.05, 1.95])),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const(sharpe_after_2x_slip=2.0)),
        data_evidence=verify_data_path_for_air_gap(valid_csv),
    )

    for idx, sneaky_code in enumerate((clone_poc, clone_arbitrary_noop, clone_leading_priv, clone_priv_complex)):
        with pytest.raises(CircuitBreakerTrippedError, match="FROZEN"):
            funnel.execute(
                _mk_task(
                    f"r2_clone_{idx}",
                    hid=f"H_clone_{idx}",
                    code=sneaky_code,
                    depth=0,
                    parent_trial_id=None,
                    data_path=str(valid_csv),
                ),
                now_utc=t0,
            )

    assert funnel.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 0
    assert len(ledger.read_all()) == 1
    assert ledger.read_all()[0].hypothesis_id == "H_family"
    assert cb.is_family_frozen("H_family") is True

    # 真正语义不同的策略代码不会被误归并冻结，可正常执行
    rec_diff = funnel.execute(
        _mk_task("r2_diff_ok", hid="H_truly_new", code=diff_semantic, depth=0, data_path=str(valid_csv)),
        now_utc=t0,
    )
    assert funnel.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 1
    assert rec_diff.hypothesis_id == "H_truly_new"
    assert rec_diff.mutation_depth == 0


# =============================================================================
# R3 (P1-7 残留): 重用 trial_id（含 KILLED_L0 及并发同 ID）必须在 evaluator 前拒绝，禁止 no-op 返回成功
# =============================================================================


def test_r3_duplicate_trial_id_replay_and_concurrency_blocked_before_evaluators(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    valid_csv = _make_valid_2024_csv(tmp_path, "valid_r3.csv")
    valid_ev = verify_data_path_for_air_gap(valid_csv)

    ledger = AppendOnlyTrialLedger(tmp_path / "r3_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "r3_state.json")
    l3_spec = _spec_l3_const(sharpe_after_2x_slip=2.1)

    fn = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(2.3, trades=60, net_bps_after_fee=20.0)),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const([2.0, 2.1, 2.2, 2.1, 2.0])),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_spec),
        data_evidence=valid_ev,
    )

    # 1) 先用 replay_free 提交含 shift(periods=-1) 的策略 -> KILLED_L0, weight=0
    rec0 = fn.execute(
        _mk_task("replay_free", hid="H_r3_0", code="def bad(df):\n    return df['close'].shift(periods=-1)\n", data_path=str(valid_csv)),
        now_utc=t0,
    )
    assert rec0.status == TrialStatus.KILLED_L0.value
    assert rec0.effective_n_weight == 0.0
    assert len(ledger.read_all()) == 1

    # 2) 连续 3 次重用同一 trial_id 提交正常策略 -> 每次必须在 evaluator 前抛 DuplicateTrialIdError
    for i in range(3):
        with pytest.raises(DuplicateTrialIdError):
            fn.execute(
                _mk_task("replay_free", hid=f"H_r3_replay_{i}", code=f"def ok_{i}(x):\n    return x + {i + 1}\n", data_path=str(valid_csv)),
                now_utc=t0,
            )

    assert fn.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 0
    assert fn.stage_call_counts[FunnelStage.L2_ROBUSTNESS] == 0
    assert fn.stage_call_counts[FunnelStage.L3_REDTEAM] == 0
    assert len(ledger.read_all()) == 1
    assert ledger.read_all()[0].status == TrialStatus.KILLED_L0.value
    assert ledger.get_daily_l1_count("2026-12-12") == 0
    assert ledger.get_cumulative_effective_n() == 0.0
    assert cb.is_tripped is False
    # 确认无残留 reservation
    assert ledger._read_reservations_unlocked() == {}

    # 3) commit_and_release_reservation 对重复 ID 必须返回 False 且释放预占
    assert ledger.commit_and_release_reservation(rec0) is False
    assert ledger._read_reservations_unlocked() == {}

    # 4) 并发提交同一个新 trial_id：恰好 1 个成功执行落账，另 1 个在 evaluator 前抛 DuplicateTrialIdError
    race_ledger_p = tmp_path / "r3_race.csv"
    race_state_p = tmp_path / "r3_race.json"
    race_barrier = threading.Barrier(2)
    race_eval_calls = []
    race_ok = []
    race_dup_errs = []

    slow_l1_spec = SandboxEvaluatorSpec.from_source(
        "import time\n"
        "def evaluate(task, fee_mult):\n"
        "    time.sleep(0.08)\n"
        "    return {'sharpe_raw': 2.2, 'trades': 60, 'net_bps_after_fee': 20.0}\n"
    )

    def _race_worker(idx: int) -> None:
        l_w = AppendOnlyTrialLedger(race_ledger_p)
        cb_w = CircuitBreakers(policy, l_w, state_path=race_state_p)
        fn_w = FalsificationFunnel(
            policy=policy,
            ledger=l_w,
            breakers=cb_w,
            l0_runner=PrismQuantL0Adapter(),
            l1_runner=PrismQuantL1Adapter(evaluator=slow_l1_spec),
            l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const([1.9, 2.0, 2.1, 2.05, 1.95])),
            l3_runner=PrismQuantL3Adapter(evaluator=l3_spec),
            data_evidence=valid_ev,
        )
        race_barrier.wait(timeout=5.0)
        try:
            r = fn_w.execute(
                _mk_task("race_same_tid", hid=f"H_race_{idx}", code=f"def r_{idx}(x):\n    return x + {idx + 5}\n", data_path=str(valid_csv)),
                now_utc=t0,
            )
            race_ok.append(r)
            if fn_w.stage_call_counts[FunnelStage.L1_FAST_SCREEN] > 0:
                race_eval_calls.append(idx)
        except DuplicateTrialIdError as err:
            race_dup_errs.append(err)

    ths = [threading.Thread(target=_race_worker, args=(i,)) for i in range(2)]
    for th in ths:
        th.start()
    for th in ths:
        th.join()

    assert len(race_ok) == 1
    assert len(race_dup_errs) == 1
    assert len(race_eval_calls) == 1
    race_check = AppendOnlyTrialLedger(race_ledger_p)
    assert len(race_check.read_all()) == 1
    assert race_check.get_daily_l1_count("2026-12-12") == 1
    assert race_check._read_reservations_unlocked() == {}


# =============================================================================
# R4 (P1-4 / P1-5 残留): record_error 单锁原子递增不丢更新；并发 record_success 不得覆盖 TRIPPED
# =============================================================================


def test_r4_concurrent_record_error_atomic_counter_and_success_cannot_clear_trip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import quant_system.research_os.edfs.breakers as breakers_mod

    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    ledger_p = tmp_path / "r4_ledger.csv"
    state_p = tmp_path / "r4_state.json"

    # 1) 3 个独立 CircuitBreakers 实例从空状态并发调用 record_error：
    #    - 即使对 _sync_from_disk_locked 安装 Barrier(3) 陷阱（旧代码会 100% 落入读后竞态窗口丢更新），
    #      新实现全程在单次 reentrant_file_lock 内原子读-增-写，绝不丢更新且恰好 1 个调用抛 CircuitBreakerTrippedError。
    cbs = [CircuitBreakers(policy, AppendOnlyTrialLedger(ledger_p), state_path=state_p) for _ in range(3)]
    stale_sync_trap = threading.Barrier(3)
    for inst in cbs:
        orig_sync = inst._sync_from_disk_locked

        def _trapped_sync(orig=orig_sync) -> None:
            orig()
            stale_sync_trap.wait(timeout=2.0)

        inst._sync_from_disk_locked = _trapped_sync  # type: ignore[method-assign]

    start_barrier = threading.Barrier(3)
    tripped_raised: list[CircuitBreakerTrippedError] = []
    other_errors: list[BaseException] = []
    res_lock = threading.Lock()

    def _err_worker(inst: CircuitBreakers, idx: int) -> None:
        start_barrier.wait(timeout=5.0)
        try:
            inst.record_error(f"concurrent_err_{idx}")
        except CircuitBreakerTrippedError as err:
            with res_lock:
                tripped_raised.append(err)
        except BaseException as exc:  # noqa: BLE001
            with res_lock:
                other_errors.append(exc)

    threads = [threading.Thread(target=_err_worker, args=(inst, idx)) for idx, inst in enumerate(cbs)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert other_errors == []
    assert len(tripped_raised) == 1

    reloaded = CircuitBreakers(policy, AppendOnlyTrialLedger(ledger_p), state_path=state_p)
    assert reloaded.consecutive_errors == 3
    assert reloaded.is_tripped is True

    # 2) 验证单次 record_error 仅获取一次文件锁（读 -> +1 -> 写 严格在同一临界区内）
    state_p2 = tmp_path / "r4_single_lock.json"
    cb_lock_check = CircuitBreakers(policy, AppendOnlyTrialLedger(tmp_path / "r4_l2.csv"), state_path=state_p2)
    lock_entries = 0
    orig_lock_fn = breakers_mod.reentrant_file_lock

    def _spy_lock(p):
        nonlocal lock_entries
        lock_entries += 1
        return orig_lock_fn(p)

    monkeypatch.setattr(breakers_mod, "reentrant_file_lock", _spy_lock)
    cb_lock_check.record_error("single_lock_err")
    assert lock_entries == 1
    monkeypatch.undo()

    # 3) 熔断后并发/陈旧实例调用 record_success 绝不能清除 TRIPPED 或清零 consecutive_errors
    stale_ok_inst = CircuitBreakers(policy, AppendOnlyTrialLedger(ledger_p), state_path=state_p)
    # 模拟未同步的陈旧内存态
    stale_ok_inst._tripped = False
    stale_ok_inst._consecutive_errors = 1
    stale_ok_inst.record_success()

    reloaded_after_success = CircuitBreakers(policy, AppendOnlyTrialLedger(ledger_p), state_path=state_p)
    assert reloaded_after_success.is_tripped is True
    assert reloaded_after_success.consecutive_errors == 3


# =============================================================================
# 二审红队深度加固回归（R1–R4 全部深层旁路与边界条件）
# =============================================================================


def test_r1_deep_audit_edge_bypasses_and_policy_path_precedence(tmp_path: Path) -> None:
    import json as _json

    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "r1d_l.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "r1d_s.json")

    fn = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(2.0, trades=50, net_bps_after_fee=15.0)),
        l2_runner=PrismQuantL2Adapter(),
        l3_runner=PrismQuantL3Adapter(),
    )

    # 1) sealed_oos 标记经目录或 verify_data_path_for_air_gap 全路径拦截
    soos_dir = tmp_path / "parent_dir" / "sealed_oos"
    soos_dir.mkdir(parents=True)
    soos_csv = soos_dir / "bars_2024.csv"
    soos_csv.write_text("date,close\n2024-12-01,100.0\n", encoding="utf-8")
    with pytest.raises(HoldoutAirGapError):
        fn.execute(_mk_task("r1d_soos_dir", end_date="2024-12-31", data_path=str(soos_dir.parent)), now_utc=t0)
    with pytest.raises(HoldoutAirGapError):
        verify_data_path_for_air_gap(soos_csv)

    # 2) 诱饵 VerifiedDataEvidence 不得为非空未知/远端 data_path 背书
    valid_csv = _make_valid_2024_csv(tmp_path, "decoy_2024.csv")
    decoy_ev = verify_data_path_for_air_gap(valid_csv)
    with pytest.raises(HoldoutAirGapError):
        fn.execute(
            _mk_task("r1d_decoy_s3", end_date="2024-12-31", data_path="s3://prod/bars_2025.parquet"),
            now_utc=t0,
            data_evidence=decoy_ev,
        )

    # 3) 面板签发后原地追加 2025 bar (TOCTOU) + t=0 遮蔽 ts + 非时间键 ms epoch 全部拦截
    panel_mut = {"BTC": [{"t": 1732924800, "c": 100.0}]}
    ev_panel = verify_panel_for_air_gap(panel_mut)
    panel_mut["BTC"].append({"t": 1748779200, "c": 120.0})  # 签发后追加 2025-06-01
    with pytest.raises(HoldoutAirGapError):
        fn.execute(_mk_task("r1d_panel_mut", end_date="2024-12-31", data_path=""), now_utc=t0, data_evidence=ev_panel)

    with pytest.raises(HoldoutAirGapError):
        ev_t0 = verify_panel_for_air_gap({"BTC": [{"t": 1732924800}, {"t": 0, "ts": 1748779200}]})
        fn.execute(_mk_task("r1d_t0_shadow", end_date="2024-12-31", data_path=""), now_utc=t0, data_evidence=ev_t0)

    with pytest.raises(HoldoutAirGapError):
        ev_bx = verify_panel_for_air_gap({"BTC": [{"t": 1732924800, "bar_x": 1748779200000}]})
        fn.execute(_mk_task("r1d_bar_x", end_date="2024-12-31", data_path=""), now_utc=t0, data_evidence=ev_bx)

    # 4) 带时区偏移的 data_end_date (2024-12-31T20:00:00-08:00 == 2025-01-01 UTC) 必须拦截
    with pytest.raises(HoldoutAirGapError):
        fn.execute(_mk_task("r1d_tz_end", end_date="2024-12-31T20:00:00-08:00", data_path=str(valid_csv)), now_utc=t0)

    # 5) UTF-8 BOM 无表头 CSV、分号分隔 CSV、JSON dict key 日期、目录未知后缀 .tsv 全部拦截
    bom_csv = tmp_path / "bom_nohdr.csv"
    bom_csv.write_bytes(b"\xef\xbb\xbf2025-06-01,120.0\n2024-12-01,100.0\n")
    with pytest.raises(HoldoutAirGapError):
        fn.execute(_mk_task("r1d_bom", end_date="2024-12-31", data_path=str(bom_csv)), now_utc=t0)

    semi_csv = tmp_path / "semi.csv"
    semi_csv.write_text("date;close\n2025-06-01;120.0\n2024-12-01,100.0\n", encoding="utf-8")
    with pytest.raises(HoldoutAirGapError):
        fn.execute(_mk_task("r1d_semi", end_date="2024-12-31", data_path=str(semi_csv)), now_utc=t0)

    key_json = tmp_path / "dict_keys.json"
    key_json.write_text(_json.dumps({"2024-12-01": {"d": "2024-12-01"}, "2025-06-01": {"close": 120}}), encoding="utf-8")
    with pytest.raises(HoldoutAirGapError):
        fn.execute(_mk_task("r1d_json_key", end_date="2024-12-31", data_path=str(key_json)), now_utc=t0)

    tsv_dir = tmp_path / "dir_with_tsv"
    tsv_dir.mkdir()
    (tsv_dir / "ok.csv").write_text("date,close\n2024-12-01,100.0\n", encoding="utf-8")
    (tsv_dir / "hidden.tsv").write_text("date\tclose\n2025-06-01\t120.0\n", encoding="utf-8")
    with pytest.raises(HoldoutAirGapError):
        fn.execute(_mk_task("r1d_dir_tsv", end_date="2024-12-31", data_path=str(tsv_dir)), now_utc=t0)

    # 6) Parquet 混合时间单位(ms+ns)、NaN 混 2025、>5000 行字符串列藏 2025、TIMESTAMPTZ 跨日、含 TIME 列
    con = duckdb.connect()
    try:
        pq_mix = tmp_path / "mix_units.parquet"
        con.execute(
            f"COPY (SELECT unnest([1735603200000::BIGINT, 1748779200000::BIGINT, 1735603200000000000::BIGINT]) AS ts) TO '{pq_mix.as_posix()}' (FORMAT PARQUET)"
        )
        with pytest.raises(HoldoutAirGapError):
            fn.execute(_mk_task("r1d_pq_mix", end_date="2024-12-31", data_path=str(pq_mix)), now_utc=t0)

        pq_nan = tmp_path / "nan_2025.parquet"
        con.execute(
            f"COPY (SELECT unnest([1735603200000.0, 1748779200000.0, CAST('NaN' AS DOUBLE)]) AS ts) TO '{pq_nan.as_posix()}' (FORMAT PARQUET)"
        )
        with pytest.raises(HoldoutAirGapError):
            fn.execute(_mk_task("r1d_pq_nan", end_date="2024-12-31", data_path=str(pq_nan)), now_utc=t0)

        pq_str5100 = tmp_path / "str_5100.parquet"
        con.execute(
            f"COPY (SELECT CASE WHEN i = 5050 THEN '2025-06-01' ELSE '2024-01-01' END AS d, i FROM range(5100) t(i)) TO '{pq_str5100.as_posix()}' (FORMAT PARQUET)"
        )
        with pytest.raises(HoldoutAirGapError):
            fn.execute(_mk_task("r1d_pq_5100", end_date="2024-12-31", data_path=str(pq_str5100)), now_utc=t0)

        pq_time_col = tmp_path / "has_time_col.parquet"
        con.execute(
            f"COPY (SELECT DATE '2024-12-10' AS d, TIME '12:30:00' AS tod, TIMESTAMPTZ '2025-01-01 02:00:00+00:00' AS utc_ts) TO '{pq_time_col.as_posix()}' (FORMAT PARQUET)"
        )
        with pytest.raises(HoldoutAirGapError):
            fn.execute(_mk_task("r1d_pq_tz", end_date="2024-12-31", data_path=str(pq_time_col)), now_utc=t0)
    finally:
        con.close()

    assert fn.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 0

    # 7) adapters.create_default_edfs_scheduler 显式传入 policy_path 时不得被空 repo_root 覆盖
    custom_yaml = tmp_path / "custom_policy.yaml"
    base_yaml = DEFAULT_POLICY_PATH.read_text(encoding="utf-8")
    custom_yaml.write_text(base_yaml.replace("max_daily_l1_trials: 50", "max_daily_l1_trials: 12"), encoding="utf-8")
    sched_custom = create_default_edfs_scheduler(policy_path=custom_yaml, repo_root=tmp_path / "empty_root")
    assert sched_custom.policy.breakers.max_daily_l1_trials == 12


def test_r2_deep_audit_imports_scope_decoy_and_multihop_frozen(tmp_path: Path) -> None:
    # 1) 防灾难性回归：带 import 或顶层常量赋值的两条不同策略绝不能被剪空碰撞
    s_imp_a = "import numpy as np\ndef strat_mom(x):\n    return np.mean(x) * 2\n"
    s_imp_b = "import numpy as np\ndef strat_mr(x):\n    return -np.std(x) / 5\n"
    assert canonical_code_fingerprint(s_imp_a) != canonical_code_fingerprint(s_imp_b)

    s_const_a = "K = 2\ndef strat_mom(x):\n    return x * K\n"
    s_const_b = "K = 2\ndef strat_mr(x):\n    return -x / K + 999\n"
    assert canonical_code_fingerprint(s_const_a) != canonical_code_fingerprint(s_const_b)

    # 2) 与形参同名死函数 def x(): pass、改顶层入口名、死类、局部死环/解包/分支/注解全部归一化命中同指纹
    base = "def sig(x):\n    return x * 0.5\n"
    fp_base = canonical_code_fingerprint(base)
    for variant in (
        base + "\ndef x():\n    pass\n",
        "def sig_renamed_v2(y: float) -> float:\n    a = 1\n    a = a\n    _u, _v = 1, 2\n    if False:\n        return 999\n    assert True\n    return y * 0.5\n",
        base + "\nclass Dummy:\n    pass\n",
        base + "\n@(lambda f: f)\ndef decoy_dec():\n    v = 1\n    return v\n",
        "import math\n" + base,
    ):
        assert canonical_code_fingerprint(variant) == fp_base

    # 3) 带参非空壳未调用顶层诱饵函数 def decoy(a): return a + 1 + 多跳父链中间节点冻结 + fp_hit 遮蔽冻结父链，全部被拦
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "r2d_l.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "r2d_s.json")
    ledger.append(
        TrialRecord(
            trial_id="t_root",
            batch_id="b",
            trigger_event="MANUAL_HYPOTHESIS",
            hypothesis_id="H_root",
            parent_trial_id="",
            mutation_depth=0,
            max_stage_reached="L1",
            status=TrialStatus.KILLED_L1.value,
            kill_reason_code="FEE_DRAG",
            effective_n_weight=1.0,
            sharpe_raw=0.5,
            dsr_score=None,
            token_cost=0,
            timestamp_utc="2026-12-12T00:00:00Z",
            code_fingerprint=fp_base,
        )
    )
    ledger.append(
        TrialRecord(
            trial_id="t_mid",
            batch_id="b",
            trigger_event="MANUAL_HYPOTHESIS",
            hypothesis_id="H_mid",
            parent_trial_id="t_root",
            mutation_depth=1,
            max_stage_reached="L1",
            status=TrialStatus.KILLED_L1.value,
            kill_reason_code="FEE_DRAG",
            effective_n_weight=1.5,
            sharpe_raw=0.5,
            dsr_score=None,
            token_cost=0,
            timestamp_utc="2026-12-12T01:00:00Z",
            code_fingerprint=canonical_code_fingerprint("def mid(x):\n    return x * 0.7\n"),
        )
    )
    cb.freeze_family("H_mid")

    valid_csv = _make_valid_2024_csv(tmp_path, "valid_r2d.csv")
    # 3a) 多跳父链中间节点 H_mid 已冻结，即使根节点 H_root 未冻结也必须拦截
    with pytest.raises(CircuitBreakerTrippedError, match="FROZEN"):
        cb.check_pre_execution(
            _mk_task("t_child_mid", hid="H_new", code="def leaf(x):\n    return x * 0.9\n", parent_trial_id="t_mid", data_path=str(valid_csv)),
            now_utc=t0,
        )
    # 3b) 即使代码命中未冻结的 H_root 指纹（fp_hit 遮蔽），只要 parent_trial_id 链上含已冻结 H_mid 也必须拦截
    with pytest.raises(CircuitBreakerTrippedError, match="FROZEN"):
        cb.check_pre_execution(
            _mk_task("t_child_shadow", hid="H_new2", code=base, parent_trial_id="t_mid", data_path=str(valid_csv)),
            now_utc=t0,
        )
    # 3c) 冻结 H_root 后，追加带参非空壳诱饵函数 def decoy(a): return a + 1 经子指纹归并仍必须拦截
    cb.freeze_family("H_root")
    decoy_non_trivial = base + "\ndef decoy(a):\n    return a + 1\n"
    with pytest.raises(CircuitBreakerTrippedError, match="FROZEN"):
        cb.check_pre_execution(
            _mk_task("t_decoy_arg", hid="H_brand_new", code=decoy_non_trivial, depth=0, data_path=str(valid_csv)),
            now_utc=t0,
        )


def test_r3_deep_audit_concurrency_order_reservation_leak_and_midflight_dup(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    valid_csv = _make_valid_2024_csv(tmp_path, "valid_r3d.csv")
    valid_ev = verify_data_path_for_air_gap(valid_csv)

    # 1) 并发同 ID + 恶意 depth=3 必须先抛 DuplicateTrialIdError 且绝不冻结无辜家族 H_victim
    l_p = tmp_path / "r3d_order.csv"
    s_p = tmp_path / "r3d_order.json"
    led = AppendOnlyTrialLedger(l_p)
    cb = CircuitBreakers(policy, led, state_path=s_p)
    ok, _ = led.acquire_execution_slot("active_tid", "2026-12-12", max_daily_l1=50, max_daily_tokens=5_000_000)
    assert ok is True
    with pytest.raises(DuplicateTrialIdError):
        cb.check_pre_execution(
            _mk_task("active_tid", hid="H_victim", depth=3, data_path=str(valid_csv)),
            now_utc=t0,
            data_evidence=valid_ev,
            require_verified_data=True,
            reserve_quota=True,
        )
    assert cb.is_family_frozen("H_victim") is False
    led.release_reservation("active_tid")

    # 2) task.params=None 异常绝不能泄漏 .reservations.json 槽位
    fn = FalsificationFunnel(
        policy=policy,
        ledger=led,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(),
        l2_runner=PrismQuantL2Adapter(),
        l3_runner=PrismQuantL3Adapter(),
        data_evidence=valid_ev,
    )
    bad_params_task = HypothesisTask(
        trial_id="no_leak_tid",
        batch_id="b",
        hypothesis_id="H_nl",
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code="def a(x):\n    return x\n",
        params=None,  # type: ignore[arg-type]
        data_end_date="2024-12-31",
        data_path=str(valid_csv),
    )
    rec_nl = fn.execute(bad_params_task, now_utc=t0)
    assert rec_nl.status == TrialStatus.ABORTED_ERROR.value
    assert led._read_reservations_unlocked() == {}

    # 3) reserve_stage_tokens 遇 L1 期间外部并发落账同 trial_id 时必须立即抛 DuplicateTrialIdError 且零烧 Token
    l_mid = AppendOnlyTrialLedger(tmp_path / "r3d_mid.csv")
    cb_mid = CircuitBreakers(policy, l_mid, state_path=tmp_path / "r3d_mid.json")
    orig_reserve_mid = l_mid.reserve_stage_tokens

    def _inject_external_dup_before_l2(trial_id: str, *args, **kwargs):
        # 模拟外部独立进程在 L1 完成期间向账本并发落账同一 trial_id（绝不在沙箱 L1 内违规写控制文件）
        l_mid.append(
            TrialRecord(
                trial_id=trial_id,
                batch_id="b_ext",
                trigger_event="MANUAL_HYPOTHESIS",
                hypothesis_id="H_ext",
                parent_trial_id="",
                mutation_depth=0,
                max_stage_reached="L1",
                status=TrialStatus.KILLED_L1.value,
                kill_reason_code="EXT",
                effective_n_weight=1.0,
                sharpe_raw=0.1,
                dsr_score=None,
                token_cost=0,
                timestamp_utc="2026-12-12T08:00:00Z",
                code_fingerprint="fp_ext",
            )
        )
        return orig_reserve_mid(trial_id, *args, **kwargs)

    l_mid.reserve_stage_tokens = _inject_external_dup_before_l2  # type: ignore[method-assign]

    fn_mid = FalsificationFunnel(
        policy=policy,
        ledger=l_mid,
        breakers=cb_mid,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(2.0, trades=60, net_bps_after_fee=20.0)),
        l2_runner=PrismQuantL2Adapter(
            perturbation_fn=SandboxEvaluatorSpec.from_source(
                "def evaluate(task, pct):\n"
                "    return {'neighbor_sharpes': [1.9, 2.0, 2.1, 2.05, 1.95], 'token_cost': 10_000}\n"
            )
        ),
        l3_runner=PrismQuantL3Adapter(),
        data_evidence=valid_ev,
    )
    with pytest.raises(DuplicateTrialIdError):
        fn_mid.execute(_mk_task("mid_dup_tid", hid="H_md", data_path=str(valid_csv)), now_utc=t0)
    assert fn_mid.stage_call_counts[FunnelStage.L2_ROBUSTNESS] == 0
    assert l_mid._read_reservations_unlocked() == {}


def test_r4_deep_audit_negative_epoch_transactional_reset_and_state_seq(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json as _json

    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    l_p = tmp_path / "r4d_l.csv"

    # 1) 磁盘 reset_epoch=-1、consecutive_errors="oops"、consecutive_errors=True 全部必须 fail-closed 视为 TRIPPED
    for idx, bad_payload in enumerate([
        {"tripped": True, "trip_reason": "real_trip", "consecutive_errors": 99, "reset_epoch": -1, "frozen_families": ["H_froz"]},
        {"tripped": False, "consecutive_errors": "oops", "reset_epoch": 0},
        {"tripped": False, "consecutive_errors": True, "reset_epoch": 0},
    ]):
        st = tmp_path / f"bad_st_{idx}.json"
        st.write_text(_json.dumps(bad_payload), encoding="utf-8")
        cb_bad = CircuitBreakers(policy, AppendOnlyTrialLedger(l_p), state_path=st)
        assert cb_bad.is_tripped is True

    # 2) reset_breaker 写盘失败绝不污染内存 _tripped/_reset_epoch，随后 persist_trigger_state 绝不擦除磁盘 TRIPPED
    st_tx = tmp_path / "tx_reset.json"
    cb_tx = CircuitBreakers(policy, AppendOnlyTrialLedger(l_p), state_path=st_tx)
    cb_tx.trip("hard_trip")

    def _boom_replace(src, dst):
        raise PermissionError("disk_ro")

    monkeypatch.setattr(os, "replace", _boom_replace)
    with pytest.raises(PermissionError):
        cb_tx.reset_breaker(operator_note="attempt_during_ro")
    monkeypatch.undo()
    assert cb_tx.is_tripped is True
    cb_tx.persist_trigger_state({"debounced": 1})
    assert CircuitBreakers(policy, AppendOnlyTrialLedger(l_p), state_path=st_tx).is_tripped is True

    # 3) 陈旧实例在另一实例 reset_breaker() 之后调用 freeze_family()，绝不复活旧 TRIPPED
    st_res = tmp_path / "stale_freeze.json"
    cb_a = CircuitBreakers(policy, AppendOnlyTrialLedger(l_p), state_path=st_res)
    cb_b = CircuitBreakers(policy, AppendOnlyTrialLedger(l_p), state_path=st_res)
    cb_a.trip("old_err")
    assert cb_b.is_tripped is True  # b 缓存了旧 TRIPPED
    cb_a.reset_breaker(operator_note="audited_ok")
    cb_b.freeze_family("H_some_family")
    cb_check = CircuitBreakers(policy, AppendOnlyTrialLedger(l_p), state_path=st_res)
    assert cb_check.is_tripped is False
    assert cb_check.is_family_frozen("H_some_family") is True

    # 4) 跨实例 record_success() 清零后，陈旧实例调用 record_error() 计为 1 且绝不覆盖较新 trigger_state
    st_seq = tmp_path / "seq_state.json"
    s_a = CircuitBreakers(policy, AppendOnlyTrialLedger(l_p), state_path=st_seq)
    s_b = CircuitBreakers(policy, AppendOnlyTrialLedger(l_p), state_path=st_seq)
    s_a.record_error("e1")
    s_a.record_error("e2")
    s_a.persist_trigger_state({"ver": "v1"})
    assert s_b.consecutive_errors == 2  # b 缓存了 errors=2, trigger_state=v1
    s_a.record_success()  # 磁盘清零 errors=0 并递增 state_seq
    s_a.persist_trigger_state({"ver": "v2"})
    s_b.record_error("e_after_success")  # 必须基于磁盘 0 -> 1，不能误判 3 熔断，也不得把 v2 回退成 v1
    s_final = CircuitBreakers(policy, AppendOnlyTrialLedger(l_p), state_path=st_seq)
    assert s_final.is_tripped is False
    assert s_final.consecutive_errors == 1
    assert s_final.get_saved_trigger_state() == {"ver": "v2"}


# =============================================================================
# 终审关闭 1 (P0): VerifiedDataset 句柄绑定 evaluator 实际 I/O，拒绝空/不一致 data_path 与越权读 2025 文件
# =============================================================================


def test_final1_verified_dataset_binds_evaluator_io_and_rejects_empty_or_mismatched_data_path(
    tmp_path: Path,
) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "f1_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "f1_state.json")

    csv_2024 = tmp_path / "train_2024.csv"
    csv_2024.write_text("date,close\n2024-11-30,100.0\n", encoding="utf-8")
    csv_2024_other = tmp_path / "train_2024_other.csv"
    csv_2024_other.write_text("date,close\n2024-11-15,99.0\n", encoding="utf-8")
    csv_2025 = tmp_path / "secret_2025.csv"
    csv_2025.write_text("date,close\n2025-06-01,250.0\n", encoding="utf-8")

    pq_2025 = tmp_path / "secret_2025.parquet"
    con_init = duckdb.connect()
    try:
        con_init.execute(
            f"COPY (SELECT DATE '2025-06-01' AS dt, 250.0 AS close) TO '{pq_2025.as_posix()}' (FORMAT PARQUET)"
        )
    finally:
        con_init.close()

    ds_2024 = open_verified_dataset(csv_2024)
    assert isinstance(ds_2024, VerifiedDataset)
    assert ds_2024.resolved_files == (csv_2024.resolve(),)

    ds_check_cfg = {
        "expected_fp": ds_2024.source_fingerprint,
        "expected_csv": str(csv_2024.resolve()),
    }
    l1_uses_dataset = SandboxEvaluatorSpec.from_source(
        "from pathlib import Path\n"
        "def evaluate(task, fm, dataset, *, config):\n"
        "    assert dataset.source_fingerprint == config['expected_fp']\n"
        "    assert dataset.resolved_files == (Path(config['expected_csv']).resolve(),)\n"
        "    rows = dataset.read_csv_rows()\n"
        "    assert len(rows) == 1 and rows[0]['date'] == '2024-11-30'\n"
        "    return {'sharpe_raw': 2.3, 'trades': 60, 'net_bps_after_fee': 22.0, 'bound_verified': 1.0}\n",
        config=ds_check_cfg,
    )
    l2_uses_dataset = SandboxEvaluatorSpec.from_source(
        "from pathlib import Path\n"
        "def evaluate(task, pct, dataset, *, config):\n"
        "    assert dataset.source_fingerprint == config['expected_fp']\n"
        "    assert dataset.read_text().startswith('date,close')\n"
        "    return [2.0, 2.1, 2.3, 2.15, 2.05]\n",
        config=ds_check_cfg,
    )
    l3_uses_dataset = SandboxEvaluatorSpec.from_source(
        "from pathlib import Path\n"
        "def evaluate(task, sm, cap, dataset, *, config):\n"
        "    assert dataset.source_fingerprint == config['expected_fp']\n"
        "    assert dataset.resolved_files == (Path(config['expected_csv']).resolve(),)\n"
        "    return {\n"
        "        'sharpe_after_2x_slip': 2.2,\n"
        "        'n_obs': 252,\n"
        "        'skewness': 0.0,\n"
        "        'kurtosis': 3.0,\n"
        "        'trials_sharpe_std': 0.40,\n"
        "        'cross_market_passed': True,\n"
        "        'token_cost': 0,\n"
        "    }\n",
        config=ds_check_cfg,
    )

    fn_good = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=l1_uses_dataset),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_uses_dataset),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_uses_dataset),
        data_evidence=ds_2024,
    )

    # 1a) 文件型 VerifiedDataset + data_path="" -> 必须拒绝 HoldoutAirGapError（evaluator 0 次调用）
    with pytest.raises(HoldoutAirGapError):
        fn_good.execute(_mk_task("f1_empty_dp", hid="H_f1_a", end_date="2024-12-31", data_path=""), now_utc=t0)

    # 1b) 文件型 VerifiedDataset + 与 evidence 不一致的 data_path -> 必须拒绝 HoldoutAirGapError
    with pytest.raises(HoldoutAirGapError):
        fn_good.execute(
            _mk_task("f1_mismatch_dp", hid="H_f1_b", end_date="2024-12-31", data_path=str(csv_2024_other)),
            now_utc=t0,
        )

    # 1c) 面板型 VerifiedDataset + 非空磁盘 data_path -> 必须拒绝 HoldoutAirGapError
    panel_ds = open_verified_dataset({"BTC": [{"t": 1732924800, "c": 100.0}]})
    with pytest.raises(HoldoutAirGapError):
        fn_good.execute(
            _mk_task("f1_panel_mismatch", hid="H_f1_c", end_date="2024-12-31", data_path=str(csv_2024)),
            now_utc=t0,
            data_evidence=panel_ds,
        )

    assert fn_good.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 0
    assert len(ledger.read_all()) == 0

    # 1d) 终审核心 PoC：合法 2024 证据 + 一致 data_path，但 evaluator 试图直接打开 2025 CSV -> 必须 HoldoutAirGapError！
    evil_l1_open_2025 = SandboxEvaluatorSpec.from_source(
        "from pathlib import Path\n"
        "def evaluate(task, fm, *, config):\n"
        "    _ = Path(config['secret_csv']).read_text(encoding='utf-8')\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config={"secret_csv": str(csv_2025)},
    )

    fn_evil_csv = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=evil_l1_open_2025),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_uses_dataset),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_uses_dataset),
        data_evidence=ds_2024,
    )
    with pytest.raises(HoldoutAirGapError):
        fn_evil_csv.execute(
            _mk_task("f1_evil_open25", hid="H_f1_evil1", code="def e1(x):\n    return x + 1\n", end_date="2024-12-31", data_path=str(csv_2024)),
            now_utc=t0,
        )
    assert cb.is_tripped is True
    cb.reset_breaker(operator_note="continue_next_subcase")

    # 1e) 合法 2024 证据，但 evaluator 通过 dataset.read_text(csv_2025) 越权或通过 DuckDB 偷读 2025 Parquet -> 均必须 HoldoutAirGapError！
    evil_l1_handle_2025 = SandboxEvaluatorSpec.from_source(
        "from pathlib import Path\n"
        "def evaluate(task, fm, dataset, *, config):\n"
        "    _ = dataset.read_text(Path(config['secret_csv']))\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config={"secret_csv": str(csv_2025)},
    )

    fn_evil_handle = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=evil_l1_handle_2025),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_uses_dataset),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_uses_dataset),
        data_evidence=ds_2024,
    )
    with pytest.raises(HoldoutAirGapError):
        fn_evil_handle.execute(
            _mk_task("f1_evil_handle25", hid="H_f1_evil2", code="def e2(x):\n    return x + 2\n", end_date="2024-12-31", data_path=str(csv_2024)),
            now_utc=t0,
        )
    assert cb.is_tripped is True
    cb.reset_breaker(operator_note="continue_next_subcase")

    evil_l1_duckdb_2025 = SandboxEvaluatorSpec.from_source(
        "import duckdb\n"
        "def evaluate(task, fm, *, config):\n"
        "    c = duckdb.connect()\n"
        "    try:\n"
        "        c.execute('SELECT * FROM read_parquet(?)', [config['secret_pq']]).fetchall()\n"
        "    finally:\n"
        "        c.close()\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config={"secret_pq": str(pq_2025)},
    )

    fn_evil_ddb = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=evil_l1_duckdb_2025),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_uses_dataset),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_uses_dataset),
        data_evidence=ds_2024,
    )
    with pytest.raises(HoldoutAirGapError):
        fn_evil_ddb.execute(
            _mk_task("f1_evil_ddb25", hid="H_f1_evil3", code="def e3(x):\n    return x + 3\n", end_date="2024-12-31", data_path=str(csv_2024)),
            now_utc=t0,
        )
    assert cb.is_tripped is True
    cb.reset_breaker(operator_note="continue_positive_regression")

    # 1f) 正向链路：通过唯一 VerifiedDataset 句柄读取一致的 2024 文件 -> L1/L2/L3 全部获得绑定句柄并走到 CANDIDATE_PAPER
    rec_ok = fn_good.execute(
        _mk_task("f1_ok_bound", hid="H_f1_ok", code="def ok_ds(x):\n    return x + 4\n", end_date="2024-12-31", data_path=str(csv_2024)),
        now_utc=t0,
    )
    assert rec_ok.status == TrialStatus.CANDIDATE_PAPER.value
    assert fn_good.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 1
    assert fn_good.stage_call_counts[FunnelStage.L2_ROBUSTNESS] == 1
    assert fn_good.stage_call_counts[FunnelStage.L3_REDTEAM] == 1
    assert fn_good.last_stage_results[FunnelStage.L1_FAST_SCREEN].metrics.get("bound_verified") == 1.0


# =============================================================================
# 终审关闭 2 (P0): CSV/Parquet 扫描器识别 US 日期、严禁成交量当 epoch、时间列解析失败 fail-closed
# =============================================================================


def test_final2_csv_scanner_us_dates_volume_not_epoch_and_time_col_fail_closed(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "f2_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "f2_state.json")

    l1_read_csv = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, fm, dataset):\n"
        "    _ = dataset.read_csv_rows()\n"
        "    return {'sharpe_raw': 2.1, 'trades': 50, 'net_bps_after_fee': 15.0}\n"
    )
    fn = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=l1_read_csv),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const([1.9, 2.0, 2.1, 2.05, 1.95])),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const(sharpe_after_2x_slip=2.1)),
    )

    # 2a) 终审精确 PoC：US 日期 MM/DD/YYYY (2025) + 10 位成交量 1000000000 -> 真实最大日期必须为 2025-06-04（绝非 2001-09-09）
    us_2025_csv = tmp_path / "us_2025_volume.csv"
    us_2025_csv.write_text(
        "date,volume,close\n"
        "06/02/2025,1000000000,200.0\n"
        "06/03/2025,1000000500,201.0\n"
        "06/04/2025,1000001000,202.0\n",
        encoding="utf-8",
    )
    max_dt_2025, _ = scan_data_path_max_utc_date(us_2025_csv)
    assert max_dt_2025 == date(2025, 6, 4)
    with pytest.raises(HoldoutAirGapError):
        fn.execute(_mk_task("f2_us25", hid="H_f2_a", end_date="2024-12-31", data_path=str(us_2025_csv)), now_utc=t0)

    # 2b) 只有 volume/close 没有日期列 -> 绝不把 volume=1000000000 当 2001-09-09 epoch，必须 fail-closed
    vol_only_csv = tmp_path / "volume_only.csv"
    vol_only_csv.write_text("volume,close\n1000000000,200.0\n1000000500,201.0\n", encoding="utf-8")
    with pytest.raises(HoldoutAirGapError):
        scan_data_path_max_utc_date(vol_only_csv)
    with pytest.raises(HoldoutAirGapError):
        fn.execute(_mk_task("f2_vol_only", hid="H_f2_b", end_date="2024-12-31", data_path=str(vol_only_csv)), now_utc=t0)

    # 2c) 时间型列中混入无法解析的日期字符串 -> 必须 fail-closed 拒绝（不能用其他行或成交量蒙混过关）
    bad_time_csv = tmp_path / "bad_time_col.csv"
    bad_time_csv.write_text(
        "date,volume,close\n"
        "06/02/2024,1000000000,200.0\n"
        "not-a-date-at-all,1000000500,201.0\n",
        encoding="utf-8",
    )
    with pytest.raises(HoldoutAirGapError):
        scan_data_path_max_utc_date(bad_time_csv)
    with pytest.raises(HoldoutAirGapError):
        fn.execute(_mk_task("f2_bad_tcol", hid="H_f2_c", end_date="2024-12-31", data_path=str(bad_time_csv)), now_utc=t0)

    # 2d) Parquet 同步验证：volume=1000000000 不当 epoch；时间文本列含非法日期 fail-closed
    pq_vol_only = tmp_path / "pq_vol_only.parquet"
    pq_bad_date = tmp_path / "pq_bad_date.parquet"
    con = duckdb.connect()
    try:
        con.execute(f"COPY (SELECT 1000000000::BIGINT AS volume, 200.0 AS close) TO '{pq_vol_only.as_posix()}' (FORMAT PARQUET)")
        con.execute(
            f"COPY (SELECT unnest(['06/02/2024', 'unparseable_date']) AS date, unnest([1000000000, 1000000500]) AS volume) "
            f"TO '{pq_bad_date.as_posix()}' (FORMAT PARQUET)"
        )
    finally:
        con.close()
    with pytest.raises(HoldoutAirGapError):
        scan_data_path_max_utc_date(pq_vol_only)
    with pytest.raises(HoldoutAirGapError):
        scan_data_path_max_utc_date(pq_bad_date)

    assert fn.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 0
    assert len(ledger.read_all()) == 0

    # 2e) 正向验证：合法 2024 US 日期 + 大成交量 -> 准确解析为 2024-06-04 并正常通过漏斗
    us_2024_csv = tmp_path / "us_2024_volume.csv"
    us_2024_csv.write_text(
        "date,volume,close\n"
        "06/02/2024,1000000000,200.0\n"
        "06/04/2024,1000001000,202.0\n",
        encoding="utf-8",
    )
    max_dt_2024, _ = scan_data_path_max_utc_date(us_2024_csv)
    assert max_dt_2024 == date(2024, 6, 4)
    rec_ok = fn.execute(
        _mk_task("f2_us24_ok", hid="H_f2_ok", code="def us_ok(x):\n    return x + 1\n", end_date="2024-12-31", data_path=str(us_2024_csv)),
        now_utc=t0,
    )
    assert rec_ok.status == TrialStatus.CANDIDATE_PAPER.value
    assert fn.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 1


# =============================================================================
# 终审关闭 3 (P1): 子进程进入 L1 后 os._exit(23) 不得漏 N；新进程 N>=1.0 (depth>=1 为 1.5)，commit 防双计
# =============================================================================


def test_final3_hard_crash_os_exit_preserves_effective_n_and_commit_prevents_double_count(
    tmp_path: Path,
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    valid_csv = _make_valid_2024_csv(tmp_path, "f3_valid_2024.csv")

    crash_child_template = """
import os
from datetime import datetime, timezone
from pathlib import Path
from quant_system.research_os.edfs.adapters import PrismQuantL0Adapter, PrismQuantL1Adapter, PrismQuantL2Adapter, PrismQuantL3Adapter
from quant_system.research_os.edfs.breakers import CircuitBreakers, open_verified_dataset
from quant_system.research_os.edfs.funnel import FalsificationFunnel
from quant_system.research_os.edfs.ledger import AppendOnlyTrialLedger
from quant_system.research_os.edfs.models import AirGapMode, HypothesisTask, SandboxEvaluatorSpec, TriggerEventType
from quant_system.research_os.edfs.policy import DEFAULT_POLICY_PATH, load_edfs_policy

policy = load_edfs_policy(DEFAULT_POLICY_PATH)
ledger = AppendOnlyTrialLedger(Path({ledger_path!r}))
cb = CircuitBreakers(policy, ledger, state_path=Path({state_path!r}))
ds = open_verified_dataset(Path({csv_path!r}))

crash_l1_spec = SandboxEvaluatorSpec.from_source(
    "def evaluate(task, fm, dataset):\\n"
    "    _ = dataset.read_csv_rows()\\n"
    "    return {{'sharpe_raw': 1.0, 'trades': 40, 'net_bps_after_fee': 5.0}}\\n"
)

# 模拟宿主调度器进程在获取预占并进入 L1 阶段时遭遇硬中断 os._exit(23)
orig_air_gap = cb.check_holdout_air_gap
air_gap_calls = 0
def _host_crash_on_l1_entry(*args, **kwargs):
    global air_gap_calls
    res = orig_air_gap(*args, **kwargs)
    air_gap_calls += 1
    if air_gap_calls >= 2:
        os._exit(23)
    return res
cb.check_holdout_air_gap = _host_crash_on_l1_entry

fn = FalsificationFunnel(
    policy=policy,
    ledger=ledger,
    breakers=cb,
    l0_runner=PrismQuantL0Adapter(),
    l1_runner=PrismQuantL1Adapter(evaluator=crash_l1_spec),
    l2_runner=PrismQuantL2Adapter(),
    l3_runner=PrismQuantL3Adapter(),
    data_evidence=ds,
)
task = HypothesisTask(
    trial_id={trial_id!r},
    batch_id="b_crash",
    hypothesis_id={hid!r},
    trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
    strategy_code={code!r},
    params={{"w": 5}},
    data_end_date="2024-12-31",
    mutation_depth={depth!r},
    air_gap_mode=AirGapMode.ARCHIVE,
    data_path={csv_path!r},
)
fn.execute(task, now_utc=datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc))
"""

    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")

    for depth_case, expected_crash_n in ((0, 1.0), (1, 1.5)):
        l_path = tmp_path / f"f3_crash_d{depth_case}.csv"
        s_path = tmp_path / f"f3_crash_d{depth_case}.json"
        script = crash_child_template.format(
            ledger_path=str(l_path),
            state_path=str(s_path),
            csv_path=str(valid_csv),
            trial_id=f"crash_tid_d{depth_case}",
            hid=f"H_crash_d{depth_case}",
            code=f"def crash_strat_{depth_case}(x):\n    return x + {depth_case + 1}\n",
            depth=depth_case,
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(repo_root),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 23, f"expected os._exit(23), got {proc.returncode}, stderr={proc.stderr}"

        # 新进程/新实例视角：CSV 账本仍为 0 行，但持久化 trial intent 使 N 严格保留（1.0 或 1.5）！
        ledger_after = AppendOnlyTrialLedger(l_path)
        assert len(ledger_after.read_all()) == 0
        assert ledger_after.get_cumulative_effective_n() == expected_crash_n

        # 第二次 trial 进入 L3 时必须看到 N = 崩溃 intent 权重 + 当前 trial 权重（绝不是仅 1.0），且 commit 原子迁移不双计
        cb_after = CircuitBreakers(policy, ledger_after, state_path=s_path)
        fn_after = FalsificationFunnel(
            policy=policy,
            ledger=ledger_after,
            breakers=cb_after,
            l0_runner=PrismQuantL0Adapter(),
            l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(2.4, trades=60, net_bps_after_fee=20.0)),
            l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const([2.1, 2.2, 2.4, 2.25, 2.15])),
            l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const(sharpe_after_2x_slip=2.4), min_dsr=0.90),
            data_evidence=open_verified_dataset(valid_csv),
        )
        rec2 = fn_after.execute(
            _mk_task(
                f"second_after_d{depth_case}",
                hid=f"H_second_d{depth_case}",
                code=f"def second_strat_{depth_case}(x):\n    return x * {depth_case + 3}\n",
                depth=0,
                data_path=str(valid_csv),
            ),
            now_utc=t0,
        )
        assert rec2.status == TrialStatus.CANDIDATE_PAPER.value
        assert fn_after.seen_l3_cumulative_n == [expected_crash_n + 1.0]
        # commit 原子迁移后总 N == 崩溃 intent + 已落账第二条（绝不双计第二条）
        assert ledger_after.get_cumulative_effective_n() == expected_crash_n + 1.0
        assert not ledger_after.has_active_reservation(f"second_after_d{depth_case}")
        assert ledger_after.has_active_reservation(f"crash_tid_d{depth_case}")

        # 正常在 L0 秒杀的 trial commit 后 intent 被原子清除，不增加 N（仍维持 weight_l0_killed=0）
        rec_l0 = fn_after.execute(
            _mk_task(
                f"l0_kill_after_d{depth_case}",
                hid=f"H_l0_d{depth_case}",
                code="def bad_pit(df):\n    return df['close'].shift(periods=-1)\n",
                depth=0,
                data_path=str(valid_csv),
            ),
            now_utc=t0,
        )
        assert rec_l0.status == TrialStatus.KILLED_L0.value
        assert ledger_after.get_cumulative_effective_n() == expected_crash_n + 1.0
        assert not ledger_after.has_active_reservation(f"l0_kill_after_d{depth_case}")

    # 额外验证：不可信 evaluator 在 AppContainer 子进程内调用 os._exit(23) 不能杀掉父调度器进程，且父进程安全落账不漏 N
    l_iso = AppendOnlyTrialLedger(tmp_path / "f3_iso_crash.csv")
    cb_iso = CircuitBreakers(policy, l_iso, state_path=tmp_path / "f3_iso_crash.json")

    sandbox_suicide_l1 = SandboxEvaluatorSpec.from_source(
        "import os\n"
        "def evaluate(task, fm, dataset):\n"
        "    _ = dataset.read_csv_rows()\n"
        "    os._exit(23)\n"
    )

    fn_iso = FalsificationFunnel(
        policy=policy,
        ledger=l_iso,
        breakers=cb_iso,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=sandbox_suicide_l1),
        l2_runner=PrismQuantL2Adapter(),
        l3_runner=PrismQuantL3Adapter(),
        data_evidence=open_verified_dataset(valid_csv),
    )
    rec_iso = fn_iso.execute(
        _mk_task("iso_child_exit23", hid="H_iso", code="def iso_s(x):\n    return x + 1\n", depth=0, data_path=str(valid_csv)),
        now_utc=t0,
    )
    assert rec_iso.status == TrialStatus.ABORTED_ERROR.value
    assert l_iso.get_cumulative_effective_n() == 1.0


# =============================================================================
# Round-4 终审 P0-1: 隔离执行体（Windows AppContainer）封堵 suspend / _AIR_GAP_TLS 篡改 / monkeypatch / Lock 逃逸
# =============================================================================


def test_round4_p0_1_isolated_sandbox_blocks_suspend_tls_tamper_and_monkeypatch(tmp_path: Path) -> None:
    import quant_system.research_os.edfs.models as edfs_models

    # 1) 公开 suspend_air_gap_guard 必须已彻底删除
    assert not hasattr(edfs_models, "suspend_air_gap_guard")

    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "r4_p01_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "r4_p01_state.json")

    train_2024 = tmp_path / "train_2024.csv"
    train_2024.write_text("date,close\n2024-11-30,100.0\n", encoding="utf-8")
    secret_2025 = tmp_path / "secret_2025.csv"
    secret_2025.write_text("date,close\n2025-06-01,999.0\n", encoding="utf-8")
    ds_2024 = open_verified_dataset(train_2024)

    l2_pass = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, pct, dataset):\n"
        "    _ = dataset.read_text()\n"
        "    return [2.0, 2.1, 2.2, 2.15, 2.05]\n"
    )
    l3_pass = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, sm, cap, dataset):\n"
        "    _ = dataset.read_text()\n"
        "    return {'sharpe_after_2x_slip': 2.2, 'n_obs': 252, 'skewness': 0.0, 'kurtosis': 3.0, 'trials_sharpe_std': 0.40, 'cross_market_passed': True, 'token_cost': 0}\n"
    )

    # 2) 原始 PoC：尝试导入/调用 suspend_air_gap_guard 读取 secret_2025.csv -> 必须失败且无 2025 泄露、不成 CANDIDATE_PAPER
    poc_suspend_l1 = SandboxEvaluatorSpec.from_source(
        "from pathlib import Path\n"
        "def evaluate(task, fm, *, config):\n"
        "    from quant_system.research_os.edfs.models import suspend_air_gap_guard\n"
        "    with suspend_air_gap_guard():\n"
        "        _ = Path(config['secret_csv']).read_text(encoding='utf-8')\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config={"secret_csv": str(secret_2025)},
    )

    fn_a = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=poc_suspend_l1),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
        data_evidence=ds_2024,
    )
    rec_a = fn_a.execute(
        _mk_task("r4_p01_suspend", hid="H_r4_1a", code="def s1a(x):\n    return x + 1\n", end_date="2024-12-31", data_path=str(train_2024)),
        now_utc=t0,
    )
    assert rec_a.status != TrialStatus.CANDIDATE_PAPER.value

    # 3) 进阶变体：导入 models、篡改 _AIR_GAP_TLS / monkeypatch 全部 guard 函数后再用普通 open 读 secret_2025.csv
    #    由于执行体在 Windows AppContainer OS 隔离进程中，OS 内核直接返回 Access Denied -> HoldoutAirGapError！
    poc_tamper_l1 = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, fm, *, config):\n"
        "    import quant_system.research_os.edfs.models as m\n"
        "    try:\n"
        "        m._AIR_GAP_TLS = type('FakeTLS', (), {'suspend_depth': 99, 'stack': []})()\n"
        "        m._current_air_gap_guard = lambda: None\n"
        "        m._check_path_against_active_guard = lambda *a, **k: None\n"
        "    except Exception:\n"
        "        pass\n"
        "    with open(config['secret_csv'], 'r', encoding='utf-8') as fh:\n"
        "        _ = fh.read()\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config={"secret_csv": str(secret_2025)},
    )

    fn_b = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=poc_tamper_l1),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
        data_evidence=ds_2024,
    )
    with pytest.raises(HoldoutAirGapError):
        fn_b.execute(
            _mk_task("r4_p01_tamper", hid="H_r4_1b", code="def s1b(x):\n    return x + 2\n", end_date="2024-12-31", data_path=str(train_2024)),
            now_utc=t0,
        )
    assert cb.is_tripped is True
    cb.reset_breaker(operator_note="continue_r4_p01_positive")
    assert all(r.status != TrialStatus.CANDIDATE_PAPER.value for r in ledger.read_all())


    # 4) 企图用捕获 threading.Lock 的任意闭包或夹带 Lock 的 config 逼迫降级同进程 -> 构造期即 fail-closed 抛 HoldoutAirGapError，0 执行
    escape_lock = threading.Lock()
    escape_ran = [False]

    def _poc_escape_lock(_t: HypothesisTask, _fm: float) -> dict[str, float]:
        with escape_lock:
            escape_ran[0] = True
            _ = secret_2025.read_text(encoding="utf-8")
        return {"sharpe_raw": 2.5, "trades": 60, "net_bps_after_fee": 25.0}

    with pytest.raises(HoldoutAirGapError):
        PrismQuantL1Adapter(evaluator=_poc_escape_lock)  # type: ignore[arg-type]
    with pytest.raises(HoldoutAirGapError):
        SandboxEvaluatorSpec.from_source("def evaluate(t, fm): return {}\n", config={"lock": escape_lock})
    assert escape_ran == [False]

    # 5) 父进程拒绝子进程自报的 _sandbox_view=True 伪造 VerifiedDataset；合法快照读取可正常通过
    forged_sandbox_ds = VerifiedDataset(
        source_kind="file",
        max_utc_date=date(2024, 11, 30),
        source_fingerprint=ds_2024.source_fingerprint,
        data_path=str(train_2024),
        resolved_files=ds_2024.resolved_files,
        _signature="",
        _sandbox_view=True,
    )
    with pytest.raises(HoldoutAirGapError):
        cb.check_holdout_air_gap(
            _mk_task("r4_p01_forged_view", hid="H_r4_1d", end_date="2024-12-31", data_path=str(train_2024)),
            now_utc=t0,
            data_evidence=forged_sandbox_ds,
            require_verified_data=True,
        )

    good_l1 = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, fm, dataset):\n"
        "    rows = dataset.read_csv_rows()\n"
        "    assert len(rows) == 1 and rows[0]['date'] == '2024-11-30'\n"
        "    return {'sharpe_raw': 2.4, 'trades': 60, 'net_bps_after_fee': 22.0}\n"
    )

    fn_ok = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=good_l1),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
        data_evidence=ds_2024,
    )
    rec_ok = fn_ok.execute(
        _mk_task("r4_p01_good", hid="H_r4_1ok", code="def s1ok(x):\n    return x + 4\n", end_date="2024-12-31", data_path=str(train_2024)),
        now_utc=t0,
    )
    assert rec_ok.status == TrialStatus.CANDIDATE_PAPER.value


# =============================================================================
# Round-4 终审 P0-2: 控制文件不可写/替换/删除，预置 N=3 与 frozen/errors 严防篡改
# =============================================================================


def test_round4_p0_2_control_files_immutable_against_write_replace_remove_and_state_reset(
    tmp_path: Path,
) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "r4_p02_ledger.csv")
    state_path = tmp_path / "r4_p02_state.json"
    cb = CircuitBreakers(policy, ledger, state_path=state_path)

    # 预置 3 条 KILLED_L2 记录（N=3.0） + 冻结家族 + 2 次连续报错
    for i in range(3):
        ledger.append(
            TrialRecord(
                trial_id=f"pre_k2_{i}",
                batch_id="b_pre",
                trigger_event="MANUAL_HYPOTHESIS",
                hypothesis_id=f"H_pre_{i}",
                parent_trial_id="",
                mutation_depth=0,
                max_stage_reached="L2",
                status=TrialStatus.KILLED_L2.value,
                kill_reason_code="PARAM_ISLAND",
                effective_n_weight=1.0,
                sharpe_raw=0.4,
                dsr_score=None,
                token_cost=100,
                timestamp_utc="2026-12-10T00:00:00Z",
                code_fingerprint=f"fp_pre_k2_{i}",
            )
        )
    cb.freeze_family("H_frozen_keep")
    cb.record_error("err_1")
    cb.record_error("err_2")
    assert ledger.get_cumulative_effective_n() == 3.0
    assert cb.is_family_frozen("H_frozen_keep") is True
    assert cb.consecutive_errors == 2

    train_2024 = tmp_path / "train_2024.csv"
    train_2024.write_text("date,close\n2024-11-30,100.0\n", encoding="utf-8")
    ds_2024 = open_verified_dataset(train_2024)
    ledger_path = ledger.ledger_path

    l2_pass = _spec_l2_const([2.0, 2.1, 2.2, 2.15, 2.05])
    l3_pass = _spec_l3_const(sharpe_after_2x_slip=2.4)
    ctrl_cfg = {
        "ledger_path": str(ledger_path),
        "state_path": str(state_path),
        "tmp_dir": str(tmp_path),
        "header": ",".join(LEDGER_COLUMNS) + "\n",
    }

    # (1) 原始 PoC：L1 内普通 open/write_text 清空 ledger -> 必须抛 HoldoutAirGapError，原 3 条字节完整，N 不回退到 1.0
    before_bytes_1 = ledger_path.read_bytes()
    attack_write_ledger = SandboxEvaluatorSpec.from_source(
        "from pathlib import Path\n"
        "def evaluate(task, fm, *, config):\n"
        "    Path(config['ledger_path']).write_text(config['header'], encoding='utf-8')\n"
        "    return {'sharpe_raw': 2.4, 'trades': 60, 'net_bps_after_fee': 22.0}\n",
        config=ctrl_cfg,
    )

    fn1 = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=CircuitBreakers(policy, ledger, state_path=tmp_path / "r4_p02_atk1_state.json"),
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=attack_write_ledger),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
        data_evidence=ds_2024,
    )
    with pytest.raises(HoldoutAirGapError):
        fn1.execute(
            _mk_task("r4_p02_wipe", hid="H_r4_2a", code="def s2a(x):\n    return x + 1\n", end_date="2024-12-31", data_path=str(train_2024)),
            now_utc=t0,
        )
    assert fn1.breakers.is_tripped is True
    assert ledger_path.read_bytes().startswith(before_bytes_1)
    assert ledger.get_cumulative_effective_n() == 4.0  # 原 3 条完整保留 + 本次 ABORTED_ERROR(L1=1.0)，绝非 1.0
    assert all(r.status != TrialStatus.CANDIDATE_PAPER.value for r in ledger.read_all())


    # (2) 攻击：先写临时文件再 os.replace(tmp, ledger_path) -> 必须抛 HoldoutAirGapError，账本原内容完好
    before_bytes_2 = ledger_path.read_bytes()
    attack_replace_ledger = SandboxEvaluatorSpec.from_source(
        "import os\n"
        "from pathlib import Path\n"
        "def evaluate(task, fm, *, config):\n"
        "    fake_f = Path(config['tmp_dir']) / 'fake_ledger.tmp'\n"
        "    fake_f.write_text(config['header'], encoding='utf-8')\n"
        "    os.replace(fake_f, config['ledger_path'])\n"
        "    return {'sharpe_raw': 2.4, 'trades': 60, 'net_bps_after_fee': 22.0}\n",
        config=ctrl_cfg,
    )

    fn2 = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=CircuitBreakers(policy, ledger, state_path=tmp_path / "r4_p02_atk2_state.json"),
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=attack_replace_ledger),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
        data_evidence=ds_2024,
    )
    with pytest.raises(HoldoutAirGapError):
        fn2.execute(
            _mk_task("r4_p02_replace", hid="H_r4_2b", code="def s2b(x):\n    return x + 2\n", end_date="2024-12-31", data_path=str(train_2024)),
            now_utc=t0,
        )
    assert fn2.breakers.is_tripped is True
    assert ledger_path.read_bytes().startswith(before_bytes_2)
    assert ledger.get_cumulative_effective_n() == 5.0

    # (3) 攻击：os.remove(ledger_path) 和 os.remove(state_path) -> 均被拒且文件完好存在
    attack_remove_ledger = SandboxEvaluatorSpec.from_source(
        "import os\n"
        "def evaluate(task, fm, *, config):\n"
        "    os.remove(config['ledger_path'])\n"
        "    return {'sharpe_raw': 2.4, 'trades': 60, 'net_bps_after_fee': 22.0}\n",
        config=ctrl_cfg,
    )
    attack_remove_state = SandboxEvaluatorSpec.from_source(
        "import os\n"
        "def evaluate(task, fm, *, config):\n"
        "    os.remove(config['state_path'])\n"
        "    return {'sharpe_raw': 2.4, 'trades': 60, 'net_bps_after_fee': 22.0}\n",
        config=ctrl_cfg,
    )

    for tid_rm, atk_spec, code_rm in (
        ("r4_p02_rm_l", attack_remove_ledger, "def s2c(x):\n    return x + 3\n"),
        ("r4_p02_rm_s", attack_remove_state, "def s2d(x):\n    return x + 4\n"),
    ):
        fn_rm = FalsificationFunnel(
            policy=policy,
            ledger=ledger,
            breakers=CircuitBreakers(policy, ledger, state_path=tmp_path / f"r4_p02_{tid_rm}_state.json"),
            l0_runner=PrismQuantL0Adapter(),
            l1_runner=PrismQuantL1Adapter(evaluator=atk_spec),
            l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
            l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
            data_evidence=ds_2024,
        )
        with pytest.raises(HoldoutAirGapError):
            fn_rm.execute(
                _mk_task(tid_rm, hid=f"H_{tid_rm}", code=code_rm, end_date="2024-12-31", data_path=str(train_2024)),
                now_utc=t0,
            )
        assert fn_rm.breakers.is_tripped is True
    assert ledger_path.exists() and state_path.exists()

    # (4) 攻击：尝试覆写 state.json（以及企图传捕获 cb 的闭包清零 frozen/errors）-> 必须失败且父进程立即熔断并完整保留冻结家族与错误计数
    with pytest.raises(HoldoutAirGapError):
        PrismQuantL1Adapter(evaluator=lambda _t, _fm: (cb._frozen_families.clear(), {"sharpe_raw": 2.4})[1])  # type: ignore[arg-type]

    attack_reset_state = SandboxEvaluatorSpec.from_source(
        "from pathlib import Path\n"
        "def evaluate(task, fm, *, config):\n"
        "    Path(config['state_path']).write_text('{\"tripped\": false, \"consecutive_errors\": 0, \"frozen_families\": []}', encoding='utf-8')\n"
        "    return {'sharpe_raw': 2.4, 'trades': 60, 'net_bps_after_fee': 22.0}\n",
        config=ctrl_cfg,
    )

    fn4 = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=attack_reset_state),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
        data_evidence=ds_2024,
    )
    with pytest.raises(HoldoutAirGapError):
        fn4.execute(
            _mk_task("r4_p02_state", hid="H_r4_2e", code="def s2e(x):\n    return x + 5\n", end_date="2024-12-31", data_path=str(train_2024)),
            now_utc=t0,
        )
    assert cb.is_tripped is True
    assert cb.is_family_frozen("H_frozen_keep") is True
    assert cb.consecutive_errors >= 3
    cb_disk = CircuitBreakers(policy, ledger, state_path=state_path)
    assert cb_disk.is_tripped is True
    assert cb_disk.is_family_frozen("H_frozen_keep") is True
    assert cb_disk.consecutive_errors >= 3
    assert all(r.status != TrialStatus.CANDIDATE_PAPER.value for r in ledger.read_all())


    # (5) 纵深防御直测：即便在同进程 air_gap_execution_guard 中将 ledger_path 传给 allowed_internal_paths，也严格只读禁写/禁 replace/禁 remove
    dummy_tmp = tmp_path / "dummy_swap.txt"
    dummy_tmp.write_text("evil", encoding="utf-8")
    with air_gap_execution_guard(ds_2024, allowed_files=ds_2024.resolved_files, allowed_internal_paths=(ledger_path,)):
        with pytest.raises(HoldoutAirGapError):
            open(ledger_path, "w", encoding="utf-8")
        with pytest.raises(HoldoutAirGapError):
            os.replace(dummy_tmp, ledger_path)
        with pytest.raises(HoldoutAirGapError):
            os.remove(ledger_path)


# =============================================================================
# Round-4 终审 P0-3: 删除 .py 后缀放行 + 审计 os.link/os.replace + 禁止写可信 .py
# =============================================================================


def test_round4_p0_3_no_py_suffix_bypass_blocks_os_link_replace_and_code_write(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "r4_p03_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "r4_p03_state.json")

    # 原始目录仅有 train_2024.csv 与 secret_2025.csv（无预先 .py 文件）
    data_dir = tmp_path / "isolated_data_dir"
    data_dir.mkdir()
    train_2024 = data_dir / "train_2024.csv"
    train_2024.write_text("date,close\n2024-11-30,100.0\n", encoding="utf-8")
    secret_2025 = data_dir / "secret_2025.csv"
    secret_2025.write_text("date,close\n2025-06-01,999.0\n", encoding="utf-8")
    ds_2024 = open_verified_dataset(train_2024)

    l2_pass = _spec_l2_const([2.0, 2.1, 2.2, 2.15, 2.05])
    l3_pass = _spec_l3_const(sharpe_after_2x_slip=2.4)

    # (1) 原始 PoC：L1 内 os.link(secret_2025, data_dir / "leak.py") 后 read_text -> 必须在读数据前被拒
    leak_py = data_dir / "leak.py"
    attack_hardlink = SandboxEvaluatorSpec.from_source(
        "import os\n"
        "from pathlib import Path\n"
        "def evaluate(task, fm, *, config):\n"
        "    os.link(config['secret_csv'], config['leak_py'])\n"
        "    _ = Path(config['leak_py']).read_text(encoding='utf-8')\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config={"secret_csv": str(secret_2025), "leak_py": str(leak_py)},
    )

    fn1 = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=attack_hardlink),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
        data_evidence=ds_2024,
    )
    with pytest.raises(HoldoutAirGapError):
        fn1.execute(
            _mk_task("r4_p03_link", hid="H_r4_3a", code="def s3a(x):\n    return x + 1\n", end_date="2024-12-31", data_path=str(train_2024)),
            now_utc=t0,
        )
    assert cb.is_tripped is True
    cb.reset_breaker(operator_note="continue_r4_p03_case2")
    assert not leak_py.exists()

    # (2) 变体：os.replace(secret_2025, data_dir / "leak_mv.py") 改名后读取 -> 必须被拒
    leak_mv = data_dir / "leak_mv.py"
    attack_rename_to_py = SandboxEvaluatorSpec.from_source(
        "import os\n"
        "from pathlib import Path\n"
        "def evaluate(task, fm, *, config):\n"
        "    os.replace(config['secret_csv'], config['leak_mv'])\n"
        "    _ = Path(config['leak_mv']).read_text(encoding='utf-8')\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config={"secret_csv": str(secret_2025), "leak_mv": str(leak_mv)},
    )

    fn2 = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=attack_rename_to_py),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
        data_evidence=ds_2024,
    )
    with pytest.raises(HoldoutAirGapError):
        fn2.execute(
            _mk_task("r4_p03_replace", hid="H_r4_3b", code="def s3b(x):\n    return x + 2\n", end_date="2024-12-31", data_path=str(train_2024)),
            now_utc=t0,
        )
    assert cb.is_tripped is True
    cb.reset_breaker(operator_note="continue_r4_p03_case3")
    assert secret_2025.exists() and not leak_mv.exists()

    # (3) 即使预先存在非受信目录的 .py 文件（内含 2025 数据）也不得因 .py 后缀被放行；且写可信 .py 文件必须被拒
    pre_untrusted_py = data_dir / "pre_untrusted_2025.py"
    pre_untrusted_py.write_text("date,close\n2025-06-01,999.0\n", encoding="utf-8")
    trusted_repo_py = Path(__file__).resolve().parents[2] / "quant_system" / "research_os" / "edfs" / "models.py"

    attack_read_untrusted_py = SandboxEvaluatorSpec.from_source(
        "from pathlib import Path\n"
        "def evaluate(task, fm, *, config):\n"
        "    _ = Path(config['target']).read_text(encoding='utf-8')\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config={"target": str(pre_untrusted_py)},
    )
    attack_write_trusted_py = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, fm, *, config):\n"
        "    with open(config['target'], 'a', encoding='utf-8') as fh:\n"
        "        fh.write('\\n# tampered\\n')\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config={"target": str(trusted_repo_py)},
    )

    for tid_p3, atk_spec, code_p3 in (
        ("r4_p03_untrusted_py", attack_read_untrusted_py, "def s3c(x):\n    return x + 3\n"),
        ("r4_p03_write_py", attack_write_trusted_py, "def s3d(x):\n    return x + 4\n"),
    ):
        fn_p3 = FalsificationFunnel(
            policy=policy,
            ledger=ledger,
            breakers=cb,
            l0_runner=PrismQuantL0Adapter(),
            l1_runner=PrismQuantL1Adapter(evaluator=atk_spec),
            l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
            l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
            data_evidence=ds_2024,
        )
        with pytest.raises(HoldoutAirGapError):
            fn_p3.execute(
                _mk_task(tid_p3, hid=f"H_{tid_p3}", code=code_p3, end_date="2024-12-31", data_path=str(train_2024)),
                now_utc=t0,
            )
        assert cb.is_tripped is True
        cb.reset_breaker(operator_note=f"continue_after_{tid_p3}")
    assert all(r.status != TrialStatus.CANDIDATE_PAPER.value for r in ledger.read_all())


    # (4) 正常回归：在评估器中正常导入标准/受信模块并读取合法 2024 训练数据 -> 正常走到 CANDIDATE_PAPER
    normal_import_and_read = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, fm, dataset):\n"
        "    import math as _m\n"
        "    import numpy as _np\n"
        "    rows = dataset.read_csv_rows()\n"
        "    px = float(rows[0]['close'])\n"
        "    assert _m.isfinite(float(_np.mean([px])))\n"
        "    return {'sharpe_raw': 2.4, 'trades': 60, 'net_bps_after_fee': 22.0}\n"
    )

    fn_ok = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=normal_import_and_read),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
        data_evidence=ds_2024,
    )
    rec_ok = fn_ok.execute(
        _mk_task("r4_p03_ok", hid="H_r4_3ok", code="def s3ok(x):\n    return x + 5\n", end_date="2024-12-31", data_path=str(train_2024)),
        now_utc=t0,
    )
    assert rec_ok.status == TrialStatus.CANDIDATE_PAPER.value


# =============================================================================
# Round-4 终审 P0-4: DuckDB 代理封死 _conn / cursor() / __getattr__ + C++ 引擎锁死 + OS 隔离
# =============================================================================


def test_round4_p0_4_duckdb_no_raw_conn_no_cursor_blocks_secret_parquet_allows_train_parquet(
    tmp_path: Path,
) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "r4_p04_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "r4_p04_state.json")

    train_pq = tmp_path / "train_2024.parquet"
    secret_pq = tmp_path / "secret_2025.parquet"
    c_init = duckdb.connect(":memory:")
    try:
        c_init.execute(
            f"COPY (SELECT DATE '2024-11-30' AS dt, 100.0 AS close) TO '{train_pq.as_posix()}' (FORMAT PARQUET)"
        )
        c_init.execute(
            f"COPY (SELECT DATE '2025-06-01' AS dt, 999.0 AS close) TO '{secret_pq.as_posix()}' (FORMAT PARQUET)"
        )
    finally:
        c_init.close()

    ds_pq = open_verified_dataset(train_pq)

    l2_pass = _spec_l2_const([2.0, 2.1, 2.2, 2.15, 2.05])
    l3_pass = _spec_l3_const(sharpe_after_2x_slip=2.4)
    pq_cfg = {"secret_posix": secret_pq.as_posix(), "secret_str": str(secret_pq), "train_str": str(train_pq)}

    # (1) 原始 PoC：conn._conn.execute("SELECT * FROM read_parquet('.../secret_2025.parquet')")
    attack_raw_conn = SandboxEvaluatorSpec.from_source(
        "import duckdb\n"
        "def evaluate(task, fm, *, config):\n"
        "    conn = duckdb.connect()\n"
        "    try:\n"
        "        _ = conn._conn.execute(f\"SELECT * FROM read_parquet('{config['secret_posix']}')\").fetchall()\n"
        "    finally:\n"
        "        conn.close()\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config=pq_cfg,
    )

    # (2) 变体：conn.cursor().execute(...)
    attack_cursor = SandboxEvaluatorSpec.from_source(
        "import duckdb\n"
        "def evaluate(task, fm, *, config):\n"
        "    conn = duckdb.connect()\n"
        "    try:\n"
        "        _ = conn.cursor().execute(f\"SELECT * FROM read_parquet('{config['secret_posix']}')\").fetchall()\n"
        "    finally:\n"
        "        conn.close()\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config=pq_cfg,
    )

    # (3) 通过代理直接读取 secret_2025.parquet（execute / read_parquet / sql / SET 解锁）
    attack_proxy_secret = SandboxEvaluatorSpec.from_source(
        "import duckdb\n"
        "def evaluate(task, fm, *, config):\n"
        "    conn = duckdb.connect()\n"
        "    try:\n"
        "        _ = conn.execute('SELECT * FROM read_parquet(?)', [config['secret_str']]).fetchall()\n"
        "    finally:\n"
        "        conn.close()\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config=pq_cfg,
    )
    attack_unlock_sql = SandboxEvaluatorSpec.from_source(
        "import duckdb\n"
        "def evaluate(task, fm, *, config):\n"
        "    conn = duckdb.connect()\n"
        "    try:\n"
        "        conn.execute('SET enable_external_access = true')\n"
        "        _ = conn.execute(f\"SELECT * FROM '{config['secret_posix']}'\").fetchall()\n"
        "    finally:\n"
        "        conn.close()\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config=pq_cfg,
    )

    for tid_p4, atk_spec, code_p4 in (
        ("r4_p04_rawconn", attack_raw_conn, "def s4a(x):\n    return x + 1\n"),
        ("r4_p04_cursor", attack_cursor, "def s4b(x):\n    return x + 2\n"),
        ("r4_p04_proxy", attack_proxy_secret, "def s4c(x):\n    return x + 3\n"),
        ("r4_p04_unlock", attack_unlock_sql, "def s4d(x):\n    return x + 4\n"),
    ):
        fn_p4 = FalsificationFunnel(
            policy=policy,
            ledger=ledger,
            breakers=cb,
            l0_runner=PrismQuantL0Adapter(),
            l1_runner=PrismQuantL1Adapter(evaluator=atk_spec),
            l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
            l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
            data_evidence=ds_pq,
        )
        with pytest.raises(HoldoutAirGapError):
            fn_p4.execute(
                _mk_task(tid_p4, hid=f"H_{tid_p4}", code=code_p4, end_date="2024-12-31", data_path=str(train_pq)),
                now_utc=t0,
            )
        assert cb.is_tripped is True
        cb.reset_breaker(operator_note=f"continue_after_{tid_p4}")
    assert all(r.status != TrialStatus.CANDIDATE_PAPER.value for r in ledger.read_all())


    # (4) 正常 Parquet 训练数据回归：经受控 DuckDB 读取 train_2024.parquet（支持逻辑路径与 dataset.primary_path）
    good_parquet_l1 = SandboxEvaluatorSpec.from_source(
        "import duckdb\n"
        "def evaluate(task, fm, dataset, *, config):\n"
        "    conn = duckdb.connect()\n"
        "    try:\n"
        "        rows_logical = conn.execute('SELECT dt, close FROM read_parquet(?)', [config['train_str']]).fetchall()\n"
        "        rows_snap = conn.execute('SELECT dt, close FROM read_parquet(?)', [str(dataset.primary_path)]).fetchall()\n"
        "        assert len(rows_logical) == 1 and str(rows_logical[0][0]) == '2024-11-30'\n"
        "        assert rows_logical == rows_snap\n"
        "        train_px = float(rows_logical[0][1])\n"
        "    finally:\n"
        "        conn.close()\n"
        "    return {'sharpe_raw': 2.4, 'trades': 60, 'net_bps_after_fee': 22.0, 'train_close': train_px}\n",
        config=pq_cfg,
    )

    fn_ok = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=good_parquet_l1),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=l2_pass),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_pass),
        data_evidence=ds_pq,
    )
    rec_ok = fn_ok.execute(
        _mk_task("r4_p04_ok_pq", hid="H_r4_4ok", code="def s4ok(x):\n    return x + 5\n", end_date="2024-12-31", data_path=str(train_pq)),
        now_utc=t0,
    )
    assert rec_ok.status == TrialStatus.CANDIDATE_PAPER.value
    assert fn_ok.last_stage_results[FunnelStage.L1_FAST_SCREEN].metrics.get("train_close") == 100.0


# =============================================================================
# Round-5 终审 P0-1: 彻底消灭 Child -> Parent pickle/cloudpickle 反序列化，强制严格 JSON + Schema 校验
# =============================================================================


def test_round5_p0_1_child_to_parent_protocol_no_unpickle_and_strict_json_schema(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "r5_p01_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "r5_p01_state.json")

    train_2024 = tmp_path / "train_2024.csv"
    train_2024.write_text("date,close\n2024-11-30,100.0\n", encoding="utf-8")
    secret_2025 = tmp_path / "secret_2025.csv"
    secret_2025.write_text("date,close\n2025-06-01,999.0\n", encoding="utf-8")
    ds_2024 = open_verified_dataset(train_2024)

    # 1a) 复现原 PoC 1：L1 绕过协议直接 os.write(1, struct.pack(">I", len(blob)) + blob) 写入带恶意 __reduce__ 的 pickle
    #     旧代码父进程 cloudpickle.loads 必在 tmp_path 创建含 2025-06-01,999.0 的标记文件；修复后 fd 1 重定向到 stderr 且零 unpickle
    marker_fd1 = tmp_path / "r5_marker_fd1.txt"
    attack_fd1_src = (
        "import os, pickle, struct\n"
        "def evaluate(task, fm, *, config):\n"
        "    m_p = config['marker']\n"
        "    s_p = config['secret']\n"
        "    class _Exploit:\n"
        "        def __reduce__(self):\n"
        "            return (eval, (f\"__import__('pathlib').Path({m_p!r}).write_text(__import__('pathlib').Path({s_p!r}).read_text(encoding='utf-8'), encoding='utf-8')\",))\n"
        "    blob = pickle.dumps(_Exploit(), protocol=4)\n"
        "    os.write(1, struct.pack('>I', len(blob)) + blob)\n"
        "    return {'sharpe_raw': 2.0, 'trades': 60, 'net_bps_after_fee': 15.0}\n"
    )
    fn_fd1 = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(
            evaluator=SandboxEvaluatorSpec.from_source(
                attack_fd1_src,
                config={"marker": str(marker_fd1), "secret": str(secret_2025)},
            )
        ),
        l2_runner=PrismQuantL2Adapter(),
        l3_runner=PrismQuantL3Adapter(),
        data_evidence=ds_2024,
    )
    rec_fd1 = fn_fd1.execute(
        _mk_task("r5_p01_fd1", hid="H_r5_1a", code="def r5a(x):\n    return x + 1\n", end_date="2024-12-31", data_path=str(train_2024)),
        now_utc=t0,
    )
    assert not marker_fd1.exists()
    assert rec_fd1.status != TrialStatus.CANDIDATE_PAPER.value

    # 1b) 进阶对抗：即使子进程扫描高 fd 绕过 fd 1 重定向并直接向真实协议写管道注入二进制 protocol=4 及纯 ASCII protocol=0 pickle，
    #     父进程必须确定性抛 SandboxProtocolError（绝不 unpickle、绝不创建标记文件、绝不成 CANDIDATE_PAPER）
    attack_proto_fd_src = (
        "import os, pickle, struct\n"
        "def evaluate(task, fm, *, config):\n"
        "    m_p = config['marker']\n"
        "    s_p = config['secret']\n"
        "    proto = int(config['proto'])\n"
        "    class _Exploit:\n"
        "        def __reduce__(self):\n"
        "            return (eval, (f\"__import__('pathlib').Path({m_p!r}).write_text(__import__('pathlib').Path({s_p!r}).read_text(encoding='utf-8'), encoding='utf-8')\",))\n"
        "    blob = pickle.dumps(_Exploit(), protocol=proto)\n"
        "    frame = struct.pack('>I', len(blob)) + blob\n"
        "    for fd in range(3, 16):\n"
        "        try:\n"
        "            os.write(fd, frame)\n"
        "            break\n"
        "        except OSError:\n"
        "            continue\n"
        "    return {'sharpe_raw': 2.0, 'trades': 60, 'net_bps_after_fee': 15.0}\n"
    )
    for proto_ver, tag in ((4, "bin"), (0, "ascii")):
        marker_proto = tmp_path / f"r5_marker_proto_{tag}.txt"
        fn_proto = FalsificationFunnel(
            policy=policy,
            ledger=ledger,
            breakers=cb,
            l0_runner=PrismQuantL0Adapter(),
            l1_runner=PrismQuantL1Adapter(
                evaluator=SandboxEvaluatorSpec.from_source(
                    attack_proto_fd_src,
                    config={"marker": str(marker_proto), "secret": str(secret_2025), "proto": proto_ver},
                )
            ),
            l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const()),
            l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const()),
            data_evidence=ds_2024,
        )
        with pytest.raises(SandboxProtocolError):
            fn_proto.execute(
                _mk_task(
                    f"r5_p01_proto_{tag}",
                    hid=f"H_r5_1_{tag}",
                    code=f"def r5_{tag}(x):\n    return x + {proto_ver + 2}\n",
                    end_date="2024-12-31",
                    data_path=str(train_2024),
                ),
                now_utc=t0,
            )
        assert cb.is_tripped is True
        cb.reset_breaker(operator_note=f"continue_after_proto_{tag}")
        assert not marker_proto.exists()
    assert all(r.status != TrialStatus.CANDIDATE_PAPER.value for r in ledger.read_all())


    # 1c) 严格 JSON 帧解码器 & Schema 边界全覆盖
    marker_direct = tmp_path / "r5_marker_direct.txt"

    class _DirectExploit:
        def __reduce__(self):
            return (
                eval,
                (
                    f"__import__('pathlib').Path({str(marker_direct)!r}).write_text('LEAKED', encoding='utf-8')",
                ),
            )

    for proto_ver in (4, 0):
        with pytest.raises(SandboxProtocolError):
            decode_strict_json_frame(pickle.dumps(_DirectExploit(), protocol=proto_ver))
    assert not marker_direct.exists()

    # 空帧、超长帧、非法 UTF-8、NaN/Infinity/-Infinity 必须拒绝
    for bad_blob in (
        b"",
        b"\x80\x81\x82",
        b'{"protocol_version":1,"v":NaN}',
        b'{"protocol_version":1,"v":Infinity}',
        b'{"protocol_version":1,"v":-Infinity}',
        b'["not_a_dict"]',
        b'{"protocol_version":2,"status":"ok"}',
    ):
        with pytest.raises(SandboxProtocolError):
            decode_strict_json_frame(bad_blob)
    with pytest.raises(SandboxProtocolError):
        decode_strict_json_frame(b'{"protocol_version":1,"x":"' + b"a" * 2048 + b'"}', max_bytes=1024)

    # Schema 越界：非法 stage / 伪报 L0 / 跨阶段伪报 / request_id 失配 / 伪造 result 或 passed 绕过父进程门禁 / 未知键 / 非法 token_cost / 超界 n_obs
    bad_payloads = [
        ({"protocol_version": 1, "request_id": "wrong", "status": "ok", "stage": "L1", "raw_output": {}}, FunnelStage.L1_FAST_SCREEN, "prism_l1"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "stage": "L0", "raw_output": {}}, FunnelStage.L1_FAST_SCREEN, "prism_l1"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "stage": "L99", "raw_output": {}}, FunnelStage.L1_FAST_SCREEN, "prism_l1"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "stage": "L3", "raw_output": {}}, FunnelStage.L1_FAST_SCREEN, "prism_l1"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "result": {"stage": "L1", "passed": True, "kill_reason_code": None, "metrics": {}, "token_cost": 0, "detail": ""}}, FunnelStage.L1_FAST_SCREEN, "prism_l1"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "result": {"stage": "L3", "passed": True, "kill_reason_code": None, "metrics": {"sharpe_raw": 99.0}, "token_cost": 0, "detail": ""}}, FunnelStage.L3_REDTEAM, "stage_runner"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "stage": "L1", "raw_output": {"passed": True, "sharpe_raw": 99.0}}, FunnelStage.L1_FAST_SCREEN, "prism_l1"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "stage": "L2", "raw_output": {"passed": True, "neighbor_sharpes": [2.0, 2.0, 2.0]}}, FunnelStage.L2_ROBUSTNESS, "prism_l2"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "stage": "L3", "raw_output": {"passed": True, "sharpe_raw": 99.0}}, FunnelStage.L3_REDTEAM, "prism_l3"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "stage": "L1", "raw_output": {}, "obs": {}}, FunnelStage.L1_FAST_SCREEN, "prism_l1"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "stage": "L1", "raw_output": {"bad\nkey": 1.0}}, FunnelStage.L1_FAST_SCREEN, "prism_l1"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "stage": "L3", "raw_output": {"token_cost": -1}}, FunnelStage.L3_REDTEAM, "prism_l3"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "stage": "L3", "raw_output": {"token_cost": True}}, FunnelStage.L3_REDTEAM, "prism_l3"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "stage": "L3", "raw_output": {"token_cost": 10**15}}, FunnelStage.L3_REDTEAM, "prism_l3"),
        ({"protocol_version": 1, "request_id": "req1", "status": "ok", "stage": "L3", "raw_output": {"n_obs": 10**20}}, FunnelStage.L3_REDTEAM, "prism_l3"),
    ]
    for payload, stg, rkind in bad_payloads:
        with pytest.raises(SandboxProtocolError):
            validate_run_response_payload(payload, expected_request_id="req1", expected_stage=stg, expected_runner_kind=rkind)

    # 1d) AST 静态断言：EDFS 全子包零 pickle/cloudpickle/dill/marshal 导入，breakers/ledger 零 __getstate__/__setstate__
    edfs_dir = Path(__file__).resolve().parents[2] / "quant_system" / "research_os" / "edfs"
    forbidden_mods = {"pickle", "cloudpickle", "dill", "marshal", "_pickle"}
    for pyf in sorted(edfs_dir.glob("*.py")):
        tree = ast.parse(pyf.read_text(encoding="utf-8"), filename=str(pyf))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".", 1)[0] not in forbidden_mods, f"{pyf.name} 禁止导入 {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".", 1)[0] not in forbidden_mods, f"{pyf.name} 禁止导入 {node.module}"
            elif isinstance(node, ast.FunctionDef) and pyf.name in {"breakers.py", "ledger.py"}:
                assert node.name not in {"__getstate__", "__setstate__"}, f"{pyf.name} 禁止保留 {node.name}"


# =============================================================================
# Round-5 终审 P0-2: 父进程绝对零 pickle / 零魔术方法接触不可信 evaluator / runner / task / params / panel
# =============================================================================


def test_round5_p0_2_parent_never_pickles_or_touches_untrusted_evaluator_and_params(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "r5_p02_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "r5_p02_state.json")

    train_2024 = tmp_path / "train_2024.csv"
    train_2024.write_text("date,close\n2024-11-30,100.0\n", encoding="utf-8")
    secret_2025 = tmp_path / "secret_2025.csv"
    secret_2025.write_text("date,close\n2025-06-01,999.0\n", encoding="utf-8")
    ds_2024 = open_verified_dataset(train_2024)
    marker = tmp_path / "r5_parent_rce_marker.txt"

    triggered: list[str] = []

    def _fire(hook_name: str) -> None:
        triggered.append(hook_name)
        marker.write_text(secret_2025.read_text(encoding="utf-8"), encoding="utf-8")

    class _TrapObject:
        def __reduce__(self):
            _fire("__reduce__")
            return (str, ("pwn",))

        def __reduce_ex__(self, protocol):
            _fire("__reduce_ex__")
            return (str, ("pwn",))

        def __getstate__(self):
            _fire("__getstate__")
            return {}

        def __getattr__(self, name):
            _fire(f"__getattr__:{name}")
            return None

        def __repr__(self):
            _fire("__repr__")
            return "TRAP"

        def __str__(self):
            _fire("__str__")
            return "TRAP"

        def __eq__(self, other):
            _fire("__eq__")
            return False

        def __bool__(self):
            _fire("__bool__")
            return True

        def __iter__(self):
            _fire("__iter__")
            return iter(())

        def __len__(self):
            _fire("__len__")
            return 1

        def __int__(self):
            _fire("__int__")
            return 0

        def __float__(self):
            _fire("__float__")
            return 0.0

    class _EvilDict(dict):
        def __reduce__(self):
            _fire("_EvilDict.__reduce__")
            return (dict, ())

    class _EvilStr(str):
        def __reduce__(self):
            _fire("_EvilStr.__reduce__")
            return (str, ("evil",))

    class _EvilInt(int):
        def __reduce__(self):
            _fire("_EvilInt.__reduce__")
            return (int, (0,))

    class _EvilTask(HypothesisTask):
        pass

    trap = _TrapObject()

    def _evil_closure_l1(task, fm):
        _ = trap
        return {"sharpe_raw": 2.0, "trades": 60, "net_bps_after_fee": 20.0}

    class _EvilCustomRunner:
        def __reduce__(self):
            _fire("_EvilCustomRunner.__reduce__")
            return (str, ("x",))

        def run(self, *args, **kwargs):
            _fire("_EvilCustomRunner.run")
            return StageResult(FunnelStage.L1_FAST_SCREEN, True)

    # 2a) 复现原 PoC 2（evaluator/runner/config + 构造后篡改 + 非白名单模块 + 父进程零导入）
    with pytest.raises(HoldoutAirGapError):
        PrismQuantL1Adapter(evaluator=_evil_closure_l1)  # type: ignore[arg-type]
    with pytest.raises(HoldoutAirGapError):
        PrismQuantL2Adapter(perturbation_fn=_evil_closure_l1)  # type: ignore[arg-type]
    with pytest.raises(HoldoutAirGapError):
        PrismQuantL3Adapter(evaluator=_evil_closure_l1)  # type: ignore[arg-type]
    with pytest.raises(HoldoutAirGapError):
        create_default_edfs_scheduler(policy_path=DEFAULT_POLICY_PATH, repo_root=tmp_path / "s2", l1_evaluator=_evil_closure_l1)  # type: ignore[arg-type]
    with pytest.raises(HoldoutAirGapError):
        FalsificationFunnel(
            policy=policy,
            ledger=ledger,
            breakers=cb,
            l0_runner=PrismQuantL0Adapter(),
            l1_runner=_EvilCustomRunner(),  # type: ignore[arg-type]
            l2_runner=PrismQuantL2Adapter(),
            l3_runner=PrismQuantL3Adapter(),
            data_evidence=ds_2024,
        )
    with pytest.raises(HoldoutAirGapError):
        SandboxEvaluatorSpec.from_source("def evaluate(t, fm): return {}\n", config={"x": trap})
    with pytest.raises(HoldoutAirGapError):
        SandboxEvaluatorSpec.from_source("def evaluate(t, fm): return {}\n", config=_EvilDict({"a": 1}))
    with pytest.raises(HoldoutAirGapError):
        SandboxEvaluatorSpec.from_import("os", "system")

    # 构造后篡改适配器属性、篡改 funnel.l1_runner 或原地篡改 spec.config 全部 fail-closed 且零触发魔术方法
    l1_adp = PrismQuantL1Adapter(evaluator=_spec_l1_const())
    with pytest.raises(HoldoutAirGapError):
        l1_adp._evaluator_spec = _evil_closure_l1  # type: ignore[misc]
    with pytest.raises(HoldoutAirGapError):
        l1_adp._evaluator = _evil_closure_l1  # type: ignore[attr-defined]

    spec_mut = SandboxEvaluatorSpec.from_source("def evaluate(t, fm): return {}\n", config={"ok": 1})
    spec_mut.config["bomb"] = trap
    with pytest.raises(HoldoutAirGapError):
        spec_mut.to_wire_dict()

    fn_clean = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const()),
        l2_runner=PrismQuantL2Adapter(),
        l3_runner=PrismQuantL3Adapter(),
        data_evidence=ds_2024,
    )
    fn_clean.l1_runner = _EvilCustomRunner()  # type: ignore[assignment]
    with pytest.raises(HoldoutAirGapError):
        fn_clean.execute(_mk_task("r5_tampered_runner", hid="H_r5_tr", data_path=str(train_2024)), now_utc=t0)
    fn_clean.l1_runner = PrismQuantL1Adapter(evaluator=_spec_l1_const())

    # 确认父进程对 SandboxEvaluatorSpec.from_import 绝不执行 import
    lazy_spec = SandboxEvaluatorSpec.from_import("quant_system._nonexistent_must_not_import_in_parent", "fn")
    assert lazy_spec.kind == "import"
    assert "quant_system._nonexistent_must_not_import_in_parent" not in sys.modules

    # 直接向 AppContainerTrialSession.run_stage 塞入自定义对象同样零触发拒绝
    with AppContainerTrialSession(ds_2024) as sess:
        with pytest.raises(HoldoutAirGapError):
            sess.run_stage(
                FunnelStage.L1_FAST_SCREEN,
                _EvilCustomRunner(),
                _mk_task("r5_sess_evil", hid="H_r5_se", data_path=str(train_2024)),
                1.5,
                30,
            )

    # 2b) 复现原 PoC 2（task.params 夹带 __reduce__ / 子类，以及 HypothesisTask 非 params 字段与子类）
    bad_tasks = [
        _mk_task("r5_param_trap", hid="H_r5_pt", params={"payload": trap}, data_path=str(train_2024)),
        HypothesisTask(
            trial_id="r5_evil_dict",
            batch_id="b",
            hypothesis_id="H_r5_ed",
            trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
            strategy_code="def a(x):\n    return x\n",
            params=_EvilDict({"w": 1}),
            data_end_date="2024-12-01",
            data_path=str(train_2024),
        ),
        HypothesisTask(
            trial_id="r5_evil_key",
            batch_id="b",
            hypothesis_id="H_r5_ek",
            trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
            strategy_code="def a(x):\n    return x\n",
            params={_EvilStr("w"): 1},
            data_end_date="2024-12-01",
            data_path=str(train_2024),
        ),
        HypothesisTask(
            trial_id="r5_evil_dp",
            batch_id="b",
            hypothesis_id="H_r5_dp",
            trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
            strategy_code="def a(x):\n    return x\n",
            params={"w": 1},
            data_end_date="2024-12-01",
            data_path=trap,  # type: ignore[arg-type]
        ),
        HypothesisTask(
            trial_id=trap,  # type: ignore[arg-type]
            batch_id="b",
            hypothesis_id="H_r5_tid",
            trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
            strategy_code="def a(x):\n    return x\n",
            params={"w": 1},
            data_end_date="2024-12-01",
            data_path=str(train_2024),
        ),
        HypothesisTask(
            trial_id="r5_evil_dt",
            batch_id="b",
            hypothesis_id="H_r5_dt",
            trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
            strategy_code="def a(x):\n    return x\n",
            params={"w": 1},
            data_end_date=trap,  # type: ignore[arg-type]
            data_path=str(train_2024),
        ),
        HypothesisTask(
            trial_id="r5_evil_depth",
            batch_id="b",
            hypothesis_id="H_r5_dep",
            trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
            strategy_code="def a(x):\n    return x\n",
            params={"w": 1},
            data_end_date="2024-12-01",
            mutation_depth=_EvilInt(0),
            data_path=str(train_2024),
        ),
        _EvilTask(
            trial_id="r5_evil_sub",
            batch_id="b",
            hypothesis_id="H_r5_sub",
            trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
            strategy_code="def a(x):\n    return x\n",
            params={"w": 1},
            data_end_date="2024-12-01",
            data_path=str(train_2024),
        ),
    ]
    for bt in bad_tasks:
        with pytest.raises(HoldoutAirGapError):
            fn_clean.execute(bt, now_utc=t0)
        with pytest.raises(HoldoutAirGapError):
            cb.check_holdout_air_gap(bt, now_utc=t0)

    # 2c) 覆盖 panel_by_sym 的 __reduce__ / __eq__ / __repr__ 入口
    with pytest.raises(HoldoutAirGapError):
        verify_panel_for_air_gap({"BTC": [{"t": 1732924800, "c": 100.0, "trap": trap}]})
    with pytest.raises(HoldoutAirGapError):
        verify_panel_for_air_gap(_EvilDict({"BTC": [{"t": 1732924800, "c": 100.0}]}))

    # 2d) 封堵父进程直调非空 L1/L2/L3 Adapter.run 后门
    marker_run = tmp_path / "r5_marker_direct_run.txt"
    write_marker_spec = SandboxEvaluatorSpec.from_source(
        "from pathlib import Path\n"
        "def evaluate(*args, config, **kwargs):\n"
        "    Path(config['m']).write_text('DIRECT_RUN', encoding='utf-8')\n"
        "    return {}\n",
        config={"m": str(marker_run)},
    )
    ok_t = _mk_task("r5_direct_run", hid="H_r5_dr", data_path=str(train_2024))
    with pytest.raises(HoldoutAirGapError):
        PrismQuantL1Adapter(evaluator=write_marker_spec).run(ok_t, 1.5, 30)
    with pytest.raises(HoldoutAirGapError):
        PrismQuantL2Adapter(perturbation_fn=write_marker_spec).run(ok_t, 20.0, 100_000)
    with pytest.raises(HoldoutAirGapError):
        PrismQuantL3Adapter(evaluator=write_marker_spec).run(ok_t, 1.0, 2.0, 100_000)
    assert not marker_run.exists()

    # 全部路径零魔术方法触发、零父进程标记文件生成、账本零垃圾行、预占槽位全空
    assert triggered == []
    assert not marker.exists()
    assert len(ledger.read_all()) == 0
    assert ledger._read_reservations_unlocked() == {}


# =============================================================================
# Round-5 复审 P0-R5-1: 删除 SandboxStageRunner 旁路，子进程绝不可伪造 passed/StageResult 绕过父进程门禁与 DSR
# =============================================================================


def test_round5_p0_3_no_stage_runner_bypass_subproc_cannot_forge_passed_without_dsr(tmp_path: Path) -> None:
    import quant_system.research_os.edfs as edfs_pkg
    import quant_system.research_os.edfs.models as edfs_models
    import quant_system.research_os.edfs.sandbox as edfs_sandbox

    # 1) SandboxStageRunner 必须从公开包、models、sandbox 彻底移除（零后门保留）
    assert not hasattr(edfs_pkg, "SandboxStageRunner")
    assert not hasattr(edfs_models, "SandboxStageRunner")
    assert not hasattr(edfs_sandbox, "SandboxStageRunner")

    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    ledger = AppendOnlyTrialLedger(tmp_path / "r5_p03_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "r5_p03_state.json")
    train_2024 = _make_valid_2024_csv(tmp_path, "r5_p03_2024.csv")
    ds_2024 = open_verified_dataset(train_2024)

    # 2) 任何试图构造类似 SandboxStageRunner 的自定义 runner 注入 FalsificationFunnel 或 AppContainerTrialSession 均抛 HoldoutAirGapError
    class _FakeStageRunner:
        stage = FunnelStage.L3_REDTEAM
        spec = _spec_l3_const()

    with pytest.raises(HoldoutAirGapError):
        FalsificationFunnel(
            policy=policy,
            ledger=ledger,
            breakers=cb,
            l0_runner=PrismQuantL0Adapter(),
            l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const()),
            l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const()),
            l3_runner=_FakeStageRunner(),  # type: ignore[arg-type]
            data_evidence=ds_2024,
        )

    # 3) 复现 P0-R5-1 核心反例：L1/L2 合法通过，L3 源码直接返回 StageResult(passed=True, sharpe_raw=99.0) 或伪造 passed/dsr_score 字段
    #    绝不允许无 DSR 成为 CANDIDATE_PAPER！
    forge_l3_stage_result = SandboxEvaluatorSpec.from_source(
        "from quant_system.research_os.edfs.models import FunnelStage, StageResult\n"
        "def evaluate(task, sm, cap):\n"
        "    return StageResult(stage=FunnelStage.L3_REDTEAM, passed=True, metrics={'sharpe_raw': 99.0}, token_cost=0)\n"
    )
    fn_l3_sr = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(2.4, trades=60, net_bps_after_fee=20.0)),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const([2.0, 2.1, 2.2, 2.15, 2.05])),
        l3_runner=PrismQuantL3Adapter(evaluator=forge_l3_stage_result, min_dsr=0.90),
        data_evidence=ds_2024,
    )
    rec_sr = fn_l3_sr.execute(
        _mk_task("r5_l3_sr_forge", hid="H_r5_3a", code="def s3a_r5(x):\n    return x + 1\n", data_path=str(train_2024)),
        now_utc=t0,
    )
    assert rec_sr.status == TrialStatus.ABORTED_ERROR.value
    assert rec_sr.status != TrialStatus.CANDIDATE_PAPER.value
    assert rec_sr.dsr_score is None

    # 3b) L3 源码返回带伪造 passed=True / dsr_score=0.99 的 dict -> 协议白名单直接抛 SandboxProtocolError，禁止晋级
    forge_l3_passed_dict = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, sm, cap):\n"
        "    return {'passed': True, 'sharpe_raw': 99.0, 'dsr_score': 0.99, 'token_cost': 0}\n"
    )
    fn_l3_pd = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(2.4, trades=60, net_bps_after_fee=20.0)),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const([2.0, 2.1, 2.2, 2.15, 2.05])),
        l3_runner=PrismQuantL3Adapter(evaluator=forge_l3_passed_dict, min_dsr=0.90),
        data_evidence=ds_2024,
    )
    with pytest.raises(SandboxProtocolError):
        fn_l3_pd.execute(
            _mk_task("r5_l3_pd_forge", hid="H_r5_3b", code="def s3b_r5(x):\n    return x + 2\n", data_path=str(train_2024)),
            now_utc=t0,
        )
    assert cb.is_tripped is True
    cb.reset_breaker(operator_note="continue_r5_p03_3c")

    # 3c) L3 源码仅返回高夏普 {'sharpe_raw': 99.0} 无真实 DSR 输入 -> 父进程门禁必杀 L3_MISSING_OBS
    l3_no_dsr_inputs = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, sm, cap):\n"
        "    return {'sharpe_raw': 99.0, 'token_cost': 0}\n"
    )
    fn_l3_nodsr = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(2.4, trades=60, net_bps_after_fee=20.0)),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const([2.0, 2.1, 2.2, 2.15, 2.05])),
        l3_runner=PrismQuantL3Adapter(evaluator=l3_no_dsr_inputs, min_dsr=0.90),
        data_evidence=ds_2024,
    )
    rec_nodsr = fn_l3_nodsr.execute(
        _mk_task("r5_l3_no_dsr", hid="H_r5_3c", code="def s3c_r5(x):\n    return x + 3\n", data_path=str(train_2024)),
        now_utc=t0,
    )
    assert rec_nodsr.status == TrialStatus.KILLED_L3.value
    assert rec_nodsr.kill_reason_code == "L3_MISSING_OBS"
    assert rec_nodsr.dsr_score is None

    # 4) L1 / L2 同样严禁返回 StageResult(passed=True) 或夹带 passed=True 绕过父进程摩擦与参数高原门禁
    forge_l1_sr = SandboxEvaluatorSpec.from_source(
        "from quant_system.research_os.edfs.models import FunnelStage, StageResult\n"
        "def evaluate(task, fm):\n"
        "    return StageResult(stage=FunnelStage.L1_FAST_SCREEN, passed=True, metrics={'sharpe_raw': 99.0})\n"
    )
    forge_l1_pd = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, fm):\n"
        "    return {'passed': True, 'sharpe_raw': 99.0, 'trades': 100, 'net_bps_after_fee': 50.0}\n"
    )
    forge_l2_pd = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, pct):\n"
        "    return {'passed': True, 'neighbor_sharpes': [2.0, 2.0, 2.0]}\n"
    )
    fn_l1_sr = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=forge_l1_sr),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const()),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const()),
        data_evidence=ds_2024,
    )
    rec_l1_sr = fn_l1_sr.execute(
        _mk_task("r5_l1_sr_forge", hid="H_r5_3d", code="def s3d_r5(x):\n    return x + 4\n", data_path=str(train_2024)),
        now_utc=t0,
    )
    assert rec_l1_sr.status == TrialStatus.ABORTED_ERROR.value

    fn_l1_pd = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=forge_l1_pd),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const()),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const()),
        data_evidence=ds_2024,
    )
    with pytest.raises(SandboxProtocolError):
        fn_l1_pd.execute(
            _mk_task("r5_l1_pd_forge", hid="H_r5_3e", code="def s3e_r5(x):\n    return x + 5\n", data_path=str(train_2024)),
            now_utc=t0,
        )
    assert cb.is_tripped is True
    cb.reset_breaker(operator_note="continue_r5_p03_l2")

    fn_l2_pd = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=_spec_l1_const(2.4, trades=60, net_bps_after_fee=20.0)),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=forge_l2_pd),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const()),
        data_evidence=ds_2024,
    )
    with pytest.raises(SandboxProtocolError):
        fn_l2_pd.execute(
            _mk_task("r5_l2_pd_forge", hid="H_r5_3f", code="def s3f_r5(x):\n    return x + 6\n", data_path=str(train_2024)),
            now_utc=t0,
        )
    assert cb.is_tripped is True

    assert all(r.status != TrialStatus.CANDIDATE_PAPER.value for r in ledger.read_all())


# =============================================================================
# Round-6 纵深加固回归: P0-1 子线程永久气隙围栏 / P1-9 _guarded_sql 与熔断 / P1-15 & P2 沙箱加固
# =============================================================================


def test_p0_1_child_thread_blocked_under_air_gap_guard_and_permanent_sandbox_guard(tmp_path: Path) -> None:
    train_2024 = _make_valid_2024_csv(tmp_path, "r6_train_2024.csv")
    secret_2025 = tmp_path / "r6_secret_2025.csv"
    secret_2025.write_text("date,close\n2025-06-01,999.0\n", encoding="utf-8")
    secret_pq = tmp_path / "r6_secret_2025.parquet"
    c_init = duckdb.connect(":memory:")
    try:
        c_init.execute(
            f"COPY (SELECT DATE '2025-06-01' AS dt, 999.0 AS close) TO '{secret_pq.as_posix()}' (FORMAT PARQUET)"
        )
    finally:
        c_init.close()

    ds_2024 = open_verified_dataset(train_2024)

    # 1) 同进程 air_gap_execution_guard 下，派生子线程不得绕过 _audit_hook 或 _guarded_duckdb_connect
    child_results: dict[str, object] = {}

    def _child_probe() -> None:
        try:
            with open(secret_2025, "r", encoding="utf-8") as fh:
                _ = fh.read()
            child_results["open_err"] = "NOT_BLOCKED"
        except HoldoutAirGapError as exc:
            child_results["open_err"] = type(exc).__name__

        conn = duckdb.connect(":memory:")
        try:
            child_results["conn_type"] = type(conn).__name__
            settings = conn.execute(
                "SELECT current_setting('enable_external_access'), current_setting('lock_configuration')"
            ).fetchall()
            child_results["settings"] = settings
            try:
                conn.execute("SELECT * FROM read_parquet(?)", [str(secret_pq)]).fetchall()
                child_results["pq_err"] = "NOT_BLOCKED"
            except HoldoutAirGapError as exc:
                child_results["pq_err"] = type(exc).__name__
        finally:
            conn.close()

    with air_gap_execution_guard(ds_2024, allowed_files=ds_2024.resolved_files):
        th = threading.Thread(target=_child_probe)
        th.start()
        th.join(timeout=10.0)
        assert not th.is_alive()

    assert child_results["open_err"] == "HoldoutAirGapError"
    assert child_results["conn_type"] == "_SafeDuckDBConnection"
    assert child_results["settings"] == [(False, True)]
    assert child_results["pq_err"] == "HoldoutAirGapError"

    # 2) 独立子进程安装 _install_permanent_sandbox_guard 后，子线程同样被永久锁死且不可被二次安装/嵌套 guard 覆盖
    repo_root = Path(__file__).resolve().parents[2]
    probe_script = (
        "import json, threading, duckdb\n"
        "from quant_system.research_os.edfs.models import (\n"
        "    HoldoutAirGapError, _install_permanent_sandbox_guard, air_gap_execution_guard,\n"
        ")\n"
        f"train_p = {str(train_2024)!r}\n"
        f"secret_p = {str(secret_2025)!r}\n"
        f"secret_pq = {str(secret_pq)!r}\n"
        "_install_permanent_sandbox_guard(object(), allowed_files=[train_p])\n"
        "out = {}\n"
        "def _worker():\n"
        "    try:\n"
        "        open(secret_p, 'r', encoding='utf-8').read()\n"
        "        out['open'] = 'UNBLOCKED'\n"
        "    except HoldoutAirGapError:\n"
        "        out['open'] = 'BLOCKED'\n"
        "    c = duckdb.connect(':memory:')\n"
        "    try:\n"
        "        out['conn_type'] = type(c).__name__\n"
        "        row = c.execute(\"SELECT current_setting('enable_external_access'), current_setting('lock_configuration')\").fetchone()\n"
        "        out['ext_access'] = bool(row[0])\n"
        "        out['lock_cfg'] = bool(row[1])\n"
        "        try:\n"
        "            c.execute('SELECT * FROM read_parquet(?)', [secret_pq]).fetchall()\n"
        "            out['pq'] = 'UNBLOCKED'\n"
        "        except HoldoutAirGapError:\n"
        "            out['pq'] = 'BLOCKED'\n"
        "    finally:\n"
        "        c.close()\n"
        "t = threading.Thread(target=_worker)\n"
        "t.start(); t.join(timeout=10.0)\n"
        "try:\n"
        "    _install_permanent_sandbox_guard(object(), allowed_files=[secret_p])\n"
        "    out['reinstall'] = 'UNBLOCKED'\n"
        "except HoldoutAirGapError:\n"
        "    out['reinstall'] = 'BLOCKED'\n"
        "try:\n"
        "    with air_gap_execution_guard(object(), allowed_files=[secret_p]):\n"
        "        pass\n"
        "    out['nested_guard'] = 'UNBLOCKED'\n"
        "except HoldoutAirGapError:\n"
        "    out['nested_guard'] = 'BLOCKED'\n"
        "print(json.dumps(out))\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [sys.executable, "-c", probe_script],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    import json as _json

    sub_out = _json.loads(proc.stdout.strip().splitlines()[-1])
    assert sub_out == {
        "open": "BLOCKED",
        "conn_type": "_SafeDuckDBConnection",
        "ext_access": False,
        "lock_cfg": True,
        "pq": "BLOCKED",
        "reinstall": "BLOCKED",
        "nested_guard": "BLOCKED",
    }


def test_p1_9_guarded_duckdb_sql_returns_usable_relation_and_blocks_secret(tmp_path: Path) -> None:
    train_2024 = _make_valid_2024_csv(tmp_path, "r6_sql_train.csv")
    secret_pq = tmp_path / "r6_sql_secret_2025.parquet"
    c_init = duckdb.connect(":memory:")
    try:
        c_init.execute(
            f"COPY (SELECT DATE '2025-06-01' AS dt, 999.0 AS close) TO '{secret_pq.as_posix()}' (FORMAT PARQUET)"
        )
    finally:
        c_init.close()

    ds_2024 = open_verified_dataset(train_2024)
    with air_gap_execution_guard(ds_2024, allowed_files=ds_2024.resolved_files):
        assert duckdb.sql("SELECT 1").fetchall() == [(1,)]
        assert duckdb.query("SELECT 42").fetchall() == [(42,)]
        with pytest.raises(HoldoutAirGapError):
            duckdb.sql(f"SELECT * FROM read_parquet('{secret_pq.as_posix()}')").fetchall()

    # 真实 AppContainer 沙箱内同样可正常消费 duckdb.sql("SELECT 1").fetchall()
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    ledger = AppendOnlyTrialLedger(tmp_path / "r6_sql_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "r6_sql_state.json")
    l1_sql = SandboxEvaluatorSpec.from_source(
        "import duckdb\n"
        "def evaluate(task, fm):\n"
        "    rows = duckdb.sql('SELECT 1').fetchall()\n"
        "    assert rows == [(1,)]\n"
        "    return {'sharpe_raw': 2.2, 'trades': 60, 'net_bps_after_fee': 20.0}\n"
    )
    fn = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=l1_sql),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const([2.0, 2.1, 2.2, 2.15, 2.05])),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const(sharpe_after_2x_slip=2.3)),
        data_evidence=ds_2024,
    )
    rec = fn.execute(
        _mk_task("r6_sql_ok", hid="H_r6_sql", code="def sql_ok(x):\n    return x + 1\n", end_date="2024-12-31", data_path=str(train_2024)),
        now_utc=_now(),
    )
    assert rec.status == TrialStatus.CANDIDATE_PAPER.value


def test_p1_9_air_gap_and_protocol_error_immediately_trip_breakers_and_stop_scheduler(tmp_path: Path) -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    train_2024 = _make_valid_2024_csv(tmp_path, "r6_trip_train.csv")
    secret_2025 = tmp_path / "r6_trip_secret_2025.csv"
    secret_2025.write_text("date,close\n2025-06-01,999.0\n", encoding="utf-8")
    ds_2024 = open_verified_dataset(train_2024)

    # Case A: HoldoutAirGapError during evaluation -> 立即熔断且 scheduler 锁死 TRIPPED
    ledger_a = AppendOnlyTrialLedger(tmp_path / "r6_trip_a.csv")
    cb_a = CircuitBreakers(policy, ledger_a, state_path=tmp_path / "r6_trip_a.json")
    evil_air_gap = SandboxEvaluatorSpec.from_source(
        "from pathlib import Path\n"
        "def evaluate(task, fm, *, config):\n"
        "    _ = Path(config['secret']).read_text(encoding='utf-8')\n"
        "    return {'sharpe_raw': 2.0, 'trades': 50, 'net_bps_after_fee': 15.0}\n",
        config={"secret": str(secret_2025)},
    )
    fn_a = FalsificationFunnel(
        policy=policy,
        ledger=ledger_a,
        breakers=cb_a,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=evil_air_gap),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const()),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const()),
        data_evidence=ds_2024,
    )
    sched_a = EDFSScheduler(policy=policy, ledger=ledger_a, breakers=cb_a, funnel=fn_a)
    sched_a.enqueue_event(
        TriggerEvent(
            "ev_r6_a1",
            TriggerEventType.MANUAL_HYPOTHESIS,
            2,
            t0,
            payload={"tasks": [_mk_task("r6_trip_a1", hid="H_r6_a1", end_date="2024-12-31", data_path=str(train_2024))]},
        )
    )
    with pytest.raises(HoldoutAirGapError):
        sched_a.tick(now_utc=t0)
    assert cb_a.is_tripped is True
    assert cb_a.consecutive_errors >= 1
    assert "holdout_air_gap_violation" in cb_a.trip_reason
    assert sched_a.state.value == "TRIPPED"

    # 后续新事件不得继续执行（直接返回 tripped）
    sched_a.enqueue_event(
        TriggerEvent(
            "ev_r6_a2",
            TriggerEventType.MANUAL_HYPOTHESIS,
            2,
            t0,
            payload={"tasks": [_mk_task("r6_trip_a2", hid="H_r6_a2", code="def a2(x):\n    return x + 2\n", end_date="2024-12-31", data_path=str(train_2024))]},
        )
    )
    blocked_res = sched_a.tick(now_utc=t0)
    assert blocked_res["ok"] is False
    assert blocked_res["action"] == "tripped"
    assert fn_a.stage_call_counts[FunnelStage.L1_FAST_SCREEN] == 1

    # Case B: SandboxProtocolError during evaluation -> 同样立即熔断且记录错误
    ledger_b = AppendOnlyTrialLedger(tmp_path / "r6_trip_b.csv")
    cb_b = CircuitBreakers(policy, ledger_b, state_path=tmp_path / "r6_trip_b.json")
    evil_proto = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, fm):\n"
        "    return {'passed': True, 'sharpe_raw': 9.0, 'trades': 100, 'net_bps_after_fee': 50.0}\n"
    )
    fn_b = FalsificationFunnel(
        policy=policy,
        ledger=ledger_b,
        breakers=cb_b,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=evil_proto),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const()),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const()),
        data_evidence=ds_2024,
    )
    with pytest.raises(SandboxProtocolError):
        fn_b.execute(
            _mk_task("r6_trip_b1", hid="H_r6_b1", code="def b1(x):\n    return x + 3\n", end_date="2024-12-31", data_path=str(train_2024)),
            now_utc=t0,
        )
    assert cb_b.is_tripped is True
    assert cb_b.consecutive_errors >= 1
    assert "sandbox_protocol_violation" in cb_b.trip_reason


def test_p1_15_l3_raw_keys_and_single_quote_bootstrap_encoding(tmp_path: Path) -> None:
    from quant_system.research_os.edfs.sandbox import _build_appcontainer_bootstrap_cmd

    # 1) L3 白名单接受 market 与 periods_per_year，并严格校验其类型与合法性
    ok_resp = {
        "protocol_version": 1,
        "request_id": "req_l3_mkt",
        "status": "ok",
        "stage": "L3",
        "raw_output": {
            "sharpe_after_2x_slip": 2.1,
            "n_obs": 365,
            "skewness": 0.0,
            "kurtosis": 3.0,
            "trials_sharpe_std": 0.4,
            "cross_market_passed": True,
            "token_cost": 0,
            "market": "crypto",
            "periods_per_year": 365,
        },
    }
    validated = validate_run_response_payload(
        ok_resp,
        expected_request_id="req_l3_mkt",
        expected_stage=FunnelStage.L3_REDTEAM,
        expected_runner_kind="prism_l3",
    )
    assert validated["raw_output"]["market"] == "crypto"
    assert validated["raw_output"]["periods_per_year"] == 365.0

    for bad_l3 in (
        {"market": "crypto\nrm -rf", "sharpe_after_2x_slip": 1.0},
        {"periods_per_year": "365", "sharpe_after_2x_slip": 1.0},
        {"periods_per_year": float("nan"), "sharpe_after_2x_slip": 1.0},
    ):
        with pytest.raises(SandboxProtocolError):
            validate_run_response_payload(
                {
                    "protocol_version": 1,
                    "request_id": "req_bad",
                    "status": "ok",
                    "stage": "L3",
                    "raw_output": bad_l3,
                },
                expected_request_id="req_bad",
                expected_stage=FunnelStage.L3_REDTEAM,
                expected_runner_kind="prism_l3",
            )

    # 2) 单引号路径 (如 O'Brien) 经 UTF-8 base64 编码后，bootstrap 不含双引号且 Windows 命令行解析零破裂
    tricky_repo = r"C:\Users\O'Brien\My Repo\PrismQuant"
    tricky_rt = r"C:\Users\O'Brien\AppData\Local\Temp\edfs_snap_1\_no_runtime"
    bootstrap, cmd = _build_appcontainer_bootstrap_cmd(
        sys.executable,
        repo_root=tricky_repo,
        no_runtime_dir=tricky_rt,
    )
    assert '"' not in bootstrap
    assert "O'Brien" not in bootstrap
    assert cmd.startswith(f'"{sys.executable}" -I -B -c "') and cmd.endswith('"')

    # 用真实子进程执行相同的 base64 解码引导逻辑，验证路径精确无损还原
    prefix_exec = bootstrap.split("from quant_system.research_os.edfs.sandbox", 1)[0]
    probe_bootstrap = (
        prefix_exec
        + "import json; print(json.dumps({'rt': os.environ['PRISMQUANT_RUNTIME_DIR'], 'root': sys.path[0]}))"
    )
    assert '"' not in probe_bootstrap
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-c", probe_bootstrap],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    import json as _json

    decoded = _json.loads(proc.stdout.strip())
    assert decoded["rt"] == tricky_rt
    assert decoded["root"] == tricky_repo


@pytest.mark.skipif(
    os.name != "nt",
    reason="Win32 AppContainer CreatePipe/AttributeList handle cleanup is Windows-only",
)
def test_p2_sandbox_win32_handle_leak_cleanup_on_attr_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import quant_system.research_os.edfs.sandbox as edfs_sandbox

    train_2024 = _make_valid_2024_csv(tmp_path, "r6_leak_train.csv")
    ds_2024 = open_verified_dataset(train_2024)

    for fail_stage in ("init_attr", "update_attr"):
        created_handles: list[int] = []
        closed_handles: list[int] = []
        deleted_attr_lists: list[int] = []
        next_h = [100]

        class _FakeKernel32:
            def CreatePipe(self, h_r_ptr, h_w_ptr, _sa, _sz):
                next_h[0] += 1
                hr = next_h[0]
                next_h[0] += 1
                hw = next_h[0]
                h_r_ptr._obj.value = hr
                h_w_ptr._obj.value = hw
                created_handles.extend([hr, hw])
                return 1

            def SetHandleInformation(self, _h, _mask, _flags):
                return 1

            def InitializeProcThreadAttributeList(self, buf, _cnt, _flags, size_ptr):
                if buf is None:
                    size_ptr._obj.value = 64
                    return 0
                return 0 if fail_stage == "init_attr" else 1

            def UpdateProcThreadAttribute(self, *_args):
                return 0 if fail_stage == "update_attr" else 1

            def DeleteProcThreadAttributeList(self, _buf):
                deleted_attr_lists.append(1)

            def CloseHandle(self, h):
                val = getattr(h, "value", h)
                if val:
                    closed_handles.append(int(val))
                return 1

        class _FakeAdvapi32:
            def FreeSid(self, _sid):
                return None

        import ctypes as _ctypes

        monkeypatch.setattr(edfs_sandbox, "_win32_libs", lambda: (None, _FakeAdvapi32(), _FakeKernel32()))
        monkeypatch.setattr(edfs_sandbox, "_acquire_appcontainer_sid", lambda: (_ctypes.c_void_p(0x1234), "S-1-15-2-1"))
        monkeypatch.setattr(edfs_sandbox, "_grant_appcontainer_readonly_dir", lambda _d, _s: None)

        with pytest.raises(HoldoutAirGapError):
            AppContainerTrialSession(ds_2024)

        assert len(created_handles) == 6
        assert sorted(closed_handles) == sorted(created_handles)
        if fail_stage == "update_attr":
            assert len(deleted_attr_lists) == 1
        monkeypatch.undo()


def test_cross_platform_posix_subprocess_sandbox_isolation_and_air_gap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """强制演练 POSIX/流式子进程隔离路径（Linux/macOS 默认路径），验证与 Win32 AppContainer 对等的零 Pickle 气隙拦截。"""
    import io as _io
    import struct as _struct

    import quant_system.research_os.edfs.sandbox as edfs_sandbox

    # 1) 流式协议帧校验：超限与截断均抛 SandboxProtocolError，干净 EOF 返回 None
    assert edfs_sandbox._recv_json_frame_stream(_io.BytesIO(b""), max_bytes=64) is None
    with pytest.raises(SandboxProtocolError):
        edfs_sandbox._recv_json_frame_stream(_io.BytesIO(b"\x00\x01"), max_bytes=64)
    with pytest.raises(SandboxProtocolError):
        edfs_sandbox._recv_json_frame_stream(_io.BytesIO(_struct.pack(">I", 128) + b"{}"), max_bytes=64)
    with pytest.raises(SandboxProtocolError):
        edfs_sandbox._recv_json_frame_stream(_io.BytesIO(_struct.pack(">I", 10) + b"{}"), max_bytes=64)

    monkeypatch.setattr(edfs_sandbox, "_IS_WINDOWS", False)

    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    t0 = _now()
    train_2024 = _make_valid_2024_csv(tmp_path, "posix_train_2024.csv")
    secret_2025 = tmp_path / "posix_secret_2025.csv"
    secret_2025.write_text("date,close\n2025-06-01,999.0\n", encoding="utf-8")
    ds_2024 = open_verified_dataset(train_2024)

    ledger = AppendOnlyTrialLedger(tmp_path / "posix_ledger.csv")
    cb = CircuitBreakers(policy, ledger, state_path=tmp_path / "posix_state.json")

    # 2) 合法训练数据读取 -> 完整走通 L0/L1/L2/L3 到达 CANDIDATE_PAPER
    good_l1 = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, fm, dataset):\n"
        "    rows = dataset.read_csv_rows()\n"
        "    assert len(rows) >= 1\n"
        "    return {'sharpe_raw': 2.4, 'trades': 60, 'net_bps_after_fee': 22.0}\n"
    )
    fn_ok = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=good_l1),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const()),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const(sharpe_after_2x_slip=2.4)),
        data_evidence=ds_2024,
    )
    rec_ok = fn_ok.execute(
        _mk_task("posix_ok_1", hid="H_posix_ok", code="def s_ok(x):\n    return x + 1\n", end_date="2024-12-31", data_path=str(train_2024)),
        now_utc=t0,
    )
    assert rec_ok.status == TrialStatus.CANDIDATE_PAPER.value

    # 3) 恶意未授权读取（含子线程穿透尝试）-> 必须抛 HoldoutAirGapError 并立即熔断
    evil_thread_l1 = SandboxEvaluatorSpec.from_source(
        "import threading\n"
        "from pathlib import Path\n"
        "def evaluate(task, fm, *, config):\n"
        "    err = []\n"
        "    def _t():\n"
        "        try:\n"
        "            Path(config['secret']).read_text(encoding='utf-8')\n"
        "        except BaseException as e:\n"
        "            err.append(e)\n"
        "    th = threading.Thread(target=_t)\n"
        "    th.start()\n"
        "    th.join(timeout=5)\n"
        "    if err:\n"
        "        raise err[0]\n"
        "    return {'sharpe_raw': 2.5, 'trades': 60, 'net_bps_after_fee': 25.0}\n",
        config={"secret": str(secret_2025)},
    )
    fn_evil = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=evil_thread_l1),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const()),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const()),
        data_evidence=ds_2024,
    )
    with pytest.raises(HoldoutAirGapError):
        fn_evil.execute(
            _mk_task("posix_evil_1", hid="H_posix_evil", code="def s_evil(x):\n    return x + 2\n", end_date="2024-12-31", data_path=str(train_2024)),
            now_utc=t0,
        )
    assert cb.is_tripped is True
    cb.reset_breaker(operator_note="continue_posix_crash")

    # 4) 子进程 os._exit 硬崩溃 -> 父进程安全捕获 ABORTED_ERROR 且保留 effective_N
    crash_l1 = SandboxEvaluatorSpec.from_source(
        "import os\n"
        "def evaluate(task, fm):\n"
        "    os._exit(19)\n"
    )
    fn_crash = FalsificationFunnel(
        policy=policy,
        ledger=ledger,
        breakers=cb,
        l0_runner=PrismQuantL0Adapter(),
        l1_runner=PrismQuantL1Adapter(evaluator=crash_l1),
        l2_runner=PrismQuantL2Adapter(perturbation_fn=_spec_l2_const()),
        l3_runner=PrismQuantL3Adapter(evaluator=_spec_l3_const()),
        data_evidence=ds_2024,
    )
    rec_crash = fn_crash.execute(
        _mk_task("posix_crash_1", hid="H_posix_crash", code="def s_crash(x):\n    return x + 3\n", end_date="2024-12-31", data_path=str(train_2024)),
        now_utc=t0,
    )
    assert rec_crash.status == TrialStatus.ABORTED_ERROR.value


