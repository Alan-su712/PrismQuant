"""PrismPulse-Crypto V2 跨所费率/基差套利矩阵与 Almgren-Chriss 最优执行单元测试。"""

from __future__ import annotations

import pytest

from quant_system.prism_core.pulse_kernel import (
    AlmgrenChrissExecutionPlanner,
    CrossExchangeOmniArbEngine,
    CrossVenueArbOpportunity,
    VenuePerpQuote,
)


def test_cross_exchange_arb_pair_direction_and_ranking() -> None:
    """跨所资金费率差应精准选择做多低/负费率所、做空高正费率所，并按净年化降序排列。"""
    engine = CrossExchangeOmniArbEngine()
    quotes = {
        "binance": {
            "BTCUSDT": VenuePerpQuote("binance", "BTCUSDT", 94000.0, 0.005, spread_bps=1.0),
            "SOLUSDT": VenuePerpQuote("binance", "SOLUSDT", 190.0, -0.015, spread_bps=1.5),
        },
        "bybit": {
            "BTCUSDT": VenuePerpQuote("bybit", "BTCUSDT", 94020.0, 0.018, spread_bps=1.2),
            "SOLUSDT": VenuePerpQuote("bybit", "SOLUSDT", 190.2, 0.030, spread_bps=2.0),
        },
        "okx": {
            "BTCUSDT": VenuePerpQuote("okx", "BTCUSDT", 93995.0, 0.008, spread_bps=1.0),
            "SOLUSDT": VenuePerpQuote("okx", "SOLUSDT", 190.05, 0.010, spread_bps=1.5),
        },
    }

    opps = engine.evaluate_quotes_matrix(quotes, holding_days=14.0, min_net_apr_pct=8.0, use_maker=True)
    assert len(opps) == 2
    assert isinstance(opps[0], CrossVenueArbOpportunity)

    # SOLUSDT: long binance (-0.015%) + short bybit (+0.030%) => +0.045%/8h 必定排第一
    best = opps[0]
    assert best.symbol == "SOLUSDT"
    assert best.long_venue == "binance"
    assert best.short_venue == "bybit"
    assert best.funding_diff_8h_pct == pytest.approx(0.045, abs=1e-6)
    assert best.actionable is True
    assert opps[0].net_apr_pct > opps[1].net_apr_pct

    # BTCUSDT: long binance (+0.005%) + short bybit (+0.018%) => +0.013%/8h
    second = opps[1]
    assert second.symbol == "BTCUSDT"
    assert second.long_venue == "binance"
    assert second.short_venue == "bybit"
    assert second.funding_diff_8h_pct == pytest.approx(0.013, abs=1e-6)
    assert second.to_dict()["symbol"] == "BTCUSDT"


def test_cross_exchange_fees_net_apr_and_breakeven_hours_exact() -> None:
    """精确校验双边 Maker/Taker 手续费摊销、净年化及零费率差回本时间哨兵值 9999.0。"""
    engine = CrossExchangeOmniArbEngine()
    quotes = {
        "binance": {
            "ETHUSDT": VenuePerpQuote(
                "binance",
                "ETHUSDT",
                mark_price=3000.0,
                funding_rate_8h_pct=-0.010,
                spread_bps=1.0,
                maker_fee_bps=2.0,
                taker_fee_bps=5.0,
            ),
            "FLATUSDT": VenuePerpQuote(
                "binance",
                "FLATUSDT",
                mark_price=10.0,
                funding_rate_8h_pct=0.010,
                spread_bps=2.0,
            ),
        },
        "bybit": {
            "ETHUSDT": VenuePerpQuote(
                "bybit",
                "ETHUSDT",
                mark_price=3003.0,
                funding_rate_8h_pct=0.020,
                spread_bps=3.0,
                maker_fee_bps=2.0,
                taker_fee_bps=5.5,
            ),
            "FLATUSDT": VenuePerpQuote(
                "bybit",
                "FLATUSDT",
                mark_price=10.0,
                funding_rate_8h_pct=0.010,
                spread_bps=2.0,
            ),
        },
    }

    maker_opps = {
        op.symbol: op
        for op in engine.evaluate_quotes_matrix(quotes, holding_days=14.0, min_net_apr_pct=8.0, use_maker=True)
    }
    eth_maker = maker_opps["ETHUSDT"]
    # roundtrip = 2*(2+2) + 0.5*(1+3) = 10.0 bps = 0.10%
    expected_cost_bps = 10.0
    expected_gross_apr = 0.030 * 3.0 * 365.0
    expected_net_apr = expected_gross_apr - (expected_cost_bps / 100.0) * (365.0 / 14.0)
    expected_be_hours = (expected_cost_bps / 100.0) / 0.030 * 8.0

    assert eth_maker.roundtrip_cost_bps == pytest.approx(expected_cost_bps, abs=1e-6)
    assert eth_maker.gross_funding_apr_pct == pytest.approx(expected_gross_apr, abs=1e-4)
    assert eth_maker.net_apr_pct == pytest.approx(expected_net_apr, abs=1e-4)
    assert eth_maker.breakeven_hours == pytest.approx(expected_be_hours, abs=1e-4)
    assert eth_maker.basis_bps > 0.0
    assert eth_maker.actionable is True

    # 平费率标的回本时间为 9999.0 且不可执行
    flat = maker_opps["FLATUSDT"]
    assert flat.funding_diff_8h_pct == pytest.approx(0.0, abs=1e-9)
    assert flat.breakeven_hours == pytest.approx(9999.0, abs=1e-6)
    assert flat.actionable is False

    # Taker 模式下摩擦成本显著更高（2*(5.0+5.5) + 0.5*(1+3) = 23.0 bps）
    taker_opps = {
        op.symbol: op
        for op in engine.evaluate_quotes_matrix(quotes, holding_days=14.0, min_net_apr_pct=8.0, use_maker=False)
    }
    assert taker_opps["ETHUSDT"].roundtrip_cost_bps == pytest.approx(23.0, abs=1e-6)
    assert taker_opps["ETHUSDT"].net_apr_pct < eth_maker.net_apr_pct


def test_scan_synthetic_fallback_is_deterministic_and_partial_live_isolated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """离线模式需确定性输出 synthetic_fallback；在线仅 1 所连通回退，2+ 所连通走 live_multi_exchange。"""
    engine = CrossExchangeOmniArbEngine()

    res_a = engine.scan_live_or_synthetic(allow_network=False)
    res_b = engine.scan_live_or_synthetic(allow_network=False)
    assert res_a["data_source"] == "synthetic_fallback"
    assert res_a == res_b
    assert res_a["opportunity_count"] == 6
    assert res_a["actionable_count"] >= 1

    class _FakeAdapter:
        def __init__(self, vid: str) -> None:
            self.vid = vid

        def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, object]]:
            if self.vid == "okx":
                raise TimeoutError("okx timeout simulated")
            if self.vid == "binance":
                return {
                    "BTCUSDT": {"symbol": "BTCUSDT", "mark_price": 95000.0, "last_funding_pct": -0.012},
                    "ETHUSDT": {"symbol": "ETHUSDT", "mark_price": 3400.0, "last_funding_pct": 0.005},
                }
            return {
                "BTCUSDT": {"symbol": "BTCUSDT", "mark_price": 95025.0, "last_funding_pct": 0.025},
                "ETHUSDT": {"symbol": "ETHUSDT", "mark_price": 3402.0, "last_funding_pct": 0.019},
            }

    monkeypatch.setattr(
        "quant_system.prism_core.pulse_kernel.cross_exchange_arb.get_omni_adapter",
        lambda vid, timeout=4.0: _FakeAdapter(vid),
    )

    live_res = engine.scan_live_or_synthetic(("BTCUSDT", "ETHUSDT"), allow_network=True, timeout=1.0)
    assert live_res["data_source"] == "live_multi_exchange"
    assert sorted(live_res["connected_venues"]) == ["binance", "bybit"]
    assert "okx" in live_res["venue_errors"]
    assert live_res["best_opportunity"]["symbol"] == "BTCUSDT"
    assert live_res["best_opportunity"]["long_venue"] == "binance"
    assert live_res["best_opportunity"]["short_venue"] == "bybit"


def test_almgren_chriss_slice_quantity_and_notional_conservation() -> None:
    """Almgren-Chriss 所有分片数量与名义金额总和必须严格守恒等于订单总量。"""
    planner = AlmgrenChrissExecutionPlanner()
    plan = planner.plan(
        symbol="BTCUSDT",
        side="BUY",
        total_notional_usd=150_000.0,
        mid_price=75_000.0,
        bid_px=74_995.0,
        ask_px=75_005.0,
        bid_sz=10.0,
        ask_sz=5.0,
        volatility_15m_pct=1.1,
        horizon_seconds=180,
        n_slices=8,
        risk_aversion=2e-5,
        temp_impact_bps=4.0,
    )

    assert len(plan.slices) == 8
    assert plan.total_quantity == pytest.approx(2.0, abs=1e-12)
    assert sum(s.quantity for s in plan.slices) == pytest.approx(plan.total_quantity, abs=1e-12)
    assert sum(s.notional_usd for s in plan.slices) == pytest.approx(150_000.0, abs=1e-9)
    assert sum(s.weight for s in plan.slices) == pytest.approx(1.0, abs=1e-12)
    assert [s.slice_index for s in plan.slices] == list(range(1, 9))
    assert all(plan.slices[i].offset_seconds < plan.slices[i + 1].offset_seconds for i in range(7))


def test_almgren_chriss_front_loading_vs_twap_and_impact_savings() -> None:
    """高风险厌恶下首片比例严格大于均匀 TWAP 且单调递增；低风险厌恶趋近 TWAP。"""
    planner = AlmgrenChrissExecutionPlanner()
    common_kwargs = {
        "symbol": "ETHUSDT",
        "side": "SELL",
        "total_notional_usd": 120_000.0,
        "mid_price": 3000.0,
        "bid_px": 2999.0,
        "ask_px": 3001.0,
        "bid_sz": 25.0,
        "ask_sz": 25.0,
        "volatility_15m_pct": 1.2,
        "horizon_seconds": 120,
        "n_slices": 6,
        "temp_impact_bps": 3.5,
    }

    low_ra = planner.plan(risk_aversion=0.0, **common_kwargs)
    mid_ra = planner.plan(risk_aversion=1e-5, **common_kwargs)
    high_ra = planner.plan(risk_aversion=8e-5, **common_kwargs)

    twap_weight = 1.0 / 6.0
    assert low_ra.first_slice_weight == pytest.approx(twap_weight, abs=1e-6)
    assert mid_ra.first_slice_weight > twap_weight
    assert high_ra.first_slice_weight > mid_ra.first_slice_weight > twap_weight
    # 前重后轻单调递减
    high_weights = [s.weight for s in high_ra.slices]
    assert all(high_weights[i] >= high_weights[i + 1] for i in range(len(high_weights) - 1))

    # 拆单相比单笔市价冲击节省必须为正，且单切片时节省冲击为 0
    assert mid_ra.saved_impact_bps > 0.0
    assert mid_ra.estimated_fee_saving_usd > 0.0
    single_shot = planner.plan(
        symbol="ETHUSDT",
        side="SELL",
        total_notional_usd=120_000.0,
        mid_price=3000.0,
        bid_px=2999.0,
        ask_px=3001.0,
        bid_sz=25.0,
        ask_sz=25.0,
        n_slices=1,
    )
    assert single_shot.saved_impact_bps == pytest.approx(0.0, abs=1e-9)


def test_micro_price_skews_according_to_orderbook_imbalance() -> None:
    """Micro-Price 严格遵循量加权公式并在买/卖挂单失衡时呈现预期偏移。"""
    planner = AlmgrenChrissExecutionPlanner()
    bid_px, ask_px, mid_px = 100.0, 102.0, 101.0

    # 买一深度远大于卖一深度：微价格上移靠近 ask_px
    bid_heavy = planner.plan(
        symbol="SOLUSDT",
        side="BUY",
        total_notional_usd=50_000.0,
        mid_price=mid_px,
        bid_px=bid_px,
        ask_px=ask_px,
        bid_sz=90.0,
        ask_sz=10.0,
    )
    assert bid_heavy.micro_price == pytest.approx((100.0 * 10.0 + 102.0 * 90.0) / 100.0, abs=1e-9)
    assert bid_heavy.micro_price > mid_px

    # 卖一深度远大于买一深度：微价格下移靠近 bid_px
    ask_heavy = planner.plan(
        symbol="SOLUSDT",
        side="SELL",
        total_notional_usd=50_000.0,
        mid_price=mid_px,
        bid_px=bid_px,
        ask_px=ask_px,
        bid_sz=10.0,
        ask_sz=90.0,
    )
    assert ask_heavy.micro_price == pytest.approx((100.0 * 90.0 + 102.0 * 10.0) / 100.0, abs=1e-9)
    assert ask_heavy.micro_price < mid_px

    # 买卖对称时严格等于中间价
    balanced = planner.compute_micro_price(bid_px, ask_px, 25.0, 25.0)
    assert balanced == pytest.approx(mid_px, abs=1e-9)
