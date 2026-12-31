"""仅用合成裁决与临时账本验证定价精度、条件和固定到期窗口。"""

import json
from datetime import datetime, timedelta, timezone

import pytest

from quant_system.prediction import polymarket_client as poly
from quant_system.prediction.crypto_short_pricer import auto_settle_expired_crypto_bets
from quant_system.prediction.prediction_ledger import PredictionPaperLedger


def _settle(tmp_path, monkeypatch, *, prices="[1,0]", form="text", change=None, minutes=5, labels=("Up", "Down")):
    start = datetime(2024, 3, 2, 2, 10, tzinfo=timezone.utc)
    end = start + timedelta(minutes=minutes, microseconds=1)
    path = tmp_path / "synthetic.json"
    ledger = PredictionPaperLedger(path)
    meta = dict(venue="polymarket", condition_id="cond", event_id="parent",
                outcome_yes=labels[0], outcome_no=labels[1], event_start_utc=start.isoformat(), end_date=end.isoformat(),
                clob_token_yes="101", clob_token_no="102", clob_token_id="101")
    assert ledger.place_paper_bet(
        market_id="m", question="合成事件", side="YES", entry_prob=0.5, calibrated_prob_side=0.8,
        stake_usd=10, now=start, extra_meta=meta,
    )["ok"]
    doc = dict(id="m", eventId="parent", conditionId="cond", outcomes=labels, outcomePrices=prices,
               closed=True, umaResolutionStatus="resolved", clobTokenIds=["101", "102"],
               eventStartTime=start.isoformat(), endDate=end.isoformat(), closedTime=end.isoformat())
    doc.update(change or {})
    raw = json.dumps(doc)
    if form != "text":
        raw = raw.replace(json.dumps(prices), prices)
        if form == "bytes":
            raw = raw.encode()
        elif form == "decoded":
            raw = json.loads(raw)
    monkeypatch.setattr(poly, "make_json_transport", lambda **kw: lambda *args: raw)
    auto_settle_expired_crypto_bets(PredictionPaperLedger(path), client=poly.PolymarketClient())
    return PredictionPaperLedger(path).state


@pytest.mark.parametrize("form", ["text", "array", "bytes", "decoded"])
@pytest.mark.parametrize("prices", [
    "[0.999999999999999999999,0]", "[0,0.999999999999999999999]", "[1,1e-1000]",
    "[0.5000000000000000001,0.4999999999999999999]",
])
def test_inexact_price_must_keep_the_reservation(tmp_path, monkeypatch, form, prices):
    state = _settle(tmp_path, monkeypatch, form=form, prices=prices)
    assert state["cash_usd"] == 990 and len(state["positions"]) == 1 and not state["settled"]


@pytest.mark.parametrize("form, prices", [
    ("text", "[1.000,0.000]"), ("array", "[0.5,0.5]"), ("bytes", "[0,1]"),
    ("decoded", "[1,0]"), ("decoded", '["0.5","0.5"]'),
])
def test_exact_prices_remain_settleable(tmp_path, monkeypatch, form, prices):
    state = _settle(tmp_path, monkeypatch, form=form, prices=prices, change={"condition_id": "cond"})
    assert not state["positions"] and state["settled"][0]["resolution_verified"] is True


@pytest.mark.parametrize("minutes, change", [
    (5, {"condition_id": "other"}), (5, {"condition_id": None}),
    (5, {"closedTime": "2024-03-02T02:15:00Z"}), (15, {"closedTime": "2024-03-02T02:24:59Z"}),
])
def test_ambiguous_contract_or_early_up_down_result_is_pending(tmp_path, monkeypatch, minutes, change):
    state = _settle(tmp_path, monkeypatch, change=change, minutes=minutes)
    assert state["cash_usd"] == 990 and len(state["positions"]) == 1 and not state["settled"]


def test_early_close_check_is_specific_to_fixed_up_down_contract(tmp_path, monkeypatch):
    state = _settle(tmp_path, monkeypatch, change={"closedTime": "2024-03-02T02:12:00Z"}, labels=("Yes", "No"))
    assert not state["positions"] and state["settled"][0]["resolution_verified"] is True
