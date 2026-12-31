"""离线合成对照，核对结算时点、事件独立性和盲段隔离。"""

import json
from datetime import datetime, timedelta, timezone

import pytest

from tests.quant_system.prediction_evidence import official_evidence
from quant_system.prediction import calibration_engine as cal
from quant_system.prediction import clob_live_executor as live


BASE = datetime(2024, 1, 1, tzinfo=timezone.utc)


def _row(i=0, **overrides):
    p = overrides.pop("calibrated_prob_side", 0.65 + (i % 3) * 0.01)
    return {
        **official_evidence(i, BASE + timedelta(days=i), pillar=overrides.get("strategy_pillar", "DERIBIT_SURFACE")),
        "calibrated_prob_side": p,
        "mid_market_prob_side": 0.50,
        "model_brier": round((1 - p) ** 2, 4),
        "market_brier": 0.25,
        **overrides,
    }


def _early():
    return _row(
        settlement_type="EARLY_EXIT",
        settled_utc="2024-01-01T00:01:00Z",
        end_date="2024-01-01T00:05:00Z",
        resolution_received_utc="2024-01-01T00:05:00Z",
        brier_backfilled_utc="2024-01-01T00:06:00Z",
        brier_available_utc="2024-01-01T00:01:00Z",
    )


def test_early_exit_requires_all_time_constraints_and_sorts_by_last_one():
    early = _early()
    ordinary = _row(settled_utc="2024-01-01T00:05:30Z")
    ledger = {"settled": [early, ordinary]}
    assert cal._extract_causal_pillar_rows(ledger, as_of_utc="2024-01-01T00:05:59Z")[0] == [ordinary]
    assert cal._extract_causal_pillar_rows(ledger, as_of_utc="2024-01-01T01:06:00+01:00")[0] == [ordinary, early]
    early["brier_backfilled_utc"] = "2024-01-01T00:05:00Z"
    assert cal._row_brier_available_dt(early) == BASE + timedelta(minutes=5, seconds=12)
    early["brier_available_utc"] = "2024-01-01T00:07:00Z"
    assert cal._row_brier_available_dt(early) == BASE + timedelta(minutes=7)


@pytest.mark.parametrize("key", ["brier_backfilled_utc", "end_date"])
def test_early_exit_without_required_evidence_is_excluded(key):
    row = _early()
    del row[key]
    assert cal._row_brier_available_dt(row) is None


@pytest.mark.parametrize("fields", [
    {"settled_utc": "bad"},
    {"brier_available_utc": "2024-01-01T00:00:00-04:60"},
    {"brier_backfilled_utc": None},
    {"end_date": "2024-01-01"},
    {"end_date": "2024-01-01T10:00:00"},
    {"pending_brier_backfill": True},
    {"opened_utc": "2024-01-02T00:00:00Z"},
])
def test_bad_evidence_cannot_fall_back_to_other_timestamp(fields):
    row = _row(brier_available_utc=BASE.isoformat())
    row.update(fields)
    assert cal._row_brier_available_dt(row) is None


@pytest.mark.parametrize("cutoff", ["", "not-a-date", "2024-01-01", "2024-01-01T00:00:00-00:60",
                                    datetime(2024, 1, 10)])
def test_invalid_cutoff_never_becomes_unbounded(cutoff):
    assert not cal._extract_causal_pillar_rows({"settled": [_row()]}, as_of_utc=cutoff)[0]


@pytest.mark.parametrize("later", ["settled_utc", "brier_backfilled_utc", "end_date"])
def test_later_constraint_beats_declared_availability(later):
    row = _row(brier_available_utc=BASE.isoformat())
    row[later] = "2024-01-02T00:00:00Z"
    assert cal.compute_online_brier_guard({"settled": [row]}, as_of_utc=BASE)["sample_count"] == 0


def test_default_cutoff_rejects_missing_and_future_in_both_consumers():
    rows = [{"model_brier": 0.12, "market_brier": 0.22} for _ in range(12)]
    rows += [_row(i, settled_utc="9999-01-01T00:00:00Z") for i in range(12)]
    for consumer in (cal.compute_online_brier_guard, cal.fit_online_temperature_and_pooling):
        assert consumer({"settled": rows})["sample_count"] == 0


@pytest.mark.parametrize("module", [cal, live], ids=["research", "live"])
@pytest.mark.parametrize("key", ["event_id", "market_id"])
def test_repeated_slices_cannot_inflate_independent_count(module, key):
    rows = [_row(i, **{key: "one"}) for i in range(110)]
    if key == "market_id":
        for row in rows:
            row.pop("event_id")
            row.pop("condition_id")
    sig = module.compute_paired_skill_significance(rows)
    assert sig["n"] == sig["n_clusters"] == (0 if key == "market_id" and module is live else 1)
    assert sig["significant_outperform"] is False


def test_live_rejects_missing_event_and_constant_advantage():
    rows = [_row(i) for i in range(100)]
    assert live.compute_paired_skill_significance(rows)["significant_outperform"]
    for row in rows:
        del row["event_id"]
    assert not live.compute_paired_skill_significance(rows)["significant_outperform"]
    for row in rows:
        del row["market_id"]
    assert not live.compute_paired_skill_significance(rows)["significant_outperform"]


@pytest.mark.parametrize("score,pnl", [(0.12, 4.0), (0.14, 5.0)])
def test_constant_or_undated_gate_fixtures_are_not_evidence(score, pnl):
    legacy = [{"model_brier": score, "market_brier": 0.22, "pnl_usd": pnl} for _ in range(100)]
    for rows in (legacy, [_row(i, model_brier=score) for i in range(100)]):
        assert not live.compute_paired_skill_significance(rows)["significant_outperform"]


@pytest.mark.parametrize("invalid", [
    {"settled_utc": None}, {"settled_utc": "9999-01-01T00:00:00Z"},
    {"market_brier": float("nan")}, {"model_brier": False}, {"research_only": True},
])
def test_discarding_bad_outcomes_cannot_unlock_live(invalid):
    rows = [_row(i) for i in range(100)]
    rows.append(_row(100, **invalid))
    assert not live.compute_paired_skill_significance(rows)["significant_outperform"]


def test_deduplication_does_not_reverse_a_failing_gate():
    good = [_row(i) for i in range(100)]
    bad = _row(100, calibrated_prob_side=0.26)
    assert not live.compute_paired_skill_significance(good + [bad] * 100)["significant_outperform"]


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.setattr(live, "_load_polymarket_private_key_secure", lambda **kw: ("", False, {}))
    monkeypatch.setattr(live, "get_secret", lambda *a, **kw: "")
    monkeypatch.setattr(live, "is_kill_switch_active", lambda: False)
    monkeypatch.setattr(live, "load_slow_lp_state", lambda path: {})
    def evaluate(rows, *, auto=None, provider="polymarket", mode="route_a_multi_alpha", realized=10.0, **flags):
        return live.evaluate_prediction_live_gate(
            ledger_state={"settled": rows, "realized_pnl_usd": realized, **flags},
            auto_status=auto or {}, cfg=live.UserRuntimeConfig(prediction_alpha_mode=mode), provider=provider,
        )
    return evaluate


def test_gate_requires_100_distinct_observed_events(gate):
    rows = [_row(i) for i in range(99)]

    def checks(**flags):
        result = gate(rows, **flags)
        assert not result["live_unlocked"]
        return [c["passed"] for c in result["checks"][:2]]

    rows.append(dict(rows[0]))
    assert not checks()[0]
    rows[-1] = _row(99)
    assert checks() == [True, True]
    assert checks(research_only=True) == [False, False]
    assert checks(market_baseline_source="KLINE_PROXY") == [False, False]
    for row in rows:
        del row["market_id"]
    assert checks() == [False, False]


@pytest.mark.parametrize("fields", [
    {"resolution_method": None}, {"resolution_method": "BINANCE_KLINE_FALLBACK"},
    {"resolution_method": "MANUAL"}, {"book_source": "GAMMA_FALLBACK"},
    {"venue": "binance_prediction"}, {"event_id": None}, {"market_id": ""},
    {"settlement_type": "EARLY_EXIT", "brier_backfilled_utc": "2024-06-01T00:00:00Z"},
    {"expiry_outcome_won": None}, {"entry_mode": "MANUAL"}, {"settlement_type": "VOID_50_50"},
    {"strategy_pillar": "MANUAL_EVENT"}, {"strategy_pillar": "CUSTOM"},
])
def test_non_official_records_cannot_train_or_qualify(gate, fields):
    rows = [_row(i, condition_id=f"condition-{i}", **fields) for i in range(100)]
    for fn in (cal.compute_online_brier_guard, cal.fit_online_temperature_and_pooling):
        assert fn({"settled": rows})["sample_count"] == 0
    assert not any(c["passed"] for c in gate(rows)["checks"][:2])


def test_online_windows_count_parent_events_once():
    rows = [_row(i, event_id="one") for i in range(100)]
    for fn in (cal.compute_online_brier_guard, cal.fit_online_temperature_and_pooling):
        report = fn({"settled": rows})
        assert report["sample_count"] == 1
        assert report["per_pillar_counts"] == {"DERIBIT_SURFACE": 1}
    assert not cal.fit_online_temperature_and_pooling({"settled": rows})["fitted"]


def test_microsecond_availability_is_not_rounded_down():
    when = BASE + timedelta(microseconds=999999)
    state = {"settled": [_row(settled_utc=when.isoformat(), brier_available_utc=BASE.isoformat())]}
    for fn in (cal.compute_online_brier_guard, cal.fit_online_temperature_and_pooling):
        assert fn(state, as_of_utc=when-timedelta(microseconds=1))["sample_count"] == 0
        assert fn(state, as_of_utc=when)["sample_count"] == 1


@pytest.mark.parametrize("receipt", [None, "bad", "2023-12-31T23:59:47.999999Z", "2024-01-01T00:00:00.000001Z"])
def test_official_receipt_cannot_precede_expiry_or_follow_booking(receipt):
    row = _row(resolution_received_utc=receipt)
    assert cal.compute_online_brier_guard({"settled": [row]})["sample_count"] == 0
    good = _row(resolution_received_utc="2023-12-31T23:59:48.000001Z")
    assert cal.compute_online_brier_guard({"settled": [good]})["sample_count"] == 1


@pytest.mark.parametrize("key,value", [
    ("resolution_received_utc", None), ("resolution_verified", None), ("resolution_verified", 1),
    ("condition_id", None), ("condition_id", " "), ("condition_id", True),
    ("calibrated_prob_side", 0.1), ("mid_market_prob_side", 0.11),
    ("model_brier", 0.11), ("market_brier", 0.26), ("outcome_won", False),
])
def test_missing_proof_or_inconsistent_scores_cannot_qualify(gate, key, value):
    rows = [_row(i) for i in range(100)]
    for row in rows:
        if value is None:
            del row[key]
        else:
            row[key] = value
    for fn in (cal.compute_online_brier_guard, cal.fit_online_temperature_and_pooling):
        assert fn({"settled": rows})["sample_count"] == 0
    assert not any(c["passed"] for c in gate(rows)["checks"][:2])
    assert len(cal._extract_causal_pillar_rows({"settled": rows})[0]) == 100


@pytest.mark.parametrize("same", ["market_id", "condition_id", "both"])
def test_one_contract_cannot_claim_multiple_parent_events(gate, same):
    rows = [_row(i) for i in range(100)]
    for row in rows:
        for key in ("market_id", "condition_id"):
            if same in (key, "both"):
                row[key] = "same"
    state = {"settled": rows}
    assert cal.compute_online_brier_guard(state, as_of_utc=BASE)["sample_count"] == 1
    for fn in (cal.compute_online_brier_guard, cal.fit_online_temperature_and_pooling):
        assert fn(state)["sample_count"] == 0
    assert not any(c["passed"] for c in gate(rows)["checks"][:2])
    assert not live.compute_paired_skill_significance(rows)["significant_outperform"]


def test_cross_pillar_identity_conflict_blocks_only_affected_evidence(gate):
    rows = [_row(i) for i in range(101)]
    other = _row(101, strategy_pillar="LEGACY_5M", entry_mode="AUTO_PILOT", condition_id="condition-0")
    rows.append(other)
    state = {"settled": rows}
    assert cal.compute_online_brier_guard(state, strategy_pillar="DERIBIT_SURFACE")["sample_count"] == 100
    assert cal.compute_online_brier_guard(state, strategy_pillar="LEGACY_5M")["sample_count"] == 0
    assert not gate(rows)["checks"][1]["passed"]
    other["condition_id"] = "condition-101"
    assert all(c["passed"] for c in gate(rows)["checks"][:2])


@pytest.mark.parametrize("fields", [
    {"book_verified": 1}, {"book_verified": False}, {"book_ts": None},
    {"book_received_ts": None}, {"book_ts": float("nan")}, {"book_received_ts": float("inf")},
    {"book_ts": -5.000001}, {"book_ts": -0.999999}, {"book_received_ts": 0.000001},
    {"end_date": (BASE - timedelta(seconds=11, microseconds=999999)).isoformat()},
])
def test_gate_requires_verified_and_causal_book(gate, fields):
    rows = [_row(i) for i in range(100)]
    when = (BASE - timedelta(minutes=5)).timestamp()
    rows[0].update(book_ts=when-5.0, book_received_ts=when)
    assert all(c["passed"] for c in gate(rows)["checks"][:2])
    rows[0] = _row()
    for key, value in fields.items():
        rows[0][key] = when + value if key.endswith("_ts") and value is not None else value
    assert not any(c["passed"] for c in gate(rows)["checks"][:2])


@pytest.mark.parametrize("auto", [
    {"brier_kelly_mult": 0.0}, {"brier_guard_status": "CIRCUIT_BREAKER_HALT"},
    {"brier_kelly_mult": float("nan")}, {"brier_kelly_mult": None},
])
def test_live_gate_obeys_actual_zero_or_invalid_multiplier(gate, auto):
    result = gate([_row(i) for i in range(100)], auto=auto)
    assert not result["checks"][3]["passed"]


def test_recent_degradation_vetoes_profitable_history_before_order(gate, monkeypatch):
    rows = [_row(i, calibrated_prob_side=0.46 if i >= 75 else 0.8 - (i % 3) * 0.01) for i in range(100)]
    monkeypatch.setattr(live, "_load_polymarket_private_key_secure", lambda **kw: ("合成", False, {}))
    result = gate(rows, auto={"brier_kelly_mult": 1.0})
    assert result["significance"]["significant_outperform"]
    assert not result["checks"][3]["passed"]
    guard = live.enforce_prediction_live_order_guard(
        stake_usd=1.0, ledger_state={"settled": rows, "realized_pnl_usd": 10.0},
        auto_status={}, cfg=live.UserRuntimeConfig(),
    )
    assert guard["code"] == "LIVE_GATE_BLOCKED"


def test_strategy_channel_and_realized_profit_must_all_match(gate):
    rows = [_row(i) for i in range(100)]
    assert all(c["passed"] for c in gate(rows)["checks"][:2])
    assert not gate(rows, mode="legacy_5m_twap")["checks"][0]["passed"]
    assert not gate(rows, provider="binance_prediction")["checks"][0]["passed"]
    assert not gate(rows, provider="unrecognized")["checks"][0]["passed"]
    assert not gate(rows, realized=-1.0)["checks"][1]["passed"]
    for i, row in enumerate(rows):
        row.update(official_evidence(i, BASE + timedelta(days=i), pillar="LEGACY_5M"))
    assert all(c["passed"] for c in gate(rows, mode="legacy_5m_twap")["checks"][:2])
    for row in rows:
        row["pnl_usd"] = -0.1
    rows.append(_row(100, strategy_pillar="COMBO_ARB", pnl_usd=500.0))
    assert not gate(rows, mode="legacy_5m_twap")["checks"][1]["passed"]


def test_proxy_ledger_cannot_feed_online_fit():
    ledger = {"research_only": True, "settled": [_row(i) for i in range(15)]}
    assert not cal.fit_online_temperature_and_pooling(ledger)["fitted"]
    assert cal.compute_online_brier_guard(ledger)["sample_count"] == 0


def test_legacy_report_cannot_gain_trade_eligibility(tmp_path):
    path = tmp_path / "old.json"
    path.write_text(json.dumps({"ok": True, "eligible_for_live_trading": True}), encoding="utf-8")
    loaded = cal.load_prediction_calibration_report(path)
    assert loaded["research_only"] and not loaded["eligible_for_live_trading"]
    assert loaded["threshold_grid_diagnostic_only"] and not loaded.get("test_calibration_frozen")


def _bars(n=240):
    start = int(BASE.timestamp()) * 1000
    return [
        {"open_ms": start + i * 60000, "close_ms": start + i * 60000 + 59999,
         "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.1 if i % 2 else 99.9}
        for i in range(n)
    ]


def _report(bars, now=BASE + timedelta(minutes=240)):
    return cal.run_crypto_5m_walkforward_backtest(klines=bars, windows=60, now=now, save_path=None)


def test_replay_cutoff_includes_exactly_closed_last_window_and_ignores_future():
    bars = _bars(300)
    cutoff = BASE + timedelta(minutes=240)
    complete = _report(bars[:240], cutoff)
    assert complete["ok"] and complete["windows_evaluated"] == 40
    assert _report(bars, cutoff) == complete
    assert _report(bars, cutoff - timedelta(milliseconds=1))["windows_evaluated"] == 39
    assert not _report(bars, BASE)["ok"]


@pytest.mark.parametrize("key,value", [
    ("open_ms", 0.5), ("open_ms", float("nan")), ("open_ms", True),
    ("close_ms", 0), ("close_ms", None), ("close_ms", float("inf")),
])
def test_bad_bar_timestamps_fail_closed(key, value):
    bars = _bars()
    bars[121][key] = value
    assert not _report(bars)["ok"]


def test_order_and_duplicates_cannot_change_replay():
    bars = _bars()
    expected = _report(bars)
    assert _report(bars[::-1]) == expected
    assert not _report(bars + [dict(bars[60], close=99.85)])["ok"]


@pytest.mark.parametrize("cutoff", [datetime(2024, 1, 1, 6), "bad", datetime.max.replace(tzinfo=timezone.utc)])
def test_bad_replay_cutoff_is_rejected(cutoff):
    assert not _report(_bars(), cutoff)["ok"]


def test_proxy_is_diagnostic_and_threshold_grid_is_blind_to_final_quarter():
    bars = _bars()
    rep = _report(bars)
    assert rep["research_only"] and not rep["eligible_for_live_trading"]
    assert rep["market_baseline_source"] == "KLINE_PROXY" and not rep["has_real_orderbook"]
    assert rep["threshold_grid_diagnostic_only"] and rep["threshold_grid_windows"] == 30
    assert rep["oos_splits"]["test_25"]["events"] == 10
    assert rep["oos_splits"]["test_25"]["slices"] == 30
    for row in bars[190:]:
        row["close"] = 100.2
    changed = _report(bars)
    assert changed["threshold_grid"] == rep["threshold_grid"]
    assert changed["oos_splits"]["test_25"] != rep["oos_splits"]["test_25"]


def test_blind_outcomes_never_return_to_fitting(monkeypatch):
    before = cal._binary_log_loss
    fits = []

    def observe(p, y):
        fits.append(y)
        return before(p, y)

    monkeypatch.setattr(cal, "_binary_log_loss", observe)
    report = _report(_bars())
    # 每场 3 切片各评价两次，滑动拟合每轮评估 12 个候选，只允许用盲段开始前的样本。
    assert len(fits) == report["slices_evaluated"] * 2 + 12 * sum(range(20, 31))


@pytest.mark.parametrize("field", ["cluster_id", "event_cluster"])
def test_contradictory_event_alias_cannot_inflate_independent_samples(field):
    rows = [_row(i, event_id="parent", **{field: f"group-{i}"}) for i in range(3)]
    rows.append(_row(4))
    for fn in (cal.compute_online_brier_guard, cal.fit_online_temperature_and_pooling):
        assert fn({"settled": rows})["sample_count"] == 1
        assert fn({"settled": rows}, as_of_utc=BASE)["sample_count"] == 1
        assert fn({"settled": rows}, as_of_utc=BASE + timedelta(days=1))["sample_count"] == 0


def test_shared_group_does_not_depend_on_leg_or_event_count():
    rows = [_row(i, event_cluster="region") for i in range(4)]
    assert cal.compute_online_brier_guard({"settled": rows})["sample_count"] == 1
    assert not cal.conflicting_markets(rows)


@pytest.mark.parametrize("change", ["swap", "reuse", "parent"])
def test_reject_ambiguous_binary_identities(change):
    row = _row(0)
    if change == "swap":
        altered = dict(row, clob_token_yes="down-0", clob_token_no="up-0", clob_token_id="down-0")
    elif change == "reuse":
        altered = _row(1, clob_token_no="up-0")
    else:
        row.update(cluster_id="root", event_cluster="east")
        altered = _row(1, cluster_id="root", event_cluster="west")
    assert cal.conflicting_markets([row, altered]) == {row["market_id"], altered["market_id"]}
