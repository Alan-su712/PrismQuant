"""超出嘉信网关单次响应上限时，必须保留全部到期、双向合约与真实时序。"""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from quant_system.broker import schwab_oauth
from quant_system.options import schwab_chain as chain
from quant_system.research_os import data_warehouse as wh
from tests.quant_system.test_opra_point_in_time import CLOSE, chain_data


def response(data, status=200):
    return SimpleNamespace(status_code=status, json=lambda: data)


@pytest.fixture
def market(monkeypatch, tmp_path):
    days = [str(CLOSE.date() + timedelta(days=n)) for n in (30, 90)]
    m = SimpleNamespace(now=CLOSE, calls=[], raw=tmp_path / "raw", db=tmp_path / "test.duckdb",
                        mutate=lambda data: None, days=days,
                        fault=response({"fault": {"detail": {"errorcode": "protocol.http.TooBigBody"},
                                                  "faultstring": "不可写入诊断"}}, 502))

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return m.now.astimezone(tz)

    def calendar(symbol):
        m.calls.append("日期")
        return response({"expirationList": [{"expirationDate": x} for x in m.days]})

    def request(symbol, **kw):
        assert kw.get("include_underlying_quote") is True
        if "from_date" not in kw:
            m.calls.append("首次")
            return m.fault
        m.calls.append(str(kw["from_date"]))
        assert kw["from_date"] == kw["to_date"] and kw["strike_range"] == "ALL"
        m.now += timedelta(seconds=3)
        data = chain_data(symbol, m.now)
        data["underlyingPrice"] = 101 if m.calls[-1] == days[0] else 99
        data["numberOfContracts"] = 6
        for side in ("putExpDateMap", "callExpDateMap"):
            data[side] = {k:v for k, v in data[side].items() if k.startswith(m.calls[-1])}
        m.mutate(data)
        return response(data)

    client = SimpleNamespace(Options=SimpleNamespace(StrikeRange=SimpleNamespace(ALL="ALL")),
                             get_option_expiration_chain=calendar, get_option_chain=request)
    monkeypatch.setattr(schwab_oauth, "client", lambda: client)
    monkeypatch.setattr(chain, "datetime", Clock)
    m.collect = lambda scope=None: chain.collect_live_option_snapshots(
        ["SPY"], strike_count=scope, snapshot_dir=m.raw, warehouse_db_path=m.db)[0]
    return m


def test_all_expiries_and_last_receipt_replay(market):
    m = market
    rec = m.collect()
    assert m.calls == ["首次", "日期", *reversed(m.days)]
    assert rec["quality"] == "verified" and rec["n_contracts"] == 12 and rec["spot"] == 101
    assert rec["captured_utc"] == m.now.isoformat()
    frame = pd.read_parquet(next(m.raw.rglob("*.parquet")))
    assert frame.page_received_utc.nunique() == 2 and set(frame.underlying_price) == {99, 101}
    again = m.db.with_name("again.duckdb")
    chain.backfill_options_snapshots_to_warehouse(m.raw, again)
    for db in (m.db, again):
        assert wh.query_options_surface_history("SPY", db_path=db)[0]["opra_verified"]
    # 第一段出现一笔在收件后一秒才发布的报价，虽早于第二段也不能入选。
    frame.loc[frame.dte == 90, "quote_ms"] += 2000
    altered = chain._snapshot_record(frame, "SPY", str(CLOSE.date()), "schwab_opra_live", m.now)
    assert not altered.get("opra_proof")
    assert not chain._snapshot_record(frame.iloc[6:], "SPY", str(CLOSE.date()),
                                      "schwab_opra_live", m.now).get("opra_proof")
    log = json.loads(next(m.raw.rglob("collection/*.json")).read_text(encoding="utf8"))
    assert log[0]["symbol"] == "SPY" and log[0]["pages"] == 2


@pytest.mark.parametrize("change", ["少合约", "空页", "单边", "错标的", "重复", "延迟", "跨收盘", "跨日", "中途异常"])
def test_partial_chain_never_qualifies(market, change):
    m = market

    def mutate(data):
        if change == "少合约":
            data["numberOfContracts"] += 1
        elif change == "空页":
            data["putExpDateMap"] = data["callExpDateMap"] = {}
        elif change == "单边":
            data.update(putExpDateMap={}, numberOfContracts=3)
        elif change == "错标的":
            data["symbol"] = "QQQ"
        elif change == "重复":
            calls = next(iter(data["callExpDateMap"].values()))
            calls["100"] = calls["95"]
        elif change == "延迟":
            data["isDelayed"] = True
        elif change == "跨收盘":
            m.now += timedelta(minutes=10)
        elif change == "跨日":
            m.now += timedelta(days=1)
        elif change == "中途异常":
            raise TimeoutError("不可写入诊断")
    m.mutate = mutate
    rec = m.collect()
    assert rec.get("error") and not rec.get("opra_proof") and not list(m.raw.rglob("*.parquet"))
    log = next(m.raw.rglob("collection/*.json")).read_text(encoding="utf8")
    assert "不可写入诊断" not in log and "SPY" in log
    if change in ("跨日", "跨收盘"):
        assert len(m.calls) == 3


@pytest.mark.parametrize("status,scope", [(401,None), (403,None), (429,None), (502,None), (503,None), (502,24)])
def test_only_size_error_on_full_request_triggers_split(market, status, scope):
    if scope is None:
        market.fault = response({"message": "不可写入诊断"}, status)
    assert market.collect(scope)["error"] == f"HTTP {status}"
    assert market.calls == ["首次"]


def test_first_import_rejects_a_duplicated_far_page(market):
    m = market
    m.collect()
    frame = pd.read_parquet(next(m.raw.rglob("*.parquet")))
    far = frame.iloc[:6].copy()
    expiry = CLOSE.date() + timedelta(days=180)
    old = CLOSE.date() + timedelta(days=90)
    far["expiration"] = str(expiry)
    far["dte"] = 180
    far["contract_symbol"] = far.contract_symbol.str.replace(f"{old:%y%m%d}", f"{expiry:%y%m%d}", regex=False)
    far["page_received_utc"] = CLOSE.isoformat()
    first = far.copy()
    first["page_received_utc"] = (CLOSE - timedelta(seconds=1)).isoformat()
    for page in (far, first):
        for k in ("spot_quote_ms", "quote_ms"):
            page[k] -= 5000
    copied = pd.concat([first, far, frame], ignore_index=True)
    copied["page_total_rows"] = len(copied)
    rec = chain._snapshot_record(copied, "SPY", str(CLOSE.date()), "schwab_opra_parquet_backfill", m.now)
    assert not rec.get("opra_proof")


def test_one_row_out_of_order_cannot_reprice_the_chain(market):
    m = market
    m.collect()
    frame = pd.read_parquet(next(m.raw.rglob("*.parquet")))
    frame = pd.concat([frame.iloc[1:], frame.iloc[:1]], ignore_index=True)
    rec = chain._snapshot_record(frame, "SPY", str(CLOSE.date()), "schwab_opra_parquet_backfill", m.now)
    assert not rec.get("opra_proof")


def test_scheduler_retries_only_the_missing_chain_and_verifies_all_eight(market, monkeypatch, tmp_path):
    """首轮纳指末页断开，下一轮只补该标的。真实调度、清洗、临时库和研究入口联验。"""
    from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
    from quant_system.research_os import opra_defense as study

    m = market
    app = AutopilotOrchestrator(runtime_config_path=tmp_path / "config.json", options_snapshots_dir=m.raw)
    monkeypatch.setattr(app, "_current_utc_now", lambda: m.now)
    monkeypatch.setattr(app, "_resolve_edfs_scheduler", lambda: None)
    monkeypatch.setattr(wh, "_receipt_ns", lambda: int(m.now.timestamp()*1_000_000)*1000)
    client = schwab_oauth.client()
    quotes = client.get_option_chain
    bars = [dict(datetime=int((CLOSE-timedelta(days=k)).timestamp()*1000),
                 open=100, high=110, low=90, close=99, volume=10) for k in range(1,221)]
    client.get_price_history_every_day = lambda s, **kw: response({"symbol":s, "candles":bars})
    queried = []

    def request(symbol, **kw):
        if "from_date" not in kw:
            queried.append(symbol)
        if symbol in {"SPY", "QQQ", "MU"}:
            return quotes(symbol, **kw)
        m.now += timedelta(seconds=1)
        return response(chain_data(symbol, m.now))

    def disconnect(p):
        if p["symbol"] == "QQQ" and m.calls[-1] == m.days[0]:
            raise TimeoutError

    client.get_option_chain = request
    m.mutate = disconnect
    first = app._job_tradfi_opra_options_sync()["payload"]
    assert not first["close_sample_ready"] and first["failed_count"] == 1
    assert "QQQ" not in first["symbols"] and set(queried) == set(chain.DEFAULT_OPTION_WATCHLIST)
    m.now += timedelta(seconds=20)
    m.mutate = lambda data: None
    queried.clear()
    again = app._job_tradfi_opra_options_sync()["payload"]
    # 收到末页时模拟钟仍停在小数秒。未到可见整秒，不得先报齐。
    assert queried == ["QQQ"] and again["symbols"] == ["QQQ"] and not again["close_sample_ready"]
    assert not again["daily_missing"] and not again["failed_count"]
    m.now += timedelta(seconds=1)
    complete = app._job_tradfi_opra_options_sync()["payload"]
    assert queried == ["QQQ"] and complete["close_sample_ready"] and complete["reason"] == "close_complete"
    with wh.warehouse_connection(app._resolve_warehouse_path()) as con:
        after = CLOSE + timedelta(minutes=11)
        panel, _ = study.read_panel(con, after, freeze=False)
        assert set(panel[CLOSE.date()]) == set(study.SYMBOLS)
        assert not study.missing_daily(con, study.SYMBOLS, CLOSE.date(), after)
        for s in ("SPY", "QQQ"):
            assert len(panel[CLOSE.date()][s]["opra_proof"]["page_receipts"]) == 2
