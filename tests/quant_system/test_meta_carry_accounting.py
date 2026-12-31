"""仅用四小时模拟仓和临时账本核对成交、资金费及归因。"""

from datetime import datetime, timedelta, timezone

import pytest

from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM, build_attribution_report
from quant_system.prism_core.alpha_x.paper_drift_audit import audit_alpha_x_paper_drift
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal

SYM = "BTCUSDT"
OPEN = datetime(2025, 1, 1, 7, 59, tzinfo=timezone.utc)
DUE = OPEN + timedelta(minutes=1)


def _book(root):
    fsm = ConvexityExecutionFSM(state_path=root / "paper.json", attribution_path=root / "report.json")
    fsm.bind_paper_scope("meta_carry_4h")
    return fsm


def _open(root, **kwargs):
    fsm = _book(root)
    sig = AlphaXSignal(SYM, "binance", "META_CARRY_4H", "LONG", 68, 2.5, 100, 99.98, 96, 110, 4, 2, "模拟")
    assert fsm.try_open_from_signal(sig, now=OPEN, target_notional_usd=999.8, **kwargs)["ok"]
    return fsm


def _tick(fsm, t, price, rate=0):
    return fsm.update_positions({SYM: price}, {SYM: 2}, funding_rates_pct={SYM: rate}, now=t)


@pytest.mark.parametrize("field,bad", [
    ("fundingTime", -1), ("fundingTime", 2_100), ("fundingRate", None), ("fundingRate", "nan"),
    ("symbol", "OTHER"), ("markPrice", "0"), ("markPrice", "inf"), ("rateType", "OTHER"),
    ("fundingTime", True), ("multiple", True), ("markPrice", True),
])
def test_funding_source_requires_one_matching_published_record(field, bad):
    from types import SimpleNamespace
    from quant_system.venues.perps.binance_perp import BinanceFuturesClient
    start = int(DUE.timestamp() * 1000)
    row = dict(symbol=SYM, markPrice="100", fundingTime=start+2, fundingRate="0")
    def request(path, params):
        assert path == "/fapi/v1/fundingRate" and params["symbol"] == SYM
        assert params["startTime"] == start and params["endTime"] == start+2000
        return [row] * (2 if row.get("multiple") else 1)

    stub = SimpleNamespace(_public_request=request)
    assert BinanceFuturesClient.funding_settlement(stub, SYM, start, start+2000) == (0., 100.)
    row[field] = start+bad if type(bad) is int else bad
    assert BinanceFuturesClient.funding_settlement(stub, SYM, start, start+2000) is None


def test_funding_uses_settlement_price_and_quantity_held_at_boundary(tmp_path):
    fsm = _open(tmp_path)
    due = int(DUE.timestamp()*1000)
    calls = []

    def official(sym, start, end):
        calls.append((sym, start, end))
        return (.1, 101.) if end > due else None

    for seconds, px in [(0, 109.5), (30, 108.9), (45, 108.8)]:
        fsm.update_positions({SYM: px}, {SYM: 2}, funding_rates_pct={SYM: -.4},
                             funding_settlement=official, now=DUE+timedelta(seconds=seconds))
    assert calls == [(SYM, due, due), (SYM, due, due+30_000)]
    assert fsm.state["funding_net_usd"] == -1.01
    assert fsm.state["positions"][SYM]["quantity"] < 10
    assert not fsm.state["positions"][SYM].get("pending_funding")


def test_network_failure_does_not_delay_stop_or_mark_funding_complete(tmp_path):
    fsm = _open(tmp_path)

    def missing(*args):
        raise TimeoutError

    fsm.update_positions({SYM: 93.}, funding_rates_pct={SYM: .1}, funding_settlement=missing, now=DUE)
    assert not fsm.state["positions"]
    assert fsm.state["closed_trades"][0]["funding_net_usd"] is None
    assert not fsm.state["closed_trades"][0]["funding_complete"]


def test_confirmed_mark_curve_and_fee_adjustment(tmp_path):
    fsm = _open(tmp_path, mark_price=99.97)
    s = fsm.state
    assert s["equity_usd"] == 9999.7
    assert s["equity_curve"][-1]["equity"] == s["equity_usd"]
    for _ in range(2):
        assert fsm.reconcile_position_to_guard(SYM, effective_leverage=2, guard_quantity=8)["ok"]
        assert s["fees_paid_usd"] == .16 and s["wallet_balance_usd"] == 9999.84
        assert s["equity_usd"] == s["equity_curve"][-1]["equity"] == 9999.76
    _tick(fsm, OPEN, 99.97)
    assert s["equity_usd"] == 9999.76 and len(s["equity_curve"]) == 1


def test_one_trade_matches_fee_audit_and_cash(tmp_path):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 109, .01)
    assert not _tick(fsm, DUE, 109, .01)
    fsm = _book(tmp_path)
    s = fsm.state
    assert s["wallet_balance_usd"] == 10035.553 and s["available_balance_usd"] == 9735.613
    _tick(fsm, DUE + timedelta(minutes=1), 104, .01)
    tr, = s["closed_trades"]
    assert tr["realized_slippage_bps"] == 102.4021
    assert tr["fee_usd"] == s["fees_paid_usd"] == .73
    assert s["equity_usd"] == s["wallet_balance_usd"] == s["available_balance_usd"] == 10059.361
    assert tr["pnl_usd"] == s["realized_pnl_usd"] == 59.361
    assert tr["funding_net_usd"] == s["funding_net_usd"] == -.109
    audit = audit_alpha_x_paper_drift(s, now=DUE + timedelta(minutes=1), persist=False)
    assert audit["actual_fee_usd"] == audit["expected_fee_usd"] == .73
    assert audit["est_turnover_usd"] == 2059.8


def test_net_loss_includes_funding_exactly_once(tmp_path):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 100.1, .1)
    fsm._close_full(SYM, exit_price=100.1, reason="META_CARRY_ZERO_TARGET", liquidated=False, ts=DUE.isoformat())
    fsm.save()
    s = fsm.state
    rpt = build_attribution_report(s)
    assert s["wallet_balance_usd"] == s["equity_curve"][-1]["equity"] == 9999.4985
    assert rpt["by_regime"]["META_CARRY_4H"]["pnl_usd"] == -.5015
    assert rpt["win_rate_pct"] == 0


@pytest.mark.parametrize("invalid", [None, False, float("nan"), float("inf")])
def test_missing_funding_keeps_original_notional(tmp_path, invalid):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 109, invalid)
    fsm = _book(tmp_path)
    _tick(fsm, DUE + timedelta(seconds=1), 108, .01)
    assert fsm.state["funding_net_usd"] == -.109
    _tick(fsm, DUE + timedelta(seconds=2), 108, .01)
    assert fsm.state["funding_net_usd"] == -.109


def test_zero_rate_settles_but_unknown_at_close_does_not_count(tmp_path):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 100, 0)
    _tick(fsm, DUE, 100, .1)
    assert fsm.state["funding_net_usd"] == 0
    _tick(fsm, DUE + timedelta(hours=8), 95, None)
    tr, = fsm.state["closed_trades"]
    assert tr["funding_complete"] is False and not tr.get("paper_scope")


def test_old_tick_cannot_use_future_stop_but_same_time_can(tmp_path):
    fsm = _open(tmp_path)
    later = DUE + timedelta(minutes=10)
    _tick(fsm, later, 109, .01)
    fsm = _book(tmp_path)
    assert not _tick(fsm, DUE, 100, .01)
    assert fsm.state["updated_utc"] == later.isoformat()
    assert _tick(fsm, later, 100)[0]["reason"] == "TRAILING_STOP_PROFIT"
    assert len(fsm.state["closed_trades"]) == 1


def test_liquidation_cap_and_zero_equity(tmp_path):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 40)
    tr, = fsm.state["closed_trades"]
    assert tr["pnl_usd"] == -500.1
    assert fsm.state["wallet_balance_usd"] == 9499.9
    assert build_attribution_report({"equity_usd": 0, "initial_capital_usd": 10000})["total_return_pct"] == -100


def test_legacy_partial_not_reported_as_verified(tmp_path):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 109)
    pos = fsm.state["positions"][SYM]
    pos.pop("partial_exit_notional_usd", None)
    pos.pop("funding_net_usd", None)
    _tick(fsm, DUE, 104)
    tr, = fsm.state["closed_trades"]
    assert not tr.get("funding_complete") and not tr.get("paper_scope")
    assert not audit_alpha_x_paper_drift(fsm.state, now=DUE, persist=False)["fee_verified"]


def test_repeated_rounding_at_half_tick(tmp_path):
    fsm = _book(tmp_path)
    sig = AlphaXSignal(SYM, "binance", "META_CARRY_4H", "LONG", 68, 2.5, 100, 99.225, 96, 110, 4, 2, "模拟")
    assert fsm.try_open_from_signal(sig, now=OPEN, target_notional_usd=992.25)["ok"]
    s = fsm.state
    first = s["wallet_balance_usd"]
    for _ in range(2):
        assert fsm.reconcile_position_to_guard(SYM, effective_leverage=2, guard_quantity=10)["ok"]
    assert first == s["wallet_balance_usd"] == round(10000 - s["fees_paid_usd"], 4)
    assert s["realized_pnl_usd"] == -s["fees_paid_usd"]


def test_missing_slot_never_charged_at_later_rate(tmp_path):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 100, None)
    _tick(fsm, DUE + timedelta(hours=8), 100, .01)
    assert fsm.state["funding_net_usd"] == -.1
    _tick(fsm, DUE + timedelta(hours=8), 110, .01)
    s = fsm.state
    assert not s["closed_trades"][0].get("paper_scope")
    report = build_attribution_report(s)
    assert report["closed_trades_count"] == 1
    assert report["unverified_trades_count"] == 1 and not report["by_regime"]


def test_legacy_no_execution_time_uses_first_tick(tmp_path):
    fsm = _open(tmp_path)
    fsm.state.pop("last_position_update_utc", None)
    fsm.state["updated_utc"] = (OPEN + timedelta(days=1)).isoformat()
    assert fsm.reconcile_position_to_guard(SYM, effective_leverage=2, guard_quantity=8)["ok"]
    _tick(fsm, DUE, 99, .01)
    assert fsm.state["positions"][SYM]["mark_price"] == 99


@pytest.mark.parametrize("mark", [None, 0, True, float("nan"), float("inf")])
def test_missing_mark_does_not_drive_exit_or_funding(tmp_path, mark):
    fsm = _open(tmp_path, mark_price=95)
    marks = {} if mark is None else {SYM: mark}
    assert not fsm.update_positions(marks, funding_rates_pct={SYM: .1}, now=DUE)
    assert fsm.state["funding_net_usd"] == 0
    assert _tick(fsm, DUE, 95, .1)[-1]["reason"] == "SERVER_STOP_MARKET"


def test_same_tick_stop_only_for_confirmed_fill(tmp_path):
    fsm = _open(tmp_path, mark_price=95)
    other = AlphaXSignal("ETHUSDT", "binance", "META_CARRY_4H", "LONG", 68, 2.5, 100, 99.98, 96, 110, 4, 2, "模拟")
    assert fsm.try_open_from_signal(other, now=OPEN, target_notional_usd=999.8, mark_price=95)["ok"]
    events = _tick(fsm, OPEN, 95)
    assert [event["symbol"] for event in events] == [SYM]
    assert list(fsm.state["positions"]) == ["ETHUSDT"]


def _audit(state, now=DUE, **replay):
    return audit_alpha_x_paper_drift(state, now=now, lookback_days=1, persist=False, backtest_replay=replay)


def _summary(root, state):
    import json
    from quant_system.research_os.dual_paper_drift import _audit_crypto_domain
    path = root / "crypto/binance/alpha_x_state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding="utf-8")
    return _audit_crypto_domain(eff_runtime=root, eff_venue="binance", lookback_days=7,
                                user_cfg={"crypto_strategy_mode": "meta_carry_4h"}, ref_now=DUE)


def test_summary_does_not_certify_unknown_funding(tmp_path):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96., None)
    state = fsm.state
    state["started_utc"] = (OPEN - timedelta(days=300)).isoformat()
    row = _summary(tmp_path, state)
    assert row["status"] == "WATCH" and not row["live_gate_passed"]
    assert row["fee_verified"] and row["actual_funding_usd"] is None
    assert row["paper_days"] <= 1


def test_summary_never_counts_future_closures_as_maker_or_paper_days(tmp_path):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96.)
    state = fsm.state
    row = _summary(tmp_path, state)
    assert row["maker_entry_ratio"] == 1.0 and row["status"] == "ALIGNED"
    state["closed_trades"].append(dict(state["closed_trades"][0], entry_fee_mode="TAKER",
                                       closed_utc=(DUE + timedelta(days=2)).isoformat()))
    after = _summary(tmp_path, state)
    assert after["maker_entry_ratio"] == 1.0
    assert after["paper_days"] == row["paper_days"]
    state["closed_trades"][0].pop("entry_fee_mode")
    assert _summary(tmp_path, state)["maker_entry_ratio"] is None


def test_console_preserves_missing_cost_and_venue(tmp_path, monkeypatch):
    from tests.quant_system.test_cli_console_upgrade import _make_console
    from quant_system.prism_core.alpha_x import paper_drift_audit as audit
    console, lines = _make_console(tmp_path)
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96., None)
    rep = _audit(fsm.state)
    monkeypatch.setattr(audit, "load_alpha_x_paper_drift", lambda: dict(rep, venue="other", audit_status="ALIGNED"))
    monkeypatch.setattr(audit, "audit_alpha_x_paper_drift", lambda **kw: rep)
    assert console.execute_line("perp drift") == 0
    printed = "".join(lines)
    assert "ALIGNED" not in printed
    assert "—" in printed and ("INSUFFICIENT" in printed or "证据不足" in printed)


@pytest.mark.parametrize("now,total", [(OPEN, 0), (DUE + timedelta(days=8), 1)])
def test_audit_window_excludes_future_and_expired_funding(tmp_path, now, total):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96, .1)
    assert fsm.state["funding_net_usd"] == -.96
    audit = _audit(fsm.state, now)
    assert audit["window_closed_trades"] == 0 and audit["total_closed_trades"] == total
    assert audit["actual_funding_usd"] == audit["actual_fee_usd"] == 0
    assert not audit["telemetry_complete"] and audit["audit_status"] == "INSUFFICIENT_TELEMETRY"


@pytest.mark.parametrize("now", [DUE, DUE + timedelta(days=1)])
def test_audit_window_counts_only_fees_of_closed_trades_at_boundaries(tmp_path, now):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96, .1)
    state = fsm.state
    tr, = state["closed_trades"]
    tr["closed_utc"] = "2025-01-01T16:00:00+08:00"
    state["closed_trades"].append(dict(tr, trade_id="b"*32, symbol="ETHUSDT", funding_net_usd=.26))
    state["funding_net_usd"] = -5
    audit = _audit(state, now, expected_funding_usd=-.7)
    assert audit["window_closed_trades"] == 2 and audit["actual_fee_usd"] == 1.36
    assert audit["actual_funding_usd"] == -.7 and audit["funding_drift_pct"] == 0
    assert audit["funding_verified"] and audit["telemetry_complete"] and audit["audit_status"] == "ALIGNED"


@pytest.mark.parametrize("when", [None, "错", "2025-01-01T08:00:00", (OPEN - timedelta(seconds=1)).isoformat()])
def test_audit_window_requires_valid_close_time(tmp_path, when):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96)
    fsm.state["closed_trades"][0].update(opened_utc=OPEN.isoformat(), closed_utc=when)
    audit = _audit(fsm.state)
    assert audit["window_closed_trades"] == 0 and not audit["telemetry_complete"]


def test_audit_per_trade_missing_funding_does_not_mean_zero(tmp_path):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96, None)
    audit = _audit(fsm.state)
    assert audit["window_closed_trades"] == 1 and audit["fee_verified"]
    assert audit["actual_funding_usd"] is None and audit["funding_drift_pct"] is None
    assert not audit["telemetry_complete"] and audit["audit_status"] == "INSUFFICIENT_TELEMETRY"


@pytest.mark.parametrize("flag,value", [(False, 0), (None, 0), (True, None), (True, False),
                                        (True, float("nan")), (True, float("inf"))])
def test_audit_per_trade_replay_cannot_replace_missing_funding(tmp_path, flag, value):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96)
    tr, = fsm.state["closed_trades"]
    assert _audit(fsm.state)["audit_status"] == "ALIGNED"
    other = dict(tr, trade_id="b"*32, symbol="ETHUSDT", funding_complete=flag, funding_net_usd=value)
    fsm.state["closed_trades"].append(other)
    audit = _audit(fsm.state, expected_funding_usd=0)
    assert audit["window_closed_trades"] == 2 and audit["actual_funding_usd"] is None
    assert not audit["funding_verified"] and audit["funding_drift_pct"] is None
    assert not audit["telemetry_complete"] and audit["audit_status"] == "INSUFFICIENT_TELEMETRY"


@pytest.mark.parametrize("key", ["fee_usd", "entry_fee_mode", "realized_slippage_bps"])
def test_audit_per_trade_missing_evidence_cannot_be_replaced_by_another_trade(tmp_path, key):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96)
    tr, = fsm.state["closed_trades"]
    other = dict(tr, trade_id="b"*32, symbol="ETHUSDT")
    other.pop(key)
    fsm.state["closed_trades"].append(other)
    audit = _audit(fsm.state)
    assert not audit["telemetry_complete"] and audit["audit_status"] == "INSUFFICIENT_TELEMETRY"


def test_audit_per_trade_requires_exit_evidence(tmp_path):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96)
    tr, = fsm.state["closed_trades"]
    tr.pop("exit_notional_usd")
    assert _audit(fsm.state)["fee_verified"]
    tr.pop("exit_price")
    audit = _audit(fsm.state)
    assert not audit["fee_verified"] and not audit["telemetry_complete"]


@pytest.mark.parametrize("expected", [False, float("nan"), float("inf")])
def test_audit_per_trade_invalid_replay_funding_cannot_validate_ledger(tmp_path, expected):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96, .1)
    audit = _audit(fsm.state, expected_funding_usd=expected)
    assert audit["actual_funding_usd"] == -.96 and audit["expected_funding_usd"] is None
    assert not audit["funding_verified"] and not audit["telemetry_complete"]


def test_audit_per_trade_offsetting_funding_still_needs_comparison(tmp_path):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96, .1)
    tr, = fsm.state["closed_trades"]
    fsm.state["closed_trades"].append(dict(tr, trade_id="b"*32, symbol="ETHUSDT", funding_net_usd=.96))
    audit = _audit(fsm.state)
    assert audit["actual_funding_usd"] == 0 and not audit["telemetry_complete"]
    assert _audit(fsm.state, expected_funding_usd=0)["telemetry_complete"]


def test_audit_window_replay_alone_cannot_invent_transactions(tmp_path):
    fsm = _open(tmp_path)
    _tick(fsm, DUE, 96, .1)
    audit = _audit(fsm.state, OPEN, actual_slippage_bps=95, expected_fee_usd=5, expected_funding_usd=-.96)
    assert not audit["drift_detected"] and not audit["telemetry_complete"]
    assert not audit["slippage_verified"] and not audit["funding_verified"] and not audit["fee_verified"]
