"""合成行情、裁决及持仓。只验证证据链，不接触真实账户。"""

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from quant_system.prediction import crypto_short_pricer as price
from quant_system.prediction import polymarket_client as poly
from quant_system.prediction.prediction_ledger import PredictionPaperLedger


NOW = datetime(2024, 3, 2, 2, 10, tzinfo=timezone.utc)
END = NOW + timedelta(minutes=4)
DUE = END + timedelta(seconds=30)
BASE = int(NOW.timestamp() * 1000)
META = dict(venue="polymarket", clob_token_id="u", event_id="parent", condition_id="cond", is_crypto_short=True,
            underlying_symbol="BTCUSDT", outcome_yes="Up", outcome_no="Down",
            event_start_utc=(NOW - timedelta(minutes=1)).isoformat(), end_date=END.isoformat())


def _place(ledger, **changes):
    return ledger.place_paper_bet(
        market_id="test", question="模拟", side="YES", entry_prob=0.5, stake_usd=10.0,
        calibrated_prob_side=0.6, extra_meta={**META, **changes}, now=NOW,
    )


@pytest.mark.parametrize("end", [NOW.isoformat(), (NOW - timedelta(microseconds=1)).isoformat(),
                                  "2024-03-02T02:55:00", "invalid", None])
def test_missing_receipt_never_bypasses_deadline(tmp_path, end):
    ledger = PredictionPaperLedger(tmp_path / "ledger.json")
    assert not _place(ledger, end_date=end)["ok"]
    assert ledger.state["cash_usd"] == 1000 and not ledger.state["positions"]


@pytest.mark.parametrize("change", [
    {"side": "NO"}, {"condition_id": "another"}, {"clob_token_id": "another"},
    {"clob_token_yes": "another"}, {"clob_token_no": "another"},
    {"opened_utc": (NOW + timedelta(microseconds=1)).isoformat()}, {"shares": 19.99},
    {"event_id": "another"}, {"end_date": (END + timedelta(seconds=1)).isoformat()},
    {"venue": "another"}, {},
])
def test_lock_rechecks_position_after_book_fetch(tmp_path, change):
    ledger = PredictionPaperLedger(tmp_path / "ledger.json")
    assert _place(ledger)["ok"]
    expected = {**ledger.state["positions"][0], **change}
    result = ledger.close_position_early(
        market_id="test", exit_prob=0.75, now=NOW + timedelta(seconds=15), expected_position=expected,
    )
    assert result["ok"] is (not change)
    assert bool(ledger.state["positions"]) is bool(change)


def _reply(*args):
    return json.dumps(dict(id="test", eventId="parent", conditionId="cond", outcomes=["Up", "Down"],
                           outcomePrices=["1", "0"], closed=True, umaResolutionStatus="resolved"))


@pytest.mark.parametrize("kind", ["custom_url", "custom_transport", "dictionary", "mutated", "direct", "official"])
def test_authenticated_resolution_cannot_be_copied_or_overridden(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(poly, "make_json_transport", lambda **kw: _reply)
    ledger = PredictionPaperLedger(tmp_path / "ledger.json")
    assert _place(ledger)["ok"]
    params = {"gamma_url": "https://example.invalid"} if kind == "custom_url" else {}
    if kind == "custom_transport":
        params["transport"] = _reply
    client = poly.PolymarketClient(**params)
    reply = client.fetch_market_resolution("test")
    assert reply["resolved"]
    if kind in ("dictionary", "direct", "mutated"):
        if kind == "mutated":
            reply["outcome_yes_won"] = False
            reply["payout_yes"] = 0.0
        else:
            reply = {**reply, "resolution_verified": True}
        client = SimpleNamespace(fetch_market_resolution=lambda *a, **kw: reply)
    if kind == "direct":
        ledger.settle_market(market_id="test", outcome_yes_won=True, verdict=reply,
                             now=datetime.now(timezone.utc))
    else:
        price.auto_settle_expired_crypto_bets(ledger, now=DUE, client=client)
    if kind == "official":
        assert not ledger.state["positions"]
        assert ledger.state["settled"][0]["resolution_verified"] is True
    else:
        assert ledger.state["cash_usd"] == 990 and not ledger.state["settled"]


def _minute(i, close=100.0, **extra):
    start = BASE + i * 60000
    return dict(open_ms=start, close_ms=start + 59999, open=100., close=close,
                low=min(99.9, close), high=max(100.1, close), **extra)


def _history():
    return [_minute(i) for i in range(-15, 0)]


def _forecast(bars, **extra):
    ctx = {"BTCUSDT": {"klines": bars, "spot_price": bars[-1]["close"], **extra}}
    return (price.price_crypto_short_market(META, context_map=ctx, now=NOW),
            price.compute_cross_asset_breadth(ctx, now=NOW))


@pytest.mark.parametrize("bar", [
    _minute(1, 98), _minute(1, 102), _minute(0, 98), _minute(0, 102),
    _minute(1, 99) | {"close_ms": BASE - 1}, {"close": 105.0, "open_ms": BASE + 1},
    _minute(0, 998) | {"close_ms": float("nan")}, _minute(-1, 55, received_ms=BASE + 0.001),
])
def test_future_minute_never_moves_forecast_or_breadth(bar):
    expected = _forecast(_history())
    assert expected[0]["spot_price"] == 100. and expected[1]["symbols_count"] == 1
    assert _forecast(_history() + [bar]) == expected


def test_clock_protects_spot_when_there_are_too_few_closed_bars():
    expected = _forecast(_history()[-3:])
    assert _forecast(_history()[-3:] + [_minute(0, 88), _minute(1, 112)]) == expected
    assert _forecast([_minute(0, 99)])[0] is None
    assert _forecast([_minute(0, 99), _minute(1, 100)])[1]["symbols_count"] == 0


@pytest.mark.parametrize("extra", [
    {"received_ms": BASE + 0.001}, {"symbol": "ETHUSDT"}, {"price_source": "FUTURES_WS_FALLBACK"},
    {"received_ms": float("nan")}, {"received_ms": False}, {"received_ms": float("inf")},
])
def test_incompatible_or_late_spot_has_no_price_or_vote(extra):
    quote, breadth = _forecast(_history(), **extra)
    assert quote is None and breadth["symbols_count"] == 0


def test_timestamped_prices_are_causal_and_order_independent():
    bars = _history()
    expected = _forecast(bars)
    assert _forecast(bars[::-1]) == expected
    assert _forecast(bars + [_minute(-1, 102)])[0] is None
    assert _forecast(bars[:-2])[0] is None
    assert _forecast(bars[:-1] + [_minute(-1, 101)])[0]["prob_up"] > expected[0]["prob_up"]
    for stamp in (BASE + 1, BASE - 15001, None):
        assert _forecast(bars, ws_active=True, ws_update_ms=stamp, cvd_15s_ratio=5, obi_imbalance=0.8) == expected


def _rows():
    return [[bar[f] for f in ("open_ms", "open", "high", "low", "close")] + [1]
            for bar in _history() + [_minute(0, 94), _minute(1, 99)]]


@pytest.mark.parametrize("source", ["BINANCE_SPOT", "BYBIT_SPOT", "OKX_SPOT", "NONE"])
def test_context_does_not_substitute_perpetual_for_spot(source):
    calls = []

    def fetch(method, url, *args):
        calls.append(url)
        if url.startswith(price.DEFAULT_BINANCE_SPOT_KLINES) and source == "BINANCE_SPOT":
            return json.dumps(_rows())
        if url.startswith(price.DEFAULT_BINANCE_FAPI_KLINES):
            return json.dumps(_rows())
        if url.startswith(price.DEFAULT_BYBIT_SPOT_KLINES) and source == "BYBIT_SPOT":
            return json.dumps({"result": {"symbol": "BTCUSDT", "list": _rows()[::-1]}})
        if url.startswith(price.DEFAULT_OKX_SPOT_KLINES) and source == "OKX_SPOT":
            return json.dumps({"data": _rows()[::-1]})
        return "[]"

    ctx = price.fetch_crypto_short_context_batch(["BTCUSDT"], transport=fetch, now=NOW)
    assert all(not url.startswith(price.DEFAULT_BINANCE_FAPI_KLINES) for url in calls)
    assert ctx["BTCUSDT"]["price_source"] == source
    assert ctx["BTCUSDT"]["spot_price"] == (0 if source == "NONE" else 100)
    row = price.price_crypto_short_market(META, context_map=ctx, now=NOW)
    if source == "NONE":
        assert row is None
    else:
        assert row["price_source"] == source and row["price_verified"] is False


def _tick_book(size="79.99999", *, client=None):
    ts = int(datetime.now(timezone.utc).timestamp()*1000)
    return (client or poly.PolymarketClient())._normalize_clob_book("u", {
        "asset_id": "u", "timestamp": str(ts), "market": "market",
        "asks": [{"price": "0.5", "size": size}],
        "bids": [{"price": "0.48501", "size": "19.64759"}],
    })


def test_raw_book_precision_is_preserved_before_eligibility():
    book = _tick_book()
    assert book["book_verified"]
    assert book["asks"][0]["size"] == 79.99999
    assert book["bids"][0] == {"price": .48501, "size": 19.64759}
    assert book["ask_depth_usd"] < 40 and book["best_bid"] == .48501


@pytest.mark.parametrize("side,size,full", [
    ("BUY", 79.99999, False), ("BUY", 79.9999999, False), ("BUY", 80., True),
    ("SELL", 19.64759, False), ("SELL", 19.64759999, False), ("SELL", 19.6476, True),
])
def test_full_depth_is_exact(side, size, full):
    key = "asks" if side == "BUY" else "bids"
    book = {key: [{"price": .5, "size": size}]}
    fill = poly.simulate_clob_fill(book, side=side, stake_usd=40., shares=19.6476)
    assert fill["ok"] and fill["depth_ok"] is full


@pytest.mark.parametrize("bad", [True, "nan", "inf", "-1", "0", "79.999999999999999999"])
def test_unusable_depth_cannot_be_certified(bad):
    assert not _tick_book(bad)
    assert not poly.simulate_clob_fill({"asks": [{"price": .5, "size": bad}]}, stake_usd=1.)["depth_ok"]


def test_duplicate_levels_cannot_be_spent_twice():
    asks = [{"price": .5, "size": 40}, {"price": "0.50", "size": "40"}]
    assert not poly.simulate_clob_fill({"asks": asks}, stake_usd=40)["depth_ok"]
    assert not poly.PolymarketClient()._normalize_clob_book("u", {"asset_id": "u", "asks": asks})


def test_transport_change_cannot_certify_a_book():
    client = poly.PolymarketClient()
    client._transport = lambda *a, **kw: {}
    assert not _tick_book(client=client)["book_verified"]


def test_alias_clock_cannot_hide_future_book_receipt():
    book = _tick_book()
    decision = datetime.now(timezone.utc) + timedelta(seconds=.1)
    assert poly.visible_book(book, "u", "market", decision)["book_verified"]
    book["fetched_at_ts"] = decision.timestamp()+1
    assert not poly.visible_book(book, "u", "market", decision)
