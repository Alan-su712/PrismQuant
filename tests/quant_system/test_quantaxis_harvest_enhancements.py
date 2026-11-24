"""Tests for the 3 lightweight capabilities harvested from QuantAxis into AI Quant V4.5:
1. Dirty-price / quote last-vs-mid conflict / reference-price jump hard gate
2. Institutional tail-risk & concentration metrics (Sortino, Calmar, MaxDD, VaR95, CVaR95, HHI)
3. Zero-dependency dashboard performance curves (Paper Equity vs SPY + CSEvo 3-policy race)
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import pytest

from quant_system.broker.base import Position, Quote
from quant_system.config import Settings
from quant_system.dashboard.server import HTML_PATH, build_status_payload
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


def test_risk_gate_rejects_nan_and_last_mid_conflict() -> None:
    now = _market_now()
    st = _base_state(now)
    cfg = _base_settings()

    q_nan = Quote(symbol="NVDA", bid=100.0, ask=100.1, last=math.nan, timestamp=now)
    r_nan = check_order(OrderIntent(symbol="NVDA", side="BUY", quote=q_nan, desired_notional=1000.0), st, cfg)
    assert isinstance(r_nan, Rejected)
    assert "有效买卖盘" in r_nan.reason

    # mid = 100.05, last = 112.0 -> 11.9% internal conflict > 5%
    q_conflict = Quote(symbol="NVDA", bid=100.0, ask=100.1, last=112.0, timestamp=now)
    r_conf = check_order(OrderIntent(symbol="NVDA", side="BUY", quote=q_conflict, desired_notional=1000.0), st, cfg)
    assert isinstance(r_conf, Rejected)
    assert "冲突" in r_conf.reason


def test_risk_gate_reference_jump_blocks_buy_but_never_blocks_sell() -> None:
    now = _market_now()
    cfg = _base_settings()

    # +35% sudden jump vs reference_price=100 -> BUY must be rejected
    q_jump = Quote(symbol="NVDA", bid=135.0, ask=135.1, last=135.05, timestamp=now)
    r_buy = check_order(
        OrderIntent(symbol="NVDA", side="BUY", quote=q_jump, desired_notional=1000.0, reference_price=100.0),
        _base_state(now),
        cfg,
    )
    assert isinstance(r_buy, Rejected)
    assert "跳变" in r_buy.reason

    # -35% crash vs reference_price=100 -> protective SELL must still be Approved
    q_crash = Quote(symbol="NVDA", bid=65.0, ask=65.1, last=65.05, timestamp=now)
    st_held = _base_state(now, positions={"NVDA": Position(symbol="NVDA", quantity=10.0, avg_price=100.0, market_value=650.0)})
    r_sell = check_order(
        OrderIntent(symbol="NVDA", side="SELL", quote=q_crash, desired_quantity=10.0, reference_price=100.0),
        st_held,
        cfg,
    )
    assert isinstance(r_sell, Approved)
    assert r_sell.side == "SELL"


def test_institutional_risk_metrics_and_evolution_report(tmp_path: Path) -> None:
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
    assert rm["sortino"] > 0.0
    assert rm["calmar"] > 0.0
    # Two equal 1/3 positions -> HHI = (1/3)^2 + (1/3)^2 = 2/9 ≈ 0.2222
    assert rm["concentration_hhi"] == pytest.approx(2.0 / 9.0, abs=0.002)
    assert rm["effective_positions_n"] == pytest.approx(4.5, abs=0.05)
    assert rm["cash_weight_pct"] == pytest.approx(33.3, abs=0.2)

    ledger_path = tmp_path / "ledger.json"
    ledger_path.write_text(
        json.dumps({"initial_capital": 10000.0, "cash": 3500.0, "positions": positions, "fills": [], "daily_equity": daily_eq}),
        encoding="utf-8",
    )
    rep = build_evolution_report(ledger_path=ledger_path, logs_dir=tmp_path / "logs", save_path=None)
    assert "risk_metrics" in rep
    assert rep["risk_metrics"]["sortino"] == rm["sortino"]
    txt = format_evolution_summary(rep)
    for tok in ("Sortino", "Calmar", "VaR95", "CVaR95", "HHI"):
        assert tok in txt


def test_csevo_nav_history_roundtrip_and_dashboard_curves(tmp_path: Path) -> None:
    csevo = CounterfactualShadowLedgerAllocator()
    targets = {
        "v3_anchor": {"NVDA": 0.5},
        "v4_wdro": {"NVDA": 0.7},
        "v45_sym_evo": {"NVDA": 1.1},
    }
    csevo.record_targets(targets)
    csevo.mark_returns({"NVDA": 0.02})
    csevo.mark_returns({"NVDA": -0.01})
    assert len(csevo.nav_history) == 2
    assert csevo.nav_history[-1]["step"] == 2

    payload = csevo.to_dict()
    restored = CounterfactualShadowLedgerAllocator.from_dict(payload)
    assert restored.nav_history == csevo.nav_history

    # Backwards-compatible load of legacy snapshot without nav_history
    legacy = dict(payload)
    legacy.pop("nav_history", None)
    restored_legacy = CounterfactualShadowLedgerAllocator.from_dict(legacy)
    assert restored_legacy.nav_history == []

    # Wire into dashboard build_status_payload()
    ledger_path = tmp_path / "paper_ledger.json"
    ledger_path.write_text(
        json.dumps({
            "initial_capital": 10000.0,
            "cash": 10000.0,
            "positions": {},
            "daily_equity": {
                "2026-11-23": {"start_equity": 10000.0, "last_equity": 10120.0},
                "2026-11-24": {"start_equity": 10120.0, "last_equity": 10250.0},
            },
        }),
        encoding="utf-8",
    )
    genome_path = tmp_path / "evolved_genome.json"
    genome_path.write_text(json.dumps({"csevo": payload}), encoding="utf-8")

    opt_dir = tmp_path / "options_snapshots"
    for day, spot in (("2026-11-23", 690.0), ("2026-11-24", 696.9)):
        d = opt_dir / day
        d.mkdir(parents=True)
        (d / "summary.json").write_text(json.dumps({"SPY": {"spot": spot}}), encoding="utf-8")

    state = build_status_payload(
        status_path=tmp_path / "status.json",
        paper_ledger_path=ledger_path,
        live_ledger_path=tmp_path / "live.json",
        validation_path=tmp_path / "val.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        logs_dir=tmp_path / "logs",
        options_snapshots_dir=opt_dir,
        genome_path=genome_path,
    )
    curves = state["curves"]
    assert curves["initial_capital"] == 10000.0
    assert len(curves["paper_equity"]) == 2
    assert curves["paper_equity"][0]["spy_equity"] == 10000.0
    assert curves["paper_equity"][1]["spy_return_pct"] == pytest.approx(1.0, abs=0.05)
    assert curves["csevo_race"]["n_steps"] == 2
    assert len(curves["csevo_race"]["nav_history"]) == 2
    assert "sortino" in curves["live_risk_metrics"]

    html = HTML_PATH.read_text(encoding="utf-8")
    for token in ("renderCurves", "equityCurveBox", "csevoRaceBox", "risk-strip"):
        assert token in html
