"""合成档位、报价时点与账本，核对实际下单量和扣费。"""
from datetime import datetime, timedelta, timezone

import pytest

from quant_system.prediction import auto_runner as ar
from quant_system.prediction import calibration_engine as cal
from quant_system.prediction import prediction_ledger as pl
from quant_system.prediction.fee_model import buy_from_asks
from tests.quant_system.prediction_evidence import maker_frame

NOW = datetime(2024, 1, 1, 0, 2, 30, tzinfo=timezone.utc)


@pytest.mark.parametrize("p", [.005, .007, .97, .98, .99, .992, .995])
@pytest.mark.parametrize("amount", [1.999, 12.00])
def test_no_synthetic_entry_price_or_budget_expansion(tmp_path, p, amount):
    ledger = pl.PredictionPaperLedger(tmp_path / "paper.json")
    got = ledger.place_paper_bet(market_id="m", question="合成", side="YES", entry_prob=p,
                                 calibrated_prob_side=.992, stake_usd=amount, now=NOW)
    assert got["ok"]
    pos = got["position"]
    assert pos["entry_prob"] == p and pos["calibrated_prob_side"] == .992
    assert pos["stake_usd"] == (1.99 if amount < 2 else 12)
    assert pos["net_stake_usd"] == pytest.approx(pos["shares"] * p)
    assert pos["net_stake_usd"] + pos["gas_usd"] + pos["fee_usd"] <= amount + 1e-10


@pytest.mark.parametrize("field", ["entry_prob", "calibrated_prob_side", "stake_usd", "gas_usd"])
@pytest.mark.parametrize("bad", [True, None, -1, float("inf")])
def test_invalid_paper_input_cannot_be_converted_or_repriced(tmp_path, field, bad):
    ledger = pl.PredictionPaperLedger(tmp_path / "paper.json")
    values = dict(market_id="m", question="合成", side="YES", entry_prob=.52,
                  calibrated_prob_side=.7, stake_usd=4., now=NOW)
    values[field] = bad
    assert not ledger.place_paper_bet(**values)["ok"]
    assert not ledger.state["positions"]


def _scanned(side="YES"):
    row = maker_frame(150, bid=.58, ask=.60, size=3., prob=.86 if side == "YES" else .14)
    book = row["clob_book_yes"]
    book["asks"].append({"price": .61, "size": 100.})
    if side == "NO":
        row["clob_book_no"] = row.pop("clob_book_yes")
        book["token_id"] = row["clob_token_no"]
        for key in ("clob_best_ask", "clob_best_bid"):
            row[key + "_no"] = row.pop(key + "_yes")
        row["market_prob_yes"] = .41
    row.update(action="BET_" + side, calibrated_prob_no=.86 if side == "NO" else .14,
               raw_model_prob_yes=row["calibrated_prob_yes"], market_prob_no=1 - row["market_prob_yes"],
               book_verified=True, book_ts=book["book_ts"], book_received_ts=book["book_received_ts"],
               outcome_yes="Up", outcome_no="Down", entry_price_prob=.6, suggested_stake_usd=20.,
               clob_depth_ok=True, entry_slippage_bps=0., net_edge_pct=21.,
               jury_verdict={"passed": True, "min_edge_required_pct": 1.5})
    return row


@pytest.fixture
def round_trip(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(pl, "datetime", Clock)
    cfg = ar.UserRuntimeConfig(prediction_auto_enabled=True, prediction_alpha_mode="legacy_5m_twap")
    path = tmp_path / "ledger.json"
    runner = ar.PredictionAutoRunner(ledger_path=path, scan_path=None, status_path=tmp_path / "status.json",
                                     snapshots_dir=tmp_path / "raw")

    def go(row, capital=1000.):
        cfg.prediction_paper_capital_usd = capital
        monkeypatch.setattr(ar, "scan_prediction_opportunities", lambda **kw: {"rows": [row]})
        out = runner.run_once(now=NOW, cfg=cfg)
        return out, pl.PredictionPaperLedger(path).state
    return go


@pytest.mark.parametrize("price,volume,next_price,expected", [
    (.68, 45, .69, 40.), (.70, 43, .72, 39.), (.71, 43, .72, 39.),
    (.74, 41, .76, 30.), (.75, 41, .76, 30.),
])
def test_final_depth_can_only_reduce_budget(round_trip, price, volume, next_price, expected):
    row = _scanned()
    row.update(clob_best_ask_yes=price, entry_price_prob=price, suggested_stake_usd=50.)
    row["jury_verdict"]["track"] = "CONVERGENCE_LOCK"
    row["clob_book_yes"].update(best_ask=price, asks=[
        {"price": price, "size": volume}, {"price": next_price, "size": 500.},
    ])
    _, state = round_trip(row)
    pos = state["positions"][0]
    assert pos["stake_usd"] == expected
    fill = buy_from_asks(expected, row["clob_book_yes"]["asks"], .02)
    assert pos["shares"] == fill["shares"] and pos["fee_usd"] == fill["fee_usd"]


@pytest.mark.parametrize("capital,expected", [(20., 0.), (49.99, 0.), (50., 2.), (100., 4.), (111.17, 4.44)])
def test_four_percent_is_a_ceiling_for_small_accounts(round_trip, capital, expected):
    result, state = round_trip(_scanned(), capital)
    assert sum(p["stake_usd"] for p in state["positions"]) == expected
    assert bool(result["entries"]) == bool(expected)


@pytest.mark.parametrize("side", ["YES", "NO"])
def test_entries_reprice_final_stake_and_pay_each_level_once(round_trip, side):
    row = _scanned(side)
    result, state = round_trip(row)
    assert result["entries"] and len(state["positions"]) == 1
    pos = state["positions"][0]
    fill = buy_from_asks(pos["stake_usd"], row["clob_book_" + side.lower()]["asks"], .02)
    assert fill["vwap_price"] > .6
    assert pos["shares"] == fill["shares"] and pos["fee_usd"] == fill["fee_usd"]
    assert pos["net_stake_usd"] == fill["net_stake_usd"]
    assert pos["entry_prob"] == round(fill["vwap_price"], 4) == result["entries"][0]["entry_prob"]
    assert pos["entry_slippage_bps"] == pytest.approx(fill["slippage_bps"])
    assert pos["execution_verified"] and pos["execution_side"] == side
    assert pos["execution_stake_usd"] == pos["stake_usd"]
    assert pos["clob_token_id"] == row["clob_token_" + side.lower()]
    assert pos["mid_market_prob_side"] == .59
    expected = 100 * (.86 - fill["vwap_price"] - (fill["fee_usd"] + .02) / fill["shares"])
    assert result["entries"][0]["net_edge_pct"] == pytest.approx(expected)
    assert not any(k in pos for k in ("_levels", "clob_book_yes", "clob_book_no"))


@pytest.mark.parametrize("case", [
    "token", "condition", "opposite", "future", "after_decision", "bad_stamp", "stale", "price",
    "close", "future_bar", "spot", "event", "received", "alias", "expired", "no_depth", "spread",
    "short", "jump", "fee", "unverified", "source", "window", "shift", "start", "swap",
])
def test_bad_provenance_or_final_price_cannot_take_cash(round_trip, case):
    row = _scanned()
    book = row["clob_book_yes"]
    ts = NOW.timestamp()
    if case in {"token", "condition", "future", "bad_stamp", "unverified", "source"}:
        book.update({
            "token": {"token_id": "down-m"}, "condition": {"market": "other"},
            "future": {"book_received_ts": ts + .001}, "bad_stamp": {"timestamp": "123"},
            "unverified": {"book_verified": False}, "source": {"book_source": "KLINE_PROXY"},
        }[case])
    elif case == "no_depth":
        del row["clob_book_yes"]
    elif case == "short":
        book["asks"].pop()
    elif case == "spread":
        book["bids"] = [{"price": .61, "size": 4.}]
    elif case == "jump":
        book["asks"][-1]["price"] = .85
    elif case == "fee":
        row.update(calibrated_prob_yes=.77, net_edge_pct=16., jury_verdict={"passed": True, "min_edge_required_pct": 15.})
    else:
        row.update({
            "opposite": {"clob_token_no": row["clob_token_yes"]},
            "after_decision": {"decision_ts": ts - .5}, "stale": {"book_ts": ts - 6},
            "price": {"price_verified": False}, "close": {"price_close_ms": int(ts*1000)},
            "future_bar": {"price_received_ms": ts*1000 + .5}, "spot": {"price_source": "PERPETUAL"},
            "event": {"event_verified": False}, "received": {"observed_ts": ts + 1},
            "alias": {"clob_best_ask_yes": .61}, "expired": {"end_date": (NOW + timedelta(seconds=39)).isoformat()},
            "window": {"short_interval_sec": 900}, "shift": {"event_start_utc": (NOW-timedelta(seconds=100)).isoformat()},
            "start": {"event_start_utc": None}, "swap": {"venue": "other"},
        }[case])
    result, state = round_trip(row)
    assert not result["entries"] and not state["positions"] and state["cash_usd"] == 1000.


@pytest.mark.parametrize("bad", [
    "price_source", "decision_ts", "event_verified", "price_verified", "execution_verified", "execution_side",
    "execution_stake_usd", "execution_price", "clob_token_id", "book_received_ts", "price_received_ms",
    "shares", "fee_usd", "gas_usd", "net_stake_usd", "fee_coefficient", "fee_source", "fee_verified",
    "payout_usd", "pnl_usd", "fee_per_share_usd", "fee_rate", "entry_slippage_bps",
])
def test_official_short_record_cannot_lose_execution_binding(round_trip, bad):
    _, state = round_trip(_scanned())
    rec = state["positions"][0]
    settled = NOW + timedelta(minutes=6)
    rec.update(resolution_method="POLYMARKET_GAMMA_OFFICIAL", resolution_verified=True,
               payout_usd=round(rec["shares"], 2), pnl_usd=round(round(rec["shares"], 2)-rec["stake_usd"], 2),
               resolution_received_utc=settled.isoformat(), settlement_type="BINARY_EXPIRY",
               expiry_outcome_won=True, outcome_won=True, settled_utc=settled.isoformat(),
               model_brier=round((rec["calibrated_prob_side"]-1)**2, 4),
               market_brier=round((rec["mid_market_prob_side"]-1)**2, 4))
    assert cal.official_binary_evidence(rec)
    assert not cal.official_binary_evidence({**rec, bad: None})
    assert not cal.official_binary_evidence({**rec, "payout_usd": 999.})
    assert not cal.official_binary_evidence({**rec, "pnl_usd": 999.})


@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("loss", [True, False])
def test_mark_and_stop_are_visible_before_next_entry(tmp_path, monkeypatch, stop, loss):
    from types import SimpleNamespace

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return tick.astimezone(tz)

    tick = NOW
    monkeypatch.setattr(pl, "datetime", Clock)
    cfg = ar.UserRuntimeConfig(prediction_auto_enabled=True, prediction_alpha_mode="legacy_5m_twap",
                               prediction_daily_loss_cap_pct=1., prediction_allow_mid_sl=stop)
    row = _scanned()
    book = dict(row["clob_book_yes"])
    bid = .10 if loss else .58
    book.update(best_bid=bid, bids=[{"price": bid, "size": 100.}])
    path = tmp_path / "ledger.json"
    runner = ar.PredictionAutoRunner(ledger_path=path, scan_path=None, status_path=tmp_path / "status.json",
                                     snapshots_dir=tmp_path / "raw",
                                     client=SimpleNamespace(fetch_clob_book=lambda *a, **kw: book))
    monkeypatch.setattr(ar, "scan_prediction_opportunities", lambda **kw: {"rows": [row]})
    assert len(runner.run_once(now=tick, cfg=cfg)["entries"]) == 1
    row = _scanned("NO")
    row.update(market_id="n", condition_id="c-n", event_id="e-n", clob_token_yes="yes-n",
               clob_token_no="no-n", underlying_symbol="ETHUSDT")
    row["clob_book_no"].update(token_id="no-n", market="c-n")
    tick += timedelta(seconds=1)
    result = runner.run_once(now=tick, cfg=cfg)
    assert bool(result["early_exits"]) == (stop and loss)
    assert result["daily_loss_halted"] is loss
    assert bool(result["entries"]) is not loss
    assert (result["daily_pnl_usd"] <= -10.) is loss


@pytest.mark.parametrize("offset", [-1, 0, 1, 60_000_000, None])
def test_unseen_profit_cannot_release_drawdown(offset):
    losses = [{"pnl_usd": -22., "settled_utc": (NOW - timedelta(seconds=i)).isoformat()} for i in (30, 20)]
    stamp = ((NOW + timedelta(microseconds=offset)).astimezone(timezone(timedelta(hours=-8))).isoformat()
             if offset is not None else "2024-01-01T00:02:30")
    guard = ar.compute_loss_streak_guard({"settled": [*losses, {"pnl_usd": 18., "settled_utc": stamp}]}, now=NOW)
    seen = offset is not None and offset <= 0
    assert guard["in_cooldown"] is not seen
    assert guard["rolling_15m_pnl_usd"] == (-26. if seen else -44.)
    assert guard["daily_pnl_usd"] == (-26. if seen else -44.)
    assert guard["evidence_valid"] is seen


@pytest.mark.parametrize("pillar", ["LEGACY_5M", "DERIBIT_SURFACE"])
def test_no_inferred_or_zero_cost_sample_in_calibration(pillar):
    from tests.quant_system.prediction_evidence import official_evidence

    rec = {**official_evidence(1, NOW, pillar=pillar), "calibrated_prob_side": .7,
           "mid_market_prob_side": .5, "model_brier": .09, "market_brier": .25}
    assert cal.official_binary_evidence(rec)
    assert not cal.official_binary_evidence({**rec, "strategy_pillar_inferred": True})
    assert not cal.official_binary_evidence({**rec, "clob_token_no": None})
    rec.update(fee_usd=0., net_stake_usd=9.98, shares=9.98/.51)
    payout = round(rec["shares"], 2)
    rec.update(payout_usd=payout, pnl_usd=round(payout-10., 2))
    assert not cal.official_binary_evidence(rec)


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("delay,expiry,ok", [(5, 15, True), (5.001, 15, False), (2, 2, False)])
def test_final_save_rechecks_market_and_book_time(tmp_path, monkeypatch, side, delay, expiry, ok):
    from quant_system.prediction.fee_model import sell_to_bids
    from tests.quant_system.prediction_evidence import paper_book

    class Clock(datetime):
        point = NOW

        @classmethod
        def now(cls, tz=None):
            return cls.point.astimezone(tz)

    def authorize():
        Clock.point += timedelta(seconds=delay)

    monkeypatch.setattr(pl, "datetime", Clock)
    ledger = pl.PredictionPaperLedger(tmp_path / "paper.json")
    book = dict(paper_book("up", "c", .49, .51), book_ts=NOW.timestamp(), book_received_ts=NOW.timestamp())
    contract = {
        **{k: book[k] for k in ("book_verified", "book_source", "book_ts", "book_received_ts")},
        "entry_mode": "MANUAL_EVENT_CARD", "venue": "polymarket", "condition_id": "c",
        "clob_token_yes": "up", "clob_token_no": "down", "clob_token_id": "up",
        "end_date": (NOW + timedelta(seconds=expiry)).isoformat(),
    }
    opening = ledger.place_paper_bet(
        market_id="m", side="YES", question="测试", stake_usd=10., entry_prob=.51,
        calibrated_prob_side=.65, extra_meta=contract, execution_book=book,
        commit_guard=authorize if side == "buy" else None,
    )
    if side == "buy":
        result = opening
    else:
        pos = opening["position"]
        fill = sell_to_bids(pos["shares"], book["bids"])
        result = ledger.close_position_early(
            market_id="m", exit_prob=.49, expected_position=pos, commit_guard=authorize,
            execution_fill={**fill, "book_ts": NOW.timestamp()},
        )
    assert Clock.point == NOW + timedelta(seconds=delay)
    assert result["ok"] is ok
    expected = int(ok if side == "buy" else not ok)
    for state in (ledger.state, pl.PredictionPaperLedger(ledger.path).state):
        assert len(state["positions"]) == expected
        assert len(state["settled"]) == int(side == "sell" and ok)
        if not ok:
            assert state["cash_usd"] == (1000 if side == "buy" else 990)
