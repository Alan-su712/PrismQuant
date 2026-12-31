"""离线回放衍生品定价、盘口选边和纸面付款。"""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.prediction import deribit_options_pricer as der
from quant_system.prediction import polymarket_client as pm
from quant_system.prediction import prediction_ledger
from quant_system.prediction.prediction_ledger import PredictionPaperLedger


NOW = datetime(2026, 12, 2, 4, 0, 0, 123456, tzinfo=timezone.utc)


def add_synthetic_books(scan, now):
    """给只关注风险额度的旧用例补齐本次动作对应的合成盘口，绝不标为正式证据。"""
    scan["generated_utc"] = now.isoformat()
    for row in scan["rows"]:
        side = row["action"].split("_")[-1].lower()
        price = row["entry_price_prob"]
        row.update(event_id="event-" + row["market_id"], condition_id=row["market_id"],
                   book_token_id=side, book_market=row["market_id"], book_verified=False,
                   clob_token_yes="yes", clob_token_no="no", book_ts=now.timestamp() - 2,
                   book_received_ts=now.timestamp() - 1)
        row["clob_bids_" + side] = [{"price": price - 0.01, "size": 300}]
        row["clob_asks_" + side] = [{"price": price, "size": 300}]


@pytest.fixture
def ledger(tmp_path):
    return PredictionPaperLedger(ledger_path=tmp_path / "paper.json", initial_capital=1000.)


@pytest.fixture
def scan(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(der, "datetime", Clock)
    monkeypatch.setattr(prediction_ledger, "datetime", Clock)
    monkeypatch.setattr(pm, "time", SimpleNamespace(time=lambda: NOW.timestamp() - 0.1))
    end = NOW + timedelta(days=9)
    rows = [{"instrument_name": f"BTC-{end.strftime('%d%b%y').upper()}-{k}-C", "mark_iv": iv,
             "underlying_price": 60000.}
            for k, iv in [(50000, 72.), (55000, 62.), (58000, 56.), (60000, 52.), (65000, 50.), (70000, 54.)]]
    surface = der.build_deribit_surface_from_rows("BTC", rows, now=NOW)
    monkeypatch.setattr(der, "fetch_deribit_option_surface", lambda c, **kw: surface if c == "BTC" else None)
    monkeypatch.setattr(der, "estimate_causal_realized_vol", lambda *a, **kw: None)

    def run(anchor=.75, amount=100., extra=None, no_bid=False, override=False, **kw):
        market = dict(id="m", question="Will Bitcoin be above $65,000 on December 11?", endDate=end.isoformat(),
                      outcomePrices=[anchor, 1-anchor], clobTokenIds=["y", "n"], liquidityNum=50000.,
                      eventId="ev", conditionId="cd", outcomes=["Yes", "No"])
        monkeypatch.setattr(pm, "make_json_transport", lambda **opts: lambda *a: json.dumps([market]).encode())
        client = pm.PolymarketClient()
        asks = [{"price": .5, "size": amount}]
        if extra:
            asks.append({"price": extra, "size": 100.})
        book = client._normalize_clob_book("n", dict(
            asset_id="n", market="cd", timestamp=str(int(NOW.timestamp() * 1000) - 300),
            asks=asks, bids=[] if no_bid else [{"price": .48, "size": 500.}],
        ))
        monkeypatch.setattr(client, "fetch_clob_books_batch", lambda *a, **k: {"n": book})
        return der.scan_deribit_crypto_strike_opportunities(
            client=client, persist=False, clob_books_override={"n": book} if override else None, **kw)

    return run


@pytest.mark.parametrize("anchor", [.51, .75])
def test_selected_no_book_is_the_anchor(scan, ledger, anchor):
    result = scan(anchor)
    row = result["rows"][0]
    assert row["action"] == "BET_NO"
    assert der.execute_deribit_surface_paper_entries(result, ledger)
    pos = ledger.state["positions"][0]
    assert pos["book_verified"] and pos["mid_market_prob_side"] == .49
    assert pos["calibrated_prob_side"] == round(min(.98, .78 * row["deribit_prob_no"] + .22 * .49), 4)
    assert pos["stake_usd"] == 40.


@pytest.mark.parametrize("case", ["probe", "almost", "slip", "fee", "missing_bid", "wrong_token",
                                  "wrong_condition", "missing_clock", "late", "stale", "early", "missing_depth"])
def test_execution_refuses_unproven_fill(scan, ledger, case):
    result = scan(amount=79.9999 if case == "almost" else 60.,
                  extra=.7 if case == "slip" else (.52 if case == "fee" else None),
                  no_bid=case == "missing_bid")
    row = result["rows"][0]
    if case == "fee":
        row["effective_min_edge_pct"] = row["net_edge_pct"] - .1
    if case not in {"probe", "almost", "slip", "fee", "missing_bid"}:
        row["clob_asks_no"][0]["size"] = 100.
    row.update({
        "wrong_token": {"clob_token_no": "other"}, "wrong_condition": {"condition_id": "other"},
        "missing_clock": {"book_ts": None}, "late": {"book_received_ts": NOW.timestamp() + .000001},
        "stale": {"book_ts": NOW.timestamp() - 5.000001}, "missing_depth": {"clob_asks_no": []},
    }.get(case, {}))
    if case == "early":
        result["generated_utc"] = (NOW + timedelta(microseconds=1)).isoformat()
    assert not der.execute_deribit_surface_paper_entries(result, ledger)
    assert not ledger.state["positions"]


@pytest.mark.parametrize("scale,amount", [(1., 40.), (.5, 20.)])
def test_final_stake_drives_cost_and_slippage(scan, ledger, scale, amount):
    result = scan(amount=60., extra=.52)
    placed = der.execute_deribit_surface_paper_entries(result, ledger, brier_kelly_mult=scale)
    pos = ledger.state["positions"][0]
    # 扣 0.02 固定额，第一档 60 份花 30.9375，第二档余款 9.0425 只能再付 16.8829 份。
    effective = .5 if amount == 20. else (30. + 16.8829 * .52) / 76.8829
    assert pos["stake_usd"] == amount and pos["entry_prob"] == round(effective, 4)
    assert pos["entry_slippage_bps"] == pytest.approx((effective/.5 - 1.)*10000)
    if amount == 40.:
        assert pos["shares"] == 76.8829 and pos["fee_usd"] == pytest.approx(.9375 + .26337)
    assert pos["gas_usd"] + pos["fee_usd"] + pos["net_stake_usd"] <= amount + 1e-10
    assert placed[0]["net_edge_pct"] < result["rows"][0]["net_edge_pct"] or scale < 1.


def test_override_only_permits_diagnostic_replay(scan, ledger):
    result = scan(override=True, now=NOW)
    assert not result["rows"][0]["book_verified"]
    assert not der.execute_deribit_surface_paper_entries(result, ledger)
    assert der.execute_deribit_surface_paper_entries(result, ledger, now=NOW)
    assert not ledger.state["positions"][0]["book_verified"]


@pytest.mark.parametrize("prob,fraction,scale,equity,suggested,paid", [
    (.63, .05, 1., 1000., 17.3, 17.3), (.63, .08, 1., 1000., 27.6, 27.6),
    (.63, .25, 1., 1000., 86.3, 86.3), (.63, .25, .5, 1000., 86.3, 43.15),
    (.63, .25, 1., 900., 86.3, 77.67), (.85, .25, 1., 1000., 200., 200.),
    (.85, .25, 1., 900., 200., 180.),
])
def test_touch_paper_sizing(scan, ledger, monkeypatch, prob, fraction, scale, equity, suggested, paid):
    market = dict(id="m", question="Will Bitcoin reach $65,000 on December 11?",
                  endDate=(NOW + timedelta(days=9)).isoformat(), outcomePrices=[.51, .49],
                  clobTokenIds=["y", "n"], liquidityNum=50000., eventId="ev", conditionId="cd",
                  outcomes=["Yes", "No"])
    price = der.price_crypto_strike_from_surface
    monkeypatch.setattr(der, "price_crypto_strike_from_surface",
                        lambda **kw: dict(price(**kw), prob_no=prob, prob_yes=1 - prob))
    result = scan(amount=500., raw_markets_override=[market], now=NOW, min_edge_pct=5., kelly_fraction=fraction)
    row = result["rows"][0]
    assert row["payoff_type"] == "TOUCH_UP" and row["action"] == "BET_NO"
    # 含费单价 0.515625，校准概率 0.5992 时半凯利应为 8.63%。
    assert row["suggested_stake_usd"] == suggested
    assert row["paper_event_cap"] == .20
    ledger.state["equity_usd"] = equity
    placed = der.execute_deribit_surface_paper_entries(result, ledger, now=NOW, brier_kelly_mult=scale)
    assert placed[0]["stake_usd"] == ledger.state["positions"][0]["stake_usd"] == paid


def test_touch_paper_portfolio_limits():
    def remaining(positions, mode="DERIBIT_SURFACE", payoff="TOUCH_UP"):
        return prediction_ledger.check_correlated_exposure_cap(
            positions, underlying_symbol="BTCUSDT", side="YES", end_date="2026-12-11T00:00:00Z",
            stake_usd=200., initial_capital=1000., equity_usd=1000., entry_mode=mode, payoff_type=payoff,
        )["adjusted_stake_usd"]

    def held(symbol, side, stake):
        return dict(underlying_symbol=symbol, side=side, stake_usd=stake, payoff_type="TOUCH_UP",
                    end_date="2026-12-11T00:00:00Z")

    assert remaining([held("BTCUSDT", "YES", 10.)]) == 0.
    assert remaining([held("BTCUSDT", "NO", 90.)]) == 110.
    assert remaining([held("ETHUSDT", "YES", 200.)]) == 100.
    assert remaining([held("ETHUSDT", "YES", 180.), held("SOLUSDT", "NO", 160.)]) == 60.
    assert remaining([], mode="MANUAL_EVENT_CARD") == remaining([], payoff="EURO_ABOVE") == 60.
