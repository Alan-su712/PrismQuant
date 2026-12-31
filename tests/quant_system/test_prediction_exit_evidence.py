"""自动退出只认同一持仓可见且足额的逐档买盘。全程使用合成盘口和临时账本。"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.prediction import auto_runner as ar
from quant_system.prediction.prediction_ledger import PredictionPaperLedger

NOW = datetime(2024, 1, 3, 16, tzinfo=timezone.utc)
END = NOW + timedelta(seconds=20)
STAMP = NOW.timestamp()
# 合成预算 10 美元，扣固定成本后以每份 0.50 美元和压力费用 0.015625 美元求量。
POSITION_SHARES = int((10 - .02) / (.50 + .015625) * 10000) / 10000


def _book(side="YES", **changes):
    return {
        "token_id": side.lower(), "market": "condition", "best_bid": 0.96, "best_ask": 0.98,
        "book_verified": True, "book_source": "CLOB_L2", "book_ts": STAMP-1, "book_received_ts": STAMP,
        "asks": [{"price": .98, "size": 30}],
        "bids": [{"price": 0.96, "size": 30}], "bid_depth_usd": 28.8, **changes,
    }


def _row(side="YES", **changes):
    return {
        "market_id": "m", "condition_id": "condition", "venue": "polymarket",
        "book_source": "CLOB_L2", "clob_token_yes": "yes", "clob_token_no": "no",
        f"clob_best_bid_{side.lower()}": 0.96, f"clob_bid_depth_{side.lower()}_usd": 80,
        "end_date": END.isoformat(), **changes,
    }


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    def prepare(*, rows=(), book=None, side="YES", fetch=None, **meta):
        path = tmp_path / "synthetic.json"
        ledger = PredictionPaperLedger(ledger_path=path)
        fields = {"venue": "polymarket", "condition_id": "condition", "end_date": END.isoformat(),
                  "clob_token_id": side.lower(), "clob_token_yes": "yes", "clob_token_no": "no", **meta}
        if fields["end_date"] is None:
            fields.pop("end_date")
        position = ledger.place_paper_bet(
            market_id="m", question="合成", side=side, entry_prob=0.5, calibrated_prob_side=0.8,
            stake_usd=10, now=NOW-timedelta(minutes=5),
            extra_meta=fields,
        )
        assert position["ok"]
        calls = []

        def depth(token, **kwargs):
            calls.append(token)
            return book if fetch is None else fetch()

        monkeypatch.setattr(ar, "scan_prediction_opportunities", lambda **kw: {"rows": list(rows)})
        monkeypatch.setattr(ar, "record_prediction_l2_snapshot", lambda *a, **kw: {})
        monkeypatch.setattr(ar, "summarize_l2_recorder_status", lambda *a, **kw: {})
        monkeypatch.setattr(ar._l2_rec_mod, "record_barrier_l2_snapshots", lambda *a, **kw: {})
        runner = ar.PredictionAutoRunner(ledger_path=path, status_path=tmp_path / "status.json", scan_path=None,
                                         client=SimpleNamespace(fetch_clob_book=depth))
        return runner, position["position"], calls

    return prepare


def _run(runner, now=NOW):
    result = runner.run_once(now=now, cfg=ar.UserRuntimeConfig())
    assert result["ok"]
    state = PredictionPaperLedger(ledger_path=runner.ledger_path).state
    if not result["early_exits"]:
        assert not state["settled"] and len(state["positions"]) == 1
        assert state["cash_usd"] == 990.0
    return result["early_exits"], state


@pytest.mark.parametrize("side", ["YES", "NO"])
@pytest.mark.parametrize("via", ["fetch", "row", "summary"])
def test_exits_on_visible_exact_full_book_only(scenario, side, via):
    raw = _book(side)
    rows = [_row(side)] if via != "fetch" else []
    if via == "row":
        rows[0]["clob_book_" + side.lower()] = raw
    runner, pos, calls = scenario(rows=rows, book=raw, side=side)
    assert pos["shares"] == pytest.approx(POSITION_SHARES)
    exits, state = _run(runner)
    assert len(exits) == 1 and exits[0]["exit_prob"] == 0.96
    assert not state["positions"] and state["settled"][0]["exit_book_source"] == "CLOB_L2"
    assert calls == ([] if via == "row" else [side.lower()])


@pytest.mark.parametrize("size", [10, 11, 19, POSITION_SHARES - .00001, POSITION_SHARES - .0000001, True, float("inf")])
def test_partial_or_invalid_volume_cannot_liquidate_full_position(scenario, size):
    runner, _, _ = scenario(book=_book(bids=[{"price": 0.96, "size": size}]))
    assert not _run(runner)[0]


@pytest.mark.parametrize("changes", [
    {"market": "other"}, {"market": ""}, {"token_id": "no"}, {"asset_id": "no"},
    {"book_verified": False}, {"book_verified": 1}, {"book_source": "GAMMA_FALLBACK"},
    {"book_ts": None}, {"book_received_ts": None}, {"book_ts": STAMP-6},
    {"book_received_ts": STAMP+0.001}, {"book_received_ts": STAMP+60},
    {"book_ts": STAMP+1, "book_received_ts": STAMP+1}, {"book_received_ts": STAMP-2},
    {"bids": []}, {"bids": [{"price": 0.96, "size": 10}] * 2},
    {"bids": [{"price": 0.40, "size": 40}]}, {"best_ask": 0.90},
])
def test_invalid_identity_time_or_book_cannot_trigger_exit_or_update_peak(scenario, changes):
    runner, _, _ = scenario(book=_book(**changes))
    exits, state = _run(runner)
    assert not exits and not runner._peak_bids
    assert state["positions"][0].get("current_prob") != 0.96


@pytest.mark.parametrize("changes", [
    {"venue": "other"}, {"condition_id": ""}, {"clob_token_id": "no"}, {"clob_token_no": "yes"},
    {"end_date": None}, {"research_only": True},
])
def test_unbound_positions_do_not_fetch_or_exit(scenario, changes):
    runner, _, calls = scenario(book=_book(), **changes)
    assert not _run(runner)[0] and not calls


@pytest.mark.parametrize("changes", [
    {"condition_id": "other"}, {"clob_token_yes": "no"}, {"venue": "other"},
    {"clob_token_no": "other"}, {"conditionId": "different"},
    {"end_date": (END+timedelta(seconds=1)).isoformat()}, {"clob_book_yes": _book(market="other")},
])
def test_wrong_scan_row_cannot_bind_to_position(scenario, changes):
    runner, _, _ = scenario(rows=[_row(**changes)], book=_book())
    assert not _run(runner)[0]


def test_summary_or_cached_mark_without_visible_depth_never_fills(scenario):
    runner, _, _ = scenario(rows=[_row()], book={})
    ledger = PredictionPaperLedger(ledger_path=runner.ledger_path)
    ledger.mark_positions_to_market({"m": {"exit_prob_yes": 0.99, "book_source": "CLOB_L2"}}, now=NOW)
    assert not _run(runner)[0]


def test_exit_uses_single_depth_weighted_slippage(scenario):
    levels = [{"price": 0.96, "size": 10}, {"price": 0.95, "size": 30}]
    runner, pos, _ = scenario(rows=[_row(exit_slippage_bps=1900)], book=_book(bids=levels))
    exits, state = _run(runner)
    gross = 10 * 0.96 + (pos["shares"] - 10) * 0.95
    assert exits[0]["exit_prob"] == pytest.approx(gross / pos["shares"], abs=0.0001)
    assert state["settled"][0]["gross_proceeds_usd"] == round(gross, 2)
    fees = sum(round(q * .0625 * p * (1-p), 5) for q, p in ((10, .96), (pos["shares"] - 10, .95)))
    assert state["settled"][0]["exit_fee_usd"] == pytest.approx(fees)


def test_second_expiry_check_after_slow_fetch(scenario, monkeypatch):
    current = [NOW]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current[0].astimezone(tz)

    def fetch():
        current[0] = END
        return _book(book_ts=END.timestamp()-1, book_received_ts=END.timestamp())

    monkeypatch.setattr(ar, "datetime", Clock)
    runner, _, calls = scenario(fetch=fetch)
    assert not _run(runner, now=None)[0] and calls == ["yes"]


@pytest.mark.parametrize("rows", [
    [_row(condition_id="other"), _row()],
    [_row(clob_token_id="no")],
    [_row(end_date=END.replace(tzinfo=None).isoformat())],
])
def test_conflicting_or_ambiguous_scan_never_drives_exit(scenario, rows):
    runner, _, _ = scenario(rows=rows, book=_book())
    assert not _run(runner)[0]


@pytest.mark.parametrize("changes", [
    {"asks": 1}, {"best_ask": 0.80, "asks": [{"price": 0.98, "size": 2}]},
    {"best_ask": float("nan")}, {"best_ask": True},
    {"bids": [{"price": 0.96, "size": 10}, {"price": 0.03, "size": 50}]},
])
def test_bad_opposite_book_or_loss_cannot_be_reported_as_take_profit(scenario, changes):
    runner, _, _ = scenario(book=_book(**changes))
    assert not _run(runner)[0]


def test_failed_refresh_cannot_reuse_last_cached_exit_or_retry(scenario):
    def failed():
        raise TimeoutError

    runner, _, calls = scenario(fetch=failed)
    ledger = PredictionPaperLedger(ledger_path=runner.ledger_path)
    ledger.mark_positions_to_market({"m": {"exit_prob_yes": 0.99, "book_source": "CLOB_L2"}}, now=NOW)
    assert not _run(runner)[0] and calls == ["yes"]


def test_share_count_is_rechecked_inside_ledger_lock(scenario):
    import json

    def swap():
        doc = json.loads(runner.ledger_path.read_text(encoding="utf-8"))
        doc["positions"][0]["shares"] += 5
        runner.ledger_path.write_text(json.dumps(doc), encoding="utf-8")
        return _book()

    runner, pos, _ = scenario(fetch=swap)
    exits, state = _run(runner)
    assert not exits and state["positions"][0]["shares"] == pos["shares"] + 5


def test_live_clock_uses_receipt_not_scan_start(scenario, monkeypatch):
    from quant_system.prediction import prediction_ledger

    current = [NOW]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current[0].astimezone(tz)

    def fetch():
        current[0] += timedelta(seconds=1)
        return _book(book_ts=STAMP, book_received_ts=current[0].timestamp())

    runner, _, _ = scenario(fetch=fetch)
    monkeypatch.setattr(ar, "datetime", Clock)
    monkeypatch.setattr(prediction_ledger, "datetime", Clock)
    exits, state = _run(runner, now=None)
    assert exits and state["settled"][0]["settled_utc"] == (NOW+timedelta(seconds=1)).isoformat()


def test_full_quantity_on_the_oldest_allowed_book(scenario):
    runner, _, _ = scenario(book=_book(book_ts=STAMP-5, bids=[{"price": 0.96, "size": POSITION_SHARES}]))
    assert len(_run(runner)[0]) == 1


@pytest.mark.parametrize("thin", [True, False])
def test_protect_profit_on_full_size_after_fees(scenario, thin):
    row = _row(calibrated_prob_yes=.58, clob_best_bid_yes=.91,
               clob_book_yes=_book(best_bid=.91, bids=[{"price": .91, "size": 60.}]))
    runner, _, _ = scenario(rows=[row], is_crypto_short=True)
    cfg = ar.UserRuntimeConfig(prediction_allow_mid_sl=True)
    assert not runner.run_once(now=NOW, cfg=cfg)["early_exits"]
    levels = [{"price": .55, "size": .01 if thin else 60.}, {"price": .15, "size": 50.}]
    row.update(clob_best_bid_yes=.55, clob_book_yes=_book(best_bid=.55, bids=levels))
    exit_row, = runner.run_once(now=NOW, cfg=cfg)["early_exits"]
    if thin:
        assert exit_row["pnl_usd"] < 0 and exit_row["reason"].startswith("AUTO_HARD_TAIL_SL")
    else:
        assert exit_row["pnl_usd"] > 0 and exit_row["reason"].startswith("AUTO_PROFIT_PROTECT")


def test_raw_best_bid_above_threshold_is_insufficient_for_take_profit(scenario):
    levels = [{"price": .96, "size": .01}, {"price": .80, "size": 40.}]
    runner, _, _ = scenario(book=_book(bids=levels))
    exits, state = _run(runner)
    assert not exits
    assert state["positions"][0]["current_prob"] == pytest.approx(.80, abs=.001)
