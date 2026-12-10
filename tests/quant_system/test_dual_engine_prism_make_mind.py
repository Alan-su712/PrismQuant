"""PrismMake 预测市场异步 WS 与因果做市回测回归测试。"""

from __future__ import annotations

from quant_system.prediction.dual_ws_feed import ClobTokenBookState, parse_polymarket_ws_message
from quant_system.prediction.logit_market_maker import (
    compute_logit_as_quotes,
    detect_cross_duration_arbitrage,
    polymarket_dynamic_taker_fee,
    run_causal_maker_backtest,
)


def test_polymarket_ws_parser_handles_book_delta_and_tick_size() -> None:
    """验证 Polymarket CLOB Market WS 协议全消息类型解析（含 size=='0' 清档与 tick_size_change）。"""
    books: dict[str, ClobTokenBookState] = {}
    n1 = parse_polymarket_ws_message(
        {
            "event_type": "book",
            "asset_id": "tok-yes-1",
            "bids": [{"price": "0.48", "size": "120"}, {"price": "0.47", "size": "200"}],
            "asks": [{"price": "0.52", "size": "80"}, {"price": "0.54", "size": "150"}],
        },
        books,
        now_ms=1000.0,
    )
    assert n1 == 1
    assert books["tok-yes-1"].best_bid == 0.48
    assert books["tok-yes-1"].best_ask == 0.52

    # 撤掉 0.48 买一档位 -> 买一自动回落至 0.47
    parse_polymarket_ws_message(
        {
            "event_type": "price_change",
            "price_changes": [{"asset_id": "tok-yes-1", "price": "0.48", "size": "0", "side": "BUY"}],
        },
        books,
        now_ms=1100.0,
    )
    assert books["tok-yes-1"].best_bid == 0.47

    # 动态 tick_size 切换与成交费率更新
    parse_polymarket_ws_message(
        [
            {"event_type": "tick_size_change", "asset_id": "tok-yes-1", "new_tick_size": "0.001"},
            {"event_type": "last_trade_price", "asset_id": "tok-yes-1", "price": "0.97", "fee_rate_bps": "150"},
        ],
        books,
        now_ms=1200.0,
    )
    assert books["tok-yes-1"].tick_size == 0.001
    assert books["tok-yes-1"].fee_rate_bps == 150.0


def test_logit_as_quotes_bounds_inventory_skew_and_toxic_cancel() -> None:
    """验证 Logit A-S 严格 Post-Only 不越界、库存偏斜单调下压保留价、现货脉冲触发毒流撤单。"""
    q_flat = compute_logit_as_quotes(
        fair_prob=0.55,
        market_bid=0.52,
        market_ask=0.54,
        seconds_remaining=180.0,
        inventory_shares=0.0,
    )
    q_long = compute_logit_as_quotes(
        fair_prob=0.55,
        market_bid=0.52,
        market_ask=0.54,
        seconds_remaining=180.0,
        inventory_shares=25.0,
    )
    assert q_flat.bid_price is not None and q_flat.ask_price is not None
    assert 0.01 <= q_flat.bid_price < 0.54  # Post-Only: 买单严格低于市场卖一
    assert 0.52 < q_flat.ask_price <= 0.99  # Post-Only: 卖单严格高于市场买一
    assert q_long.reservation_prob < q_flat.reservation_prob  # 多仓库存必须下调保留价促成去库存

    # 现货 250ms 急拉 +16bps -> 撤销空仓卖单防被扫穿
    q_toxic = compute_logit_as_quotes(
        fair_prob=0.55,
        market_bid=0.52,
        market_ask=0.54,
        seconds_remaining=180.0,
        inventory_shares=0.0,
        spot_pulse_bps=16.0,
    )
    assert q_toxic.ask_active is False
    assert "TOXIC_UP_PULSE_CANCEL_ASK" in q_toxic.toxic_guard_reason


def test_cross_duration_5m_15m_dominance_arb_with_dynamic_fee() -> None:
    """验证 5m vs 15m 同到期单调支配套利精准扣除 Polymarket 动态费率。"""
    assert abs(polymarket_dynamic_taker_fee(0.50, fee_rate=0.0625) - 0.015625) < 1e-6
    assert polymarket_dynamic_taker_fee(0.95) < polymarket_dynamic_taker_fee(0.50)

    rows = [
        {
            "market_id": "m-5m",
            "is_crypto_short": True,
            "underlying_symbol": "BTCUSDT",
            "short_interval_sec": 300,
            "end_date": "2026-12-01T18:15:00+00:00",
            "window_open_price": 60_000.0,  # S0_5m <= S0_15m => 5m UP + 15m DOWN 必兑付 >= $1
            "clob_best_ask_yes": 0.44,
            "clob_best_ask_no": 0.58,
            "clob_depth_ok": True,
        },
        {
            "market_id": "m-15m",
            "is_crypto_short": True,
            "underlying_symbol": "BTCUSDT",
            "short_interval_sec": 900,
            "end_date": "2026-12-01T18:15:00+00:00",
            "window_open_price": 60_120.0,
            "clob_best_ask_yes": 0.55,
            "clob_best_ask_no": 0.45,
            "clob_depth_ok": True,
        },
    ]
    arbs = detect_cross_duration_arbitrage(rows, min_net_roi_pct=1.0)
    assert len(arbs) >= 1
    assert arbs[0]["arb_kind"] == "CROSS_DURATION_DOMINANCE_5M_15M"
    assert arbs[0]["net_roi_pct"] > 5.0


def test_causal_maker_backtest_never_fills_on_same_frame() -> None:
    """对抗性零未来函数测试：单帧骤降行情下绝不可当帧自成交，必须滞后 >= 1 帧才撮合。"""
    frames = []
    for i in range(25):
        # 始终处于平稳 48c/52c 盘口，绝不触及宽安全垫挂单 -> 严格应为 0 成交
        frames.append({
            "_ts_utc": f"2026-12-01T18:00:{i:02d}+00:00",
            "market_id": "m-flat",
            "underlying_symbol": "BTCUSDT",
            "seconds_to_expiry": 240 - i,
            "short_interval_sec": 300,
            "spot_price": 60_000.0,
            "window_open_price": 60_000.0,
            "calibrated_prob_yes": 0.50,
            "market_prob_yes": 0.50,
            "clob_best_bid_yes": 0.48,
            "clob_best_ask_yes": 0.52,
            "sigma_1m_pct": 0.15,
        })
    res = run_causal_maker_backtest(frames_by_market={"m-flat": frames}, min_frames_per_market=10)
    assert res["zero_lookahead_verified"] is True
    assert res["total_fills"] == 0
