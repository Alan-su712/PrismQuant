"""以捕获调用的内存替身核对目标合约、价格和模拟金额。"""
from types import SimpleNamespace

import pytest

from quant_system.dashboard import autopilot_orchestrator as orch
from quant_system.dashboard import routes_prediction_lab as route
from quant_system.prediction import clob_live_executor, prediction_ledger
from quant_system.prediction.polymarket_client import PolymarketClient
from tests.quant_system.prediction_evidence import paper_book


@pytest.fixture
def invoke(tmp_path, monkeypatch):
    server = SimpleNamespace(runtime_config_path=tmp_path / "config.json",
                             secrets_path=None, kill_switch_path=None)
    doc = {"rows": [dict(market_id="31", condition_id="c31", event_id="p",
                         question="合成事件", action="BET_YES", market_prob_yes=.55, market_prob_no=.45,
                         calibrated_prob_yes=.6, calibrated_prob_no=.4, entry_price_prob=.57,
                         suggested_stake_usd=12., clob_best_ask_yes=.58, clob_best_bid_yes=.52,
                         clob_best_ask_no=.48, clob_best_bid_no=.42, clob_token_yes="123", clob_token_no="456",
                         venue="polymarket", end_date="2099-01-01T00:00:00Z")]}
    monkeypatch.setattr(PolymarketClient, "fetch_clob_book",
                        lambda _, token, **kw: paper_book(token, "c31", .42, .48))
    monkeypatch.setattr(route, "_read_json", lambda *_: doc)
    monkeypatch.setattr(orch, "get_autopilot_orchestrator",
                        lambda **_: SimpleNamespace(get_cached_payload=lambda *_: {"rows": []}))
    writes = []

    def capture(**kwargs):
        writes.append(kwargs)
        return {"ok": True}

    monkeypatch.setattr(prediction_ledger, "PredictionPaperLedger",
                        lambda *a, **kw: SimpleNamespace(place_paper_bet=capture))
    monkeypatch.setattr(clob_live_executor, "preview_or_submit_clob_maker_order", capture)

    def request(endpoint="clob-preview", *, row=None, duplicate=False, **body):
        if row:
            doc["rows"][0].update(row)
        if duplicate:
            doc["rows"].append(dict(doc["rows"][0], condition_id="different"))
        messages = []
        handler = SimpleNamespace(_send_json=lambda payload, code: messages.append((code, payload)))
        assert route.handle_prediction_lab_post(handler, server, "/api/prediction/" + endpoint, body)
        assert len(messages) == 1
        status, result = messages[0]
        if writes:
            assert status == 200 and result["ok"] and len(writes) == 1
            return writes[0]
        assert 400 <= status < 500 and not result["ok"]
        return None
    return request


@pytest.mark.parametrize("bad", [
    {"market_id": "unknown"}, {"market_id": " "}, {"market_id": False}, {"duplicate": True},
    {"stake_usd": 0}, {"stake_usd": -1}, {"stake_usd": True}, {"stake_usd": float("nan")},
    {"stake_usd": float("inf")}, {"side": "unexpected"},
])
@pytest.mark.parametrize("endpoint", ["paper-bet", "clob-preview"])
def test_invalid_explicit_input_never_silently_selects_a_default(invoke, endpoint, bad):
    assert not invoke(endpoint, **{"market_id": "31", **bad})


@pytest.mark.parametrize("field", ["clob_best_ask_yes", "calibrated_prob_yes", "market_prob_yes"])
@pytest.mark.parametrize("bad", [0, 1, -1, 1.1, False, float("nan"), float("inf")])
def test_invalid_probability_cannot_turn_into_a_trade(invoke, field, bad):
    assert not invoke("paper-bet", market_id="31", side="YES", row={field: bad})


@pytest.mark.parametrize("bad", [
    {"token_id": "789"}, {"token_id": "456"}, {"order_book": {"asset_id": "456"}},
    {"row": {"venue": "binance"}}, {"row": {"clob_token_yes": ""}},
    {"row": {"clob_token_no": "123"}}, {"best_bid": .51}, {"best_ask": .60},
])
def test_explicit_preview_does_not_mix_contracts(invoke, bad):
    assert not invoke(market_id="31", **bad)


@pytest.mark.parametrize("request_args", [{"market_id": "31"}, {}, {"market_id": "31", "token_id": "123"}])
def test_yes_leg_preview_uses_one_market(invoke, request_args):
    call = invoke(**request_args)
    assert call["dry_run"] and call["token_id"] == "123"
    assert (call["best_bid"], call["best_ask"]) == (.52, .58)


def test_standalone_preview_does_not_borrow_a_scan_price(invoke):
    assert not invoke(token_id="789", best_bid=.12)


def test_no_direction_uses_its_own_ask_and_amount(invoke):
    call = invoke("paper-bet", market_id="31", side="NO", stake_usd=9)
    assert call["entry_prob"] == .48 and call["stake_usd"] == 9
    assert call["extra_meta"]["clob_token_id"] == "456"
    assert call["execution_book"]["token_id"] == "456"
    assert call["extra_meta"]["strategy_pillar"] == "MANUAL_EVENT"
    assert call["calibrated_prob_side"] == .4
