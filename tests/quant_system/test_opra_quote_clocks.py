"""仅用合成的嘉信回包验证双时钟、延迟标志与独立接收凭据。"""
from datetime import datetime, timedelta, timezone

import pytest

from quant_system.options import schwab_chain as chain
from quant_system.options.opra import eligible_snapshot

CAPTURE = datetime(2024, 6, 12, 19, 51, 0, 125000, tzinfo=timezone.utc)
CLOSE = CAPTURE.replace(hour=20, minute=0, microsecond=0)
QUOTE_MS = int(CAPTURE.timestamp() * 1000) - 1000
DAY = str(CAPTURE.date())


def payload():
    data = {"symbol": "SPY", "isDelayed": False, "underlyingPrice": 100, "status": "SUCCESS",
            "underlying": {"symbol": "SPY", "quoteTime": QUOTE_MS}}
    for side in ("PUT", "CALL"):
        book = data[side.lower() + "ExpDateMap"] = {}
        for dte in (30, 93):
            expiry = CAPTURE.date() + timedelta(days=dte)
            leg = dict(symbol=f"SPY   {expiry:%y%m%d}{side[0]}00100000", putCall=side, strikePrice=100,
                       daysToExpiration=dte, bid=2, ask=3, multiplier=100, nonStandard=False,
                       volatility=23, quoteTimeInLong=QUOTE_MS, gamma=0.02, totalVolume=20,
                       delta=-0.25 if side == "PUT" else 0.25, openInterest=300)
            book[f"{expiry}:{dte}"] = {"100": [leg]}
    return data


def snapshot(frame):
    return chain._snapshot_record(frame, "SPY", DAY, "schwab_opra_live", CLOSE)


def test_standard_and_matching_aliases():
    data = payload()
    frame = chain.parse_schwab_chain(data, CAPTURE.isoformat())
    original = snapshot(frame)
    assert original["quality"] == "verified"
    assert not eligible_snapshot(original, "SPY", DAY, CAPTURE)
    assert eligible_snapshot(original, "SPY", DAY, CAPTURE + timedelta(seconds=1))
    data["underlying"].update(quoteTimeInLong=QUOTE_MS, isDelayed=False)
    data.update(received_ts=CAPTURE.isoformat(), available_ts=QUOTE_MS, available_date=DAY)
    leg = next(iter(data["callExpDateMap"].values()))["100"][0]
    leg.update(quoteTime=QUOTE_MS, delayed=False)
    assert snapshot(chain.parse_schwab_chain(data, CAPTURE.isoformat())) == original


@pytest.mark.parametrize("where,extra", [
    ("chain", {"delayed": True}),
    ("spot", {"isDelayed": True}),
    ("contract", {"delayed": True}),
    ("contract", {"isDelayed": 0}),
    ("spot", {"quoteTimeInLong": QUOTE_MS - 1}),
    ("contract", {"quoteTime": QUOTE_MS + 1}),
    ("contract", {"quoteTimeInLong": f"{QUOTE_MS}.00001"}),
    ("contract", {"quoteTime": QUOTE_MS, "quoteTimeInLong": None}),
    ("chain", {"available_date": "2024-06-13"}),
    ("spot", {"received_ts": "2024-06-12T19:51:00.125000001Z"}),
    ("contract", {"available_ts": (QUOTE_MS + 1000) * 10**6 + 1}),
    ("chain", {"received_ts": True}),
    ("spot", {"available_ts": "bad"}),
])
def test_inconsistent_response(where, extra):
    data = payload()
    leg = next(iter(data["callExpDateMap"].values()))["100"][0]
    {"chain": data, "spot": data["underlying"], "contract": leg}[where].update(extra)
    assert not snapshot(chain.parse_schwab_chain(data, CAPTURE.isoformat())).get("opra_proof")


def test_no_quote_alias_replacing_required_contract_clock():
    data = payload()
    leg = next(iter(data["callExpDateMap"].values()))["100"][0]
    leg["quoteTime"] = leg.pop("quoteTimeInLong")
    assert not snapshot(chain.parse_schwab_chain(data, CAPTURE.isoformat())).get("opra_proof")


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_receipt_must_precede_actual_close(offset):
    capture = CLOSE - timedelta(seconds=60)
    data = payload()
    frame = chain.parse_schwab_chain(data, capture.isoformat())
    frame["quote_ms"] = frame["spot_quote_ms"] = int(capture.timestamp() * 1000) - 1000
    row = snapshot(frame)
    assert row["quality"] == "verified"
    received = int(CLOSE.timestamp()) * 1000 + offset
    frame["received_ts"] = row["received_ts"] = received
    assert bool(snapshot(frame).get("opra_proof")) == (offset < 0)
    assert eligible_snapshot(row, "SPY", DAY, CLOSE) == (offset < 0)


def test_expired_by_one_nanosecond():
    frame = chain.parse_schwab_chain(payload(), CAPTURE.isoformat())
    frame["quote_ms"] = int(CAPTURE.timestamp() * 1000) - 300_000
    row = snapshot(frame)
    assert row["quality"] == "verified"
    frame["captured_utc"] = row["captured_utc"] = "2024-06-12T19:51:00.125000001Z"
    assert not snapshot(frame).get("opra_proof")
    assert not eligible_snapshot(row, "SPY", DAY, CLOSE)


@pytest.mark.parametrize("field", ["bid", "gamma", "volume", "open_interest", "iv"])
def test_booleans_are_not_archive_prices_or_exposures(field):
    frame = chain.parse_schwab_chain(payload(), CAPTURE.isoformat())
    frame[field] = True
    assert not snapshot(frame).get("opra_proof")


@pytest.mark.parametrize("extra", [
    {"received_ts": "2024-06-12T19:44:59.999Z"},
    {"received_ts": QUOTE_MS - 1},
    {"bidSize": 0},
    {"askSize": -1},
    {"askPrice": 1.0},
    {"bidPrice": 4.0},
])
def test_bad_contract_evidence(extra):
    data = payload()
    leg = next(iter(data["callExpDateMap"].values()))["100"][0]
    leg.update(extra)
    assert not snapshot(chain.parse_schwab_chain(data, CAPTURE.isoformat())).get("opra_proof")


@pytest.mark.parametrize("field", ["isDelayed", "delayed"])
def test_archive_cannot_override_delayed_flag(field):
    frame = chain.parse_schwab_chain(payload(), CAPTURE.isoformat())
    row = snapshot(frame)
    frame[field] = row[field] = True
    assert not snapshot(frame).get("opra_proof")
    assert not eligible_snapshot(row, "SPY", DAY, CLOSE)


def test_packet_cannot_arrive_before_an_option_it_contains():
    data = payload()
    data["underlying"]["quoteTime"] = QUOTE_MS - 1000
    data["received_ts"] = QUOTE_MS - 1
    assert not snapshot(chain.parse_schwab_chain(data, CAPTURE.isoformat())).get("opra_proof")


@pytest.mark.parametrize("age", [299999, 300000, 300001])
def test_independent_clock_uses_exact_age(age):
    frame = chain.parse_schwab_chain(payload(), CAPTURE.isoformat())
    frame["quote_ms"] = int(CAPTURE.timestamp()*1000) - age
    frame["received_ts"] = int(CAPTURE.timestamp()*1000)
    assert bool(snapshot(frame).get("opra_proof")) == (age <= 300000)


def test_observed_clock_cannot_hide_an_expired_quote():
    frame = chain.parse_schwab_chain(payload(), CAPTURE.isoformat())
    frame["quote_ms"] = int(CAPTURE.timestamp()*1000) - 300000
    row = snapshot(frame)
    assert eligible_snapshot(row, "SPY", DAY, CLOSE)
    row["opra_proof"]["observed"] = "2024-06-12T19:51:00.126"
    assert not eligible_snapshot(row, "SPY", DAY, CLOSE)


def test_remote_strikes_do_not_change_atm_term():
    raw = payload()
    for side in ("put", "call"):
        near, far = raw[side + "ExpDateMap"].values()
        near["100"][0]["volatility"] = 24
        far["100"][0]["volatility"] = 20
    old = snapshot(chain.parse_schwab_chain(raw, CAPTURE.isoformat()))
    assert old["term_ratio_30_90"] == pytest.approx(1.2)
    expiry = CAPTURE.date() + timedelta(days=93)
    for strike in (120, 130):
        far[str(strike)] = [dict(far["100"][0], strikePrice=strike, volatility=60,
                                 symbol=f"SPY   {expiry:%y%m%d}C{strike*1000:08d}")]
    more = snapshot(chain.parse_schwab_chain(raw, CAPTURE.isoformat()))
    assert more["n_contracts"] == 6
    assert more["term_ratio_30_90"] == pytest.approx(old["term_ratio_30_90"])


def test_uneven_strikes_keep_both_sides_at_half():
    raw = payload()
    far = list(raw["callExpDateMap"].values())[1]
    far["100"][0]["volatility"] = 33
    expiry = CAPTURE.date() + timedelta(days=93)
    for strike in (101, 102, 103):
        far[str(strike)] = [dict(far["100"][0], strikePrice=strike,
                                 symbol=f"SPY   {expiry:%y%m%d}C{strike*1000:08d}")]
    row = snapshot(chain.parse_schwab_chain(raw, CAPTURE.isoformat()))
    assert row["quality"] == "verified" and row["n_contracts"] == 7
    assert row["iv_90d"] == pytest.approx(0.28)


@pytest.mark.parametrize("value", [0.009, 5.01, 6.0])
def test_summary_cannot_exceed_contract_iv_range(value):
    row = snapshot(chain.parse_schwab_chain(payload(), CAPTURE.isoformat()))
    row.update(iv_30d=value, term_ratio_30_90=value / row["iv_90d"])
    assert not eligible_snapshot(row, "SPY", DAY, CLOSE)


@pytest.mark.parametrize("value", [-5.0, 5.0])
def test_summary_skew_cannot_exceed_leg_difference(value):
    row = snapshot(chain.parse_schwab_chain(payload(), CAPTURE.isoformat()))
    row["skew_25d"] = value
    assert not eligible_snapshot(row, "SPY", DAY, CLOSE)


@pytest.mark.parametrize("release", ["2024-06-12T19:51:00.125000001Z",
                                      int(CAPTURE.timestamp()*1000)*10**6+1])
def test_raw_available_clock_must_not_hide_expiry(release):
    frame = chain.parse_schwab_chain(payload(), CAPTURE.isoformat())
    frame["quote_ms"] = int(CAPTURE.timestamp()*1000) - 300000
    row = snapshot(frame)
    assert eligible_snapshot(row, "SPY", DAY, CLOSE)
    row["available_ts"] = release
    assert not eligible_snapshot(row, "SPY", DAY, CLOSE)
