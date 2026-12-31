"""预测市场 Route A 模拟盘硬化 v4 回归测试。

覆盖：
1. 组合套利过期拦截、已结算 arb_id 永久去重（根治 cs_yes_81557 循环刷分 52 次 Bug）、
   多腿滑点/跛腿摩擦拒单与 directional/arb 独立分账；
2. Deribit 曲面 >72c 负偏度拒单、(65c, 72c] 缩仓与高 Edge 门槛 + Brier 缩放透传；
3. 跨支柱 (DERIBIT_SURFACE + PRISM_MIND_AUTO) 同一 (标的, 到期周, 方向) 与单标的总本金 6% 联合封顶；
4. Slow LP 防毒流退档报价 + 相邻轮中位价跳变 >= 2.5c 冷静熔断保护。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from quant_system.prediction.deribit_options_pricer import execute_deribit_surface_paper_entries
from quant_system.prediction.prediction_ledger import (
    PredictionPaperLedger,
    check_correlated_exposure_cap,
    infer_underlying_symbol,
)
from quant_system.prediction.slow_lp_maker import compute_slow_lp_quote, step_slow_lp_paper_engine


def test_arb_rejects_expired_and_previously_settled_and_separates_pnl(tmp_path: Path) -> None:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    lg = PredictionPaperLedger(ledger_path=tmp_path / "ledger.json", initial_capital=1000.0)

    # 1) 已过期事件必须拒绝建仓（根治过期事件循环刷单 Bug）
    expired_res = lg.place_paper_arb_basket(
        arb_id="cs_yes_expired",
        arb_type="COMPLETE_SET_YES",
        title="Expired Election Market",
        legs=[
            {"market_id": "m1", "side": "YES", "ask_price": 0.45, "end_date": (now - timedelta(hours=2)).isoformat()},
            {"market_id": "m2", "side": "YES", "ask_price": 0.50, "end_date": (now - timedelta(hours=2)).isoformat()},
        ],
        bundle_units=50.0,
        guaranteed_payout_per_unit=1.0,
        now=now,
    )
    assert expired_res["ok"] is False

    # 2) 多腿并发滑点 + 跛腿折价吞噬微薄锁利时拒单
    future_end = (now + timedelta(days=5)).isoformat()
    thin_res = lg.place_paper_arb_basket(
        arb_id="cs_yes_thin_edge",
        arb_type="COMPLETE_SET_YES",
        title="Thin 5-Leg Arb",
        legs=[{"market_id": f"m{i}", "side": "YES", "ask_price": 0.1996, "end_date": future_end} for i in range(5)],
        bundle_units=50.0,
        guaranteed_payout_per_unit=1.0,
        end_date=future_end,
        now=now,
        leg_slippage_bps=15.0,
        extra_leg_penalty_bps=5.0,
    )
    assert thin_res["ok"] is False

    # 3) 合法未来套利建仓 -> 到期结算 -> 再次同 arb_id 建仓必须永久拒绝
    from tests.quant_system.arb_evidence import synthetic_legs, synthetic_verdicts

    legs = synthetic_legs({"m1": .30, "m2": .30, "m3": .35}, future_end)
    ok_res = lg.place_paper_arb_basket(
        arb_id="cs_yes_valid_1",
        arb_type="COMPLETE_SET_YES",
        title="Valid Future 3-Leg",
        legs=legs,
        bundle_units=50.0,
        guaranteed_payout_per_unit=1.0,
        end_date=future_end,
        now=now,
        leg_slippage_bps=15.0,
        extra_leg_penalty_bps=5.0,
    )
    assert ok_res["ok"] is True
    cash_after_open = lg.state["cash_usd"]
    # 无官方结算映射时严禁盲结记盈，仅标记 PENDING_OFFICIAL_RESOLUTION
    blind = lg.settle_expired_arb_baskets(now=now + timedelta(days=6))
    assert blind == []
    assert lg.state["arb_baskets"][0]["status"] == "PENDING_OFFICIAL_RESOLUTION"
    assert lg.state["cash_usd"] == cash_after_open
    assert lg.state["arb_realized_pnl_usd"] == 0.0

    # 传入官方核验兑付后正式结算，再重复同 arb_id 建仓永久拒绝
    settled = lg.settle_expired_arb_baskets(
        now=now + timedelta(days=6),
        official_payouts={"cs_yes_valid_1": synthetic_verdicts(legs, now + timedelta(days=6))},
    )
    assert len(settled) == 1
    assert lg.state["arb_realized_pnl_usd"] > 0.0
    assert lg.state["directional_realized_pnl_usd"] == 0.0

    repeat_res = lg.place_paper_arb_basket(
        arb_id="cs_yes_valid_1",
        arb_type="COMPLETE_SET_YES",
        title="Valid Future 3-Leg",
        legs=[
            {"market_id": "m1", "side": "YES", "ask_price": 0.30, "end_date": (now + timedelta(days=10)).isoformat()},
            {"market_id": "m2", "side": "YES", "ask_price": 0.30, "end_date": (now + timedelta(days=10)).isoformat()},
            {"market_id": "m3", "side": "YES", "ask_price": 0.35, "end_date": (now + timedelta(days=10)).isoformat()},
        ],
        bundle_units=50.0,
        guaranteed_payout_per_unit=1.0,
        now=now + timedelta(days=6),
    )
    assert repeat_res["ok"] is False


def test_deribit_negative_skew_guard_and_cross_pillar_correlation_cap(tmp_path: Path) -> None:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    end_wk1 = (now + timedelta(days=3)).isoformat()
    end_wk2 = (now + timedelta(days=17)).isoformat()
    lg = PredictionPaperLedger(ledger_path=tmp_path / "ledger.json", initial_capital=1000.0)

    # 预先放入一笔 PRISM_MIND_AUTO 的 BTC wk1 YES 持仓（$40）
    lg.place_paper_bet(
        market_id="mind-btc-wk1",
        question="[PrismMind研投] Will Bitcoin reach $70,000 this week?",
        side="YES",
        entry_prob=0.45,
        calibrated_prob_side=0.55,
        stake_usd=40.0,
        extra_meta={"strategy_pillar": "PRISM_MIND_AUTO", "end_date": end_wk1},
        now=now,
    )

    assert infer_underlying_symbol("Will Ethereum dip to $1,500?") == "ETH"
    assert infer_underlying_symbol("Whether inflation falls") == ""

    scan = {
        "rows": [
            # 1) >72c 负偏度捡钢镚单 -> 必须拦截
            {
                "market_id": "deribit-eth-78c",
                "question": "Will Ethereum be above $1,600?",
                "action": "BET_NO",
                "book_source": "CLOB_L2",
                "clob_depth_ok": True,
                "underlying_symbol": "ETH",
                "entry_price_prob": 0.785,
                "net_edge_pct": 11.0,
                "calibrated_prob_yes": 0.10,
                "calibrated_prob_no": 0.90,
                "deribit_prob_yes": 0.08,
                "market_prob_yes": 0.215,
                "suggested_stake_usd": 40.0,
                "end_date": end_wk1,
            },
            # 2) 与已有 PRISM_MIND_AUTO 同标的同周同向 (BTC wk1 YES) -> 必须跨支柱拦截
            {
                "market_id": "deribit-btc-wk1-dup",
                "question": "Will Bitcoin reach $72,000 this week?",
                "action": "BET_YES",
                "book_source": "CLOB_L2",
                "clob_depth_ok": True,
                "underlying_symbol": "BTC",
                "entry_price_prob": 0.35,
                "net_edge_pct": 9.0,
                "calibrated_prob_yes": 0.45,
                "calibrated_prob_no": 0.55,
                "deribit_prob_yes": 0.46,
                "market_prob_yes": 0.35,
                "suggested_stake_usd": 40.0,
                "end_date": end_wk1,
            },
            # 3) 跨周 BTC NO（已占 BTC $40 / 上限 $60，剩余 $20）+ (65c, 72c] 缩仓 0.55x + brier_kelly_mult 0.75x
            {
                "market_id": "deribit-btc-wk2-ok",
                "question": "Will Bitcoin stay below $80,000 next month?",
                "action": "BET_NO",
                "book_source": "CLOB_L2",
                "clob_depth_ok": True,
                "underlying_symbol": "BTC",
                "entry_price_prob": 0.68,
                "net_edge_pct": 8.5,
                "calibrated_prob_yes": 0.22,
                "calibrated_prob_no": 0.78,
                "deribit_prob_yes": 0.20,
                "market_prob_yes": 0.32,
                "suggested_stake_usd": 40.0,
                "end_date": end_wk2,
            },
        ]
    }
    from tests.quant_system.test_prediction_deribit_execution import add_synthetic_books

    add_synthetic_books(scan, now)
    placed = execute_deribit_surface_paper_entries(
        scan,
        lg,
        max_deribit_open=3,
        max_single_stake_usd=40.0,
        brier_kelly_mult=0.75,
        now=now,
    )
    assert len(placed) == 1
    assert placed[0]["market_id"] == "deribit-btc-wk2-ok"
    # 40 * 0.75 * 0.55 = 16.50 <= 剩余 BTC 预算 $20.00
    assert placed[0]["stake_usd"] == 16.5

    # 再检验总本金封顶：BTC 已用 40 + 16.5 = 56.5，上限 60，新单最多只能拿 $3.50
    cap_chk = check_correlated_exposure_cap(
        lg.state["positions"],
        underlying_symbol="BTC",
        end_date=(now + timedelta(days=35)).isoformat(),
        side="YES",
        stake_usd=30.0,
        initial_capital=1000.0,
        max_symbol_pct=0.06,
    )
    assert cap_chk["ok"] is True
    assert cap_chk["adjusted_stake_usd"] == 3.5


def test_slow_lp_wider_defensive_quote_and_toxic_jump_cooldown(tmp_path: Path) -> None:
    from tests.quant_system.test_slow_lp_evidence import lp_books

    # 1) 防毒退档后挂单更远离中位价，且依然享受官方二次方 LP 积分 (>0)
    q = compute_slow_lp_quote(market_bid=0.49, market_ask=0.51, rewards_max_spread_cents=4.0, inventory_shares=0.0)
    assert q["bid_active"] and q["ask_active"]
    assert q["bid_price"] <= 0.48 and q["ask_price"] >= 0.52
    assert q["lp_score_norm"] > 0.0

    # 2) 突发跳价 >= 2.5c 触发 TOXIC_JUMP_COOLDOWN，暂停新挂单
    t0 = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    sp = tmp_path / "slow_lp.json"
    mkts = [
        {
            "id": "slow-1",
            "conditionId": "condition",
            "question": "Will Federal Reserve cut rates by 25bps in March?",
            "endDate": (t0 + timedelta(days=30)).isoformat(),
            "liquidityNum": 50000.0,
            "outcomes": '["Yes","No"]',
            "outcomePrices": '["0.50","0.50"]',
            "clobTokenIds": '["tok-yes-1","tok-no-1"]',
            "rewardsMaxSpread": 4.0,
            "rewardsMinSize": 10.0,
            "clobRewards": [{"rewardsDailyRate": 200.0}],
            "enableOrderBook": True,
            "active": True,
            "closed": False,
        }
    ]
    r1 = step_slow_lp_paper_engine(
        raw_markets_override=mkts,
        clob_books_override=lp_books("tok-yes-1", t0, .49, .51),
        state_path=sp,
        now=t0,
    )
    assert r1["active_quotes"][0]["bid_active"] is True

    # 下一轮中位价从 0.50 暴跳到 0.54 (+4c >= 2.5c) -> 触发冷静熔断
    r2 = step_slow_lp_paper_engine(
        raw_markets_override=mkts,
        clob_books_override=lp_books("tok-yes-1", t0 + timedelta(seconds=60), .53, .55),
        state_path=sp,
        now=t0 + timedelta(seconds=60),
    )
    assert r2["active_quotes"][0]["reason"] == "TOXIC_JUMP_COOLDOWN"
    assert r2["active_quotes"][0]["bid_active"] is False and r2["active_quotes"][0]["ask_active"] is False

    # 冷静期过后盘口平稳 -> 自动恢复双边挂单
    r3 = step_slow_lp_paper_engine(
        raw_markets_override=mkts,
        clob_books_override=lp_books("tok-yes-1", t0 + timedelta(seconds=240), .53, .55),
        state_path=sp,
        now=t0 + timedelta(seconds=240),
    )
    assert r3["active_quotes"][0]["bid_active"] is True and r3["active_quotes"][0]["ask_active"] is True
