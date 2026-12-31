"""用可重复的消息流核对模拟生命周期，不连接交易所或账户。"""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quant_system.prism_core.alpha_x import crypto_runner as runner
from quant_system.prism_core.alpha_x.paper_drift_audit import audit_alpha_x_paper_drift
from quant_system.prism_core.realtime.ws_stream import ingest_exchange_message
from tests.quant_system.test_meta_carry_paper_orders import SYM, T
from tests.quant_system import test_meta_carry_paper_orders as orders

market = orders.market
from tests.quant_system.test_p5_crypto_meta_carry_and_drift import _FakeMetaCarry4hAdapter


def _ms(s):
    return int((T + timedelta(seconds=s)).timestamp() * 1000)


def test_history_request_size_never_changes_current_price():
    venue = _FakeMetaCarry4hAdapter()
    before = venue.ticker_24hr()[SYM]["last_price"]
    history = venue.klines(SYM, limit=361)
    assert history[-1].timestamp + timedelta(hours=4) <= venue.observed_at
    assert venue.ticker_24hr()[SYM]["last_price"] == before


@pytest.mark.parametrize("source,ok", [("binance_fapi_rich", True), ("binance_perp_rich", True),
    ("binance_vision_rich", False), ("bybit_perp_rich", False), ("", False)])
def test_carry_warehouse_only_uses_available_same_contract_history(monkeypatch, source, ok):
    from quant_system.research_os import data_warehouse
    cutoff = int(T.timestamp())
    stamp = cutoff // 14_400 * 14_400 - 14_400
    calls = []

    def load(*args, **kwargs):
        calls.append(kwargs)
        return [dict(t=stamp, c=101., v=20., funding_rate=.002, source=source)]

    monkeypatch.setattr(data_warehouse, "load_rich_bars_from_warehouse", load)
    ex = SimpleNamespace(profile=SimpleNamespace(venue_id="binance"),
                         klines=lambda *a, **kw: [dict(t=stamp, c=100., v=20.)])
    panel, *_ = runner._collect_meta_carry_4h_panel(
        ex, ref_now=T, symbols=[SYM], meta_cache={}, prem_cache={}, tik_cache={},
        ws_ticks={}, use_warehouse_backfill=True,
    )
    assert panel[SYM][-1]["c"] == 100.
    assert ("funding_rate" in panel[SYM][-1]) == ok
    assert calls[0].get("as_of_ts") == cutoff


@pytest.mark.parametrize("offset", [None, 1, -5])
def test_interest_requires_observed_time(offset):
    stamp = int(T.timestamp()) // 14_400 * 14_400 - 14_400
    market = SimpleNamespace(
        klines=lambda *a, **kw: [dict(t=stamp, c=100., v=20.)],
        open_interest_change=lambda *a, **kw: dict(oi_usd=123., observed_at_ms=_ms(offset) if offset is not None else None),
    )
    panel, *_ = runner._collect_meta_carry_4h_panel(
        market, ref_now=T, received_at=T, symbols=[SYM], meta_cache={}, prem_cache={},
        tik_cache={}, ws_ticks={}, use_warehouse_backfill=False,
    )
    assert ("oi_usd" in panel[SYM][-1]) == (offset == -5)


def _fast(market, at, event, px=90., depth=False):
    ticks = {}
    msg = dict(e="markPriceUpdate", s=SYM, p=px)
    if event is not None:
        msg["E"] = _ms(event)
    ingest_exchange_message("binance", msg, ticks, {}, now_ms=_ms(at))
    if depth:
        msg = dict(e="depthUpdate", s=SYM, b=[["89", "1"]], a=[["91", "1"]], E=_ms(at + 4))
        ingest_exchange_message("binance", msg, ticks, {}, now_ms=_ms(at + 4))
    feed = SimpleNamespace(all_snapshots=lambda: {s: t.to_dict() for s, t in ticks.items()})
    folder = market.state.parent
    runner.step_ws_fast_positions("binance", feed, state_path=market.state, attribution_path=folder/"audit.json",
        runtime_config_path=folder/"test.json", kill_switch_path=market.stop, now=T + timedelta(seconds=at + 4*depth))
    return json.loads(market.state.read_text(encoding="utf-8"))


@pytest.mark.parametrize("event,price,depth,stopped", [
    (11, 90., False, False), (-10, 90., False, False), (None, 90., False, False),
    (9, True, False, False), (9, 100., True, False), (9, 90., False, True),
])
def test_exchange_mark_clock(market, event, price, depth, stopped):  # noqa: F811
    market.maker = False
    market.run(0)
    state = _fast(market, 10, event, price, depth)
    assert bool(state["closed_trades"]) == stopped


def test_empty_poll_does_not_advance_a_positions_quote_time(market):  # noqa: F811
    market.maker = False
    market.run(0)
    market.quote, market.mark = False, None
    market.run(10)
    assert _fast(market, 11, 9)["closed_trades"]


def test_earlier_mark_cannot_stop_a_later_fill(market, monkeypatch):  # noqa: F811
    market.run(0)
    market.mark = market.price = 99.95
    market.order += 1
    collect = runner._collect_meta_carry_4h_panel

    def feed(ex, **kwargs):
        kwargs["prem_cache"] = {SYM: dict(mark_price=90., observed_at_ms=_ms(2), funding_interval_sec=3600)}
        return collect(ex, **kwargs)

    monkeypatch.setattr(runner, "_collect_meta_carry_4h_panel", feed)
    result = market.run(10)
    assert result["opened"] and not result["state"]["closed_trades"]


@pytest.mark.parametrize("fast", [True, False])
@pytest.mark.parametrize("cash,when", [(9600.55, 14410), (8101.15, 72000)])
def test_late_settlement_after_exit_charges_once_before_new_risk(market, monkeypatch, fast, cash, when):  # noqa: F811
    def official(self, symbol, start, end):
        return (.1, 100.) if start == _ms(3599) and end >= _ms(3603) else None

    monkeypatch.setattr(_FakeMetaCarry4hAdapter, "funding_settlement", official, raising=False)
    market.maker = False
    book = market.run(0)["state"]
    book.update(wallet_balance_usd=cash, realized_pnl_usd=round(cash-10000., 4))
    market.state.write_text(json.dumps(book), encoding="utf-8")
    market.price = market.mark = 90.
    if fast:
        _fast(market, 3600, 3600)
    else:
        market.run(3600)
    market.run(3603)
    state = market.run(3610)["state"]
    assert state["funding_net_usd"] == -1. and state["closed_trades"][0]["funding_net_usd"] == -1.
    # 补记不能让更早的审计报告提前知道后来的费率。
    earlier = audit_alpha_x_paper_drift(state, now=T + timedelta(seconds=3601), persist=False)
    assert earlier["actual_funding_usd"] is None and not earlier["telemetry_complete"]
    market.mark = market.price = 100.
    market.order += 1
    assert not market.run(when)["opened"]


@pytest.mark.parametrize("polls", [(3600, 7200, 10800, 14400), (14400,)])
def test_each_missed_settlement_uses_its_own_rate(market, monkeypatch, polls):  # noqa: F811
    rates = {_ms(3600*i-1): i*.01 for i in range(1, 5)}
    monkeypatch.setattr(_FakeMetaCarry4hAdapter, "funding_settlement",
                        lambda self, symbol, start, end: (rates[start], 100.), raising=False)
    market.maker = False
    market.run(0)
    for stamp in polls:
        market.run(stamp)
    assert market.run(14402)["state"]["funding_net_usd"] == -1.
