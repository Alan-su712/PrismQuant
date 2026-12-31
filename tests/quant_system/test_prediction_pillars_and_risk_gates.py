"""预测市场五大支柱、三道风控门禁、配对 Bootstrap 显著性与影子对照组的离线单元测试。"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from tests.quant_system.prediction_evidence import official_evidence
from quant_system.prediction.auto_runner import PredictionAutoRunner
from quant_system.prediction.clob_live_executor import (
    compute_paired_skill_significance,
    evaluate_prediction_live_gate,
)
from quant_system.prediction.combinatorial_arb import (
    scan_complete_set_arbs,
    scan_monotonicity_arbs,
)
from quant_system.prediction.crypto_short_pricer import auto_settle_expired_crypto_bets
from quant_system.prediction.deribit_options_pricer import (
    build_deribit_shadow_hedge,
    scan_deribit_crypto_strike_opportunities,
)
from quant_system.prediction.prediction_ledger import (
    PredictionPaperLedger,
    backfill_ledger_pillars,
    infer_record_pillar,
    load_prediction_paper_ledger,
    summarize_ledger_by_pillar,
)
from quant_system.prediction.risk_gates import (
    audit_rule_and_oracle_risk,
    evaluate_risk_free_hurdle,
    simulate_atomic_basket_fill,
)
from quant_system.prediction.slow_lp_maker import step_slow_lp_paper_engine
from quant_system.prediction.superforecaster import (
    audit_market_clause_with_llm,
    evaluate_prediction_market,
)
from quant_system.prediction.tail_carry import (
    execute_tail_carry_paper_entries,
    scan_tail_carry_opportunities,
)
from quant_system.runtime_config import UserRuntimeConfig


def test_pillar_backfill_and_brier_isolation(tmp_path: Path) -> None:
    """历史记录自动回填支柱标签，非方向性支柱严禁污染方向性 Brier 分母。"""
    lpath = tmp_path / "pred_ledger.json"
    ledger = PredictionPaperLedger(ledger_path=lpath, initial_capital=1000.0)

    # 1) 方向性 LEGACY_5M 记账 + 结算（模拟差预测 brier=0.25 vs mkt=0.16）
    r_dir = ledger.place_paper_bet(
        market_id="m_legacy_5m",
        question="Will BTC be above 100k in 5m?",
        side="YES",
        entry_prob=0.60,
        calibrated_prob_side=0.50,
        stake_usd=20.0,
        extra_meta={"is_crypto_short": True, "mid_market_prob_side": 0.60},
    )
    assert r_dir["ok"]
    ledger.settle_market(market_id="m_legacy_5m", outcome_yes_won=True)

    # 2) 非方向性 TAIL_CARRY 记账 + 结算（极低 brier=0.0004）
    r_tc = ledger.place_paper_bet(
        market_id="m_tail_carry",
        question="[尾盘债息] Fed hold March",
        side="YES",
        entry_prob=0.97,
        calibrated_prob_side=0.98,
        stake_usd=20.0,
        extra_meta={
            "is_crypto_short": False,
            "strategy_pillar": "TAIL_CARRY",
            "net_apy_pct": 18.5,
            "mid_market_prob_side": 0.96,
        },
    )
    assert r_tc["ok"]
    ledger.settle_market(market_id="m_tail_carry", outcome_yes_won=True)

    reloaded = load_prediction_paper_ledger(lpath)
    # 方向性 Brier 只能包含 m_legacy_5m (1 笔)，绝不能被 m_tail_carry 拉低！
    assert reloaded["brier_resolved_count"] == 1
    assert reloaded["resolved_count"] == 2
    assert math.isclose(float(reloaded["brier_score"]), 0.25, abs_tol=1e-4)

    # 历史缺省标签记录按启发式回填
    legacy_raw = backfill_ledger_pillars({
        "positions": [{"market_id": "p1", "is_crypto_short": True}],
        "settled": [{"market_id": "s1", "is_crypto_short": False, "entry_mode": "TAIL_CARRY"}],
    })
    assert legacy_raw["positions"][0]["strategy_pillar"] == "LEGACY_5M"
    assert legacy_raw["settled"][0]["strategy_pillar"] == "TAIL_CARRY"
    assert infer_record_pillar({"is_crypto_short": False, "entry_mode": "DERIBIT_SURFACE"}) == "DERIBIT_SURFACE"

    summary = summarize_ledger_by_pillar(reloaded, risk_free_apy_pct=4.5)
    by_id = {p["id"]: p for p in summary["pillars"]}
    assert by_id["TAIL_CARRY"]["settled_count"] == 1
    assert by_id["SHADOW_5M"]["settled_count"] == 1


def test_paired_bootstrap_significance_and_power_estimate(tmp_path: Path) -> None:
    """配对 Bootstrap 检验：随机噪声无法通过显著性门禁，真实技能样本能算出更小 N 与通过门禁。"""
    # A) 等均值高方差噪声（50 胜 50 负对称，diff = 0）
    noisy = [{"model_brier": 0.21, "market_brier": 0.21} for _ in range(60)]
    sig_noise = compute_paired_skill_significance(noisy)
    assert sig_noise["significant_outperform"] is False
    assert sig_noise["required_n_est"] is None or sig_noise["required_n_est"] > 100

    # B) 真实显著技能样本（110 笔一致更优）
    skilled = [
        {"model_brier": 0.14 if i % 2 == 0 else 0.16, "market_brier": 0.22 if i % 2 == 0 else 0.23, "pnl_usd": 4.0}
        for i in range(110)
    ]
    assert not compute_paired_skill_significance(skilled)["significant_outperform"]
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    for i, row in enumerate(skilled):
        row.update(official_evidence(i, start + timedelta(days=i), price=.54))
        p = 0.62 if i % 2 == 0 else 0.60
        row.update(calibrated_prob_side=p, mid_market_prob_side=0.53,
                   model_brier=round((1 - p) ** 2, 4), market_brier=0.2209)
    sig_ok = compute_paired_skill_significance(skilled)
    assert sig_ok["significant_outperform"] is True
    assert float(sig_ok["ci95_high"]) < 0.0
    assert int(sig_ok["required_n_est"]) <= 100

    gate = evaluate_prediction_live_gate(
        ledger_state={
            "resolved_count": len(skilled),
            "brier_score": 0.15,
            "market_baseline_brier": 0.225,
            "realized_pnl_usd": 200.0,
            "settled": skilled,
        },
        auto_status={"brier_guard_status": "HEALTHY", "clob_health": {"ok": True}},
        cfg=UserRuntimeConfig(prediction_live_enabled=False),
        secrets_path=tmp_path / "vault.json",
    )
    assert gate["significance"]["significant_outperform"] is True
    assert gate["checks"][1]["passed"] is True
    assert "pillar_breakdown" in gate


def test_three_risk_gates_and_combinatorial_arb_wiring() -> None:
    """三道共享风控闸门能拦截模糊/争议条款、跑不赢无风险年化以及非原子化残缺深度。"""
    # 1) 条款争议与主观措辞拦截
    assert audit_rule_and_oracle_risk({"disputed": True})["tier"] == "BLOCKED"
    assert audit_rule_and_oracle_risk({
        "question": "Will policy change by sole discretion?",
        "rules": "Resolved based on committee discretion without official index.",
    })["passed"] is False
    assert audit_rule_and_oracle_risk({
        "question": "Will BTC close above 100k?",
        "resolutionSource": "Chainlink BTC/USD",
        "rules": "Resolved using Chainlink BTC/USD 1m close.",
    })["tier"] == "LOW"

    # 2) 无风险年化门槛：180天仅净赚 1% => APY ~2.0% < RF(4.5%) + 2%
    low_apy = evaluate_risk_free_hurdle(
        net_profit_usd=0.01,
        capital_locked_usd=0.99,
        holding_days=180.0,
        risk_free_apy_pct=4.5,
        safety_margin_pct=2.0,
    )
    assert low_apy["passed"] is False

    # 3) 原子多腿成交模拟：第 2 条腿深度不足回滚整篮
    partial = simulate_atomic_basket_fill(
        [
            {"market_id": "a", "side": "YES", "ask_price": 0.45, "depth_usd": 120.0, "book_source": "CLOB_L2"},
            {"market_id": "b", "side": "YES", "ask_price": 0.46, "depth_usd": 8.0, "book_source": "CLOB_L2"},
        ],
        bundle_units=50.0,
        require_clob_l2=True,
    )
    assert partial["passed"] is False
    assert partial["failed_leg_index"] == 1
    assert partial["failed_reason"] == "INSUFFICIENT_LEG_DEPTH"

    # 3b) 传入真实 asks 档位列表时正常使用 simulate_clob_fill 校验深度与 VWAP
    ok_levels = simulate_atomic_basket_fill(
        [
            {"market_id": "a", "side": "YES", "ask_price": 0.45, "asks": [{"price": "0.45", "size": "200"}], "book_source": "CLOB_L2"},
            {"market_id": "b", "side": "YES", "ask_price": 0.46, "asks": [{"price": "0.46", "size": "200"}], "book_source": "CLOB_L2"},
        ],
        bundle_units=50.0,
        require_clob_l2=True,
    )
    assert ok_levels["passed"] is True and ok_levels["atomic_total_cost_usd"] > 0

    # 4) 组合套利接入三门禁：预言机不一致 / 混入主观腿 / 远期低年化不允许成为可执行机会
    end_far = (datetime.now(timezone.utc) + timedelta(days=360)).strftime("%Y-%m-%d")
    ev_ambig = {
        "id": "ev_ambig",
        "title": "Disputed Candidate Event",
        "negRisk": True,
        "enableNegRisk": True,
        "endDate": end_far,
        "markets": [
            {"id": "m1", "question": "Alice wins at sole discretion", "outcomePrices": '["0.30", "0.70"]', "clobTokenIds": '["t1y","t1n"]'},
            {"id": "m2", "question": "Bob wins", "outcomePrices": '["0.30", "0.70"]', "clobTokenIds": '["t2y","t2n"]'},
            {"id": "m3", "question": "Carol wins", "outcomePrices": '["0.32", "0.68"]', "clobTokenIds": '["t3y","t3n"]'},
        ],
    }
    res_cs = scan_complete_set_arbs([ev_ambig], clob_books={}, require_clob_all_legs=False, risk_free_apy_pct=4.5)
    assert res_cs and res_cs[0]["rule_risk_ok"] is False
    assert res_cs[0]["executable"] is False

    # 混合陷阱验证：一条客观预言机腿（Chainlink）不能掩护另一条主观措辞腿
    ev_mixed_trap = {
        "id": "ev_mixed_trap",
        "title": "Mixed Trap Event",
        "negRisk": True,
        "enableNegRisk": True,
        "endDate": (datetime.now(timezone.utc) + timedelta(days=5)).strftime("%Y-%m-%d"),
        "markets": [
            {"id": "m1", "question": "BTC settles via Chainlink BTC/USD", "resolutionSource": "Chainlink BTC/USD", "outcomePrices": '["0.30", "0.70"]', "clobTokenIds": '["ty1","tn1"]'},
            {"id": "m2", "question": "Bob wins at sole discretion", "outcomePrices": '["0.30", "0.70"]', "clobTokenIds": '["ty2","tn2"]'},
            {"id": "m3", "question": "Other", "outcomePrices": '["0.30", "0.70"]', "clobTokenIds": '["ty3","tn3"]'},
        ],
    }
    res_trap = scan_complete_set_arbs([ev_mixed_trap], clob_books={}, require_clob_all_legs=False, risk_free_apy_pct=4.5)
    assert res_trap and res_trap[0]["rule_risk_ok"] is False
    assert res_trap[0]["rule_risk_tier"] in {"HIGH", "BLOCKED"}
    assert res_trap[0]["executable"] is False

    # 单调性跨源不一致拦截
    ev_mono = {
        "id": "ev_mono_mismatch",
        "title": "BTC Strike",
        "endDate": "2026-12-31T00:00:00Z",
        "markets": [
            {"id": "ma", "question": "BTC above $120,000 on 2026-12-31?", "resolutionSource": "Coinbase", "outcomePrices": '["0.50", "0.50"]', "clobTokenIds": '["ay","an"]'},
            {"id": "mb", "question": "BTC above $100,000 on 2026-12-31?", "resolutionSource": "Binance", "outcomePrices": '["0.40", "0.60"]', "clobTokenIds": '["by","bn"]'},
        ],
    }
    res_mono = scan_monotonicity_arbs([ev_mono], clob_books={}, require_clob_all_legs=False, risk_free_apy_pct=4.5)
    assert res_mono and res_mono[0]["rule_risk_ok"] is False
    assert res_mono[0]["executable"] is False


def test_deribit_shadow_hedge_and_tail_carry_filters(tmp_path: Path) -> None:
    """Deribit 输出垂直价差/超级复制与基差预警；尾盘债息只做 LOW 客观预言机且单事件<=2%。"""
    surf = {
        "currency": "BTC",
        "spot_price": 95_000.0,
        "forward_price": 95_500.0,
        "atm_iv": 0.55,
        "points": [
            {"strike": 95_000.0, "t_yr": 0.04, "iv": 0.54},
            {"strike": 100_000.0, "t_yr": 0.04, "iv": 0.52},
            {"strike": 105_000.0, "t_yr": 0.04, "iv": 0.53},
        ],
    }
    sh = build_deribit_shadow_hedge(
        surface=surf,
        strike_usd=100_000.0,
        side="YES",
        payoff_type="EURO_ABOVE",
        target_t_yr=0.04,
        entry_prob=0.22,
        stake_usd=40.0,
        resolution_source="Binance BTC/USDT 1m close",
    )
    assert sh["shadow_only"] is True
    assert sh["tight_spread"]["pin_zone_width_usd"] > 0
    assert sh["super_replication"]["pinned_zero_loss"] is True
    assert "TWAP" in sh["settlement_basis_risk"]

    der_end = (datetime.now(timezone.utc) + timedelta(days=14)).strftime("%Y-%m-%d")
    der_scan = scan_deribit_crypto_strike_opportunities(
        bankroll_usd=1000.0,
        min_edge_pct=3.5,
        fetch_clob_depth=False,
        surfaces_override={"BTC": surf},
        raw_markets_override=[{
            "id": "m_der_ok",
            "question": f"Will BTC close above $100,000 on {der_end}?",
            "resolutionSource": "Chainlink BTC/USD",
            "description": "Official settlement using Chainlink spot price.",
            "endDate": f"{der_end}T16:00:00Z",
            "outcomePrices": '["0.10", "0.90"]',
            "clobTokenIds": '["dy", "dn"]',
            "liquidityNum": 30_000,
        }],
        risk_free_apy_pct=4.5,
        kline_transport=lambda *args, **kwargs: (200, "[]"),
        persist=False,
    )
    assert der_scan["ok"] is True and len(der_scan["rows"]) == 1
    assert der_scan["rows"][0]["shadow_hedge"]["shadow_only"] is True

    ref_now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    end_10d = (ref_now + timedelta(days=10)).isoformat(timespec="seconds")
    raw_mkts = [
        {
            "id": "m_obj_ok",
            "question": "Will BTC stay above $50,000?",
            "resolutionSource": "Chainlink BTC/USD",
            "description": "Official settlement using Chainlink spot price.",
            "endDate": end_10d,
            "outcomePrices": '["0.97", "0.03"]',
            "clobTokenIds": '["tok_ok_y", "tok_ok_n"]',
            "liquidityNum": 35_000,
            "feesEnabled": False,
        },
        {
            "id": "m_subj_reject",
            "question": "Will spokesperson comment warmly?",
            "description": "Resolved by committee discretion and consensus.",
            "endDate": end_10d,
            "outcomePrices": '["0.97", "0.03"]',
            "clobTokenIds": '["tok_sub_y", "tok_sub_n"]',
            "liquidityNum": 50_000,
            "feesEnabled": False,
        },
        {
            "id": "m_low_apy",
            "question": "Will US CPI print be published by Bureau of Labor Statistics?",
            "resolutionSource": "bls.gov",
            "description": "Official settlement from bls.gov.",
            "endDate": (ref_now + timedelta(days=44)).isoformat(timespec="seconds"),
            "outcomePrices": '["0.991", "0.009"]',
            "clobTokenIds": '["tok_low_y", "tok_low_n"]',
            "liquidityNum": 50_000,
            "feesEnabled": False,
        },
    ]
    books = {
        "tok_ok_y": {"asks": [{"price": "0.97", "size": "500"}], "bids": [{"price": "0.96", "size": "500"}]},
        "tok_sub_y": {"asks": [{"price": "0.97", "size": "500"}], "bids": [{"price": "0.96", "size": "500"}]},
        "tok_low_y": {"asks": [{"price": "0.991", "size": "500"}], "bids": [{"price": "0.985", "size": "500"}]},
    }
    tc_scan = scan_tail_carry_opportunities(
        bankroll_usd=1000.0,
        risk_free_apy_pct=4.5,
        safety_margin_pct=2.5,
        raw_markets_override=raw_mkts,
        clob_books_override=books,
        save_path=tmp_path / "tail_carry.json",
        persist=True,
        now=ref_now,
    )
    ids = [r["market_id"] for r in tc_scan["rows"]]
    assert ids == ["m_obj_ok"]
    assert tc_scan["rejected_rule_risk"] >= 1

    ledger = PredictionPaperLedger(ledger_path=tmp_path / "tc_ledger.json", initial_capital=1000.0)
    placed = execute_tail_carry_paper_entries(tc_scan, ledger, max_tail_open=3, max_single_stake_usd=100.0, now=ref_now)
    assert len(placed) == 1
    assert placed[0]["stake_usd"] <= 20.0  # <= 2% initial capital cap


def test_slow_lp_toxic_markout_auto_blacklist(tmp_path: Path) -> None:
    """慢盘 LP 在 5m Markout 连续<= -1.5¢ 且样本>=3 后自动永久拉黑撤单，防止为内幕接盘。"""
    from tests.quant_system.test_slow_lp_evidence import lp_books

    state_p = tmp_path / "slow_lp.json"
    t0 = datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc)
    end_iso = (t0 + timedelta(days=20)).isoformat(timespec="seconds")
    mk = [{
        "id": "m_lp_toxic",
        "conditionId": "condition",
        "outcomes": ["Yes", "No"],
        "question": "Will bill pass committee vote?",
        "endDate": end_iso,
        "outcomePrices": '["0.50", "0.50"]',
        "liquidityNum": 40_000,
        "volume24hr": 12_000,
        "rewardsDailyRate": 20.0,
        "rewardsMaxSpread": 4.0,
        "rewardsMinSize": 25.0,
        "clobTokenIds": '["tok_lp_y", "tok_lp_n"]',
    }]

    # Step t0: 建立双边挂单，并动态读取真实 bid 挂单价（完整保留生产防毒流宽价差逻辑）
    res_prev = step_slow_lp_paper_engine(
        raw_markets_override=mk,
        clob_books_override=lp_books("tok_lp_y", t0, .52, .54),
        state_path=state_p,
        persist=True,
        now=t0,
    )
    prev_bid = float(res_prev["active_quotes"][0]["bid_price"])

    cur_t = t0
    for _ in range(3):
        # 一分钟后，卖一严格低于上一轮挂单买价，触发模拟成交。
        cur_t += timedelta(minutes=1)
        step_slow_lp_paper_engine(
            raw_markets_override=mk,
            clob_books_override=lp_books("tok_lp_y", cur_t, round(prev_bid - .02, 3), round(prev_bid - .01, 3)),
            state_path=state_p,
            persist=True,
            now=cur_t,
        )
        # Step B (+6m): 盘口中位相对成交价 prev_bid 继续滑落 -2.2¢，结清本笔 5m markout 且冷却期已过重新挂单
        cur_t += timedelta(minutes=6)
        mid_next = max(0.20, prev_bid - 0.022)
        res_next = step_slow_lp_paper_engine(
            raw_markets_override=mk,
            clob_books_override=lp_books("tok_lp_y", cur_t, round(mid_next - .008, 3), round(mid_next + .012, 3)),
            state_path=state_p,
            persist=True,
            now=cur_t,
        )
        q0 = res_next["active_quotes"][0]
        if q0.get("bid_price") is not None:
            prev_bid = float(q0["bid_price"])

    res_final = step_slow_lp_paper_engine(
        raw_markets_override=mk,
        clob_books_override=lp_books("tok_lp_y", cur_t + timedelta(minutes=1), round(prev_bid - .01, 3), round(prev_bid + .01, 3)),
        state_path=state_p,
        persist=True,
        now=cur_t + timedelta(minutes=1),
    )
    q_item = next(q for q in res_final["active_quotes"] if q["market_id"] == "m_lp_toxic")
    assert res_final["markout_summary"]["blacklisted_count"] >= 1
    assert q_item["reason"] == "TOXIC_MARKOUT_BLACKLIST"
    assert q_item["bid_active"] is False and q_item["ask_active"] is False


def test_5m_shadow_control_and_llm_clause_auditor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """5m 在 Route A 影子模式下不扣模拟盘现金并支持独立结算；LLM 仅审条款不篡改概率。"""
    t0 = datetime(2026, 6, 1, 14, 0, tzinfo=timezone.utc)
    end_dt = (t0 + timedelta(seconds=120)).isoformat(timespec="seconds")

    monkeypatch.setattr(
        "quant_system.prediction.auto_runner.scan_prediction_opportunities",
        lambda **kwargs: {
            "ok": True,
            "clob_l2_count": 1,
            "clob_health": {"ok": True, "status": "HEALTHY"},
            "rows": [
                {
                    "market_id": "btc_5m_shadow_test",
                    "event_id": "parent", "condition_id": "cond", "venue": "polymarket",
                    "question": "BTC up in 5m?",
                    "question_zh": "BTC 5分钟上涨？",
                    "is_crypto_short": True,
                    "window_started": True,
                    "seconds_to_expiry": 120,
                    "short_interval_sec": 300,
                    "action": "BET_YES",
                    "book_source": "CLOB_L2",
                    "entry_price_prob": 0.55,
                    "calibrated_prob_yes": 0.78,
                    "calibrated_prob_no": 0.22,
                    "market_prob_yes": 0.54,
                    "market_prob_no": 0.46,
                    "net_edge_pct": 8.0,
                    "clob_depth_ok": True,
                    "entry_slippage_bps": 25.0,
                    "underlying_symbol": "BTCUSDT",
                    "end_date": end_dt,
                    "event_start_utc": t0.isoformat(timespec="seconds"),
                    "outcome_yes": "Up",
                    "outcome_no": "Down",
                    "suggested_stake_usd": 40.0,
                }
            ],
        },
    )

    lpath = tmp_path / "shadow_ledger.json"
    runner = PredictionAutoRunner(
        ledger_path=lpath,
        scan_path=tmp_path / "scan.json",
        status_path=tmp_path / "status.json",
    )
    cfg = UserRuntimeConfig(
        prediction_alpha_mode="route_a_multi_alpha",
        prediction_short_shadow_only=True,
        prediction_auto_enabled=True,
    )
    out = runner.run_once(cfg=cfg, now=t0)
    assert out["entries"] == []
    assert len(out["shadow_entries"]) == 1

    st_after_open = load_prediction_paper_ledger(lpath)
    assert math.isclose(float(st_after_open["cash_usd"]), 1000.0, abs_tol=1e-6)
    assert len(st_after_open["shadow_5m_open"]) == 1

    class _MockGammaClient:
        def fetch_market_resolution(self, market_id: str, timeout: float = 5.0) -> dict[str, Any]:
            from quant_system.prediction.polymarket_client import _GammaReceipt
            return _GammaReceipt(dict(market_id=market_id, closed=True, resolved=True, outcome_yes_won=True,
                                      received_utc=end_dt, payout_yes=1.0, event_id="parent",
                                      condition_id="cond", outcome_yes="Up", outcome_no="Down"))

    ledger_obj = PredictionPaperLedger(ledger_path=lpath, initial_capital=1000.0)
    auto_settle_expired_crypto_bets(
        ledger_obj,
        now=t0 + timedelta(seconds=150),
        client=_MockGammaClient(),
    )
    st_after_settle = load_prediction_paper_ledger(lpath)
    assert len(st_after_settle["shadow_5m_open"]) == 0
    assert len(st_after_settle["shadow_5m_settled"]) == 1
    assert st_after_settle["shadow_5m_settled"][0]["model_brier"] < st_after_settle["shadow_5m_settled"][0]["market_brier"]

    # LLM 仅审查条款，方向性概率始终用数学量化定价；高风险条款必须拦截下单
    ev_res = evaluate_prediction_market(
        {
            "id": "m_clause_block",
            "question": "Will event resolve at sole discretion?",
            "rules": "Subjective committee discretion applies.",
            "market_prob_yes": 0.25,
            "spread_prob": 0.02,
            "liquidity_usd": 30_000.0,
        },
        use_llm=True,
        runtime_config_path=tmp_path / "offline_cfg.json",
        secrets_path=tmp_path / "offline_sec.json",
    )
    assert ev_res["model_source"] == "MARKET_BASELINE_NO_LLM"
    assert ev_res["rule_risk_tier"] == "HIGH"
    assert ev_res["action"] == "PASS"
    assert ev_res["kelly_weight_pct"] == 0.0
    assert audit_market_clause_with_llm({"disputed": True}, use_llm=False)["tier"] == "BLOCKED"
