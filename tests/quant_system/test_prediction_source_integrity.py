"""仅用内存应答核对预测合约、裁决与事件归属。"""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from quant_system.prediction.polymarket_client import PolymarketClient


def _resolution(**update):
    doc = {"id": "31", "closed": True, "umaResolutionStatus": "resolved",
           "outcomes": '["Up","Down"]', "outcomePrices": '["1","0"]', "conditionId": "c31",
           "events": [{"id": "e1"}], **update}
    return PolymarketClient(transport=lambda *_: json.dumps(doc)).fetch_market_resolution("31")


@pytest.mark.parametrize("update", [
    {"id": "32"}, {"id": ""}, {"closed": "false"}, {"closed": 1}, {"closed": False},
    {"umaResolutionStatus": ""}, {"umaResolutionStatus": "disputed"}, {"umaResolutionStatus": "proposed"},
    {"resolutionStatus": "active"}, {"resolved": False}, {"acceptingOrders": True},
    {"outcomePrices": ["0.999", "0.001"]}, {"outcomePrices": [True, False]},
    {"outcomePrices": ["1", None]}, {"outcomePrices": ["1.00000000000000001", "0"]},
    {"outcomePrices": ["0.50", "0.501"]}, {"outcomePrices": [1, 0, 0]},
    {"outcomes": ["Up", "Up"]}, {"outcomes": []}, {"outcomes": ["Down", "Up"]},
    {"outcomes": ["No", "Yes"]}, {"events": [{"id": "e1"}, {"id": "e2"}]},
])
def test_unconfirmed_result_is_not_evidence(update):
    out = _resolution(**update)
    assert out is None or not out["resolved"]


@pytest.mark.parametrize("prices,won,payout", [(["1", "0"], True, 1), ([0, 1], False, 0), ([0.5, 0.5], None, 0.5)])
def test_match_terminal_outcomes_and_event(prices, won, payout):
    before = datetime.now(timezone.utc)
    out = _resolution(outcomePrices=prices)
    assert out["resolved"] and out["closed"] and out["outcome_yes_won"] is won
    assert out["is_void"] == (won is None) and out["payout_yes"] == payout
    assert (out["market_id"], out["condition_id"], out["event_id"]) == ("31", "c31", "e1")
    assert before <= datetime.fromisoformat(out["received_utc"]) <= datetime.now(timezone.utc)


def _event(answers=("Up", "Down"), slug="btc-updown-5m-1704067200"):
    return {"id": "parent", "slug": slug, "markets": [
        {"id": "31", "conditionId": "c31", "question": "合成事件", "outcomes": list(answers),
         "outcomePrices": [0.6, 0.4], "liquidityNum": 9000.0, "clobTokenIds": ["leg1", "leg2"],
         "endDate": "2024-01-01T08:05:00+08:00", "eventStartTime": "2024-01-01T08:00:00+08:00"}
    ]}


def _short(events, second=17, client=None):
    client = client or PolymarketClient(transport=lambda *_: json.dumps(events))
    return client.fetch_crypto_updown_markets(
        coins=("btc",), intervals=(300,), include_next=False, now=datetime(2024, 1, 1, 0, 0, second, tzinfo=timezone.utc),
    )


def test_event_identity_and_utc_survive_scans():
    events = [_event()]
    market = _short(events)[0]
    assert market["event_id"] == "parent" and market["condition_id"] == "c31"
    assert datetime.fromisoformat(market["event_start_utc"]) == datetime(2024, 1, 1, tzinfo=timezone.utc)
    assert datetime.fromisoformat(market["end_date"]) == datetime(2024, 1, 1, 0, 5, tzinfo=timezone.utc)
    doc = [_event(("Yes", "No"))]
    client = PolymarketClient(transport=lambda *_: json.dumps(doc))
    event = client.fetch_active_markets(limit=1, now=datetime(2024, 1, 1, tzinfo=timezone.utc))[0]
    assert event["event_id"] == "parent" and event["condition_id"] == "c31"


@pytest.mark.parametrize("events", [
    [_event(("Down", "Up"))], [_event(slug="eth-updown-5m-1704067200")],
    [_event(), _event()], [_event(("Up", "Down", "Other"))],
])
def test_short_market_does_not_assume_first_match(events):
    assert not _short(events)


def test_earlier_decision_cannot_see_later_book_cache():
    events = [_event()]
    client = PolymarketClient(transport=lambda *_: json.dumps(events))
    assert _short(events, 57, client)
    events.clear()
    assert not _short(events, 15, client)


def test_batch_book_never_guesses_outcome_token():
    book = {"bids": [{"price": "0.2", "size": "50"}], "asks": [{"price": "0.3", "size": "50"}]}
    def response(method, *_):
        return json.dumps([book, dict(book, asset_id="other")]) if method == "POST" else "{}"
    assert not PolymarketClient(transport=response).fetch_clob_books_batch(["leg1", "leg2"])


def test_conflicting_or_repeated_batch_rows_are_not_evidence():
    leg = {"asset_id": "leg1", "asks": [{"price": "0.3", "size": "50"}]}
    rows = [leg, dict(leg, asks=[{"price": "0.7", "size": "50"}]), dict(leg, asset_id="leg2", token_id="other")]
    client = PolymarketClient(transport=lambda method, *_: json.dumps(rows) if method == "POST" else "{}")
    assert not client.fetch_clob_books_batch(["leg1", "leg2"])


def test_wrong_token_on_single_response_is_not_accepted():
    doc = {"asset_id": "other", "asks": [{"price": "0.3", "size": "50"}]}
    assert not PolymarketClient(transport=lambda *_: json.dumps(doc)).fetch_clob_book("leg1")


def test_manual_paper_event_comes_from_the_matched_scan(monkeypatch, tmp_path):
    from quant_system.dashboard import autopilot_orchestrator as orch
    from quant_system.dashboard import routes_prediction_lab as route
    from quant_system.prediction import prediction_ledger
    from tests.quant_system.prediction_evidence import paper_book

    row = {"market_id": "31", "condition_id": "c31", "event_id": "parent", "question": "合成事件",
           "venue": "polymarket", "clob_token_yes": "yes31", "clob_token_no": "no31",
           "end_date": "2099-01-01T00:00:00Z", "strategy_pillar": "DERIBIT_SURFACE",
           "market_prob_yes": 0.57, "calibrated_prob_yes": 0.63, "action": "BET_YES"}
    results = []
    monkeypatch.setattr(route, "_read_json", lambda _: {"rows": [row]})
    monkeypatch.setattr(PolymarketClient, "fetch_clob_book",
                        lambda _, token, **kw: paper_book(token, "c31", .56, .58))
    monkeypatch.setattr(orch, "get_autopilot_orchestrator", lambda **_: SimpleNamespace(
        get_cached_payload=lambda *_: {"rows": []}))
    monkeypatch.setattr(prediction_ledger, "PredictionPaperLedger", lambda *a, **kw: SimpleNamespace(
        place_paper_bet=lambda **kwargs: {"ok": True, **kwargs["extra_meta"]}))
    h = SimpleNamespace(_send_json=lambda payload, status: results.append((status, payload)))
    srv = SimpleNamespace(runtime_config_path=tmp_path / "paper.json", secrets_path=None, kill_switch_path=None)
    body = {"market_id": "31", "side": "YES", "event_id": "ignored", "condition_id": "wrong"}
    assert route.handle_prediction_lab_post(h, srv, "/api/prediction/paper-bet", body)
    status, receipt = results[0]
    assert status == 200 and receipt["entry_mode"] == "MANUAL_EVENT_CARD"
    assert receipt["strategy_pillar"] == "MANUAL_EVENT" and receipt["analysis_pillar"] == "DERIBIT_SURFACE"
    assert receipt["event_id"] == "parent" and receipt["condition_id"] == "c31"


def _book(timestamp, **change):
    return {"timestamp": str(timestamp), "asset_id": "leg1", "market": "c31",
            "bids": [{"price": "0.39", "size": "500"}], "asks": [{"price": "0.40", "size": "500"}],
            **change}


def test_book_proof_uses_venue_clock_and_actual_receipt(monkeypatch):
    from quant_system.prediction import polymarket_client as api

    monkeypatch.setattr(api.time, "time", lambda: 1704067201.125)
    responses = [_book(1704067200100), _book(1704067201126), _book(1704067195000), _book(True)]
    monkeypatch.setattr(api, "make_json_transport", lambda **kw: lambda *_: json.dumps(responses.pop(0)))
    client = api.PolymarketClient()
    valid = client.fetch_clob_book("leg1")
    assert valid["book_verified"] is True
    assert valid["book_ts"] == 1704067200.1 and valid["book_received_ts"] == 1704067201.125
    for _ in range(3):
        assert not client.fetch_clob_book("leg1").get("book_verified")


@pytest.mark.parametrize("mode", ["valid", "wrong_market", "future", "late", "other_leg", "no_time"])
def test_scoring_checks_source_on_selected_leg(monkeypatch, mode):
    from quant_system.prediction import polymarket_client as api
    from quant_system.prediction import superforecaster as scorer

    now = datetime(2024, 1, 1, 0, 0, 2, tzinfo=timezone.utc)
    timestamp = 1704067203 if mode == "future" else 1704067201
    monkeypatch.setattr(api.time, "time", lambda: timestamp + 0.125)
    doc = _book(timestamp * 1000, market="other" if mode == "wrong_market" else "c31")
    if mode == "no_time":
        doc.pop("timestamp")
    monkeypatch.setattr(api, "make_json_transport", lambda **kw: lambda *_: json.dumps(doc))
    client = api.PolymarketClient()
    book = client.fetch_clob_book("leg1")
    if mode == "late":
        now = now.replace(second=8)
    market = {"market_prob_yes": 0.4, "market_prob_no": 0.6, "question": "合成事件", "market_id": "31",
              "condition_id": "c31", "event_id": "parent", "clob_token_yes": "leg1", "clob_token_no": "leg2",
              "venue": "polymarket"}
    books = {"leg2" if mode == "other_leg" else "leg1": book}
    monkeypatch.setattr(scorer, "_llm_superforecast_blind", lambda *a, **kw: {"calibrated_prob_yes": 0.91})
    out = scorer.evaluate_prediction_market(market, clob_books=books, use_llm=True, now=now)
    if mode == "valid":
        assert out["action"] == "BET_YES" and out["book_verified"] is True
        assert out["book_ts"] == timestamp and out["book_received_ts"] == timestamp + 0.125
    else:
        assert out.get("book_verified") is False
        if mode in {"wrong_market", "future", "other_leg", "late"}:
            assert out["book_source"] != "CLOB_L2"


@pytest.mark.parametrize("status_scale,guard_scale,tripped", [(0, 1, False), (1, 0, True), (1, 1, True), (1, 0.4, False)])
def test_deribit_scheduler_respects_current_and_persisted_circuit_breakers(
    tmp_path, monkeypatch, status_scale, guard_scale, tripped,
):
    from quant_system.dashboard import autopilot_orchestrator as jobs
    from quant_system.engine import runner
    from quant_system.prediction import auto_runner, calibration_engine, prediction_ledger
    from quant_system.prediction import deribit_options_pricer as options

    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    job = SimpleNamespace(runtime_config_path=tmp_path / "cfg.json", pred_ledger_path=None, pred_deribit_path=None, kill_switch_path=None)
    cfg = UserRuntimeConfig(prediction_paper_capital_usd=1000, prediction_auto_min_edge_pct=4,
                            prediction_kelly_fraction=0.25, prediction_auto_enabled=True,
                            prediction_daily_loss_cap_pct=5, prediction_max_stake_usd=50,
                            prediction_auto_max_open=3, prediction_require_clob_l2=True)
    save_runtime_config(cfg, job.runtime_config_path)
    monkeypatch.setattr(runner, "is_kill_switch_active", lambda *_: False)
    monkeypatch.setattr(options, "scan_deribit_crypto_strike_opportunities", lambda **_: {"ok": True, "rows": []})
    monkeypatch.setattr(prediction_ledger, "PredictionPaperLedger", lambda **_: SimpleNamespace(state={}))
    monkeypatch.setattr(auto_runner, "load_prediction_auto_status", lambda **_: {"brier_kelly_mult": status_scale})
    monkeypatch.setattr(calibration_engine, "compute_online_brier_guard", lambda *args, **kwargs: {
        "kelly_scale_mult": guard_scale, "circuit_breaker_tripped": tripped})
    entries = []
    monkeypatch.setattr(options, "execute_deribit_surface_paper_entries",
                        lambda *args, **kwargs: entries.append(kwargs["brier_kelly_mult"]) or [])
    assert jobs.AutopilotOrchestrator._job_pred_deribit_surface(job)["ok"]
    assert entries == ([0.4] if not tripped and status_scale > 0 else [])


@pytest.mark.parametrize("case", ["receipt", "past", "naive", "swapped", "cache", "implicit"])
def test_event_metadata_requires_actual_receipt_and_origin(monkeypatch, case):
    from quant_system.prediction import polymarket_client as api

    start = datetime(2024, 1, 1, 0, 0, 17, tzinfo=timezone.utc)
    received = start.replace(microsecond=275000)

    class Clock(datetime):
        current = start

        @classmethod
        def now(cls, tz=None):
            return cls.current

    def deliver(*args):
        Clock.current = received
        event = _event()
        if case == "implicit":
            event["markets"][0].pop("eventStartTime")
        return json.dumps([event])

    monkeypatch.setattr(api, "datetime", Clock)
    monkeypatch.setattr(api, "make_json_transport", lambda **kw: deliver)
    monkeypatch.setattr(api, "_SHORT_WIN_CACHE", {})
    client = api.PolymarketClient()
    args = dict(coins=("btc",), intervals=(300,), include_next=False)
    if case == "naive":
        assert not client.fetch_crypto_updown_markets(**args, now=start.replace(tzinfo=None))
    elif case == "past":
        assert not client.fetch_crypto_updown_markets(**args, now=start)
    elif case == "swapped":
        client._transport = lambda *a: deliver(*a)
        assert client.fetch_crypto_updown_markets(**args)[0]["event_verified"] is False
        assert not api._SHORT_WIN_CACHE
    else:
        row = client.fetch_crypto_updown_markets(**args)[0]
        if case == "cache":
            assert not client.fetch_crypto_updown_markets(**args, now=start)
        else:
            assert row["observed_ts"] == received.timestamp()
            assert row["event_verified"] is (case != "implicit")


@pytest.mark.parametrize("missing", ["yes", "no", "neither", "reversed", "same_token"])
def test_book_levels_cannot_be_invented_for_opposite_outcome(monkeypatch, missing):
    from quant_system.prediction import polymarket_client as api
    from quant_system.prediction import superforecaster as scorer

    now = datetime(2024, 1, 1, 0, 0, 2, tzinfo=timezone.utc)
    monkeypatch.setattr(api.time, "time", lambda: 1704067201.125)
    doc = _book(1704067201000)
    monkeypatch.setattr(api, "make_json_transport", lambda **kw: lambda *_: json.dumps(doc))
    client = api.PolymarketClient()
    yes = client.fetch_clob_book("leg1")
    doc.update(asset_id="leg2", bids=[{"price": "0.55", "size": "200"}], asks=[{"price": "0.56", "size": "240"}])
    no = client.fetch_clob_book("leg2")
    yes["private_field"] = no["private_field"] = "仅测试"
    yes["bids"][0]["private_field"] = "仅测试"
    books = {"leg1": yes, "leg2": no}
    if missing in ("yes", "no"):
        books.pop("leg1" if missing == "yes" else "leg2")
    elif missing == "reversed":
        yes["best_ask"] = 0.28
    market = {"market_prob_yes": 0.4, "market_prob_no": 0.6, "question": "合成事件", "market_id": "31",
              "condition_id": "c31", "event_id": "parent", "clob_token_yes": "leg1", "venue": "polymarket",
              "clob_token_no": "leg1" if missing == "same_token" else "leg2"}
    prior = 0.05 if missing == "no" else 0.95
    monkeypatch.setattr(scorer, "_llm_superforecast_blind", lambda *a, **kw: {"calibrated_prob_yes": prior})
    out = scorer.evaluate_prediction_market(market, clob_books=books, use_llm=True, now=now)
    if missing == "neither":
        assert out["action"] == "BET_YES" and out["market_prob_no"] == 0.555
        assert out["clob_book_yes"]["book_ts"] == 1704067201
        assert out["clob_book_no"]["asks"][0]["size"] == 240
        assert "private_field" not in json.dumps(out)
        yes["bids"][0]["price"] = 0.8
        assert out["clob_book_yes"]["bids"][0]["price"] == 0.39
    else:
        assert out["action"] == "PASS" and out["suggested_stake_usd"] == 0
        assert not out["book_verified"]
        if missing in ("yes", "no"):
            assert out[f"clob_best_ask_{missing}"] is None
            assert out[f"clob_bid_depth_{missing}_usd"] is None
            assert not out[f"clob_book_{missing}"]
