"""Clean-room tests for V4.5 hardened quote/dirty-price risk gate, institutional tail-risk
metrics, CSEvo post-cost nav_history synchronization, and zero-dependency dashboard curves.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

from quant_system.broker.base import Position, Quote
from quant_system.config import Settings
from quant_system.dashboard.server import HTML_PATH, _sanitize_json_value, build_status_payload
from quant_system.engine.evolution_report import (
    build_evolution_report,
    compute_portfolio_risk_metrics,
    format_evolution_summary,
)
from quant_system.experimental.csevo_meta_ledger import CounterfactualShadowLedgerAllocator
from quant_system.risk.gate import Approved, OrderIntent, Rejected, RiskState, check_order


def _market_now() -> datetime:
    # Regular US equity session: 2026-11-24 10:30 ET = 15:30 UTC
    return datetime(2026, 11, 24, 15, 30, 0, tzinfo=timezone.utc)


def _base_state(now: datetime, positions: dict[str, Position] | None = None) -> RiskState:
    return RiskState(
        now=now,
        kill_switch_active=False,
        cash=10_000.0,
        positions=positions or {},
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"NVDA": "green"},
    )


def _base_settings() -> Settings:
    return Settings(
        capital_usd=10_000.0,
        max_order_notional_usd=5_000.0,
        max_positions=3,
        max_position_pct=0.50,
        max_spread_bps=30.0,
        max_quote_last_mid_conflict_pct=5.0,
        max_price_jump_pct=20.0,
    )


def test_risk_gate_blocks_dirty_buy_but_never_blocks_protective_sell_on_stale_last() -> None:
    now = _market_now()
    st = _base_state(now)
    cfg = _base_settings()

    # BUY with NaN last -> Rejected
    q_nan_last = Quote(symbol="NVDA", bid=100.0, ask=100.1, last=math.nan, timestamp=now)
    r_nan = check_order(OrderIntent(symbol="NVDA", side="BUY", quote=q_nan_last, desired_notional=1000.0), st, cfg)
    assert isinstance(r_nan, Rejected)

    # BUY with last vs mid conflict (11.9% > 5%) -> Rejected
    q_conflict = Quote(symbol="NVDA", bid=100.0, ask=100.1, last=112.0, timestamp=now)
    r_conf = check_order(OrderIntent(symbol="NVDA", side="BUY", quote=q_conflict, desired_notional=1000.0), st, cfg)
    assert isinstance(r_conf, Rejected)
    assert "冲突" in r_conf.reason

    # BUY with +35% jump vs reference_price -> Rejected
    q_jump = Quote(symbol="NVDA", bid=135.0, ask=135.1, last=135.05, timestamp=now)
    r_buy = check_order(
        OrderIntent(symbol="NVDA", side="BUY", quote=q_jump, desired_notional=1000.0, reference_price=100.0),
        st,
        cfg,
    )
    assert isinstance(r_buy, Rejected)
    assert "跳变" in r_buy.reason

    # Protective SELL during overnight crash: NBBO repriced to 82.0/82.1 while stale last=100.0 (21.9% conflict) -> MUST APPROVE
    st_held = _base_state(
        now,
        positions={"NVDA": Position(symbol="NVDA", quantity=10.0, avg_price=100.0, market_value=820.0)},
    )
    q_gap_down_stale_last = Quote(symbol="NVDA", bid=82.0, ask=82.1, last=100.0, timestamp=now)
    r_sell_stale = check_order(
        OrderIntent(symbol="NVDA", side="SELL", quote=q_gap_down_stale_last, desired_quantity=10.0, reference_price=100.0),
        st_held,
        cfg,
    )
    assert isinstance(r_sell_stale, Approved)
    assert r_sell_stale.side == "SELL"

    # Protective SELL when quote.last is NaN but live bid/ask are valid -> MUST APPROVE
    q_sell_nan_last = Quote(symbol="NVDA", bid=82.0, ask=82.1, last=math.nan, timestamp=now)
    r_sell_nan = check_order(
        OrderIntent(symbol="NVDA", side="SELL", quote=q_sell_nan_last, desired_quantity=10.0, reference_price=100.0),
        st_held,
        cfg,
    )
    assert isinstance(r_sell_nan, Approved)

    # SELL with NaN bid -> still Rejected (cannot price limit sell safely)
    q_sell_nan_bid = Quote(symbol="NVDA", bid=math.nan, ask=82.1, last=82.0, timestamp=now)
    r_sell_bad = check_order(
        OrderIntent(symbol="NVDA", side="SELL", quote=q_sell_nan_bid, desired_quantity=10.0),
        st_held,
        cfg,
    )
    assert isinstance(r_sell_bad, Rejected)


def test_risk_metrics_hhi_calmar_sortino_and_nan_safety(tmp_path: Path) -> None:
    # 1. HHI and effective_positions_n must stay strictly in [1/N, 1] and [1, N] regardless of cash or 1.35x leverage
    rm_tiny = compute_portfolio_risk_metrics(
        {"2026-11-24": {"start_equity": 10000.0, "last_equity": 10000.0}},
        positions={"NVDA": {"quantity": 1.0, "avg_price": 100.0, "market_value": 100.0}},
        cash=9900.0,
    )
    assert rm_tiny["concentration_hhi"] == pytest.approx(1.0, abs=1e-4)
    assert rm_tiny["effective_positions_n"] == pytest.approx(1.0, abs=1e-2)
    assert rm_tiny["cash_weight_pct"] == pytest.approx(99.0, abs=0.1)

    rm_lev = compute_portfolio_risk_metrics(
        {"2026-11-24": {"start_equity": 10000.0, "last_equity": 10000.0}},
        positions={"NVDA": {"quantity": 135.0, "avg_price": 100.0, "market_value": 13500.0}},
        cash=-3500.0,
    )
    assert rm_lev["concentration_hhi"] == pytest.approx(1.0, abs=1e-4)
    assert rm_lev["effective_positions_n"] == pytest.approx(1.0, abs=1e-2)
    assert rm_lev["cash_weight_pct"] == pytest.approx(-35.0, abs=0.1)

    # 2. Extreme 2-day scale jump (100 -> 2000) must NEVER raise OverflowError
    rm_jump = compute_portfolio_risk_metrics({
        "2026-11-23": {"start_equity": 100.0, "last_equity": 100.0},
        "2026-11-24": {"start_equity": 100.0, "last_equity": 2000.0},
    })
    assert math.isfinite(rm_jump["calmar"])
    assert rm_jump["calmar"] == 0.0  # < 5 days -> no spurious blowup

    # 3. Normal 3-day dip + bounce must NOT explode Calmar to 46,657
    rm_3d = compute_portfolio_risk_metrics({
        "2026-11-20": {"start_equity": 10000.0, "last_equity": 10000.0},
        "2026-11-23": {"start_equity": 10000.0, "last_equity": 9900.0},
        "2026-11-24": {"start_equity": 9900.0, "last_equity": 10500.0},
    })
    assert rm_3d["calmar"] == 0.0
    assert rm_3d["sortino"] == 0.0

    # 4. Single-day -0.01% dip must NOT report Sortino = -15.875
    rm_1d = compute_portfolio_risk_metrics({
        "2026-11-24": {"start_equity": 10000.0, "last_equity": 9999.0},
    })
    assert rm_1d["sortino"] == 0.0

    # 5. NaN in closed_trades must never leak NaN or corrupt max_drawdown to -100%
    rm_nan = compute_portfolio_risk_metrics({}, closed_trades=[{"return_pct": float("nan")}])
    assert rm_nan["max_drawdown_pct"] == 0.0
    json.dumps(_sanitize_json_value(rm_nan), allow_nan=False)

    # 6. Realistic 6-day series with two equal positions -> HHI = 0.50, N_eff = 2.0, finite bounded ratios
    daily_eq = {
        "2026-11-16": {"start_equity": 10000.0, "last_equity": 10000.0},
        "2026-11-17": {"start_equity": 10000.0, "last_equity": 10200.0},
        "2026-11-18": {"start_equity": 10200.0, "last_equity": 9900.0},
        "2026-11-19": {"start_equity": 9900.0, "last_equity": 10350.0},
        "2026-11-20": {"start_equity": 10350.0, "last_equity": 10150.0},
        "2026-11-23": {"start_equity": 10150.0, "last_equity": 10500.0},
    }
    positions = {
        "NVDA": {"quantity": 25.0, "avg_price": 120.0, "market_value": 3500.0},
        "MSFT": {"quantity": 7.0, "avg_price": 450.0, "market_value": 3500.0},
    }
    rm = compute_portfolio_risk_metrics(daily_eq, positions=positions, cash=3500.0, initial_capital=10000.0)
    assert rm["return_source"] == "daily_equity"
    assert rm["sample_days"] == 6
    assert rm["max_drawdown_pct"] == pytest.approx((9900.0 / 10200.0 - 1.0) * 100.0, abs=0.05)
    assert rm["var_95_pct"] < 0.0
    assert rm["cvar_95_pct"] <= rm["var_95_pct"]
    assert 0.0 < rm["sortino"] < 99.99
    # Non-annualized 5% / 2.94% DD ≈ 1.70 (not 363.6!)
    assert 1.0 < rm["calmar"] < 5.0
    assert rm["concentration_hhi"] == pytest.approx(0.5, abs=0.002)
    assert rm["effective_positions_n"] == pytest.approx(2.0, abs=0.02)
    assert rm["cash_weight_pct"] == pytest.approx(33.3, abs=0.2)

    ledger_path = tmp_path / "ledger.json"
    ledger_path.write_text(
        json.dumps({"initial_capital": 10000.0, "cash": 3500.0, "positions": positions, "fills": [], "daily_equity": daily_eq}),
        encoding="utf-8",
    )
    rep = build_evolution_report(ledger_path=ledger_path, logs_dir=tmp_path / "logs", save_path=None)
    assert rep["risk_metrics"]["concentration_hhi"] == rm["concentration_hhi"]
    txt = format_evolution_summary(rep)
    for tok in ("Sortino", "Calmar", "VaR95", "CVaR95", "HHI"):
        assert tok in txt


def test_csevo_post_cost_history_sync_corrupted_load_and_parquet_spy_curves(tmp_path: Path) -> None:
    csevo = CounterfactualShadowLedgerAllocator()
    targets = {
        "v3_anchor": {"NVDA": 0.5},
        "v4_wdro": {"NVDA": 0.7},
        "v45_sym_evo": {"NVDA": 1.1},
    }
    # step_shadow_ledgers marks returns then deducts 10bps turnover cost -> nav_history[-1] must match post-cost self.nav!
    csevo.step_shadow_ledgers({}, targets)
    assert len(csevo.nav_history) == 1
    for p in csevo.policies:
        assert csevo.nav_history[-1][p] == pytest.approx(csevo.nav[p], abs=1e-6)

    csevo.step_shadow_ledgers({"NVDA": 0.02}, targets)
    assert len(csevo.nav_history) == 2
    for p in csevo.policies:
        assert csevo.nav_history[-1][p] == pytest.approx(csevo.nav[p], abs=1e-6)

    payload = csevo.to_dict()
    restored = CounterfactualShadowLedgerAllocator.from_dict(payload)
    assert restored.nav_history == csevo.nav_history

    # Corrupted / legacy nav_history entries (None step, NaN nav, string value) must not crash from_dict
    corrupted = dict(payload)
    corrupted["nav_history"] = [
        {"step": None, "v3_anchor": 1.01, "v4_wdro": float("nan"), "v45_sym_evo": "bad"},
        "not_a_dict",
    ]
    restored_corrupt = CounterfactualShadowLedgerAllocator.from_dict(corrupted)
    assert len(restored_corrupt.nav_history) == 1
    assert restored_corrupt.nav_history[0]["v3_anchor"] == pytest.approx(1.01, abs=1e-6)
    assert "v4_wdro" not in restored_corrupt.nav_history[0]

    # Build real SPY.parquet option snapshots matching schwab_chain.py production format
    opt_dir = tmp_path / "options_snapshots"
    for day, spot in (("2026-11-23", 690.0), ("2026-11-24", 696.9)):
        d = opt_dir / day
        d.mkdir(parents=True)
        df = pd.DataFrame([
            {
                "symbol": "SPY",
                "underlying_price": spot,
                "put_call": "CALL",
                "dte": 30,
                "strike": spot,
                "bid": 10.0,
                "ask": 10.2,
                "iv": 0.20,
                "delta": 0.50,
            }
        ])
        df.to_parquet(d / "SPY.parquet", index=False)

    ledger_path = tmp_path / "paper_ledger.json"
    ledger_path.write_text(
        json.dumps({
            "initial_capital": 10000.0,
            "cash": 0.0,
            "positions": {"NVDA": {"quantity": 100.0, "avg_price": 100.0, "market_value": 10250.0}},
            "daily_equity": {
                "2026-11-23": {"start_equity": 10000.0, "last_equity": 10120.0},
                "2026-11-24": {"start_equity": 10120.0, "last_equity": None},
            },
        }),
        encoding="utf-8",
    )
    status_path = tmp_path / "status.json"
    status_path.write_text(
        json.dumps({"equity": 10250.0, "cash": 0.0, "updated_et": "2026-11-24 14:00:00 ET"}),
        encoding="utf-8",
    )
    genome_path = tmp_path / "evolved_genome.json"
    # Include a null nav field to confirm server.py never throws TypeError -> HTTP 500
    safe_payload = dict(payload)
    safe_payload["nav"] = {"v3_anchor": payload["nav"]["v3_anchor"], "v4_wdro": None, "v45_sym_evo": payload["nav"]["v45_sym_evo"]}
    genome_path.write_text(json.dumps({"csevo": safe_payload}), encoding="utf-8")

    state = build_status_payload(
        status_path=status_path,
        paper_ledger_path=ledger_path,
        live_ledger_path=tmp_path / "live.json",
        validation_path=tmp_path / "val.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        logs_dir=tmp_path / "logs",
        options_snapshots_dir=opt_dir,
        genome_path=genome_path,
    )
    # Must serialize with strict RFC-8259 allow_nan=False
    json.dumps(_sanitize_json_value(state), allow_nan=False)

    curves = state["curves"]
    assert curves["paper_equity"][0]["spy_equity"] == 10000.0
    assert curves["paper_equity"][1]["spy_return_pct"] == pytest.approx(1.0, abs=0.05)
    assert curves["paper_equity"][1]["equity"] == 10250.0
    assert curves["live_risk_metrics"]["cash_weight_pct"] == 0.0
    assert curves["csevo_race"]["nav"]["v4_wdro"] == 1.0  # null safely defaulted

    from quant_system.dashboard import read_dashboard_bundle_text

    bundle = read_dashboard_bundle_text()
    for token in ("renderCurves", "equityCurveBox", "csevoRaceBox", "risk-strip", "cash_weight_pct ?? 100"):
        assert token in bundle
