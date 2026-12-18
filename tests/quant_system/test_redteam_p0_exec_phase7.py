"""Phase VII 执行策略与回放实验室 P0/P1 红队专杀回归测试套件。

锁定以下全部关键红队修复，杜绝“精致死代码装饰品”、“微价归零/负价”、“放水打折”、“L2 前视泄漏”、
“TWAP 时间穿越”、“队列双扣/死锁”与“静态安全白名单绕过”回退：
1. Avellaneda-Stoikov × OFI `reservation_price` 真正驱动挂单价与状态机（改变 `sigma_bps` 真实改变 `limit_price`/`action`）；
2. 微价资产（如 PEPE @ `4e-7`）Post-Only 限价与保护性止损严格 `> 0`（绝不负价或归零）；
3. 锁盘（`bid == ask`）显式 `tick_size=0.01` 严格落在整倍网格上，杜绝 `99.999` 与 16 位 `nextafter` 小数；
4. 倒挂盘口（`bid > ask`）显式标记 `crossed_book_detected=True` 并采取保守价格（绝不静默互换）；
5. `NaN`/`Inf`/`bool`/超大数值整浮点入参防爆，绝不未捕获抛 `ValueError`/`OverflowError`；
6. `compute_correlation_cluster_weights` 带符号敞口相关性聚类 + 真实 `w^T rho w` 分母，绝不错杀完美对冲配对 `[+0.30, -0.30]`；
7. `cta_execution.py` 时段护栏接入 `adaptive_as_ofi`、`:02` 闭区间覆盖、移除谎报保底 `max(0.5, ...)` 返回真实带符号省磨损；
8. 今日 L2 深度不对称性与瞬时 OFI 严格对称化剥离，对历史回放挂单动作与 IS 影响严格为 0；
9. 队列逐 bar 累计消耗不死锁且无双扣（浅击穿 + 精确触价 + 离线仿真撤单别名 `abort_simulated_order`）；
10. `UNIFORM_TWAP` 步末转 Taker 严格按收盘价 `bar["c"]` 结算（杜绝回溯 `0.5*(open+close)`）；
11. 移除 `0.055` 逆向选择放水打折与 `0.75 * same_depth` 旁路 AC 切片后门（`$5k` 下 AC 真实分步生效），并用独立 Perold 总差额交叉核对四维恒等。
"""

from __future__ import annotations

import ast
from datetime import datetime, timezone
from decimal import Decimal
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.prism_core.alpha_x.queue_sim import QueueAwarePerpSimulator
from quant_system.research_os.adaptive_execution_policy import (
    compute_adaptive_maker_quote,
    compute_almgren_chriss_schedule,
)
from quant_system.research_os.cta_execution import (
    compute_correlation_cluster_weights,
    evaluate_execution_timing_window,
    plan_cta_execution_slices,
)
from quant_system.research_os.execution_alpha_bench import (
    EXECUTION_ALGO_NAMES,
    WARMUP_BARS,
    run_execution_alpha_ab_benchmark,
)
from tests.quant_system.test_p7_execution_alpha_bench import (
    _make_oscillating_bars,
    _make_toxic_selloff_bars,
)


def _is_exact_tick_multiple(price: float, tick: float) -> bool:
    d_price = Decimal(str(price))
    d_tick = Decimal(str(tick))
    return (d_price % d_tick) == Decimal("0")


def test_reservation_price_and_sigma_bps_genuinely_drive_action_and_limit_price() -> None:
    """大幅改变 sigma_bps 必须真实驱动 reservation_price 并改变 limit_price 或 action（消灭死代码装饰品）。"""
    # 1) 非毒流宽点差：sigma_bps 从 15 -> 50 -> 120 依次推动保留价、加深内嵌并最终跨越对手盘触发 CROSS_IOC
    q_low_vol = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.10,
        tick_size=0.01,
        ofi=0.0,
        vpin=0.10,
        sigma_bps=15.0,
        urgency=0.50,
        remaining_ratio=1.0,
        elapsed_steps=0,
        horizon_steps=6,
    )
    q_mid_vol = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.10,
        tick_size=0.01,
        ofi=0.0,
        vpin=0.10,
        sigma_bps=55.0,
        urgency=0.50,
        remaining_ratio=1.0,
        elapsed_steps=0,
        horizon_steps=6,
    )
    q_high_vol = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.10,
        tick_size=0.01,
        ofi=0.0,
        vpin=0.10,
        sigma_bps=125.0,
        urgency=0.50,
        remaining_ratio=1.0,
        elapsed_steps=0,
        horizon_steps=6,
    )
    assert q_low_vol["reservation_price"] < q_mid_vol["reservation_price"] < q_high_vol["reservation_price"]
    assert q_low_vol["action"] == "IMPROVE_TICK"
    assert q_mid_vol["action"] == "IMPROVE_TICK"
    assert q_mid_vol["limit_price"] > q_low_vol["limit_price"]
    assert q_mid_vol["limit_price"] < 100.10
    assert q_high_vol["action"] == "CROSS_IOC"
    assert q_high_vol["post_only"] is False
    assert "reservation_price_cross" in q_high_vol["reasons"]

    # 2) 毒流防守场景：提高 sigma_bps 放大逆向选择并拉低保留价，使 STEP_BACK_DEFENSIVE 退守更深
    q_tox_calm = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.10,
        tick_size=0.01,
        ofi=0.0,
        vpin=0.72,
        sigma_bps=15.0,
        urgency=0.50,
    )
    q_tox_storm = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.10,
        tick_size=0.01,
        ofi=0.0,
        vpin=0.72,
        sigma_bps=100.0,
        urgency=0.50,
    )
    assert q_tox_calm["action"] == "STEP_BACK_DEFENSIVE"
    assert q_tox_storm["action"] == "STEP_BACK_DEFENSIVE"
    assert q_tox_storm["reservation_price"] < q_tox_calm["reservation_price"]
    assert q_tox_storm["limit_price"] < q_tox_calm["limit_price"] < 100.0

    # 3) 轻度逆向流 + 高波将保留价压出盘口外时，必须阻断 IMPROVE_TICK 门槛（不再盲目加价抢队首）
    q_blocked = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.10,
        tick_size=0.01,
        ofi=-0.30,
        vpin=0.58,
        sigma_bps=80.0,
        urgency=0.50,
        elapsed_steps=0,
        horizon_steps=6,
    )
    assert q_blocked["action"] != "IMPROVE_TICK"
    assert q_blocked["post_only"] is True
    assert q_blocked["limit_price"] <= 100.0


def test_micro_price_pepe_4e7_strictly_positive_limits_and_protective_stops() -> None:
    """微价资产（PEPE @ 4e-7）无论被动挂单、自适应策略还是保护性止损，价格必须严格 > 0 且守 Post-Only。"""
    pepe_mid = 4e-7
    pepe_bid = 3.998e-7
    pepe_ask = 4.002e-7
    calm_ts = datetime(2026, 6, 15, 10, 25, tzinfo=timezone.utc)

    for side in ("BUY", "SELL"):
        # adaptive_execution_policy: 正常被动单 + 保护性止损单
        q_norm = compute_adaptive_maker_quote(
            side=side,
            bid=pepe_bid,
            ask=pepe_ask,
            urgency=0.4,
            is_protective_exit=False,
        )
        assert q_norm["limit_price"] > 0.0
        assert q_norm["reservation_price"] > 0.0
        assert q_norm["post_only"] is True
        if side == "BUY":
            assert q_norm["limit_price"] < pepe_ask
        else:
            assert q_norm["limit_price"] > pepe_bid

        q_prot = compute_adaptive_maker_quote(
            side=side,
            bid=pepe_bid,
            ask=pepe_ask,
            urgency=0.0,
            vpin=0.95,
            is_protective_exit=True,
        )
        assert q_prot["action"] == "PROTECTIVE_IOC"
        assert q_prot["post_only"] is False
        assert q_prot["limit_price"] > 0.0

        # cta_execution: standard / adaptive_as_ofi / protective_exit
        for style in ("standard", "adaptive_as_ofi"):
            plan = plan_cta_execution_slices(
                symbol="PEPEUSDT",
                side=side,
                order_notional_usd=1_000.0,
                ref_price=pepe_mid,
                bid=pepe_bid,
                ask=pepe_ask,
                bar_dollar_volume=500_000.0,
                market="crypto",
                ts=calm_ts,
                execution_style=style,
                urgency=0.4,
            )
            assert plan["limit_price"] > 0.0, f"{style} {side} 算出非正价格: {plan['limit_price']}"
            if plan["post_only"]:
                if side == "BUY":
                    assert 0.0 < plan["limit_price"] < pepe_ask
                else:
                    assert plan["limit_price"] > pepe_bid

        plan_prot = plan_cta_execution_slices(
            symbol="PEPEUSDT",
            side=side,
            order_notional_usd=1_000.0,
            ref_price=pepe_mid,
            bid=pepe_bid,
            ask=pepe_ask,
            market="crypto",
            is_protective_exit=True,
            ts=calm_ts,
        )
        assert plan_prot["order_mode"] == "PROTECTIVE_LIMIT_IOC"
        assert plan_prot["post_only"] is False
        assert plan_prot["limit_price"] > 0.0


def test_locked_book_explicit_tick_grid_alignment_and_no_nextafter_garbage() -> None:
    """锁盘（bid == ask）传入显式 tick_size=0.01 时，Post-Only 价格必须严格落于整倍网格，绝不产生 99.999 或 16 位小数。"""
    q_buy = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.0,
        tick_size=0.01,
        urgency=0.3,
    )
    assert q_buy["post_only"] is True
    assert q_buy["limit_price"] == 99.99
    assert _is_exact_tick_multiple(q_buy["limit_price"], 0.01)

    q_sell = compute_adaptive_maker_quote(
        side="SELL",
        bid=100.0,
        ask=100.0,
        tick_size=0.01,
        urgency=0.3,
    )
    assert q_sell["post_only"] is True
    assert q_sell["limit_price"] == 100.01
    assert _is_exact_tick_multiple(q_sell["limit_price"], 0.01)

    # 非整倍盘口 + 显式 tick_size=0.01 同样严格落在 0.01 网格上
    q_odd = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.005,
        ask=100.005,
        tick_size=0.01,
        urgency=0.2,
    )
    assert q_odd["post_only"] is True
    assert q_odd["limit_price"] < 100.005
    assert _is_exact_tick_multiple(q_odd["limit_price"], 0.01)

    # 无显式 tick 的锁盘绝不退化为 math.nextafter 的 16 位有效小数
    q_no_tick = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.0,
        urgency=0.2,
    )
    assert q_no_tick["post_only"] is True
    assert 0.0 < q_no_tick["limit_price"] < 100.0
    assert q_no_tick["limit_price"] != math.nextafter(100.0, -math.inf)


def test_crossed_book_explicit_flag_conservative_pricing_and_nan_inf_safety() -> None:
    """倒挂盘口显式标记 crossed_book_detected=True 且保守挂单；NaN/Inf 整浮点入参绝不未捕获崩溃。"""
    q_cb_buy = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.20,
        ask=100.00,
        tick_size=0.01,
        urgency=0.6,
    )
    assert q_cb_buy["crossed_book_detected"] is True
    assert q_cb_buy["action"] == "STEP_BACK_DEFENSIVE"
    assert q_cb_buy["post_only"] is True
    assert q_cb_buy["spread_bps"] == 0.0
    assert q_cb_buy["limit_price"] < 100.00
    assert _is_exact_tick_multiple(q_cb_buy["limit_price"], 0.01)

    q_cb_sell = compute_adaptive_maker_quote(
        side="SELL",
        bid=100.20,
        ask=100.00,
        tick_size=0.01,
        urgency=0.6,
    )
    assert q_cb_sell["crossed_book_detected"] is True
    assert q_cb_sell["action"] == "STEP_BACK_DEFENSIVE"
    assert q_cb_sell["post_only"] is True
    assert q_cb_sell["limit_price"] > 100.20
    assert _is_exact_tick_multiple(q_cb_sell["limit_price"], 0.01)

    # 倒挂盘口下的保护性止损依然第一位直通 PROTECTIVE_IOC
    q_cb_prot = compute_adaptive_maker_quote(
        side="SELL",
        bid=100.20,
        ask=100.00,
        is_protective_exit=True,
    )
    assert q_cb_prot["action"] == "PROTECTIVE_IOC"
    assert q_cb_prot["post_only"] is False
    assert q_cb_prot["crossed_book_detected"] is True
    assert q_cb_prot["limit_price"] > 0.0

    # 全边界 NaN / Inf / 超大数 / bool 防爆
    sched_bad = compute_almgren_chriss_schedule(
        float("nan"),
        float("inf"),  # type: ignore[arg-type]
        sigma_bar=float("nan"),
        urgency=float("inf"),
        eta_bps=float("-inf"),
        gamma_bps=float("nan"),
        max_slice_notional_usd=float("nan"),
    )
    assert sched_bad["ok"] is True
    assert sched_bad["n_slices"] >= 1
    assert all(math.isfinite(x) for x in sched_bad["slice_notionals"])

    sched_huge = compute_almgren_chriss_schedule(1e308, 6, urgency=0.5)
    assert sched_huge["ok"] is True
    assert all(math.isfinite(x) for x in sched_huge["slice_notionals"])

    q_bad = compute_adaptive_maker_quote(
        side="BUY",
        bid=float("nan"),
        ask=float("inf"),
        bid_depth_usd=float("nan"),
        ask_depth_usd=float("inf"),
        tick_size=float("nan"),
        ofi=float("inf"),
        vpin=float("-inf"),
        sigma_bps=float("nan"),
        remaining_ratio=float("inf"),
        elapsed_steps=float("nan"),  # type: ignore[arg-type]
        horizon_steps=float("inf"),  # type: ignore[arg-type]
        urgency=float("nan"),
        queue_ahead_usd=float("inf"),
    )
    assert math.isfinite(q_bad["limit_price"]) and q_bad["limit_price"] > 0.0
    assert math.isfinite(q_bad["reservation_price"]) and q_bad["reservation_price"] > 0.0

    plan_bad = plan_cta_execution_slices(
        symbol="BTCUSDT",
        side="BUY",
        order_notional_usd=float("nan"),
        ref_price=float("inf"),
        bid=float("nan"),
        ask=float("-inf"),
        bar_dollar_volume=float("nan"),
        execution_style="adaptive_as_ofi",
        urgency=float("inf"),
    )
    assert math.isfinite(plan_bad["limit_price"]) and plan_bad["limit_price"] > 0.0


def test_signed_correlation_clustering_preserves_hedged_long_short_pair() -> None:
    """带符号敞口相关性聚类 + 真实 w^T rho w 分母：绝不错杀完美对冲多空配对 [+0.30, -0.30]。"""
    rng = np.random.default_rng(7)
    t_len = 120
    common = rng.normal(0.0, 0.015, size=(t_len, 1))
    # 两只高度正相关资产（rho > 0.98）
    ret_pos = np.hstack([common + rng.normal(0.0, 0.001, size=(t_len, 1)), common + rng.normal(0.0, 0.001, size=(t_len, 1))])

    # 1) 完美多空对冲配对 [+0.30, -0.30]：带符号敞口相关约为 -0.99 -> 不得归为一簇，不得砍仓！
    hedged = compute_correlation_cluster_weights(
        ret_pos,
        np.array([0.30, -0.30], dtype=np.float64),
        corr_threshold=0.70,
        max_cluster_gross=0.40,
    )
    assert hedged["cluster_count"] == 2
    assert hedged["max_cluster_size"] == 1
    assert hedged["crowding_haircut_pct"] == 0.0
    np.testing.assert_allclose(hedged["weights"], np.array([0.30, -0.30]), atol=1e-9)
    assert hedged["effective_n_bets"] == pytest.approx(2.0, abs=1e-6)

    # 2) 同向做多 [+0.30, +0.30]：真实同向叠加风险 -> 归为一簇并降权
    same_dir = compute_correlation_cluster_weights(
        ret_pos,
        np.array([0.30, 0.30], dtype=np.float64),
        corr_threshold=0.70,
        max_cluster_gross=0.40,
    )
    assert same_dir["cluster_count"] == 1
    assert same_dir["max_cluster_size"] == 2
    assert same_dir["crowding_haircut_pct"] > 20.0
    assert float(np.sum(np.abs(same_dir["weights"]))) <= 0.40 + 1e-6

    # 3) 负相关资产（rho < -0.98）配反向头寸 [+0.30, -0.30]：s_i * s_j * rho > +0.98，实质同向押注 -> 必须归为一簇降权！
    ret_neg = np.hstack([common + rng.normal(0.0, 0.001, size=(t_len, 1)), -common + rng.normal(0.0, 0.001, size=(t_len, 1))])
    neg_corr_stacked = compute_correlation_cluster_weights(
        ret_neg,
        np.array([0.30, -0.30], dtype=np.float64),
        corr_threshold=0.70,
        max_cluster_gross=0.40,
    )
    assert neg_corr_stacked["cluster_count"] == 1
    assert neg_corr_stacked["max_cluster_size"] == 2
    assert neg_corr_stacked["crowding_haircut_pct"] > 20.0


def test_cta_timing_guard_inclusive_02_adaptive_consumption_and_honest_signed_savings() -> None:
    """验证 :02 闭区间、adaptive_as_ofi 消费时段护栏拦截 CROSS_IOC/IMPROVE_TICK，以及移除 0.5 bps 保底谎报。"""
    # 1) 整点插针窗闭区间包含 :02，不含 :03
    g_02 = evaluate_execution_timing_window(
        datetime(2026, 6, 15, 10, 2, 0, tzinfo=timezone.utc),
        market="crypto",
        is_protective_exit=False,
    )
    g_03 = evaluate_execution_timing_window(
        datetime(2026, 6, 15, 10, 3, 0, tzinfo=timezone.utc),
        market="crypto",
        is_protective_exit=False,
    )
    assert g_02["allow_immediate"] is False
    assert g_02["window_state"] == "TOP_OF_HOUR_ILLIQUIDITY"
    assert g_03["allow_immediate"] is True

    # 2) adaptive_as_ofi 在高危资金费率结算窗（07:59 UTC）必须拦截原本会触发 CROSS_IOC / IMPROVE_TICK 的决策
    pin_ts = datetime(2026, 6, 15, 7, 59, 0, tzinfo=timezone.utc)
    plan_pin_cross = plan_cta_execution_slices(
        symbol="ETHUSDT",
        side="BUY",
        order_notional_usd=2_000.0,
        ref_price=3_000.0,
        bid=2_998.5,
        ask=3_001.5,
        market="crypto",
        ts=pin_ts,
        execution_style="adaptive_as_ofi",
        urgency=0.90,
        microstructure_context={
            "elapsed_steps": 5,
            "horizon_steps": 6,
            "remaining_ratio": 0.5,
            "tick_size": 0.1,
        },
    )
    assert plan_pin_cross["timing_guard"]["allow_immediate"] is False
    assert plan_pin_cross["post_only"] is True
    assert plan_pin_cross["order_mode"] != "ADAPTIVE_CROSS_IOC"
    assert plan_pin_cross["adaptive_policy"]["quote"]["action"] == "STEP_BACK_DEFENSIVE"
    assert plan_pin_cross["limit_price"] < 2_998.5

    # 3) 保护性止损在资金费率结算高危窗依然 0 延迟直通 PROTECTIVE_LIMIT_IOC
    plan_pin_prot = plan_cta_execution_slices(
        symbol="ETHUSDT",
        side="SELL",
        order_notional_usd=5_000.0,
        ref_price=3_000.0,
        bid=2_998.5,
        ask=3_001.5,
        market="crypto",
        is_protective_exit=True,
        ts=pin_ts,
        execution_style="adaptive_as_ofi",
    )
    assert plan_pin_prot["order_mode"] == "PROTECTIVE_LIMIT_IOC"
    assert plan_pin_prot["post_only"] is False

    # 4) 真实带符号 saved_friction_bps（当 maker_fee > taker_fee 时诚实返回负值，绝不谎报 0.5 bps）
    calm_ts = datetime(2026, 6, 15, 10, 25, 0, tzinfo=timezone.utc)
    for style in ("standard", "adaptive_as_ofi"):
        plan_neg = plan_cta_execution_slices(
            symbol="BTCUSDT",
            side="BUY",
            order_notional_usd=500.0,
            ref_price=50_000.0,
            bid=49_999.0,
            ask=50_001.0,
            bar_dollar_volume=1_000_000.0,
            taker_fee_bps=2.0,
            maker_fee_bps=12.0,
            market="crypto",
            ts=calm_ts,
            execution_style=style,
            urgency=0.3,
        )
        assert plan_neg["saved_friction_bps"] < 0.0
        assert plan_neg["saved_friction_bps"] == pytest.approx(
            round(plan_neg["taker_baseline_cost_bps"] - plan_neg["expected_cost_bps"], 2),
            abs=0.02,
        )


def test_today_l2_asymmetry_and_ofi_have_zero_effect_on_historical_replay() -> None:
    """斩断 L2 深度前视泄漏：今日买卖盘口极端不对称与瞬时 OFI 严禁影响历史回放的任何挂单动作与 IS。"""
    bars = _make_oscillating_bars(160, base_price=520.0, qv_per_bar=5_000_000.0)
    res_bid_heavy = run_execution_alpha_ab_benchmark(
        bars,
        symbol="SPY",
        market="tradfi",
        order_notional_usd=5_000.0,
        horizon_bars=6,
        n_episodes=15,
        l2_context={
            "spread_bps": 2.4,
            "bid_depth_usd": 190_000.0,
            "ask_depth_usd": 10_000.0,
            "l2_ofi_top20": 0.99,
        },
    )
    res_ask_heavy = run_execution_alpha_ab_benchmark(
        bars,
        symbol="SPY",
        market="tradfi",
        order_notional_usd=5_000.0,
        horizon_bars=6,
        n_episodes=15,
        l2_context={
            "spread_bps": 2.4,
            "bid_depth_usd": 10_000.0,
            "ask_depth_usd": 190_000.0,
            "l2_ofi_top20": -0.99,
        },
    )
    res_sym = run_execution_alpha_ab_benchmark(
        bars,
        symbol="SPY",
        market="tradfi",
        order_notional_usd=5_000.0,
        horizon_bars=6,
        n_episodes=15,
        l2_context={
            "spread_bps": 2.4,
            "bid_depth_usd": 100_000.0,
            "ask_depth_usd": 100_000.0,
            "l2_ofi_top20": 0.0,
        },
    )
    assert res_bid_heavy["l2_context_used"] is True
    assert res_bid_heavy["algorithms"] == res_ask_heavy["algorithms"] == res_sym["algorithms"]
    assert res_bid_heavy["episode_diagnostics"] == res_ask_heavy["episode_diagnostics"] == res_sym["episode_diagnostics"]


def test_queue_cumulative_depletion_no_deadlock_and_abort_simulated_order_ast_clean() -> None:
    """浅击穿与精确触价必须逐 bar 持续扣减 queue_ahead_usd 不死锁、不双扣，且离线撤单通过 AST 门禁。"""
    # 1) QueueAwarePerpSimulator 单元测试：浅击穿（breach = 1 bps <= 5 bps）每根 bar 流量 20k < 初始队列 50k，
    #    连续 4 根 bar 累计卖流 80k > 50k，必须先递减队列并在第 3~4 根真实成交，绝不死锁在 0%！
    sim = QueueAwarePerpSimulator(default_adverse_penalty_bps=2.0)
    order = sim.submit_maker_order(
        symbol="BTCUSDT",
        side="BUY",
        limit_price=100.0,
        order_notional_usd=25_000.0,
        queue_ahead_usd=50_000.0,
    )
    ev1 = sim.on_bar_fill_check(
        symbol="BTCUSDT", high=100.1, low=99.99, aggressive_sell_notional_usd=20_000.0, shallow_breach_bps=5.0
    )[0]
    assert ev1.filled_delta_usd == 0.0
    assert ev1.queue_ahead_remaining_usd == pytest.approx(30_000.0)

    ev2 = sim.on_bar_fill_check(
        symbol="BTCUSDT", high=100.1, low=99.99, aggressive_sell_notional_usd=20_000.0, shallow_breach_bps=5.0
    )[0]
    assert ev2.filled_delta_usd == 0.0
    assert ev2.queue_ahead_remaining_usd == pytest.approx(10_000.0)

    ev3 = sim.on_bar_fill_check(
        symbol="BTCUSDT", high=100.1, low=99.99, aggressive_sell_notional_usd=20_000.0, shallow_breach_bps=5.0
    )[0]
    assert ev3.queue_ahead_remaining_usd == pytest.approx(0.0)
    assert ev3.filled_delta_usd == pytest.approx(10_000.0)

    ev4 = sim.on_bar_fill_check(
        symbol="BTCUSDT", high=100.1, low=99.99, aggressive_sell_notional_usd=20_000.0, shallow_breach_bps=5.0
    )[0]
    assert ev4.filled_delta_usd == pytest.approx(15_000.0)
    assert order.status == "FILLED"

    # 2) abort_simulated_order 离线撤单别名测试
    o2 = sim.submit_maker_order(
        symbol="BTCUSDT", side="SELL", limit_price=101.0, order_notional_usd=5_000.0, queue_ahead_usd=1_000.0
    )
    assert sim.abort_simulated_order(o2.order_id) is True
    assert o2.status == "CANCELLED"
    assert sim.abort_simulated_order(o2.order_id) is False

    # 3) 端到端回放连续浅击穿：STATIC_POST_ONLY 必须随多 bar 累计可达卖流消费完队列并成交（彻底打破旧 0.0% 死锁）
    bars: list[dict[str, Any]] = []
    start_ts = 1_760_000_000
    for i in range(WARMUP_BARS):
        bars.append(
            {
                "t": start_ts + i * 900,
                "o": 100.0,
                "h": 100.10,
                "l": 99.90,
                "c": 100.0,
                "v": 5_000.0,
                "qv": 500_000.0,
                "tbqv": 250_000.0,
            }
        )
    # 接下来 6 根 bar 每根都只浅击穿买一约 1.5 bps（< 2.5*spread），单 bar 可达卖流 < queue_ahead，
    # 但 6 根累计可达卖流远超 queue_ahead，必须真实成交！
    for j in range(6):
        bars.append(
            {
                "t": start_ts + (WARMUP_BARS + j) * 900,
                "o": 100.0,
                "h": 100.04,
                "l": 99.97,  # bid ~ 99.985 -> 浅击穿 ~1.5 bps，reach_frac ~ 0.21，每 bar 可达卖流 ~84k vs queue ~22k
                "c": 100.0,
                "v": 2_000.0,
                "qv": 200_000.0,
                "tbqv": 80_000.0,  # sell_qv = 120k, reach_frac ~ 0.21 -> 单 bar 可达卖流 ~25k，但若是 55k 队列则需多 bar 累计！
            }
        )
    # 用 l2_context 把 queue_ahead 定在 ~55k (sym_depth=400k -> top=100k -> queue_ahead=55k)，
    # 单 bar 可达卖流 ~25k < 55k（旧代码永久死锁 0.0%！），6 根累计 ~150k >> 55k！
    res_shallow = run_execution_alpha_ab_benchmark(
        bars,
        symbol="BTCUSDT",
        market="crypto",
        order_notional_usd=10_000.0,
        horizon_bars=6,
        n_episodes=1,
        l2_context={"spread_bps": 3.0, "bid_depth_usd": 400_000.0, "ask_depth_usd": 400_000.0},
    )
    assert res_shallow["ok"] is True
    assert res_shallow["algorithms"]["STATIC_POST_ONLY"]["fill_rate"] >= 0.95

    # 4) execution_alpha_bench.py 0 处 cancel_order AST 调用
    bench_src = Path(__file__).resolve().parents[2] / "quant_system" / "research_os" / "execution_alpha_bench.py"
    tree = ast.parse(bench_src.read_text(encoding="utf-8"))
    bad_calls = [
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"place_order", "cancel_order"}
    ]
    assert bad_calls == []


def test_uniform_twap_unfilled_sweep_uses_bar_close_not_open_close_midpoint() -> None:
    """UNIFORM_TWAP 步末未成交转 Taker 必须严格按 bar['c'] 结算，绝不回溯至 0.5*(open+close)。"""
    bars: list[dict[str, Any]] = []
    start_ts = 1_760_000_000
    for i in range(WARMUP_BARS):
        bars.append(
            {
                "t": start_ts + i * 900,
                "o": 100.0,
                "h": 100.05,
                "l": 99.95,
                "c": 100.0,
                "v": 10_000.0,
                "qv": 1_000_000.0,
                "tbqv": 500_000.0,
            }
        )
    # Episode 0 (BUY, horizon=1): 开盘 100.0，最低价 100.5（买单挂在 bid < 100.0 绝对无法成交），收盘暴涨至 104.0 (+400 bps)
    bars.append(
        {
            "t": start_ts + WARMUP_BARS * 900,
            "o": 100.0,
            "h": 104.2,
            "l": 100.5,
            "c": 104.0,
            "v": 10_000.0,
            "qv": 1_000_000.0,
            "tbqv": 900_000.0,
        }
    )
    res = run_execution_alpha_ab_benchmark(
        bars,
        symbol="BTCUSDT",
        market="crypto",
        order_notional_usd=1_000.0,
        horizon_bars=1,
        maker_fee_bps=2.0,
        taker_fee_bps=5.0,
        n_episodes=1,
        l2_context={"spread_bps": 4.0, "bid_depth_usd": 100_000.0, "ask_depth_usd": 100_000.0},
    )
    twap = res["algorithms"]["UNIFORM_TWAP"]
    assert twap["maker_fill_ratio"] == 0.0
    assert twap["taker_fill_ratio"] == 1.0
    # 50% 在开盘 ask (+2 bps) 成交，50% 在步末收盘价 104.0 * (1 + 2 bps) (+402.08 bps) 成交：
    # 平均 spread_and_impact_bps 必然 ~ 202+ bps；若回溯到 0.5*(100+104)=102.0 会只有 ~102 bps！
    assert twap["spread_and_impact_bps"] > 195.0
    assert abs(
        (
            twap["explicit_fee_bps"]
            + twap["spread_and_impact_bps"]
            + twap["adverse_selection_bps"]
            + twap["opportunity_cost_bps"]
        )
        - twap["total_is_bps"]
    ) < 1e-4


def test_ac_slicing_genuinely_active_at_5k_and_honest_adverse_selection_no_0055_discount() -> None:
    """$5k 下 AC 切片配额必须真实分步生效（不再被 0.75*same_depth 一把梭哈旁路），且毒流逆向选择不再打 0.055 折。"""
    # 1) 高流动性市场（med_qv ~ $2M, same_depth ~ $160k >> $5k）下 $5,000 订单，AC 切片必须真实分步约束每步挂单量
    osc_bars = _make_oscillating_bars(200, base_price=50_000.0, qv_per_bar=2_000_000.0)
    res_5k_u0 = run_execution_alpha_ab_benchmark(
        osc_bars,
        symbol="BTCUSDT",
        market="crypto",
        order_notional_usd=5_000.0,
        horizon_bars=6,
        urgency=0.0,
        n_episodes=15,
    )
    res_5k_u05 = run_execution_alpha_ab_benchmark(
        osc_bars,
        symbol="BTCUSDT",
        market="crypto",
        order_notional_usd=5_000.0,
        horizon_bars=6,
        urgency=0.5,
        n_episodes=15,
    )
    # 若旧后门 max(target_clip, 0.75*same_depth) 存在，avg_max_step_clip_ratio 会高达 1.0！
    assert res_5k_u0["algorithms"]["ADAPTIVE_AS_OFI_MAKER"]["avg_max_step_clip_ratio"] < 0.45
    assert res_5k_u05["algorithms"]["ADAPTIVE_AS_OFI_MAKER"]["avg_max_step_clip_ratio"] < 0.65
    # 独立 Perold 交叉核对恒等误差严格 < 1e-4
    for algo in EXECUTION_ALGO_NAMES:
        row = res_5k_u05["algorithms"][algo]
        assert row["identity_error_bps"] < 1e-4

    # 2) 强毒流砸盘（单 bar 跌 ~45 bps, 92% 主动卖流）：真实 markout 逆向选择必须显著 > 15 bps（绝非 0.055 打折后的 ~2 bps）
    toxic_bars = _make_toxic_selloff_bars(44, warmup=WARMUP_BARS, base_price=200.0)
    res_tox = run_execution_alpha_ab_benchmark(
        toxic_bars,
        symbol="AVAXUSDT",
        market="crypto",
        order_notional_usd=10_000.0,
        horizon_bars=6,
        urgency=0.4,
        n_episodes=1,
    )
    static_adv = res_tox["algorithms"]["STATIC_POST_ONLY"]["adverse_selection_bps"]
    adaptive_adv = res_tox["algorithms"]["ADAPTIVE_AS_OFI_MAKER"]["adverse_selection_bps"]
    assert static_adv > 15.0
    assert adaptive_adv > 10.0
    assert adaptive_adv < static_adv
