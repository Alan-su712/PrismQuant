"""隔离的收盘采集反例。只用内存客户端、合成双边报价和临时专表。"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.broker import schwab_oauth
from quant_system.options import schwab_chain as chain
from quant_system.research_os import data_warehouse as wh, opra_defense


@pytest.fixture
def batch(monkeypatch, tmp_path):
    state = SimpleNamespace(now=datetime(2024, 6, 12, 19, 51, 0, 125000, tzinfo=timezone.utc),
                            events=[], db=tmp_path / "local.duckdb", raw=tmp_path / "raw", close=101.)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return state.now.astimezone(tz)

    def daily(symbol, **kwargs):
        state.events.append(("日线", symbol))
        state.daily_args = kwargs
        state.now += timedelta(milliseconds=1)
        ts = int((state.now - timedelta(days=1)).timestamp()) * 1000
        bar = dict(datetime=ts, open=100, high=110, low=90, close=state.close, volume=12)
        return SimpleNamespace(status_code=200, json=lambda: {"symbol": symbol, "candles": [bar]})

    def quote(symbol, **kwargs):
        state.events.append(("期权", symbol))
        state.now += timedelta(milliseconds=5)
        ms = int(state.now.timestamp() * 1000) - 1
        body = dict(symbol=symbol, underlyingPrice=100, isDelayed=False,
                    underlying={"symbol": symbol, "quoteTime": ms})
        for side in ("CALL", "PUT"):
            book = body[side.lower() + "ExpDateMap"] = {}
            for dte in (30, 90):
                expiry = state.now.date() + timedelta(days=dte)
                leg = dict(symbol=f"{symbol:6s}{expiry:%y%m%d}{side[0]}00100000", putCall=side,
                           strikePrice=100, daysToExpiration=dte, bid=2, ask=3, multiplier=100,
                           nonStandard=False, volatility=23, quoteTimeInLong=ms, gamma=.02,
                           totalVolume=20, delta=-.25 if side == "PUT" else .25, openInterest=300)
                book[f"{expiry}:{dte}"] = {"100": [leg]}
        return SimpleNamespace(status_code=200, json=lambda: body)

    state.client = SimpleNamespace(Options=SimpleNamespace(StrikeRange=SimpleNamespace(ALL=1)),
                                   get_price_history_every_day=daily, get_option_chain=quote)
    monkeypatch.setattr(schwab_oauth, "client", lambda: state.client)
    monkeypatch.setattr(schwab_oauth, "reset_client", lambda: None)
    monkeypatch.setattr(chain, "datetime", Clock)
    monkeypatch.setattr(wh, "_receipt_ns",
                        lambda: int(state.now.timestamp()) * 10**9 + state.now.microsecond * 1000 + 123)

    def collect(symbols=("SPY",), strikes=None, persist=True):
        return chain.collect_live_option_snapshots(symbols, strikes, state.raw,
                                                   persist_warehouse=persist, warehouse_db_path=state.db)

    state.collect = collect
    return state


def test_each_daily_receipt_precedes_its_own_quote_and_first_version_stays(batch):
    rows = batch.collect(["spy", "MU", "QQQ", "SPY"])
    assert batch.events == [("日线", "SPY"), ("期权", "SPY"), ("期权", "MU"),
                            ("日线", "QQQ"), ("期权", "QQQ")]
    assert batch.daily_args["need_extended_hours_data"] is False
    assert [row.get("daily_bars") for row in rows] == [1, None, 1]
    assert all(row["quality"] == "verified" for row in rows)
    with wh.warehouse_connection(batch.db) as con:
        first = dict(con.execute("SELECT symbol, received_ns FROM opra_daily_prices").fetchall())
    assert set(first) == {"SPY", "QQQ"}
    for row in (rows[0], rows[2]):
        assert first[row["symbol"]] < row["opra_proof"]["spot_quote_ms"] * 10**6
    batch.close = 105.
    batch.collect()
    with wh.warehouse_connection(batch.db) as con:
        assert con.execute("SELECT c, received_ns FROM opra_daily_prices WHERE symbol='SPY'").fetchone() == (
            101., first["SPY"])


def test_failed_daily_never_blocks_archiving_or_retries(batch, monkeypatch):
    def fail(client, names, now, db):
        batch.events.append(("日线", names[0]))
        raise TimeoutError("模拟库占用")

    monkeypatch.setattr(opra_defense, "sync_daily", fail)
    row = batch.collect()[0]
    assert batch.events == [("日线", "SPY"), ("期权", "SPY")]
    assert row["daily_bars"] == 0 and row["quality"] == "verified"
    assert len(list(batch.raw.rglob("*.parquet"))) == 1


@pytest.mark.parametrize("stage", ["取得客户端", "写入日线", "换日"])
def test_half_day_deadline_before_each_send(batch, monkeypatch, stage):
    batch.now = datetime(2024, 11, 29, 17, 59, 59, tzinfo=timezone.utc)

    def client():
        if stage == "取得客户端":
            batch.now += timedelta(seconds=1)
        return batch.client

    def sync(client, names, now, db):
        batch.events.append(("日线", names[0]))
        # 直接跳到下周一收盘前一秒，仍是有效窗口，却已不属于本批次。
        batch.now += timedelta(days=3, hours=3) if stage == "换日" else timedelta(seconds=1)
        return {names[0]: 1}

    monkeypatch.setattr(schwab_oauth, "client", client)
    monkeypatch.setattr(opra_defense, "sync_daily", sync)
    rows = batch.collect(["SPY", "QQQ"])
    assert batch.events == ([] if stage == "取得客户端" else [("日线", "SPY")])
    assert len(rows) == 2 and all(r.get("error") for r in rows)
    assert not list(batch.raw.rglob("*.parquet"))


@pytest.mark.parametrize("failure", ["客户端", "取链", "兼容"])
def test_original_retry_never_repeats_daily(batch, monkeypatch, failure):
    quote = batch.client.get_option_chain
    failed = []

    def client():
        if failure == "客户端" and not failed:
            failed.append(True)
            raise OSError()
        return batch.client

    def send(symbol, **kwargs):
        if not failed:
            failed.append(True)
            batch.events.append(("尝试", symbol))
            if failure == "兼容":
                raise TypeError("include_underlying_quote")
            raise OSError()
        return quote(symbol, **kwargs)

    monkeypatch.setattr(schwab_oauth, "client", client)
    batch.client.get_option_chain = send
    row = batch.collect()[0]
    tries = [] if failure == "客户端" else [("尝试", "SPY")]
    assert batch.events == [("日线", "SPY"), *tries, ("期权", "SPY")]
    assert row["quality"] == "verified" and row["daily_bars"] == 1


def test_archive_only_and_manual_keep_original_behavior(batch):
    batch.collect(persist=False)
    assert batch.events == [("期权", "SPY")] and not batch.db.exists()
    batch.events.clear()
    assert batch.collect(strikes=24)[0]["daily_bars"] == 1
    assert batch.events == [("期权", "SPY"), ("日线", "SPY")]
