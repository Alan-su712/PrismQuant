"""慢盘只有连续、可见且足量的同场盘口才能模拟穿透，估值独立于已实现收益。"""
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from quant_system.prediction.prediction_ledger import summarize_ledger_by_pillar
from quant_system.prediction.slow_lp_maker import step_slow_lp_paper_engine

_T0 = datetime(2026, 12, 12, tzinfo=timezone.utc)
_MARKET = {
    "id": "event", "conditionId": "condition", "question": "Will CPI fall?",
    "endDate": (_T0 + timedelta(days=20)).isoformat(), "liquidityNum": 80_000,
    "outcomePrices": ["0.50", "0.50"], "clobTokenIds": ["yes", "no"], "outcomes": ["Yes", "No"],
    "rewardsMaxSpread": 3.5, "rewardsMinSize": 1, "clobRewards": [{"rewardsDailyRate": 500}],
    "bestBid": .49, "bestAsk": .51,
}


def lp_books(token, at, bid, ask, *, capacity=200, **extra):
    """离线样本每轮用独立的两侧深度和收包时刻。"""
    stamp = at.timestamp()
    return {token: {
        "token_id": token, "market": "condition", "book_verified": True,
        "book_ts": stamp, "book_received_ts": stamp,
        "bids": [{"price": bid, "size": capacity}], "asks": [{"price": ask, "size": capacity}],
        **extra,
    }}


def _step(path, sec=0, bid=.49, ask=.51, *, mk=None, books=None, **kwargs):
    at = _T0 + timedelta(seconds=sec)
    return step_slow_lp_paper_engine(
        state_path=path, now=at, raw_markets_override=[_MARKET if mk is None else mk],
        clob_books_override=lp_books("yes", at, bid, ask) if books is None else books, **kwargs,
    )


@pytest.mark.parametrize("sec", [0, -1])
def test_replay_cannot_rewind_or_earn(tmp_path, sec):
    path = tmp_path / "state.json"
    _step(path)
    first = path.read_bytes()
    result = _step(path, sec, .43, .44)
    assert result["total_fills"] == result["lp_rewards_accrued_usd"] == 0
    assert path.read_bytes() == first


@pytest.mark.parametrize("change", [
    {"book_ts": None}, {"book_received_ts": None}, {"book_ts": _T0.timestamp() - 6},
    {"book_ts": _T0.timestamp()}, {"book_ts": _T0.timestamp() + 3},
    {"book_received_ts": _T0.timestamp() + 3}, {"book_received_ts": _T0.timestamp() + 1},
    {"timestamp": int((_T0.timestamp() + 3) * 1000)}, {"fetched_at_ts": _T0.timestamp() + 3},
    {"token_id": "no"}, {"asset_id": "no"}, {"market": "other"}, {"market": ""},
    {"book_verified": False}, {"book_source": "summary"}, {"best_ask": .42},
    {"bids": []}, {"asks": []}, {"asks": [{"price": .44, "size": 0}]},
    {"asks": [[.44, 25], [.44, 25]]}, {"asks": [[.44, "49.9999999999999999"]]},
])
def test_invalid_book_cancels_without_mark_or_rewards(tmp_path, change):
    path = tmp_path / "state.json"
    _step(path)
    books = lp_books("yes", _T0 + timedelta(seconds=2), .43, .44, **change)
    result = _step(path, 2, books=books)
    assert result["total_fills"] == result["total_pnl_usd"] == 0
    assert result["active_quotes"] == []
    assert _step(path, 60, .43, .44)["total_fills"] == 0


@pytest.mark.parametrize("change", [
    {"closed": True}, {"active": False}, {"enableOrderBook": False}, {"conditionId": "other"},
    {"outcomes": ["No", "Yes"]}, {"clobTokenIds": ["yes", "yes"]}, {"clobTokenIds": ["yes", "other"]},
])
def test_market_identity_and_ordering(tmp_path, change):
    path = tmp_path / "state.json"
    _step(path)
    result = _step(path, 60, .43, .44, mk={**_MARKET, **change})
    assert result["total_fills"] == result["lp_rewards_accrued_usd"] == 0
    assert not result["active_quotes"]


def test_summary_cannot_post_or_revive_old_orders(tmp_path):
    path = tmp_path / "state.json"
    assert not _step(path, books={})["active_quotes"]
    assert not _step(path, 60, books={"yes": {"best_bid": .49, "best_ask": .51}})["active_quotes"]
    _step(path, 120)
    state = json.loads(path.read_text(encoding="utf-8"))
    quote = state["positions"]["event"]["resting_quote"]
    quote.pop("book_ts", None)
    path.write_text(json.dumps(state), encoding="utf-8")
    assert _step(path, 180, .43, .44)["total_fills"] == 0


@pytest.mark.parametrize("buy", [True, False])
@pytest.mark.parametrize("cross_size,expected", [(0, 0), (29.99, 0), (30, 1)])
def test_only_strictly_crossed_depth_counts(tmp_path, buy, cross_size, expected):
    path = tmp_path / "state.json"
    quote = _step(path)["active_quotes"][0]
    at = _T0 + timedelta(seconds=60)
    books = lp_books("yes", at, .40, .60)
    limit = quote["bid_price" if buy else "ask_price"]
    levels = [[limit, 200]]
    if cross_size:
        sign = -1 if buy else 1
        levels += [[round(limit + sign * .01, 2), 20], [round(limit + sign * .02, 2), cross_size]]
    books["yes"]["asks" if buy else "bids"] = levels
    result = _step(path, 60, books=books)
    assert result["fills_this_cycle"] == expected
    if expected:
        fill = result["recent_fills"][0]
        assert fill["price"] == limit and fill["shares"] == 50
        assert fill["side"] == ("BUY_MAKER" if buy else "SELL_MAKER")


def test_unverified_live_transport_cannot_supply_synthetic_evidence(tmp_path):
    at = _T0 + timedelta(seconds=60)
    book = lp_books("yes", at, .43, .44, asset_id="yes", timestamp=int(at.timestamp() * 1000))
    del book["yes"]["book_verified"]
    client = SimpleNamespace(fetch_clob_books_batch=lambda *a, **kw: book)
    result = step_slow_lp_paper_engine(
        client=client, raw_markets_override=[_MARKET], state_path=tmp_path / "state.json", now=at,
    )
    assert not result["active_quotes"]


@pytest.mark.parametrize("total", [None, 17.5])
def test_estimates_and_fills_are_not_realized_or_settled(total):
    lp = {"pure_spread_pnl_usd": 15, "lp_rewards_accrued_usd": 2.5, "total_fills": 3, "total_pnl_usd": total}
    lp.update(venue="polymarket", execution_mode="paper", shadow_estimate_only=True, offline=True, updated_utc=_T0.isoformat())
    pillars = summarize_ledger_by_pillar({}, slow_lp_state=lp)["pillars"]
    slow = next(row for row in pillars if row["id"] == "SLOW_LP_MAKER")
    assert slow["realized_pnl_usd"] == slow["settled_count"] == 0
    assert slow["shadow_estimate_only"] and slow["simulated_fills"] == 3
    assert slow["estimated_total_pnl_usd"] == 17.5 and slow["estimated_rewards_usd"] == 2.5


@pytest.mark.parametrize("expected", [0, 1])
def test_cached_and_on_disk_inventory_agree(tmp_path, expected):
    path = tmp_path / "state.json"
    cached = _step(path)
    if expected:
        cached = _step(path, 60, .43, .44)
    saved = json.loads(path.read_text(encoding="utf-8"))
    for source in (saved, cached):
        pillars = summarize_ledger_by_pillar({}, slow_lp_state=source)["pillars"]
        slow = next(row for row in pillars if row["id"] == "SLOW_LP_MAKER")
        assert slow["open_count"] == expected
        assert slow["open_stake_usd"] == saved["inventory_notional_usd"]
        assert slow["realized_pnl_usd"] == 0
    assert "positions" not in cached


@pytest.mark.parametrize("later", [False, True])
def test_subsecond_source_has_to_follow_posting(tmp_path, later):
    path = tmp_path / "state.json"
    _step(path, .85)
    stamp = _T0.timestamp() + (.91 if later else .84)
    books = lp_books("yes", _T0 + timedelta(seconds=.95), .43, .44, book_ts=stamp)
    assert _step(path, .95, books=books)["total_fills"] == int(later)


@pytest.mark.parametrize("duplicate", [{"id": "other"}, {"conditionId": "other"}, {}])
def test_repeated_market_cannot_duplicate_depth(tmp_path, duplicate):
    result = step_slow_lp_paper_engine(
        state_path=tmp_path / "state.json", now=_T0, raw_markets_override=[_MARKET, {**_MARKET, **duplicate}],
        clob_books_override=lp_books("yes", _T0, .49, .51),
    )
    assert not result["active_quotes"]


def test_stale_or_unverified_book_cannot_revalue_existing_inventory(tmp_path):
    path = tmp_path / "state.json"
    _step(path)
    filled = _step(path, 60, .43, .44)
    future = lp_books("yes", _T0 + timedelta(seconds=431), .70, .71)
    result = _step(path, 430, books=future)
    assert result["total_pnl_usd"] == filled["total_pnl_usd"] < 0
    assert result["markout_summary"]["samples_5m"] == 0


@pytest.mark.parametrize("change", [
    {"acceptingOrders": False}, {"startDate": "2026-12-14T00:00:00Z"},
    {"updatedAt": "2026-12-14T00:00:00Z"}, {"endDate": "2026-12-31T00:00:00-04:60"},
])
def test_stop_matching_when_market_is_unavailable(tmp_path, change):
    path = tmp_path / "state.json"
    _step(path)
    result = _step(path, 60, .43, .44, mk={**_MARKET, **change})
    assert not result["active_quotes"] and result["total_fills"] == 0


@pytest.mark.parametrize("reward,earns", [
    ({"rewardsAmount": 500}, False),
    ({"rewardsDailyRate": 500, "startDate": "2026-12-13"}, False),
    ({"rewardsDailyRate": 500, "endDate": "2026-12-11"}, False),
    ({"rewardsDailyRate": 500, "endDate": "2026-12-12T00:00:30Z"}, False),
    ({"rewardsDailyRate": 500, "startDate": "2026-12-11", "endDate": None}, True),
])
def test_only_funded_days_earn_simulated_rewards(tmp_path, reward, earns):
    path = tmp_path / "state.json"
    mk = {**_MARKET, "clobRewards": [reward]}
    _step(path, mk=mk)
    result = _step(path, 60, mk=mk)
    assert (result["lp_rewards_accrued_usd"] > 0) == earns


def test_flat_expired_market_keeps_cash_once(tmp_path):
    path = tmp_path / "state.json"
    _step(path)
    _step(path, 60, .43, .44)
    _step(path, 200, .43, .44, quote_notional_usd=21.75)
    flat = _step(path, 260, .53, .54)
    assert flat["total_fills"] == 2 and not flat["inventory_count"]
    _step(path, 4200, .53, .54)
    for days in (21, 22):
        result = _step(path, days * 86400)
        assert result["pure_spread_pnl_usd"] == flat["pure_spread_pnl_usd"] == -1
        assert not json.loads(path.read_text(encoding="utf-8"))["positions"]


@pytest.mark.parametrize("age,expected", [(300, 1), (8 * 3600, 0)])
def test_delayed_marks_do_not_backfill_short_horizons(tmp_path, age, expected):
    path = tmp_path / "state.json"
    _step(path)
    _step(path, 60, .43, .44)
    marks = _step(path, 60 + age, .53, .54)["markout_summary"]
    assert marks["samples_5m"] == expected
    assert not marks["samples_1m"] and not marks["samples_1h"]


@pytest.mark.parametrize("buy", [True, False])
@pytest.mark.parametrize("shrink", [True, False])
def test_inventory_limit_is_not_raised_to_fit_order(tmp_path, buy, shrink):
    path = tmp_path / "state.json"
    _step(path, max_inventory_usd=75 if shrink else 5)
    result = _step(path, 60, *([.43, .44] if buy else [.56, .57]), max_inventory_usd=5)
    assert result["inventory_notional_usd"] <= 5


def test_two_markets_cannot_spend_the_same_inventory_limit(tmp_path):
    path = tmp_path / "state.json"
    other = {**_MARKET, "id": "other", "conditionId": "other", "clobTokenIds": ["yes2", "no2"]}
    for sec, bid, ask in [(0, .49, .51), (60, .43, .44)]:
        when = _T0 + timedelta(seconds=sec)
        books = {**lp_books("yes", when, bid, ask), **lp_books("yes2", when, bid, ask, market="other")}
        result = step_slow_lp_paper_engine(
            state_path=path, now=when, raw_markets_override=[_MARKET, other],
            clob_books_override=books, max_inventory_usd=30,
        )
    assert 0 < result["inventory_notional_usd"] <= 30


def test_rewinding_or_mixing_sources_cannot_reveal_persisted_fill(tmp_path):
    path = tmp_path / "state.json"
    _step(path)
    assert _step(path, 60, .43, .44)["inventory_count"] == 1
    before = path.read_bytes()
    later = _T0 + timedelta(seconds=200)
    other = SimpleNamespace(fetch_clob_books_batch=lambda *a, **kw: lp_books("yes", later, .65, .66))
    for result in (_step(path, 30), step_slow_lp_paper_engine(
        state_path=path, now=later, raw_markets_override=[_MARKET], client=other,
    )):
        assert not result["ok"] and not result["total_fills"]
        assert not result["recent_fills"] and not result["inventory_count"]
        assert path.read_bytes() == before


@pytest.mark.parametrize("extra", [
    {"ok": False}, {"execution_mode": "live"}, {"venue": "other"}, {"shadow_estimate_only": False},
    {"updated_utc": "2999-01-01T00:00:00Z"}, {"updated_utc": "2026-12-12T00:00:00-04:60"},
])
def test_invalid_summary_is_not_consumed(tmp_path, extra):
    path = tmp_path / "state.json"
    _step(path)
    cached = _step(path, 60, .43, .44)
    pillars = summarize_ledger_by_pillar({}, slow_lp_state={**cached, **extra})["pillars"]
    slow = next(row for row in pillars if row["id"] == "SLOW_LP_MAKER")
    assert not slow["simulated_fills"] and not slow["estimated_total_pnl_usd"]
