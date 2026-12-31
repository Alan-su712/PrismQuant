"""官方裁决显式给出的代币、合约时点必须与持仓一致。全程只用合成数据。"""

from datetime import datetime, timedelta, timezone
import json

import pytest

from quant_system.prediction import polymarket_client as poly
from quant_system.prediction.crypto_short_pricer import auto_settle_expired_crypto_bets
from quant_system.prediction.prediction_ledger import PredictionPaperLedger


START = datetime(2024, 3, 2, 2, 10, tzinfo=timezone.utc)
END = START + timedelta(minutes=5, microseconds=1)
FUTURE = "2099-01-01T00:00:00Z"


def _replay(tmp_path, monkeypatch, change, *, side="YES", entry=None, kind="open"):
    path = tmp_path / "paper.json"
    ledger = PredictionPaperLedger(path)
    meta = dict(venue="polymarket", condition_id="cond", event_id="parent",
                outcome_yes="Up", outcome_no="Down", event_start_utc=START.isoformat(), end_date=END.isoformat(),
                clob_token_yes="101", clob_token_no="102", clob_token_id="101" if side == "YES" else "102")
    meta.update(entry or {})
    args = dict(market_id="m", question="合成事件", side=side, entry_prob=.5, calibrated_prob_side=.8,
                now=START, extra_meta=meta)
    if kind == "shadow":
        assert ledger.record_shadow_observation(**args)["ok"]
    else:
        assert ledger.place_paper_bet(**args, stake_usd=10.)["ok"]
        if kind == "early":
            assert ledger.close_position_early(market_id="m", exit_prob=.7, now=START + timedelta(minutes=1))["ok"]
    doc = dict(id="m", eventId="parent", conditionId="cond", outcomes=["Up", "Down"], outcomePrices=["1", "0"],
               closed=True, umaResolutionStatus="resolved", clobTokenIds='["101","102"]',
               eventStartTime=START.isoformat(), endDate=END.astimezone(timezone(timedelta(hours=8))).isoformat(),
               closedTime="2024-03-02 02:15:30+00")
    doc.update(change)
    monkeypatch.setattr(poly, "make_json_transport", lambda **kw: lambda *args: json.dumps(doc))
    auto_settle_expired_crypto_bets(PredictionPaperLedger(path), client=poly.PolymarketClient())
    return PredictionPaperLedger(path).state


@pytest.mark.parametrize("change", [
    {"clobTokenIds": ["102", "101"]}, {"clobTokenIds": ["201", "202"]}, {"clobTokenIds": ["101", "202"]},
    {"clobTokenIds": ["101", "101"]}, {"clobTokenIds": ["101"]}, {"clobTokenIds": ["101", "102", "103"]},
    {"clobTokenIds": ["101", False]}, {"clobTokenIds": ["101", " "]}, {"clobTokenIds": None},
    {"clobTokenIds": "invalid"}, {"endDate": FUTURE}, {"closedTime": FUTURE}, {"eventStartTime": FUTURE},
    {"endDate": (END + timedelta(minutes=15)).isoformat()}, {"endDate": END.replace(microsecond=0).isoformat()},
    {"closedTime": (START - timedelta(microseconds=1)).isoformat()}, {"closedTime": "2024-03-02T02:15:30"},
    {"endDate": "2024-03-02T02:15:00.000001-00:60"}, {"eventStartTime": END.isoformat()},
    {"conditionId": None}, {"eventId": None}, {"events": [{"id": "another"}]},
])
def test_conflicting_receipt_leaves_cash_reserved_after_restart(tmp_path, monkeypatch, change):
    state = _replay(tmp_path, monkeypatch, change)
    assert state["cash_usd"] == 990 and len(state["positions"]) == 1 and not state["settled"]


@pytest.mark.parametrize("entry", [
    {"clob_token_id": "102"}, {"clob_token_no": "101"}, {"clob_token_yes": "202"},
    {"clob_token_id": None, "clob_token_yes": None, "clob_token_no": "102"},
])
def test_purchased_side_must_match_the_token_pair(tmp_path, monkeypatch, entry):
    state = _replay(tmp_path, monkeypatch, {}, entry=entry)
    assert state["cash_usd"] == 990 and not state["settled"]


@pytest.mark.parametrize("side", ["YES", "NO"])
@pytest.mark.parametrize("pair", [[101, 102], '["101", "102"]'])
def test_matching_binary_receipt_with_offset_and_subsecond_expiry(tmp_path, monkeypatch, side, pair):
    state = _replay(tmp_path, monkeypatch, {"clobTokenIds": pair}, side=side)
    result, = state["settled"]
    assert result["resolution_verified"] is True and result["expiry_outcome_won"] is (side == "YES")
    assert not state["positions"]


@pytest.mark.parametrize("kind", ["shadow", "early"])
@pytest.mark.parametrize("flipped", [True, False])
def test_same_identity_gate_for_diagnostics(tmp_path, monkeypatch, kind, flipped):
    state = _replay(tmp_path, monkeypatch, {"clobTokenIds": ["102", "101"]} if flipped else {}, kind=kind)
    if kind == "shadow":
        assert bool(state["shadow_5m_open"]) is flipped
    else:
        assert state["settled"][0]["pending_brier_backfill"] is flipped
