"""防过拟合数学门禁、EDFS L0/L3 气隙、两阶段仿真纯 OOS 门禁与预测校准 DSR 口径红队专项回归测试。

100% 离线、确定性、隔离 tmp_path，严禁触碰真实 holdout/ 或 runtime 状态。
覆盖范围：
1. EDFS L3 (`edfs/adapters.py`)：
   - 存在 returns 时父进程强制以 returns 实算 (ret_n, ret_skew, ret_kurt)，禁止标量覆盖；
   - n_obs 与 returns 长度冲突直接 fail-closed 返回 L3_OBS_MISMATCH；
   - 沙箱伪造 periods_per_year=1.0 / <12 / >525600 直接返回 L3_INVALID_PPY；
   - 无 >=2 条真实 trial_sharpes 时标量 trials_sharpe_std < 0.10 直接返回 L3_INVALID_TRIAL_STD；
   - 无 returns 佐证时超大 n_obs > 2_000_000 直接返回 L3_INVALID_OBS。
2. EDFS L0 (`edfs/adapters.py`)：
   - AST 拦截 fillna(method="bfill"/"backfill")、pct_change(-k)、diff(-k)、np.roll(x, -k)、rolling(..., center=True)，
     同时放行合法因果写法。
3. 参数高原评分 (`overfit_metrics.py`)：
   - 中心夏普 <= 0 或邻域均值 <= 0 时严禁靠零波动拿 35.0 高分（严格 <= 15.0 且低于正中心稳健策略）。
4. 两阶段仿真 (`two_stage_sim.py`)：
   - 4 根周线/月线不再借 sample_days 绕过 n_obs < 15 DSR 护栏；真实负偏厚尾严格压低 DSR；
   - 80% IS 狂赚但 4/4 OOS WF 全亏策略不再通过 passed_gate；
   - _iv_sec_map 补齐 2h / 1w / 1mo 资金费缩放；曲线降采样保留最后一个点。
5. 预测校准引擎 (`prediction/calibration_engine.py`)：
   - DSR 的 observed_sharpe 与 periods_per_year 口径严格一致且不虚增 n_obs；
   - 未建仓窗口记录 120s 切片而非被循环末尾 60s 切片覆盖。
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.prediction import calibration_engine as cal_mod
from quant_system.prediction.calibration_engine import run_crypto_5m_walkforward_backtest
from quant_system.research_os.edfs.adapters import (
    PrismQuantL0Adapter,
    PrismQuantL3Adapter,
    create_default_edfs_scheduler,
)
from quant_system.research_os.edfs.breakers import verify_data_path_for_air_gap
from quant_system.research_os.edfs.models import (
    AirGapMode,
    HoldoutAirGapError,
    HypothesisTask,
    SandboxEvaluatorSpec,
    TrialStatus,
    TriggerEvent,
    TriggerEventType,
)
from quant_system.research_os.edfs.policy import DEFAULT_POLICY_PATH
from quant_system.research_os.overfit_metrics import (
    compute_deflated_sharpe_ratio,
    score_parameter_plateau,
)
from quant_system.research_os.two_stage_sim import (
    _compute_perf_stats,
    _run_stage_b_sim_core,
    run_two_stage_simulation,
)


def _mk_task(
    trial_id: str,
    *,
    code: str = "def sig(x):\n    return x * 0.5\n",
    params: dict[str, Any] | None = None,
    data_path: str = "",
) -> HypothesisTask:
    return HypothesisTask(
        trial_id=trial_id,
        batch_id="b_redteam_l1",
        hypothesis_id=f"H_{trial_id}",
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code=code,
        params=dict(params) if params is not None else {"w": 10},
        data_end_date="2024-12-01",
        air_gap_mode=AirGapMode.ARCHIVE,
        data_path=data_path,
    )


# =============================================================================
# 1. EDFS L3 气隙防伪造：returns 优先、n_obs 校验、ppy / trials_sharpe_std 防刷分
# =============================================================================


def test_edfs_l3_returns_override_forged_scalars_and_reject_obs_mismatch() -> None:
    l3 = PrismQuantL3Adapter(min_dsr=0.90)

    # 构造 60 条强负偏厚尾收益序列（绝大多数微赚，少数大崩盘 -> skew < -2, kurt > 10）
    fat_tail_rets = [0.008] * 56 + [-0.08, -0.09, -0.10, -0.11]
    assert len(fat_tail_rets) == 60

    # 1) 沙箱同时提交 returns(60条) 与伪造 n_obs=10000 -> 直接 fail-closed 拒绝 L3_OBS_MISMATCH
    res_mismatch = l3.evaluate_raw_output(
        {
            "sharpe_after_2x_slip": 1.6,
            "returns": fat_tail_rets,
            "n_obs": 10_000,
            "skewness": 0.0,
            "kurtosis": 3.0,
            "trials_sharpe_std": 0.45,
            "cross_market_passed": True,
        },
        cumulative_effective_n=5.0,
        slippage_multiplier=2.0,
        max_token_budget=100_000,
    )
    assert res_mismatch.passed is False
    assert res_mismatch.kill_reason_code == "L3_OBS_MISMATCH"

    # 2) 沙箱提交真实 returns(60条) + 匹配的 n_obs=60，但试图用正态标量 skewness=0.0, kurtosis=3.0 覆盖真实厚尾矩
    res_real_mom = l3.evaluate_raw_output(
        {
            "sharpe_after_2x_slip": 2.4,
            "returns": fat_tail_rets,
            "n_obs": 60,
            "skewness": 0.0,
            "kurtosis": 3.0,
            "trials_sharpe_std": 0.45,
            "cross_market_passed": True,
        },
        cumulative_effective_n=5.0,
        slippage_multiplier=2.0,
        max_token_budget=100_000,
    )
    # 父进程必须以 returns 实算高阶矩为准，绝不采用伪造的 (0.0, 3.0)
    assert res_real_mom.metrics["n_obs"] == 60.0
    assert res_real_mom.metrics["skewness"] < -2.0
    assert res_real_mom.metrics["kurtosis"] > 10.0

    # 与同夏普/同观测数下被错误放行的正态假设对比：真实厚尾负偏必须严格压低 DSR
    norm_only = l3.evaluate_raw_output(
        {
            "sharpe_after_2x_slip": 2.4,
            "n_obs": 60,
            "skewness": 0.0,
            "kurtosis": 3.0,
            "trials_sharpe_std": 0.45,
            "cross_market_passed": True,
        },
        cumulative_effective_n=5.0,
        slippage_multiplier=2.0,
        max_token_budget=100_000,
    )
    assert res_real_mom.metrics["dsr_score"] < norm_only.metrics["dsr_score"] - 0.01

    # 3) returns 方差退化 / 样本不足时，禁止回落采信不可信标量
    res_degen = l3.evaluate_raw_output(
        {
            "sharpe_after_2x_slip": 2.5,
            "returns": [0.01] * 20,
            "n_obs": 20,
            "skewness": 0.0,
            "kurtosis": 3.0,
            "trials_sharpe_std": 0.45,
            "cross_market_passed": True,
        },
        cumulative_effective_n=1.0,
        slippage_multiplier=2.0,
        max_token_budget=100_000,
    )
    assert res_degen.passed is False
    assert res_degen.kill_reason_code == "L3_MISSING_MOMENTS"

    # 4) 无 returns 佐证时提交极端超大 n_obs -> L3_INVALID_OBS
    res_huge_n = l3.evaluate_raw_output(
        {
            "sharpe_after_2x_slip": 1.2,
            "n_obs": 5_000_000,
            "skewness": 0.0,
            "kurtosis": 3.0,
            "trials_sharpe_std": 0.45,
            "cross_market_passed": True,
        },
        cumulative_effective_n=10.0,
        slippage_multiplier=2.0,
        max_token_budget=100_000,
    )
    assert res_huge_n.passed is False
    assert res_huge_n.kill_reason_code == "L3_INVALID_OBS"


def test_edfs_l3_rejects_forged_ppy_and_tiny_trial_std_unit_and_e2e(tmp_path: Path) -> None:
    l3 = PrismQuantL3Adapter(min_dsr=0.90)

    # 1) 沙箱伪造 periods_per_year=1.0 或 <12 或 >525600 -> L3_INVALID_PPY
    for bad_ppy in (1.0, 0.5, 11.9, -252.0, 525_601.0):
        res_ppy = l3.evaluate_raw_output(
            {
                "sharpe_after_2x_slip": 1.2,
                "n_obs": 252,
                "skewness": 0.0,
                "kurtosis": 3.0,
                "trials_sharpe_std": 0.45,
                "periods_per_year": bad_ppy,
                "cross_market_passed": True,
            },
            cumulative_effective_n=10.0,
            slippage_multiplier=2.0,
            max_token_budget=100_000,
        )
        assert res_ppy.passed is False
        assert res_ppy.kill_reason_code == "L3_INVALID_PPY"

    # 构造函数同样拒绝非法 periods_per_year
    with pytest.raises(HoldoutAirGapError):
        PrismQuantL3Adapter(periods_per_year=1.0)
    with pytest.raises(HoldoutAirGapError):
        PrismQuantL3Adapter(periods_per_year=600_000.0)

    # 2) 无 >=2 条真实 trial_sharpes 分布时，极小标量 trials_sharpe_std=0.001 / 0.09 -> L3_INVALID_TRIAL_STD
    for tiny_std in (0.001, 0.05, 0.099):
        res_std = l3.evaluate_raw_output(
            {
                "sharpe_after_2x_slip": 1.2,
                "n_obs": 252,
                "skewness": 0.0,
                "kurtosis": 3.0,
                "trials_sharpe_std": tiny_std,
                "cross_market_passed": True,
            },
            cumulative_effective_n=50.0,
            slippage_multiplier=2.0,
            max_token_budget=100_000,
        )
        assert res_std.passed is False
        assert res_std.kill_reason_code == "L3_INVALID_TRIAL_STD"

    # 3) 同时提供真实 trial_sharpes 与伪造极小标量 -> 父进程优先采用真实 trial_sharpes 实算标准差
    res_dist_wins = l3.evaluate_raw_output(
        {
            "sharpe_after_2x_slip": 1.5,
            "n_obs": 252,
            "skewness": 0.0,
            "kurtosis": 3.0,
            "trials_sharpe_std": 0.001,
            "trial_sharpes": [0.2, 0.9, 1.6],  # ddof=1 std == 0.7
            "cross_market_passed": True,
        },
        cumulative_effective_n=20.0,
        slippage_multiplier=2.0,
        max_token_budget=100_000,
    )
    assert res_dist_wins.metrics["trials_sharpe_std"] == pytest.approx(0.7, abs=1e-4)

    # 4) 端到端沙箱验证：经 create_default_edfs_scheduler 运行恶意 L3 评估器伪造 ppy=1.0 / trials_sharpe_std=0.001 / n_obs=10000
    valid_csv = tmp_path / "valid_2024.csv"
    valid_csv.write_text("date,close\n2024-11-30,100.0\n", encoding="utf-8")
    l1_ok = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, fm):\n    return {'sharpe_raw': 2.0, 'trades': 50, 'net_bps_after_fee': 18.0}\n"
    )
    l2_ok = SandboxEvaluatorSpec.from_source(
        "def evaluate(task, pct):\n    return [1.8, 1.9, 2.0, 1.95, 1.85]\n"
    )
    t0 = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)

    evil_cases = [
        (
            "evil_ppy",
            "def evaluate(task, sm, cap):\n"
            "    return {'sharpe_after_2x_slip': 0.9, 'n_obs': 252, 'skewness': 0.0, 'kurtosis': 3.0, "
            "'trials_sharpe_std': 0.45, 'periods_per_year': 1.0, 'cross_market_passed': True}\n",
            "L3_INVALID_PPY",
        ),
        (
            "evil_std",
            "def evaluate(task, sm, cap):\n"
            "    return {'sharpe_after_2x_slip': 0.9, 'n_obs': 252, 'skewness': 0.0, 'kurtosis': 3.0, "
            "'trials_sharpe_std': 0.001, 'cross_market_passed': True}\n",
            "L3_INVALID_TRIAL_STD",
        ),
        (
            "evil_nobs",
            "def evaluate(task, sm, cap):\n"
            "    return {'sharpe_after_2x_slip': 1.2, 'returns': [0.01, -0.005, 0.008, -0.004, 0.012, -0.003], "
            "'n_obs': 10000, 'trials_sharpe_std': 0.45, 'cross_market_passed': True}\n",
            "L3_OBS_MISMATCH",
        ),
    ]
    for idx, (tag, l3_src, expected_code) in enumerate(evil_cases):
        sched = create_default_edfs_scheduler(
            policy_path=DEFAULT_POLICY_PATH,
            repo_root=tmp_path / f"repo_{tag}",
            l1_evaluator=l1_ok,
            l2_perturbation_fn=l2_ok,
            l3_evaluator=SandboxEvaluatorSpec.from_source(l3_src),
            data_evidence=verify_data_path_for_air_gap(valid_csv),
        )
        task = _mk_task(f"t_{tag}_{idx}", code=f"def s_{tag}(x):\n    return x * {idx + 2}\n", data_path=str(valid_csv))
        sched.enqueue_event(TriggerEvent(f"ev_{tag}", TriggerEventType.MANUAL_HYPOTHESIS, 2, t0, {"tasks": [task]}))
        rec = sched.tick(now_utc=t0)["records"][0]
        assert rec.status == TrialStatus.KILLED_L3.value
        assert rec.kill_reason_code == expected_code


# =============================================================================
# 2. EDFS L0 AST 扫描补齐：bfill / pct_change(-k) / diff(-k) / np.roll(-k) / rolling(center=True)
# =============================================================================


@pytest.mark.parametrize(
    "code,expected_pass",
    [
        # 必须拦截的未来函数写法
        ("def f(df):\n    return df['close'].fillna(method='bfill')\n", False),
        ("def f(df):\n    return df['close'].fillna(method='backfill')\n", False),
        ("def f(df):\n    return df['close'].fillna(None, 'bfill')\n", False),
        ("def f(df, m):\n    return df['close'].fillna(method=m)\n", False),
        ("def f(df, kw):\n    return df['close'].fillna(**kw)\n", False),
        ("def f(df):\n    return df['close'].pct_change(-1)\n", False),
        ("def f(df):\n    return df['close'].pct_change(periods=-2)\n", False),
        ("def f(df):\n    return df['close'].pct_change(0 - 1)\n", False),
        ("def f(df, k):\n    return df['close'].pct_change(k)\n", False),
        ("def f(df):\n    return df['close'].diff(-1)\n", False),
        ("def f(df):\n    return df['close'].diff(periods=-3)\n", False),
        ("def f(df):\n    return df['close'].diff(1 - 3)\n", False),
        ("def f(df, k):\n    return df['close'].diff(k)\n", False),
        ("def f(x):\n    return np.roll(x, -1)\n", False),
        ("def f(x):\n    return numpy.roll(x, shift=-2)\n", False),
        ("def f(x):\n    return np.roll(x, (0, -1))\n", False),
        ("def f(x, k):\n    return np.roll(x, k)\n", False),
        ("def f(df):\n    return df['close'].rolling(20, center=True).mean()\n", False),
        ("def f(df):\n    return df['close'].rolling(20, 5, True).mean()\n", False),
        ("def f(df, c):\n    return df['close'].rolling(20, center=c).mean()\n", False),
        ("def f(df, kw):\n    return df['close'].rolling(**kw).mean()\n", False),
        # 必须放行的合法因果写法
        ("def f(df):\n    return df['close'].fillna(0.0)\n", True),
        ("def f(df):\n    return df['close'].fillna(method='ffill')\n", True),
        ("def f(df):\n    return df['close'].fillna(method='pad')\n", True),
        ("def f(df):\n    return df['close'].pct_change()\n", True),
        ("def f(df):\n    return df['close'].pct_change(1)\n", True),
        ("def f(df):\n    return df['close'].pct_change(periods=5)\n", True),
        ("def f(df):\n    return df['close'].diff()\n", True),
        ("def f(df):\n    return df['close'].diff(2)\n", True),
        ("def f(x):\n    return np.diff(x)\n", True),
        ("def f(x):\n    return np.roll(x, 1)\n", True),
        ("def f(x):\n    return np.roll(x, shift=2)\n", True),
        ("def f(df):\n    return df['close'].rolling(20).mean()\n", True),
        ("def f(df):\n    return df['close'].rolling(20, min_periods=5, center=False).std()\n", True),
    ],
)
def test_edfs_l0_ast_blocks_lookahead_and_allows_causal_ops(code: str, expected_pass: bool) -> None:
    res = PrismQuantL0Adapter().run(_mk_task("t_l0_pit", code=code), max_free_params=4)
    assert res.passed is expected_pass
    if not expected_pass:
        assert res.kill_reason_code == "PIT_VIOLATION"


# =============================================================================
# 3. 参数高原评分：负夏普 / 非正中心夏普不得凭零波动拿 35.0 高分
# =============================================================================


def test_score_parameter_plateau_penalizes_negative_and_non_positive_sharpes() -> None:
    all_neg_flat = score_parameter_plateau([-2.0, -2.0, -2.0, -2.0, -2.0])
    all_zero = score_parameter_plateau([0.0, 0.0, 0.0, 0.0, 0.0])
    neg_center = score_parameter_plateau([0.5, 0.4, -0.1, 0.4, 0.5])
    neg_mean = score_parameter_plateau([-1.0, -0.8, 0.6, -0.8, -1.0])
    modest_pos = score_parameter_plateau([0.35, 0.38, 0.40, 0.37, 0.36])
    robust_pos = score_parameter_plateau([0.92, 0.94, 0.95, 0.93, 0.91])

    for bad in (all_neg_flat, all_zero, neg_center, neg_mean):
        assert bad["plateau_score"] <= 15.0
        assert bad["plateau_score"] == 0.0
        assert bad["status"] == "FRAGILE_CLIFF"
        assert bad["plateau_score"] < modest_pos["plateau_score"]
        assert bad["plateau_score"] < robust_pos["plateau_score"]

    assert robust_pos["status"] == "ROBUST_PLATEAU"
    assert robust_pos["plateau_score"] > 85.0


# =============================================================================
# 4. two_stage_sim：4 根周线不绕过 DSR、真实高阶矩惩罚、纯 OOS 门禁、资金费与曲线末点
# =============================================================================


def test_two_stage_sim_4_weekly_bars_cannot_bypass_dsr_and_fat_tails_reduce_dsr() -> None:
    # 1) 4 根周线（sample_days = 28 >= 15，但真实 bar 观测数 n_obs = 4 < 15）-> DSR 必须为 0.0
    t0 = 1_730_000_000
    rets_4w = np.array([0.04, 0.05, 0.03, 0.06], dtype=np.float64)
    ts_4w = np.array([t0 + i * 7 * 86400 for i in range(4)], dtype=np.int64)
    perf_4w = _compute_perf_stats(rets_4w, np.ones(4), "1w", n_trials=12, market="crypto", timestamps=ts_4w)
    assert perf_4w["sample_days"] >= 20.0
    assert perf_4w["n_obs"] == 4
    assert perf_4w["dsr_prob"] == 0.0

    # 同样验证 4 根月线（sample_days ~ 120）亦无法绕过 n_obs < 15
    perf_4m = _compute_perf_stats(rets_4w, np.ones(4), "1mo", n_trials=12, market="tradfi")
    assert perf_4m["n_obs"] == 4
    assert perf_4m["dsr_prob"] == 0.0

    # 2) 真实负偏厚尾收益序列 vs 同夏普正态近似：DSR 必须真实反映负偏/峰度惩罚
    n_days = 252
    ts_d = np.array([t0 + i * 86400 for i in range(n_days)], dtype=np.int64)
    # 248 天小赚 + 4 天黑天鹅大跌，整体仍保持显著正均值与正夏普，但强负偏 (skew < -5) 且高厚尾 (kurt > 30)
    fat_rets = np.full(n_days, 0.0045, dtype=np.float64)
    fat_rets[[40, 100, 160, 220]] = -0.10
    perf_fat = _compute_perf_stats(fat_rets, np.ones(n_days), "1d", n_trials=12, market="crypto", timestamps=ts_d)
    assert perf_fat["skewness"] < -5.0
    assert perf_fat["kurtosis"] > 30.0
    naive_gauss_dsr = compute_deflated_sharpe_ratio(
        perf_fat["sharpe"],
        n_obs=n_days,
        n_trials=12,
        skewness=0.0,
        kurtosis=3.0,
        market="crypto",
        periods_per_year=365.0,
    )["dsr_prob"]
    assert perf_fat["dsr_prob"] < naive_gauss_dsr - 0.01


def test_two_stage_sim_passed_gate_blocks_is_overfit_when_oos_and_wf_all_lose() -> None:
    """构造前 80% IS 单边稳赢（全样本指标全绿）、后 20% OOS (4/4 折) 全亏的典型过拟合序列，验证 passed_gate=False。"""
    n = 400
    oos_split = int(n * 0.80)  # 320
    t0 = 1_730_000_000
    candles: list[dict[str, Any]] = []
    px = 100.0
    for i in range(n):
        # 周期性信号触发充足换手（trade_count >= 20）
        cycle = (i % 10) < 7
        if i < oos_split:
            # 80% IS：买方订单流强时次 bar 必涨，弱时横盘微调 -> 极高 IS 夏普与低回撤
            ofi_buy = 0.85 if cycle else 0.50
            ret = 0.0045 if ((i - 1) % 10) < 7 else 0.0001
        else:
            # 20% OOS（80 根 -> 4 折每折 20 根）：同买方订单流信号后次 bar 必跌 -> 4/4 OOS 折全亏！
            ofi_buy = 0.85 if cycle else 0.50
            ret = -0.0038 if ((i - 1) % 10) < 7 else 0.0001
        o = px
        c = max(1.0, o * (1.0 + ret))
        h = max(o, c) * 1.0008
        lo = min(o, c) * 0.9992
        v = 50_000.0
        candles.append({
            "t": t0 + i * 86400,
            "o": o,
            "h": h,
            "l": lo,
            "c": c,
            "v": v,
            "qv": v * c,
            "n": 150,
            "tbv": v * ofi_buy,
            "tbqv": v * c * ofi_buy,
            "oi": 100_000.0,
            "oi_usd": 100_000.0 * c,
            "funding_rate": 0.0,
            "taker_ls_ratio": 1.2 if cycle else 1.0,
        })
        px = c

    res = run_two_stage_simulation(
        candles,
        formula="orderflow_imbalance",
        interval="1d",
        market="crypto",
        entry_z=0.5,
        exit_z=0.1,
        allow_short=False,
        taker_fee_bps=2.0,
        maker_fee_bps=1.0,
        base_spread_bps=1.0,
        impact_coeff=0.2,
        queue_fill_prob=1.0,
        funding_annual_bps=0.0,
        target_vol_ann=2.0,
        high_vol_scale=1.0,
        max_dd_halt_pct=35.0,
        n_trials_audit=5,
    )
    assert res["ok"] is True
    m_full = res["stage_b_simulation"]["metrics"]
    m_oos = res["stage_b_simulation"]["oos_metrics"]
    wf = res["walk_forward"]

    # 确认构造确实达成了“全样本红线全绿（旧 Bug 会误放行 passed_gate=True）但 4/4 OOS 全亏”
    assert m_full["sharpe"] >= 0.8
    assert m_full["max_drawdown_pct"] <= 20.0
    assert m_full["dsr_prob"] >= 0.60
    assert m_full["trade_count"] >= 8
    assert wf["total_folds"] == 4
    assert wf["positive_folds"] == 0
    assert wf["wf_passed"] is False
    assert m_oos["total_return_pct"] < 0.0
    assert m_oos["sharpe"] < 0.0

    # 修复后：纯 OOS 与 Walk-Forward 门禁必须彻底拦截！
    assert res["stage_b_simulation"]["passed_gate"] is False


def test_two_stage_sim_funding_interval_map_and_curve_tail_point() -> None:
    # 1) 验证 _iv_sec_map 补齐 2h / 1w / 1mo 后真实资金费率缩放比例严格对齐 8h (28800s) 基准
    n_fr = 12
    px = np.full(n_fr, 100.0, dtype=np.float64)
    vols = np.full(n_fr, 1_000_000.0, dtype=np.float64)
    rv = np.full(n_fr, 0.001, dtype=np.float64)
    pos_t = np.ones(n_fr, dtype=np.float64)
    regs = ["trend_up"] * n_fr
    fr_8h = np.full(n_fr, 0.0001, dtype=np.float64)  # 1bp / 8h

    for iv, expected_scale in (("2h", 7200.0 / 28800.0), ("1w", 604800.0 / 28800.0), ("1mo", 2592000.0 / 28800.0)):
        sim = _run_stage_b_sim_core(
            px, px, px, px, vols, rv, pos_t, regs,
            interval=iv,
            market="crypto",
            taker_fee_bps=0.0,
            maker_fee_bps=0.0,
            base_spread_bps=0.0,
            impact_coeff=0.0,
            queue_fill_prob=1.0,
            funding_annual_bps=900.0,
            target_vol_ann=10.0,
            high_vol_scale=1.0,
            max_dd_halt_pct=50.0,
            liquidate_end=False,
            funding_rates=fr_8h,
        )
        # 11 根活动 bar (i=1..11) 均满仓 1.0，每根资金费精确为 0.0001 * expected_scale
        assert sim["cost_funding_acc"] == pytest.approx(11.0 * 0.0001 * expected_scale, rel=1e-6)

    # 2) 曲线降采样：n=350 -> stride=2，(350 - 1) % 2 == 1 != 0 -> 必须补入最后一个点 idx=349
    n_c = 350
    t0 = 1_730_000_000
    candles = []
    p = 100.0
    for i in range(n_c):
        p = p * (1.0 + 0.0005 * math.sin(i * 0.2))
        candles.append({
            "t": t0 + i * 900,
            "o": p,
            "h": p * 1.001,
            "l": p * 0.999,
            "c": p,
            "v": 10_000.0,
            "tbv": 5_500.0,
        })
    res = run_two_stage_simulation(candles, interval="15m", market="crypto")
    assert res["ok"] is True
    curves = res["curves"]
    assert curves[-1]["idx"] == n_c - 1
    assert curves[-1]["t"] == candles[-1]["t"]
    assert curves[-1]["sim_pos"] == pytest.approx(0.0, abs=1e-12)


# =============================================================================
# 5. prediction/calibration_engine.py：DSR 口径一致 & 未建仓记录 120s 切片而非 60s
# =============================================================================


def _make_5m_aligned_klines(n_windows: int = 80, *, step_amp: float = 0.0022) -> list[dict[str, float]]:
    base_ms = 1_796_000_100_000
    assert base_ms % 300_000 == 0
    total_bars = n_windows * 5 + 60
    klines: list[dict[str, float]] = []
    px = 90_000.0
    for i in range(total_bars):
        oms = base_ms + i * 60_000
        # 制造 5m 窗口内前 3m（含 120s 切片）趋势明显、第 4m（60s 切片）回撤的结构，利于同时产生交易与区分 120s vs 60s
        pos_in_5m = i % 5
        sign = 1.0 if ((i // 5) % 2 == 0) else -1.0
        if pos_in_5m in (0, 1, 2):
            step = sign * step_amp
        elif pos_in_5m == 3:
            step = -sign * (step_amp * 1.6)
        else:
            step = sign * (step_amp * 0.4)
        op = px
        cl = op * (1.0 + step)
        klines.append({
            "open_ms": float(oms),
            "close_ms": float(oms + 59_999),
            "open": op,
            "high": max(op, cl) * 1.0004,
            "low": min(op, cl) * 0.9996,
            "close": cl,
            "volume": 120.0,
        })
        px = cl
    return klines


def test_calibration_engine_dsr_ann_factor_alignment_and_zero_trade_guard(tmp_path: Path) -> None:
    # 1) 正常有交易场景：DSR 的 periods_per_year 严格等于 ann_factor = min(trades, 100)，绝不回落默认 252
    klines = _make_5m_aligned_klines(n_windows=70, step_amp=0.0032)
    rep = run_crypto_5m_walkforward_backtest(
        symbol="BTCUSDT",
        windows=70,
        min_edge_pct=1.0,
        slippage_bps=40.0,
        klines=klines,
        save_path=tmp_path / "cal_dsr.json",
    )
    assert rep["ok"] is True
    n_tr = int(rep["simulation"]["trades"])
    dsr = rep["deflated_sharpe_ratio"]
    assert n_tr >= 3
    assert n_tr < 100  # 关键：直接检验 <100 笔交易时 ann_factor=n_tr != 252
    expected_ann = float(min(n_tr, 100))
    assert dsr["n_obs"] == n_tr
    assert dsr["periods_per_year"] == pytest.approx(expected_ann, abs=1e-6)
    assert dsr["periods_per_year"] != pytest.approx(252.0)
    # 校验 observed_per_obs_sharpe == observed_sharpe / sqrt(ann_factor)（口径完全自洽）
    assert dsr["observed_per_obs_sharpe"] == pytest.approx(
        dsr["observed_sharpe"] / math.sqrt(expected_ann), abs=1e-4
    )

    # 2) 零交易场景（超高 min_edge_pct=20.0）：n_obs 必须如实为 0（不再虚增成 10），DSR=0.0
    rep_zero = run_crypto_5m_walkforward_backtest(
        symbol="BTCUSDT",
        windows=50,
        min_edge_pct=20.0,
        slippage_bps=300.0,
        klines=klines,
        save_path=tmp_path / "cal_zero.json",
    )
    assert rep_zero["ok"] is True
    assert rep_zero["simulation"]["trades"] == 0
    assert rep_zero["deflated_sharpe_ratio"]["n_obs"] == 0
    assert rep_zero["deflated_sharpe_ratio"]["dsr_prob"] == 0.0
    assert rep_zero["deflated_sharpe_ratio"]["verdict"] == "UNRELIABLE_OVERFIT"


def test_calibration_engine_unentered_window_records_120s_slice_not_60s(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证未建仓窗口送入滚动在线 kappa 学习的是 120s 切片 (p_t_raw, p_mkt)，而非循环末尾被覆盖的 60s 切片。"""
    base_ms = 1_796_000_100_000
    total_bars = 45 * 5 + 60
    klines: list[dict[str, float]] = []
    px = 90_000.0
    for i in range(total_bars):
        oms = base_ms + i * 60_000
        win_idx = i // 5
        pos_in_5m = i % 5
        sign = 1.0 if (win_idx % 2 == 0) else -1.0
        # 逐窗口微调幅度，确保 120s 切片在温和区间 (非饱和) 且 60s 切片显著反向回撤
        amp = 0.0004 + 0.00003 * (win_idx % 23)
        if pos_in_5m in (0, 1, 2):
            step = sign * amp
        elif pos_in_5m == 3:
            step = -sign * (amp * 2.6)
        else:
            step = sign * (amp * 0.5)
        op = px
        cl = op * (1.0 + step)
        klines.append({
            "open_ms": float(oms),
            "close_ms": float(oms + 59_999),
            "open": op,
            "high": max(op, cl) * 1.0004,
            "low": min(op, cl) * 0.9996,
            "close": cl,
            "volume": 120.0,
        })
        px = cl

    orig_price = cal_mod.compute_student_t_jump_up_probability
    orig_cal = cal_mod.apply_online_bayesian_calibration

    fit_seen_counts: dict[tuple[float, float], int] = {}
    slice_120_pairs: set[tuple[float, float]] = set()
    slice_60_pairs: set[tuple[float, float]] = set()
    in_slice_sec: list[int | None] = [None]

    def _spy_price_v2(*args: Any, **kwargs: Any) -> dict[str, Any]:
        in_slice_sec[0] = int(round(float(kwargs["seconds_remaining"])))
        return orig_price(*args, **kwargs)

    def _spy_cal_v2(raw_p: float, mkt_p: float, *, kappa: float = 0.75) -> float:
        pair = (round(float(raw_p), 6), round(float(mkt_p), 6))
        sec = in_slice_sec[0]
        if sec is not None:
            if sec == 120:
                slice_120_pairs.add(pair)
            elif sec == 60:
                slice_60_pairs.add(pair)
            in_slice_sec[0] = None
        else:
            fit_seen_counts[pair] = fit_seen_counts.get(pair, 0) + 1
        return orig_cal(raw_p, mkt_p, kappa=kappa)

    monkeypatch.setattr(cal_mod, "compute_student_t_jump_up_probability", _spy_price_v2)
    monkeypatch.setattr(cal_mod, "apply_online_bayesian_calibration", _spy_cal_v2)

    rep = run_crypto_5m_walkforward_backtest(
        symbol="BTCUSDT",
        windows=45,
        min_edge_pct=20.0,  # 确保全部窗口未建仓，100% 走未建仓记录分支
        slippage_bps=300.0,
        klines=klines,
        save_path=tmp_path / "cal_120s.json",
    )
    assert rep["ok"] is True
    assert rep["simulation"]["trades"] == 0
    # 确认 120s 与 60s 切片确实存在清晰差异（否则测试无区分度）
    only_120 = slice_120_pairs - slice_60_pairs
    only_60 = slice_60_pairs - slice_120_pairs
    assert len(only_120) >= 10
    assert len(only_60) >= 10
    assert len(fit_seen_counts) >= 20

    # 修复后：喂入在线 kappa 拟合的全部历史未建仓样本均来自 120s 切片，绝不含仅属于 60s 切片的样本！
    fit_pairs = set(fit_seen_counts.keys())
    assert fit_pairs.issubset(slice_120_pairs)
    assert len(fit_pairs & only_120) >= 10
    assert len(fit_pairs & only_60) == 0
