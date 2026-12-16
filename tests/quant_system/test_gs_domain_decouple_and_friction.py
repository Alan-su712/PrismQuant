"""高盛 QIS Pillar 2 单元测试：美股/加密战场频率解耦 + 真实摩擦成本口径 + 慢变量机构配方。"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from quant_system.research_os.ai_central_dispatcher import (
    _CTA_RECIPES,
    ResearchCentralDispatcher,
)
from quant_system.research_os.data_warehouse import (
    CRYPTO_BROAD_36_UNIVERSE,
    TRADFI_BROAD_50_UNIVERSE,
    generate_correlated_universe_benchmark,
    upsert_rich_bars,
)
from quant_system.research_os.service import run_two_stage_simulation_service
from quant_system.research_os.two_stage_sim import (
    _run_stage_b_sim_core,
    resolve_market_friction_defaults,
    run_two_stage_simulation,
)


def _make_sample_candles(symbol: str = "SPY", interval: str = "1h", count: int = 240) -> list[dict]:
    panel = generate_correlated_universe_benchmark([symbol], interval=interval, count=count)
    return panel[symbol]


def test_resolve_market_friction_defaults_exact_values() -> None:
    """校验美股（真实 0 佣金 + 监管微费 + 盘口点差/冲击）与加密 VIP0 摩擦默认值。"""
    for mkt in ("tradfi", "tradfi_50", "us_equity"):
        tf = resolve_market_friction_defaults(mkt)
        assert tf == {
            "taker_fee_bps": 0.5,
            "maker_fee_bps": 0.2,
            "base_spread_bps": 1.5,
            "impact_coeff": 1.2,
            "funding_annual_bps": 0.0,
        }
        # 严禁制造零成本幻觉
        assert tf["base_spread_bps"] > 0.0
        assert tf["impact_coeff"] > 0.0
        assert tf["taker_fee_bps"] > 0.0

    for mkt in ("crypto", "crypto_broad", "unknown_fallback"):
        cf = resolve_market_friction_defaults(mkt)
        assert cf == {
            "taker_fee_bps": 5.0,
            "maker_fee_bps": 2.0,
            "base_spread_bps": 2.0,
            "impact_coeff": 1.6,
            "funding_annual_bps": 900.0,
        }


def test_two_stage_simulation_friction_resolution_and_explicit_zero_override() -> None:
    """验证缺省按市场自动解析摩擦、显式 0.0 与自定义值优先尊重、服务层透传一致。"""
    candles = _make_sample_candles("SPY", interval="1h", count=200)

    res_tradfi = run_two_stage_simulation(candles, market="tradfi", interval="1h")
    assert res_tradfi["ok"] is True
    assert res_tradfi["applied_friction"] == {
        "market": "tradfi",
        "taker_fee_bps": 0.5,
        "maker_fee_bps": 0.2,
        "base_spread_bps": 1.5,
        "impact_coeff": 1.2,
        "funding_annual_bps": 0.0,
        "min_hold_bars": 0,
    }

    res_crypto = run_two_stage_simulation(candles, market="crypto", interval="1h")
    assert res_crypto["ok"] is True
    assert res_crypto["applied_friction"] == {
        "market": "crypto",
        "taker_fee_bps": 5.0,
        "maker_fee_bps": 2.0,
        "base_spread_bps": 2.0,
        "impact_coeff": 1.6,
        "funding_annual_bps": 900.0,
        "min_hold_bars": 0,
    }
    # 美股真实摩擦应显著低于加密（但非零成本幻觉）
    assert res_tradfi["reality_gap"]["cost_drag_pct"] >= 0.0
    assert res_tradfi["reality_gap"]["cost_drag_pct"] < res_crypto["reality_gap"]["cost_drag_pct"]

    # 显式传 0.0 绝不能被默认值覆盖
    res_zero = run_two_stage_simulation(
        candles,
        market="crypto",
        interval="1h",
        taker_fee_bps=0.0,
        maker_fee_bps=0.0,
        base_spread_bps=0.0,
        impact_coeff=0.0,
        queue_fill_prob=1.0,
        funding_annual_bps=0.0,
        min_hold_bars=3,
    )
    assert res_zero["ok"] is True
    assert res_zero["applied_friction"] == {
        "market": "crypto",
        "taker_fee_bps": 0.0,
        "maker_fee_bps": 0.0,
        "base_spread_bps": 0.0,
        "impact_coeff": 0.0,
        "funding_annual_bps": 0.0,
        "min_hold_bars": 3,
    }
    wf_by_key = {item["key"]: item["drag_pct"] for item in res_zero["reality_gap"]["waterfall"]}
    assert wf_by_key["fees"] == 0.0
    assert wf_by_key["impact"] == 0.0
    assert wf_by_key["funding"] == 0.0
    assert res_zero["reality_gap"]["cost_drag_pct"] == 0.0

    # min_hold_bars == 0 行为与缺省调用逐位一致
    res_tradfi_mh0 = run_two_stage_simulation(candles, market="tradfi", interval="1h", min_hold_bars=0)
    assert res_tradfi_mh0["stage_b_simulation"]["metrics"] == res_tradfi["stage_b_simulation"]["metrics"]

    # 显式自定义部分字段，其余仍走市场默认
    res_svc = run_two_stage_simulation_service(
        formula="ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
        market="tradfi",
        symbol="SPY",
        interval="1h",
        taker_fee_bps=1.25,
        funding_annual_bps=0.0,
        min_hold_bars=4,
        candles_override=candles,
    )
    assert res_svc["ok"] is True
    assert res_svc["applied_friction"] == {
        "market": "tradfi",
        "taker_fee_bps": 1.25,
        "maker_fee_bps": 0.2,
        "base_spread_bps": 1.5,
        "impact_coeff": 1.2,
        "funding_annual_bps": 0.0,
        "min_hold_bars": 4,
    }


def test_min_hold_bars_reduces_whipsaw_but_never_blocks_dd_halt() -> None:
    """验证 min_hold_bars 抑制普通洗仓但绝对不阻断 max_dd_halt_pct 回撤熔断与高波降杠。"""
    n = 40
    opens = np.full(n, 100.0, dtype=np.float64)
    closes = np.full(n, 100.0, dtype=np.float64)
    highs = np.full(n, 100.2, dtype=np.float64)
    lows = np.full(n, 99.8, dtype=np.float64)
    vols = np.full(n, 100_000.0, dtype=np.float64)
    rv = np.full(n, 0.005, dtype=np.float64)
    regimes = ["trend_up"] * n

    # 1) 构造频繁抖动洗仓信号（每隔 1 bar 在 1.0 与 0.0 之间切换）
    whipsaw_target = np.array([1.0 if (i % 2 == 1) else 0.0 for i in range(n)], dtype=np.float64)
    sim_0 = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, whipsaw_target, regimes,
        interval="1h", market="tradfi",
        taker_fee_bps=0.5, maker_fee_bps=0.2, base_spread_bps=1.5, impact_coeff=1.2,
        queue_fill_prob=1.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=20.0, liquidate_end=False, min_hold_bars=0,
    )
    sim_5 = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, whipsaw_target, regimes,
        interval="1h", market="tradfi",
        taker_fee_bps=0.5, maker_fee_bps=0.2, base_spread_bps=1.5, impact_coeff=1.2,
        queue_fill_prob=1.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=20.0, liquidate_end=False, min_hold_bars=5,
    )
    assert sim_5["min_hold_suppressed_bars"] > 0
    assert sim_5["executed_trades"] < sim_0["executed_trades"]
    assert sim_5["total_turnover"] < sim_0["total_turnover"]
    # 第 1 根 bar 开仓后，在 min_hold_bars=5 期间（bars 1..5）应维持多仓，到 bar 6（信号为 0）才平仓
    assert all(sim_5["pos_sim"][k] > 0.5 for k in range(1, 6))
    assert sim_5["pos_sim"][6] == pytest.approx(0.0, abs=1e-9)

    # 2) 构造开仓后次 bar 暴跌 -25% 触发 max_dd_halt_pct=10.0 熔断（此时 hold_bars=1 < min_hold_bars=12）
    crash_opens = np.full(n, 100.0, dtype=np.float64)
    crash_closes = np.full(n, 100.0, dtype=np.float64)
    crash_opens[2:] = 75.0
    crash_closes[2:] = 75.0
    crash_highs = crash_opens * 1.002
    crash_lows = crash_opens * 0.998
    always_long = np.ones(n, dtype=np.float64)

    sim_crash = _run_stage_b_sim_core(
        crash_opens, crash_highs, crash_lows, crash_closes, vols, rv, always_long, regimes,
        interval="1h", market="tradfi",
        taker_fee_bps=0.5, maker_fee_bps=0.2, base_spread_bps=1.5, impact_coeff=1.2,
        queue_fill_prob=1.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=10.0, liquidate_end=False, min_hold_bars=12,
    )
    # 即使 min_hold_bars=12，第 2 根 bar 触发回撤熔断必须立即清仓，绝不阻断！
    assert sim_crash["halt_triggered_count"] >= 1
    assert sim_crash["halt_bars"] >= 1
    assert sim_crash["pos_sim"][1] > 0.5
    assert sim_crash["pos_sim"][2] == pytest.approx(0.0, abs=1e-9)
    # P1-8 峰值永不重置，净值停在 0.75 < peak 1.0（回撤 25% >= 10%），后续始终保持熔断清仓
    assert sim_crash["peak_equity"] == pytest.approx(1.0, abs=1e-6)
    assert np.allclose(sim_crash["pos_sim"][2:], 0.0, atol=1e-9)


def _seed_pool(db_path: Path, market: str, symbols: list[str], interval: str, count: int = 240) -> None:
    panel = generate_correlated_universe_benchmark(symbols, interval=interval, count=count)
    src = "schwab_1d_bvc" if market == "tradfi" else "binance_vision_rich"
    for sym, bars in panel.items():
        upsert_rich_bars(market, sym, interval, bars, db_path=db_path, source=src)


def test_dispatcher_domain_decouple_config_backward_compat_and_recipes(tmp_path: Path) -> None:
    """验证域级解耦配置默认值、旧配置文件 100% 向后兼容、以及高盛 QIS 慢变量配方元数据。"""
    base = tmp_path / "ros_compat"
    base.mkdir(parents=True, exist_ok=True)
    # 写入一份仅含旧字段的配置文件
    (base / "ai_dispatcher_config.json").write_text(
        json.dumps({"auto_enabled": False, "market_mode": "both", "interval": "1h", "cycle_minutes": 45}),
        encoding="utf-8",
    )
    disp = ResearchCentralDispatcher(
        base_dir=base,
        warehouse_path=base / "wh.duckdb",
        proposals_path=tmp_path / "prop.json",
    )
    cfg = disp.get_status()["config"]
    assert cfg["market_mode"] == "both"
    assert cfg["interval"] == "1h"
    assert cfg["cycle_minutes"] == 45
    assert cfg["tradfi_market_pool"] == "tradfi_50"
    assert cfg["tradfi_interval"] == "1d"
    assert cfg["crypto_market_pool"] == "crypto_broad"
    assert cfg["crypto_interval"] == "1h"

    # update_config 白名单校验
    updated = disp.update_config({
        "tradfi_market_pool": "tradfi",
        "tradfi_interval": "4h",
        "crypto_market_pool": "crypto",
        "crypto_interval": "15m",
    })
    assert updated["tradfi_market_pool"] == "tradfi"
    assert updated["tradfi_interval"] == "4h"
    assert updated["crypto_market_pool"] == "crypto"
    assert updated["crypto_interval"] == "15m"

    invalid = disp.update_config({
        "tradfi_market_pool": "bad_pool",
        "tradfi_interval": "99m",
        "crypto_market_pool": "bad_crypto",
        "crypto_interval": "2m",
    })
    assert invalid["tradfi_market_pool"] == "tradfi_50"
    assert invalid["tradfi_interval"] == "1d"
    assert invalid["crypto_market_pool"] == "crypto_broad"
    assert invalid["crypto_interval"] == "1h"

    # 校验两套高盛 QIS 慢变量配方元数据与参数
    by_id = {r["id"]: r for r in _CTA_RECIPES}
    assert "crypto_slow_carry_gp" in by_id
    c_rcp = by_id["crypto_slow_carry_gp"]
    assert tuple(c_rcp["allowed_markets"]) == ("crypto",)
    assert c_rcp["w_csmom"] == 0.15 and c_rcp["w_tsmom"] == 0.15 and c_rcp["w_orderflow"] == 0.05
    assert c_rcp["w_oi_fr"] == 0.25 and c_rcp["w_carry"] == 0.40
    assert c_rcp["top_k"] == 4 and c_rcp["rebalance_bars"] == 16 and c_rcp["no_trade_band"] == 0.06
    assert c_rcp["mtf_trend_filter"] is True
    assert c_rcp["rebalance_mode"] == "gp_dynamic" and c_rcp["trend_response_mode"] == "man_ahl_bell"

    assert "tradfi_slow_vol_managed_gp" in by_id
    t_rcp = by_id["tradfi_slow_vol_managed_gp"]
    assert tuple(t_rcp["allowed_markets"]) == ("tradfi",)
    assert t_rcp["w_csmom"] == 0.45 and t_rcp["w_tsmom"] == 0.45 and t_rcp["w_orderflow"] == 0.05
    assert t_rcp["w_oi_fr"] == 0.0 and t_rcp["w_carry"] == 0.0
    assert t_rcp["top_k"] == 5 and t_rcp["rebalance_bars"] == 5 and t_rcp["no_trade_band"] == 0.08
    assert t_rcp["mtf_trend_filter"] is True
    assert t_rcp["rebalance_mode"] == "gp_dynamic" and t_rcp["trend_response_mode"] == "man_ahl_bell"


def test_dispatcher_both_mode_domain_routing_and_allowed_markets_filter(tmp_path: Path) -> None:
    """both 模式下：偶数代路由 tradfi_50×1d，奇数代路由 crypto_broad×1h，且 Stage 6 按 allowed_markets 过滤。"""
    base = tmp_path / "ros_broad"
    db_path = base / "market_warehouse.duckdb"
    # 准备达标宽池：22 只美股 (1d) 与 18 只加密 (1h)
    _seed_pool(db_path, "tradfi", list(TRADFI_BROAD_50_UNIVERSE[:22]), "1d", count=220)
    _seed_pool(db_path, "crypto", list(CRYPTO_BROAD_36_UNIVERSE[:18]), "1h", count=220)

    disp = ResearchCentralDispatcher(
        base_dir=base,
        warehouse_path=db_path,
        proposals_path=tmp_path / "prop.json",
    )
    disp.update_config({
        "market_mode": "both",
        "auto_sync_if_stale": False,
        "use_llm": False,
        "allow_factor_incubation": False,
    })

    # Gen 0 (偶数代) -> tradfi_50 × 1d
    r_even = disp.run_cycle_sync(force_sync=False, use_llm=False, trigger="scheduled_autopilot")
    assert r_even["ok"] is True
    assert r_even["market"] == "tradfi_50"
    assert r_even["interval"] == "1d"
    assert r_even["resolved_domain_profile"]["primary_market"] == "tradfi_50"
    assert r_even["resolved_domain_profile"]["db_market"] == "tradfi"
    assert r_even["resolved_domain_profile"]["interval"] == "1d"
    assert r_even["resolved_domain_profile"]["pool_fallback"] is False
    even_lb_ids = {row["id"] for row in r_even["cta_optimization"]["leaderboard"]}
    assert "tradfi_slow_vol_managed_gp" in even_lb_ids
    assert "crypto_slow_carry_gp" not in even_lb_ids

    # Gen 1 (奇数代) -> crypto_broad × 1h
    r_odd = disp.run_cycle_sync(force_sync=False, use_llm=False, trigger="scheduled_autopilot")
    assert r_odd["ok"] is True
    assert r_odd["market"] == "crypto_broad"
    assert r_odd["interval"] == "1h"
    assert r_odd["resolved_domain_profile"]["primary_market"] == "crypto_broad"
    assert r_odd["resolved_domain_profile"]["db_market"] == "crypto"
    assert r_odd["resolved_domain_profile"]["interval"] == "1h"
    assert r_odd["resolved_domain_profile"]["pool_fallback"] is False
    odd_lb_ids = {row["id"] for row in r_odd["cta_optimization"]["leaderboard"]}
    assert "crypto_slow_carry_gp" in odd_lb_ids
    assert "tradfi_slow_vol_managed_gp" not in odd_lb_ids


def test_dispatcher_broad_pool_insufficient_graceful_fallback(tmp_path: Path) -> None:
    """仓内宽池标的数不足最低门槛且无法补仓时，安全回退到核心池并在 stage_warnings 留痕。"""
    base = tmp_path / "ros_fallback"
    db_path = base / "market_warehouse.duckdb"
    # 仅放 6 只核心美股 (1d) 与 6 只核心加密 (1h)，均低于宽池门槛 (20 / 16)
    _seed_pool(db_path, "tradfi", ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"], "1d", count=220)
    _seed_pool(db_path, "crypto", ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "LINKUSDT"], "1h", count=220)

    disp = ResearchCentralDispatcher(
        base_dir=base,
        warehouse_path=db_path,
        proposals_path=tmp_path / "prop.json",
    )
    disp.update_config({
        "market_mode": "both",
        "auto_sync_if_stale": False,
        "use_llm": False,
        "allow_factor_incubation": False,
    })

    # Gen 0: 请求 tradfi_50×1d，仓内仅 6 只 -> 优雅回退至 tradfi×1d
    r0 = disp.run_cycle_sync(force_sync=False, use_llm=False, trigger="unit_fallback_test")
    assert r0["ok"] is True
    assert r0["market"] == "tradfi"
    assert r0["interval"] == "1d"
    assert r0["resolved_domain_profile"]["primary_market"] == "tradfi"
    assert r0["resolved_domain_profile"]["db_market"] == "tradfi"
    assert r0["resolved_domain_profile"]["interval"] == "1d"
    assert r0["resolved_domain_profile"]["pool_fallback"] is True
    fb_warns_0 = [w for w in r0["stage_warnings"] if w["stage"] == "warehouse_pool_fallback"]
    assert len(fb_warns_0) == 1
    assert "tradfi_50" in fb_warns_0[0]["message"] and "tradfi" in fb_warns_0[0]["message"]

    # Gen 1: 请求 crypto_broad×1h，仓内仅 6 只 -> 优雅回退至 crypto×1h
    r1 = disp.run_cycle_sync(force_sync=False, use_llm=False, trigger="unit_fallback_test")
    assert r1["ok"] is True
    assert r1["market"] == "crypto"
    assert r1["interval"] == "1h"
    assert r1["resolved_domain_profile"]["primary_market"] == "crypto"
    assert r1["resolved_domain_profile"]["db_market"] == "crypto"
    assert r1["resolved_domain_profile"]["interval"] == "1h"
    assert r1["resolved_domain_profile"]["pool_fallback"] is True
    fb_warns_1 = [w for w in r1["stage_warnings"] if w["stage"] == "warehouse_pool_fallback"]
    assert len(fb_warns_1) == 1
    assert "crypto_broad" in fb_warns_1[0]["message"] and "crypto" in fb_warns_1[0]["message"]
