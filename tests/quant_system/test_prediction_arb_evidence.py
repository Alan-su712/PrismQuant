"""合成单胜者事件和内存盘口，只验证组合模拟预算与时点证据。"""
import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.dashboard import routes_prediction_lab as routes
from quant_system.prediction import combinatorial_arb as arb


def _event(now):
    expiry = (now + timedelta(days=7)).isoformat()
    event = {
        "id": "777", "negRisk": True, "negRiskMarketID": "g", "active": True, "closed": False,
        "complete_event_verified": True, "event_verified": True, "event_received_ts": now.timestamp() - 1,
        "resolutionSource": "Official exchange", "endDate": expiry, "markets": [],
    }
    books = {}
    for i, (yes, no) in enumerate(((.20, .72), (.40, .52), (.30, .68))):
        tokens = [f"{i}y", f"{i}n"]
        event["markets"].append({
            "id": f"m{i}", "question": f"候选 {i}", "outcomes": ["Yes", "No"],
            "active": True, "closed": False, "acceptingOrders": True, "negRisk": True,
            "negRiskMarketID": "g", "conditionId": f"c{i}", "clobTokenIds": tokens,
            "endDate": expiry, "outcomePrices": [yes, 1-yes], "liquidityNum": 5000,
        })
        for token, ask in zip(tokens, (yes, no)):
            books[token] = {
                "book_verified": True, "book_source": "CLOB_L2", "token_id": token, "market": f"c{i}",
                "book_ts": now.timestamp() - .5, "book_received_ts": now.timestamp() - .25,
                "asks": [{"price": ask, "size": 1000}], "bids": [{"price": ask - .01, "size": 1000}],
            }
    return event, books


def _scan(now, *, observe=False):
    event, books = _event(now)
    rows = arb.scan_complete_set_arbs([event], clob_books=books, observe_only=observe)
    return {"ok": True, "generated_utc": now.isoformat(), "observe_only": observe, "opportunities": rows}


def _route(tmp_path, monkeypatch, scan, body):
    replies = []
    ledger = tmp_path / "paper.json"
    handler = SimpleNamespace(_send_json=lambda data, code: replies.append((data, code)))
    srv = SimpleNamespace(runtime_config_path=tmp_path / "cfg.json", kill_switch_path=tmp_path / "stop")
    monkeypatch.setattr(arb, "load_combinatorial_arb_scan", lambda: scan)
    monkeypatch.setattr(routes, "_resolved_pred_ledger_override", lambda: ledger)
    assert routes.handle_prediction_lab_post(handler, srv, "/api/prediction/arb-execute", body)
    return *replies[0], ledger


@pytest.mark.parametrize("side", ["YES", "NO"])
def test_aggregate_cost_uses_fees_and_route_caps_total_debit(tmp_path, monkeypatch, side):
    scan = _scan(datetime.now(timezone.utc))
    row = next(r for r in scan["opportunities"] if r["arb_type"].endswith(side))
    assert row["executable"]
    result, code, _ = _route(tmp_path, monkeypatch, scan, {"arb_id": row["arb_id"], "stake_usd": 50})
    assert code == 200 and result["ok"]
    basket = result["basket"]
    assert 49.9 < basket["cost_usd"] <= 50
    cost = row["cost_per_unit"] + row["taker_fee_per_unit"]
    assert row["unit_roi_before_fixed_pct"] == round((row["guaranteed_payout_per_unit"] / cost - 1) * 100, 2)
    assert row["guaranteed_roi_pct"] < row["unit_roi_before_fixed_pct"]
    assert sum(l["leg_cost_usd"] for l in basket["legs"]) + basket["gas_usd"] <= 50


def test_observation_carries_only_hypothetical_profit():
    rows = _scan(datetime.now(timezone.utc), observe=True)["opportunities"]
    assert rows and all(not r["executable"] for r in rows)
    assert all(r["hypothetical_roi_pct"] > 0 and r.get("guaranteed_roi_pct") is None for r in rows)


@pytest.mark.parametrize("defect", [
    "other_event", "other_condition", "other_token", "duplicate_id", "duplicate_token", "duplicate_condition",
    "fee_flag", "missing_market", "missing_outcome", "late", "stale", "unverified", "ended", "later_end",
    "off", "official_missing", "changed", "future_received", "future_market", "future_event",
])
def test_scanner_never_promotes_uncertain_complete_set(defect):
    now = datetime.now(timezone.utc)
    event, books = _event(now)
    market = event["markets"][0]
    book = books["0y"]
    if defect == "other_event":
        market["negRiskMarketID"] = "wrong"
    elif defect == "other_condition":
        book["market"] = "another"
    elif defect == "other_token":
        book["token_id"] = "2y"
    elif defect == "duplicate_id":
        market["id"] = "m2"
    elif defect == "duplicate_token":
        market["clobTokenIds"][0] = "2y"
    elif defect == "duplicate_condition":
        market["conditionId"] = "c2"
    elif defect == "fee_flag":
        event["negRisk"] = "false"
    elif defect == "missing_market":
        market.pop("conditionId")
    elif defect == "missing_outcome":
        market["outcomes"] = ["No", "Yes"]
    elif defect == "late":
        book["book_received_ts"] += 60
    elif defect == "stale":
        book["book_ts"] -= 90
    elif defect == "unverified":
        book["book_verified"] = False
    elif defect == "ended":
        market["endDate"] = (now - timedelta(days=1)).isoformat()
    elif defect == "later_end":
        market["endDate"] = (now + timedelta(days=10)).isoformat()
    elif defect == "off":
        market["acceptingOrders"] = False
    elif defect == "official_missing":
        event.pop("complete_event_verified")
    elif defect == "changed":
        event["event_verified"] = False
    elif defect == "future_received":
        event["event_received_ts"] += 60
    elif defect == "future_market":
        market["updatedAt"] = (now + timedelta(minutes=1)).isoformat()
    else:
        event["startDate"] = (now + timedelta(minutes=1)).isoformat()
    rows = arb.scan_complete_set_arbs([event], clob_books=books, observe_only=False)
    assert not any(r["executable"] for r in rows if r["arb_type"] == "COMPLETE_SET_YES")


@pytest.mark.parametrize("defect", [
    "readonly", "readonly_row", "not_executable", "legacy", "duplicate", "mismatch", "altered", "fallback",
    "stale", "future", "negative", "zero", "nan", "flag", "large", "micro", "missing_evidence",
])
def test_route_rejects_untrusted_scan_without_writing(tmp_path, monkeypatch, defect):
    now = datetime.now(timezone.utc)
    scan = _scan(now)
    row = next(r for r in scan["opportunities"] if r["arb_type"] == "COMPLETE_SET_YES")
    body = {"arb_id": row["arb_id"], "stake_usd": 50}
    if defect == "readonly":
        scan["observe_only"] = True
    elif defect == "readonly_row":
        row["observe_only"] = True
    elif defect == "not_executable":
        row["executable"] = False
    elif defect == "legacy":
        scan.pop("observe_only")
    elif defect == "duplicate":
        scan["opportunities"].append(copy.deepcopy(row))
    elif defect == "mismatch":
        row["arb_type"] = "CALENDAR_MONOTONICITY"
    elif defect == "altered":
        row["legs"][0]["ask_price"] = .01
    elif defect == "fallback":
        row["legs"][0]["book_source"] = "GAMMA_FALLBACK"
    elif defect in {"stale", "future"}:
        scan["generated_utc"] = (now + timedelta(seconds=120 if defect == "future" else -120)).isoformat()
    elif defect == "missing_evidence":
        row.pop("paper_evidence", None)
    else:
        body["stake_usd"] = {"negative": -100, "zero": 0, "nan": float("nan"), "flag": True,
                             "large": 201, "micro": .01}[defect]
    result, code, ledger = _route(tmp_path, monkeypatch, scan, body)
    assert 400 <= code < 500 and not result["ok"] and not ledger.exists()


@pytest.mark.parametrize("defect", [
    "calendar", "duplicate", "one", "early", "later", "mixed", "side", "fake_payout", "readonly", "fallback",
    "wrong_group", "future", "unknown_type", "valid",
])
def test_ledger_only_accepts_symmetric_basket_with_consistent_identity(tmp_path, defect):
    from quant_system.prediction.prediction_ledger import PredictionPaperLedger

    ledger = PredictionPaperLedger(tmp_path / "paper.json", initial_capital=100)
    now = datetime.now(timezone.utc)
    expiry = (now + timedelta(days=5)).isoformat()
    legs = [{"market_id": m, "event_id": "event", "ask_price": .3, "side": "YES", "end_date": expiry}
            for m in ("a", "b", "c")]
    row = legs[0]
    if defect == "one":
        legs = legs[:1]
    elif defect == "duplicate":
        row["market_id"] = "b"
    elif defect in {"early", "later"}:
        row["end_date"] = (now + timedelta(days=1 if defect == "early" else 8)).isoformat()
    elif defect == "mixed":
        row["end_date"] = ""
    elif defect == "side":
        row["side"] = "NO"
    elif defect == "readonly":
        row["observe_only"] = True
    elif defect == "fallback":
        row["book_source"] = "GAMMA_FALLBACK"
    elif defect == "wrong_group":
        row["event_id"] = "wrong"
    elif defect == "future":
        row["book_received_ts"] = now.timestamp() + 1
    kind = {"calendar": "CALENDAR_MONOTONICITY", "unknown_type": "other"}.get(defect, "COMPLETE_SET_YES")
    result = ledger.place_paper_arb_basket(
        arb_id="test", arb_type=kind, title="合成", legs=legs, bundle_units=20,
        guaranteed_payout_per_unit=3.0 if defect == "fake_payout" else 1.0, now=now,
    )
    assert result["ok"] is (defect == "valid")
    if defect != "valid":
        assert ledger.state["cash_usd"] == 100
        assert not ledger.state.get("arb_baskets")


def test_observation_cannot_be_written_by_passing_legs_directly(tmp_path):
    from quant_system.prediction.prediction_ledger import PredictionPaperLedger

    ledger = PredictionPaperLedger(tmp_path / "paper.json", initial_capital=100)
    scan = _scan(datetime.now(timezone.utc), observe=True)
    row = next(r for r in scan["opportunities"] if r["arb_type"] == "COMPLETE_SET_YES")
    result = ledger.place_paper_arb_basket(
        arb_id=row["arb_id"], arb_type=row["arb_type"], title="合成", legs=row["legs"],
        bundle_units=20, guaranteed_payout_per_unit=1,
    )
    assert not result["ok"] and ledger.state["cash_usd"] == 100


@pytest.mark.parametrize("reason", ["live", "kill"])
def test_paper_route_blocks_live_or_paused(tmp_path, monkeypatch, reason):
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    scan = _scan(datetime.now(timezone.utc))
    if reason == "kill":
        (tmp_path / "stop").touch()
    save_runtime_config(UserRuntimeConfig(prediction_live_enabled=reason == "live"), tmp_path / "cfg.json")
    result, code, ledger = _route(tmp_path, monkeypatch, scan, {"arb_id": "cs_yes_777", "stake_usd": 50})
    assert 400 <= code < 500 and not result["ok"] and not ledger.exists()


@pytest.mark.parametrize("defect", [
    "before_open", "before_expiry", "future_received", "before_received", "missing", "duplicate",
    "manual", "amount", "oversized", "reconstructed", "changed", "wrong_event", "wrong_market",
    "wrong_condition", "wrong_source", "wrong_token", "wrong_direction", "wrong_payout", "wrong_prices",
    "bad_end", "unresolved", "multiple", "none_won", "valid_yes", "valid_no",
])
def test_settlement_requires_one_consistent_official_verdict_per_leg(tmp_path, defect):
    from quant_system.prediction.polymarket_client import _GammaReceipt
    from quant_system.prediction.prediction_ledger import PredictionPaperLedger
    from tests.quant_system.arb_evidence import synthetic_legs, synthetic_verdicts

    ledger = PredictionPaperLedger(tmp_path / "paper.json", initial_capital=100)
    now = datetime.now(timezone.utc)
    expiry = now + timedelta(hours=1)
    settle = expiry + timedelta(seconds=120)
    side = "NO" if defect == "valid_no" else "YES"
    price = .55 if side == "NO" else .3
    legs = synthetic_legs(dict.fromkeys("abc", price), expiry.isoformat(), side)
    placed = ledger.place_paper_arb_basket(
        arb_id="demo", arb_type=f"COMPLETE_SET_{side}", title="合成完备集", legs=legs,
        bundle_units=20, guaranteed_payout_per_unit=2 if side == "NO" else 1, now=now,
    )
    assert placed["ok"]
    cash = ledger.state["cash_usd"]
    raw = synthetic_verdicts(legs, settle)
    changes = {
        "wrong_source": {"resolution_source": "异源"}, "wrong_event": {"event_id": "other"},
        "wrong_condition": {"condition_id": "c-b"}, "wrong_market": {"market_id": "b"},
        "wrong_token": {"clob_token_no": "a-y"}, "wrong_direction": {"outcome_yes": "No"},
        "wrong_payout": {"payout_yes": .5}, "wrong_prices": {"outcome_prices": [1., 1.]},
        "bad_end": {"end_date": now.isoformat()}, "unresolved": {"resolved": False},
        "future_received": {"received_utc": (settle + timedelta(microseconds=1)).isoformat()},
        "before_received": {"received_utc": now.isoformat()},
        "none_won": {"outcome_prices": [0., 1.], "outcome_yes_won": False, "payout_yes": 0.},
    }
    if defect in changes:
        raw["a"] = _GammaReceipt({**raw["a"], **changes[defect]})
    elif defect == "missing":
        raw.pop("c")
    elif defect == "duplicate":
        raw["x"] = raw["a"]
    elif defect == "manual":
        raw = None
    elif defect in ("amount", "oversized"):
        raw = 20. if defect == "amount" else 10000.
    elif defect == "reconstructed":
        raw["b"] = dict(raw["b"])
    elif defect == "changed":
        raw["b"]["question"] = "已改"
    elif defect == "multiple":
        raw["b"] = _GammaReceipt({**raw["b"], "outcome_prices": [1., 0.], "outcome_yes_won": True, "payout_yes": 1.})
    elif defect in ("before_open", "before_expiry"):
        settle = now + timedelta(seconds=-1 if defect == "before_open" else 2)
        raw = 20.
    settled = ledger.settle_expired_arb_baskets(now=settle, official_payouts={"demo": raw})
    if defect not in ("valid_yes", "valid_no"):
        assert not settled and ledger.state["cash_usd"] == cash and not ledger.state.get("settled_arb_baskets")
        assert ledger.state["arb_baskets"][0]["status"] == ("OPEN" if settle < expiry else "PENDING_OFFICIAL_RESOLUTION")
        return
    assert len(settled) == 1 and settled[0]["resolution_verified"]
    payout = 40. if side == "NO" else 20.
    assert settled[0]["payout_usd"] == payout and ledger.state["cash_usd"] == round(cash + payout, 2)
    assert not ledger.settle_expired_arb_baskets(now=settle, official_payouts={"demo": raw})
    assert ledger.state["cash_usd"] == round(cash + payout, 2)


@pytest.mark.parametrize("defect", ["fresh", "readonly", "stale", "legacy", "lost_source", "altered_identity"])
def test_saved_scan_rechecked_before_display_and_entry(tmp_path, defect):
    import json

    scan = _scan(datetime.now(timezone.utc))
    scan.update(executable_count=2, target_stake_usd=100)
    for row in scan["opportunities"]:
        if defect == "readonly":
            scan["observe_only"] = True
        elif defect == "legacy":
            row.pop("paper_evidence")
        elif defect == "stale":
            scan["generated_utc"] = (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat()
        elif defect == "lost_source":
            row["paper_evidence"]["event"]["event_verified"] = False
        elif defect == "altered_identity":
            row["paper_evidence"]["event"]["markets"][0]["eventId"] = "other"
    path = tmp_path / "scan.json"
    path.write_text(json.dumps(scan), encoding="utf-8")
    saved = arb.load_combinatorial_arb_scan(path)
    assert saved["executable_count"] == (2 if defect == "fresh" else 0)
    for row in saved["opportunities"]:
        assert row["executable"] == (defect == "fresh")
        if defect != "fresh":
            assert row["observe_only"] and row["guaranteed_roi_pct"] is None


@pytest.mark.parametrize("defect", ["no_proof", "unfunded", "duplicate", "altered_asks", "old_quote"])
def test_direct_budget_cannot_bypass_scan_verification(tmp_path, defect):
    from quant_system.prediction.prediction_ledger import PredictionPaperLedger

    ledger = PredictionPaperLedger(tmp_path / "paper.json", initial_capital=100)
    source = _scan(datetime.now(timezone.utc))
    row = copy.deepcopy(source["opportunities"][0])
    if defect == "unfunded":
        row["legs"][0]["asks"][0]["size"] = .01
    elif defect == "duplicate":
        row["legs"][0]["token_id"] = row["legs"][1]["token_id"]
    elif defect == "altered_asks":
        row["legs"][0]["ask_price"] = .01
    elif defect == "old_quote":
        row["legs"][0]["book_ts"] -= 300
    result = ledger.place_paper_arb_basket(
        arb_id=row["arb_id"], arb_type=row["arb_type"], title="仅有缓存字段",
        legs=row["legs"], bundle_units=100, budget_usd=50,
        source_scan=None if defect == "no_proof" else source, commit_guard=lambda: None,
        guaranteed_payout_per_unit=row["guaranteed_payout_per_unit"],
    )
    assert not result["ok"] and ledger.state["cash_usd"] == 100


@pytest.mark.parametrize("field,value", [
    ("negRiskAugmented", "false"), ("negRiskMarketId", "wrong"), ("enableNegRisk", False),
    ("condition_id", "other"), ("eventId", "other"), ("startDate", "2025-01-31T12:00:00+01:60"),
    ("acceptingOrders", 1), ("archived", True), ("resolved", True), ("active", False),
])
def test_contradictory_event_fields_do_not_authorize_entry(field, value):
    now = datetime.now(timezone.utc)
    event, books = _event(now)
    event["markets"][0][field] = value
    rows = arb.scan_complete_set_arbs([event], clob_books=books, observe_only=False)
    assert all(not r["executable"] for r in rows)


def test_pressure_costs_do_not_disappear_from_one_leg():
    now = datetime.now(timezone.utc)
    event, books = _event(now)
    event["markets"][0]["feesEnabled"] = False
    rows = arb.scan_complete_set_arbs([event], clob_books=books, observe_only=False)
    assert rows and all(r["fee_source"] == "SIMULATED_STRESS" and not r["fee_verified"] for r in rows)
    assert all(leg["taker_fee_unit"] > 0 for row in rows for leg in row["legs"])


@pytest.mark.parametrize("side", ["YES", "NO"])
def test_restart_preserves_receipted_budget_and_immutable_leg_identities(tmp_path, monkeypatch, side):
    import json

    from quant_system.prediction.prediction_ledger import PredictionPaperLedger
    from tests.quant_system.arb_evidence import synthetic_verdicts

    now = datetime.now(timezone.utc)
    cache_path = tmp_path / "scan.json"
    cache = _scan(now)
    cache.update(executable_count=2, target_stake_usd=100)
    cache_path.write_text(json.dumps(cache), encoding="utf-8")
    saved = arb.load_combinatorial_arb_scan(cache_path)
    arb_id = "cs_" + side.lower() + "_777"
    body = {"arb_id": arb_id, "stake_usd": 50}
    result, code, path = _route(tmp_path, monkeypatch, saved, body)
    assert code == 200 and result["ok"]
    basket = result["basket"]
    assert "paper_evidence" not in basket
    assert all("asks" not in leg and leg["event_id"] == "777" for leg in basket["legs"])
    rejected, _, _ = _route(tmp_path, monkeypatch, saved, body)
    assert not rejected["ok"]
    ledger = PredictionPaperLedger(path)
    cash = ledger.state["cash_usd"]
    after = now + timedelta(days=8)
    assert not ledger.settle_expired_arb_baskets(now=after, official_payouts={arb_id: 500})
    assert ledger.state["cash_usd"] == cash
    original_legs = next(row["legs"] for row in cache["opportunities"] if row["arb_id"] == arb_id)
    receipts = synthetic_verdicts(original_legs, after)
    ledger = PredictionPaperLedger(path)
    settled, = ledger.settle_expired_arb_baskets(now=after, official_payouts={arb_id: receipts})
    expected = round(basket["bundle_units"] * (1 if side == "YES" else 2), 2)
    assert settled["resolution_verified"] and settled["payout_usd"] == expected
    assert settled["pnl_usd"] == round(expected - basket["cost_usd"], 2)
    assert ledger.state["cash_usd"] == round(cash + expected, 2)
    assert not ledger.settle_expired_arb_baskets(now=after, official_payouts={arb_id: receipts})


@pytest.mark.parametrize("defect", ["different_event", "missing_market", "altered_condition", "closed", "ok"])
def test_full_gamma_event_must_match_the_requested_market_group(defect):
    from quant_system.prediction.polymarket_client import PolymarketClient

    now = datetime.now(timezone.utc)
    event, _ = _event(now)
    partial = [dict(m, events=[{"id": event["id"], "negRisk": True}]) for m in event["markets"][:2]]
    if defect == "different_event":
        event["id"] = "778"
    elif defect == "missing_market":
        event["markets"].pop(0)
    elif defect == "altered_condition":
        event["markets"][0]["conditionId"] = "conflict"
    elif defect == "closed":
        event["closed"] = True

    def transport(_method, url, *_args):
        return event if "/events/" in url else partial

    fetched, = arb.fetch_raw_gamma_events(PolymarketClient(transport=transport), max_events=1)
    assert fetched["complete_event_verified"] is (defect == "ok")
    assert not fetched.get("event_verified")


@pytest.mark.parametrize("defect", [
    "missing_market", "missing_parent", "slug", "market_bool", "parent_bool", "blank", "settled", "book_off",
    "parent_off", "market_off", "group_disputed", "wait_ledger", "before_replace", "ok",
])
def test_arb_route_only_honors_identifiable_active_groups_until_commit(tmp_path, monkeypatch, defect):
    from quant_system.prediction import prediction_ledger

    now = datetime.now(timezone.utc)
    event, books = _event(now)
    market = event["markets"][0]
    if defect == "missing_market":
        market.pop("id")
    elif defect in ("missing_parent", "slug"):
        event.pop("id")
        if defect == "slug":
            event["slug"] = "777"
    elif defect == "market_bool":
        market["id"] = True
    elif defect == "parent_bool":
        event["id"] = True
    elif defect == "blank":
        market["id"] = ""
    elif defect == "settled":
        event["resolved"] = True
    elif defect == "book_off":
        market["enableOrderBook"] = False
    elif defect == "parent_off":
        event["acceptingOrders"] = False
    elif defect == "market_off":
        market["acceptingOrders"] = False
    elif defect == "group_disputed":
        event["disputed"] = True
    elif defect in ("wait_ledger", "before_replace"):
        function = "_load_ledger_unlocked" if defect == "wait_ledger" else "atomic_write_json"
        origin = getattr(prediction_ledger, function)
        calls = []

        def interrupt(*args, **kwargs):
            calls.append(1)
            if len(calls) == (2 if defect == "wait_ledger" else 1):
                (tmp_path / "stop").touch()
            return origin(*args, **kwargs)

        monkeypatch.setattr(prediction_ledger, function, interrupt)
    rows = arb.scan_complete_set_arbs([event], clob_books=books, observe_only=False, now=now)
    scan = {"ok": True, "opportunities": rows, "observe_only": False, "generated_utc": now.isoformat()}
    row = next((r for r in rows if r["arb_type"] == "COMPLETE_SET_YES"), {})
    result, code, ledger = _route(tmp_path, monkeypatch, scan, {"arb_id": row.get("arb_id", "unknown"), "stake_usd": 50})
    if defect == "ok":
        assert code == 200 and result["ok"] and ledger.exists()
    else:
        assert 400 <= code < 500 and not result["ok"] and not ledger.exists()


@pytest.mark.parametrize("case", ["empty", "malformed", "duplicate", "bad_cash", "flag", "negative", "nan",
                                    "foreign", "no_source", "no_cash", "bad_positions", "bad_baskets"])
def test_invalid_existing_balance_never_reinitialized_or_rewritten(tmp_path, monkeypatch, case):
    import json

    from quant_system.prediction import prediction_ledger as ledger

    path = tmp_path / "paper.json"
    original = ledger.PredictionPaperLedger(path)
    raw = original.state.copy()
    if case in {"empty", "malformed", "duplicate"}:
        content = {"empty": "", "malformed": "{", "duplicate": '{"cash_usd":1,' + json.dumps(raw)[1:]}[case]
    else:
        if case == "foreign":
            raw["venue"] = "other"
        elif case in {"no_cash", "no_source"}:
            raw.pop("cash_usd" if case == "no_cash" else "venue")
        elif case in {"bad_positions", "bad_baskets"}:
            raw["positions" if case == "bad_positions" else "arb_baskets"] = {}
        else:
            raw["cash_usd"] = {"bad_cash": "12", "flag": True, "negative": -1, "nan": float("nan")}[case]
        content = json.dumps(raw)
    path.write_text(content, encoding="utf-8")
    before = path.read_bytes()
    scan = _scan(datetime.now(timezone.utc))
    result, code, _ = _route(tmp_path, monkeypatch, scan, {"arb_id": "cs_yes_777", "stake_usd": 50})
    assert code == 409 and not result["ok"] and path.read_bytes() == before
    for check in (lambda: ledger.PredictionPaperLedger(path), original.save, original.reset):
        with pytest.raises(ValueError):
            check()
        assert path.read_bytes() == before
    assert not list(tmp_path.glob("*.corrupt*"))


@pytest.mark.parametrize("case", ["pending_twice", "already_settled", "valid"])
def test_arb_receipt_must_have_exactly_one_original_basket(tmp_path, monkeypatch, case):
    import json

    from quant_system.prediction.prediction_ledger import PredictionPaperLedger
    from tests.quant_system.arb_evidence import synthetic_verdicts

    now = datetime.now(timezone.utc)
    result, _, path = _route(tmp_path, monkeypatch, _scan(now), {"arb_id": "cs_yes_777", "stake_usd": 50})
    basket = result["basket"]
    after = now + timedelta(days=8)
    verdict = {"cs_yes_777": synthetic_verdicts(basket["legs"], after)}
    if case == "already_settled":
        ledger = PredictionPaperLedger(path)
        assert len(ledger.settle_expired_arb_baskets(now=after, official_payouts=verdict)) == 1
    if case != "valid":
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw["arb_baskets"].append(basket)
        path.write_text(json.dumps(raw), encoding="utf-8")
    ledger = PredictionPaperLedger(path)
    before = ledger.state["cash_usd"]
    settled = ledger.settle_expired_arb_baskets(now=after, official_payouts=verdict)
    if case == "valid":
        assert len(settled) == 1 and ledger.state["cash_usd"] > before
    else:
        assert not settled and ledger.state["cash_usd"] == before


@pytest.mark.parametrize("side,days", [("yes", 365), ("no", 100)])
@pytest.mark.parametrize("stake", [5, 100])
def test_actual_cost_hurdle_includes_fixed_charge_and_short_budget(tmp_path, monkeypatch, side, days, stake):
    now = datetime.now(timezone.utc)
    ev, books = _event(now)
    for row in [ev, *ev["markets"]]:
        row["endDate"] = (now + timedelta(days=days)).isoformat()
    rows = arb.scan_complete_set_arbs([ev], clob_books=books, observe_only=False, now=now)
    scan = {"ok": True, "opportunities": rows, "observe_only": False, "generated_utc": now.isoformat()}
    body = {"arb_id": "cs_" + side + "_777", "stake_usd": stake}
    target = arb.scan_complete_set_arbs(
        [ev], clob_books=books, observe_only=False, now=now, target_stake_usd=stake,
    )
    estimate = next(row for row in target if row["arb_id"] == body["arb_id"])
    assert estimate["executable"] is (stake != 5)
    if stake == 5:
        assert estimate["net_apy_pct"] == (5.4 if side == "yes" else 2.92)
    result, code, path = _route(tmp_path, monkeypatch, scan, body)
    if stake == 5:
        assert not path.exists() and not result["ok"] and 400 <= code < 500
        return
    assert code == 200
    b = result["basket"]
    assert b["locked_profit_usd"] * 365 / b["cost_usd"] / days >= .06
