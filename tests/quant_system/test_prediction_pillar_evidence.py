"""只读统计核验。全部使用合成回执与空权限替身，不尝试实际下单。"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from quant_system.prediction import clob_live_executor as live
from quant_system.prediction import prediction_ledger as pl
from tests.quant_system.prediction_evidence import official_evidence


def _row(i, *, won=True, model=None, market=.5, **updates):
    when = datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=i * 10)
    model = model if model is not None else ((.81 if won else .19) + i % 3 * .005)
    return {
        **official_evidence(i, when, won=won, price=max(.51, market+.001)),
        "calibrated_prob_side": model, "mid_market_prob_side": market,
        "model_brier": round((model - won) ** 2, 4), "market_brier": round((market - won) ** 2, 4),
        **updates,
    }


@pytest.fixture
def evidence(monkeypatch):
    monkeypatch.setattr(live, "_load_polymarket_private_key_secure", lambda **kw: ("", False, {}))
    monkeypatch.setattr(live, "get_secret", lambda *a, **kw: "")
    monkeypatch.setattr(live, "is_kill_switch_active", lambda: False)
    monkeypatch.setattr(live, "load_slow_lp_state", lambda path: {})

    def evaluate(rows, *, provider="polymarket", **flags):
        gate = live.evaluate_prediction_live_gate(
            ledger_state={"settled": rows, "realized_pnl_usd": 10., **flags},
            auto_status={}, cfg=live.UserRuntimeConfig(prediction_alpha_mode="route_a_multi_alpha"),
            provider=provider,
        )
        assert not gate["live_unlocked"]
        return [c["passed"] for c in gate["checks"][:2]]

    return evaluate

def _summary(rows, *, positions=None, **state):
    result = pl.summarize_ledger_by_pillar({"settled": rows, "positions": positions or [], **state})
    return {row["id"]: row for row in result["pillars"]}


def _surface(rows, **state):
    return _summary(rows, **state)["DERIBIT_SURFACE"]


@pytest.mark.parametrize("raw", ["DERIBIT_SURFACE", "LEGACY_5M", "TAIL_CARRY", "MANUAL", None])
@pytest.mark.parametrize("entry", ["MANUAL_EVENT_CARD", "MANUAL", "MANUAL_EVENT"])
def test_manual_identity_wins_over_analysis(raw, entry):
    row = _row(1, strategy_pillar=raw, entry_mode=entry, is_crypto_short=True, payoff_type="ABOVE")
    assert pl.infer_record_pillar(row) == "MANUAL_EVENT"
    state = {"positions": [dict(row)], "settled": [dict(row)]}
    pl.backfill_ledger_pillars(state)
    for saved in state["positions"] + state["settled"]:
        assert saved["strategy_pillar"] == "MANUAL_EVENT"
        if raw and raw != "MANUAL":
            assert saved["analysis_pillar"] == raw
    before = deepcopy(state)
    assert pl.backfill_ledger_pillars(state) == before


def test_manual_rows_stay_visible_without_mutating_live_snapshot():
    rows = [_row(i, entry_mode="MANUAL_EVENT_CARD") for i in range(20)]
    rows.append({"market_id": "unlabelled", "is_crypto_short": True})
    old = deepcopy(rows)
    result = _summary(rows, positions=[dict(rows[0])])
    assert rows == old
    manual = result["MANUAL_EVENT"]
    assert manual["settled_count"] == 20 and manual["open_count"] == 1
    assert manual["diagnostic_only"] and manual["gate_status"] != "PASS"
    assert result["DERIBIT_SURFACE"]["gate_status"] != "PASS"
    assert result["DERIBIT_SURFACE"]["verified_event_count"] == 0
    assert result["DERIBIT_SURFACE"]["realized_pnl_usd"] == 0


@pytest.mark.parametrize("n", [19, 20, 25])
def test_threshold_counts_only_independent_official_events(n):
    rows = [_row(i) for i in range(n)]
    rows += [_row(91 + i, entry_mode="MANUAL_EVENT_CARD") for i in range(20)]
    result = _surface(rows)
    assert result["verified_event_count"] == n
    assert (result["gate_status"] == "PASS") is (n >= 20)


@pytest.mark.parametrize("fields", [
    {"research_only": True}, {"entry_mode": "AUTO_PILOT"}, {"book_verified": False},
    {"book_source": "GAMMA_FALLBACK"}, {"resolution_verified": False}, {"resolution_method": "MANUAL"},
    {"settlement_type": "EARLY_EXIT"}, {"resolution_received_utc": "2099-01-01T00:00:00+00:00"},
    {"brier_available_utc": "2099-01-01T00:00:00+00:00"}, {"book_received_ts": 4000000000},
    {"market_brier": float("nan")}, {"model_brier": "invalid"}, {"pnl_usd": "invalid"},
    {"venue": "binance_prediction"}, {"execution_verified": False}, {"shares": 999.},
    {"fee_usd": 0.}, {"payout_usd": 999.}, {"pnl_usd": 999.}, {"event_id": None},
])
def test_invalid_evidence_does_not_raise_or_promote(fields):
    rows = [_row(i) for i in range(20)]
    rows[-1].update(fields)
    result = _surface(rows)
    assert result["gate_status"] != "PASS"
    assert result["verified_event_count"] == 19 and result["diagnostic_count"] == 1


def test_same_event_multiple_contracts_have_equal_total_weight():
    rows = [_row(i) for i in range(20)]
    for row in rows[1:]:
        row["event_id"] = rows[1]["event_id"]
    result = _surface(rows)
    assert result["gate_status"] != "PASS" and result["verified_event_count"] == 2
    expected = (rows[0]["model_brier"] + sum(r["model_brier"] for r in rows[1:]) / 19) / 2
    assert result["model_brier"] == round(expected, 4)


@pytest.mark.parametrize("field", ["market_id", "condition_id"])
def test_mismatched_contract_is_excluded(field):
    rows = [_row(i) for i in range(21)]
    rows[-1][field] = rows[-2][field]
    result = _surface(rows)
    assert result["gate_status"] != "PASS" and result["verified_event_count"] == 19


@pytest.mark.parametrize("kind", ["worse", "degraded", "negative", "repeated_loss"])
def test_absolute_score_cannot_replace_a_baseline_or_hide_a_loss(kind, evidence):
    rows = [_row(i) for i in range(100)]
    if kind == "worse":
        rows = [_row(i, market=.99) for i in range(100)]
    if kind == "degraded":
        rows[-25:] = [_row(i, market=.99) for i in range(75, 100)]
    if kind in ("negative", "repeated_loss"):
        rows = [_row(i, won=i % 2 == 0) for i in range(100)]
        assert sum(r["pnl_usd"] for r in rows) < 0
        if kind == "repeated_loss":
            rows.extend(dict(rows[0]) for _ in range(10))
            assert sum(r["pnl_usd"] for r in rows) > 0
        assert not evidence(rows)[1]
    assert _surface(rows)["gate_status"] != "PASS"


@pytest.mark.parametrize("flags", [
    {"venue": "binance_paper"}, {"execution_mode": "live"}, {"provider": "binance_prediction"},
    {"research_only": True}, {"offline": True},
])
def test_ledger_identity_is_checked_before_accepting_evidence(flags, evidence):
    rows = [_row(i) for i in range(100)]
    assert _surface(rows, **flags)["gate_status"] != "PASS"
    assert not any(evidence(rows, **flags))


def test_valid_events_and_manual_rows_do_not_cancel_each_other(evidence):
    rows = [_row(i) for i in range(100)]
    rows.append(_row(300, entry_mode="MANUAL_EVENT_CARD"))
    assert all(evidence(rows, venue="polymarket_paper", execution_mode="paper"))
    assert not all(evidence(rows, provider=""))
    assert not evidence(rows, realized_pnl_usd="10")[1]


def test_inferred_source_cannot_create_an_authorization(evidence):
    rows = [_row(i) for i in range(100)]
    for row in rows:
        del row["strategy_pillar"]
    pl.backfill_ledger_pillars({"settled": rows})
    assert all(r["strategy_pillar_inferred"] is True for r in rows)
    assert not any(evidence(rows))
    assert _surface(rows)["gate_status"] != "PASS"


def test_unconfirmed_arb_and_tail_stay_diagnostic_only():
    history = [{"pnl_usd": 9.} for _ in range(5)]
    tail = {"strategy_pillar": "TAIL_CARRY", "net_apy_pct": 99.}
    result = _summary([], positions=[tail], settled_arb_baskets=history)
    for key in ("COMBO_ARB", "TAIL_CARRY"):
        assert result[key]["gate_status"] not in ("READY", "PASS")
        assert result[key]["diagnostic_only"]
    assert result["COMBO_ARB"]["settled_count"] == len(history)
    assert result["TAIL_CARRY"]["open_count"] == 1


def _early_loss(i):
    row = _row(i, won=False, settlement_type="EARLY_EXIT", pending_brier_backfill=True,
               model_brier=None, market_brier=None, payout_usd=.25, pnl_usd=-9.75)
    row["settled_utc"] = (datetime.fromisoformat(row["end_date"]) - timedelta(minutes=1)).isoformat()
    for key in ("resolution_method", "resolution_verified", "resolution_received_utc", "expiry_outcome_won"):
        del row[key]
    return row


@pytest.mark.parametrize("case", ["one", "loss", "missing", "future", "amount", "bad_time", "unverified"])
def test_actual_strategy_cash_flow_is_a_separate_veto(case, evidence):
    rows = [_row(i) for i in range(100)]
    losses = [_early_loss(i) for i in range(100, 200 if case in {"loss", "unverified"} else 101)]
    if case == "unverified":
        losses.extend(_row(i, resolution_verified=False) for i in range(220, 240))
    if case == "missing":
        del losses[-1]["pnl_usd"]
    if case == "future":
        losses[-1]["settled_utc"] = "2099-01-01T00:00:00+00:00"
    if case == "amount":
        losses[-1]["pnl_usd"] = 20.
    if case == "bad_time":
        del losses[-1]["settled_utc"]
    rows.extend(losses)
    rows.extend(_row(i, entry_mode="MANUAL_EVENT_CARD") for i in range(200, 220))
    net = round(sum(r.get("pnl_usd", 0) for r in rows), 2)
    assert net > 0
    result = _surface(rows)
    assert result["verified_event_count"] == 100 and result["diagnostic_count"] == len(losses)
    assert (result["gate_status"] == "PASS") is (case == "one")
    assert evidence(rows, realized_pnl_usd=net) == [True, case == "one"]
    if case in {"one", "loss", "unverified"}:
        actual = round(sum(r["pnl_usd"] for r in rows[:-20]), 2)
        assert actual == result["realized_pnl_usd"]
        assert (actual > 0) is (case != "loss")
        assert result["verified_expiry_pnl_usd"] == round(sum(r["pnl_usd"] for r in rows[:100]), 2)
        assert result["conservative_gate_pnl_usd"] == round(sum(r["pnl_usd"] for r in rows[:200]
                                                                if r["entry_mode"] != "MANUAL_EVENT_CARD"), 2)
    else:
        assert result["realized_pnl_usd"] is None
        assert result["conservative_gate_pnl_usd"] is None


@pytest.mark.parametrize("kind", ["short", "tail", "arb", "manual"])
def test_unreadable_diagnostics_cannot_take_down_summary(kind):
    record = {"model_brier": "invalid", "market_brier": .33, "pnl_usd": "invalid", "net_apy_pct": "invalid"}
    if kind == "short":
        result = _summary([dict(record, strategy_pillar="LEGACY_5M")])["SHADOW_5M"]
    if kind == "tail":
        result = _summary([dict(record, strategy_pillar="TAIL_CARRY")])["TAIL_CARRY"]
    if kind == "arb":
        result = _summary([], settled_arb_baskets=[record])["COMBO_ARB"]
    if kind == "manual":
        result = _summary([dict(record, entry_mode="MANUAL_EVENT_CARD")])["MANUAL_EVENT"]
    assert result["realized_pnl_usd"] is None and result["gate_status"] not in {"PASS", "READY"}
