"""足迹只使用合成回执和临时仓库。"""

import time
from types import SimpleNamespace

import duckdb
import pytest

from quant_system import runtime_config
from quant_system.dashboard import routes_research_os
from quant_system.research_os import footprint_engine as fp, service


def _rows(value=100., count=480):
    start = int(time.time()*1000) - 60_000
    return [
        {"agg_id": i, "ts_ms": start + i*100, "price": value + i%3, "qty": 1., "is_buyer_maker": bool(i%2)}
        for i in range(count)
    ]


@pytest.mark.parametrize("source,venue,product,kind", [
    ("schwab_1m_bvc", "schwab", "equity", "minute_estimate"),
    ("yahoo_1m_bvc", "yahoo", "equity", "minute_estimate"),
    ("binance_fapi_aggTrades", "binance", "perpetual", "aggregate_trade"),
    ("binance_vision_aggTrades", "binance", "spot", "aggregate_trade"),
    ("bybit_v5_trades", "bybit", "perpetual", "trade"),
    ("okx_v5_trades", "okx", "perpetual", "trade"),
    ("unknown", None, None, "unverified"),
])
def test_source_contract(source, venue, product, kind):
    result = fp.build_footprint_and_va_migration(_rows(), source=source)
    assert result["ok"] and result["is_real_ticks"] is (kind == "trade")
    assert (result["venue"], result["product_type"], result["data_kind"]) == (venue, product, kind)


@pytest.mark.parametrize("field,value", [
    ("source", "binance_vision_aggTrades"), ("venue", "bybit"), ("product_type", "spot"),
    ("symbol", "ETHUSDT"), ("source", ""),
])
def test_mixed_rows_do_not_inherit_last_print(tmp_path, field, value):
    source = "binance_fapi_aggTrades"
    rows = [dict(r, source=source, venue="binance", product_type="perpetual", symbol="BTCUSDT") for r in _rows()]
    rows[0][field] = value
    result = fp.build_footprint_and_va_migration(rows, source=source)
    assert not result["ok"] and result["data_kind"] == "mixed" and not result["is_real_ticks"]
    assert fp.upsert_agg_trades_to_warehouse("BTCUSDT", rows, source=source, db_path=tmp_path / "fp.db") == 0


def test_warehouse_isolates_matching_ids_and_never_relabels_legacy(tmp_path):
    db = tmp_path / "fp.db"
    with duckdb.connect(str(db)) as con:
        con.execute("""CREATE TABLE agg_trades (symbol VARCHAR, agg_id BIGINT, ts_ms BIGINT, price DOUBLE,
            qty DOUBLE, quote_qty DOUBLE, is_buyer_maker BOOLEAN, source VARCHAR, PRIMARY KEY(symbol, agg_id))""")
        con.execute("INSERT INTO agg_trades SELECT 'BTCUSDT', i, i+1, 11., 1., 11., TRUE, 'bybit_v5_trades' FROM range(500) t(i)")
    assert not fp.load_agg_trades_from_warehouse("BTCUSDT", db_path=db)
    sources = ("bybit_v5_trades", "binance_fapi_aggTrades", "binance_vision_aggTrades")
    for i, src in enumerate(sources):
        assert fp.upsert_agg_trades_to_warehouse("BTCUSDT", _rows(100.*(i+1)), source=src, db_path=db) == 480
    assert not fp.load_agg_trades_from_warehouse("BTCUSDT", db_path=db)
    for i, src in enumerate(sources):
        rows = fp.load_agg_trades_from_warehouse("BTCUSDT", db_path=db, source=src)
        assert len(rows) == 480 and rows[0]["price"] == 100.*(i+1)
        assert {r["source"] for r in rows} == {src}
    with duckdb.connect(str(db)) as con:
        assert con.execute("SELECT count(*), max(price) FROM agg_trades").fetchone() == (500, 11.)


def test_minutes_only_visible_at_close(monkeypatch):
    now = int(time.time()//60)*60
    bars = [dict(t=now-i*60, o=100., h=102., l=98., c=101., v=40.) for i in range(50, -1, -1)]
    monkeypatch.setattr(fp, "_fetch_yahoo_raw_bars", lambda *a, **kw: bars)
    ticks, source = fp.fetch_tradfi_intraday_bvc_ticks("SPY", http_get_json=lambda *a: [])
    assert source == "yahoo_1m_bvc" and len(ticks) == 100
    assert {row["ts_ms"] for row in ticks} == {(bar["t"]+60)*1000 for bar in bars[:-1]}


def test_service_isolates_venue_and_product(tmp_path, monkeypatch):
    path = tmp_path / "warehouse.db"
    service.clear_research_result_caches()
    observed = []

    def fetch(symbol, **kw):
        observed.append((kw["preferred_venue"], kw["product_type"]))
        source = {("bybit", "perpetual"): "bybit_v5_trades", ("binance", "spot"): "binance_vision_aggTrades",
                  ("binance", "perpetual"): "binance_fapi_aggTrades"}[observed[-1]]
        return _rows(10.*len(observed)), source

    monkeypatch.setattr(fp, "fetch_real_agg_trades", fetch)
    for venue, product, value in (("binance", "spot", 10.), ("bybit", "perpetual", 20.),
                                  ("binance", "perpetual", 30.), ("binance", "spot", 10.)):
        res = service.run_footprint_service(symbol="BTCUSDT", venue=venue, product_type=product, warehouse_path=path)
        assert res["ok"] and (res["venue"], res["product_type"], res["price_min"]) == (venue, product, value)
    assert len(observed) == 3


@pytest.mark.parametrize("change", ["ok", "stale", "future", "missing", "venue", "product", "source", "early_bar"])
def test_cache_rechecks_origin_and_age(tmp_path, monkeypatch, change):
    db = tmp_path / "warehouse.db"
    service.clear_research_result_caches()
    calls = []

    def build(**kw):
        calls.append(True)
        result = dict(ok=True, symbol="BTCUSDT", venue="bybit", product_type="perpetual", data_kind="trade",
                      source="bybit_v5_trades", observed_ms=int(time.time()*1000), is_real_ticks=True)
        stamp = result["observed_ms"]
        result.update(retrospective_only=True, available_ms=stamp)
        result["footprint_bars"] = [{"t_start": stamp//1000-1, "t_end": stamp//1000, "end_ms": stamp, "available_ms": stamp}]
        if len(calls) == 1:
            if change == "early_bar":
                result["footprint_bars"][0].pop("available_ms")
            if change == "stale":
                result["observed_ms"] -= 86400_000
            if change == "future":
                result["observed_ms"] += 20_000
            if change == "missing":
                del result["observed_ms"]
            if change == "venue":
                result["venue"] = "okx"
            if change == "product":
                result["product_type"] = "spot"
            if change == "source":
                del result["source"]
        return result

    monkeypatch.setattr(service, "run_footprint_analysis_service", build)
    args = dict(warehouse_path=db, venue="bybit", product_type="perpetual")
    service.run_footprint_service(**args, force_fetch=True)
    result = service.run_footprint_service(**args)
    assert result["ok"] and result["venue"] == "bybit" and result["product_type"] == "perpetual"
    assert len(calls) == (1 if change == "ok" else 2)


def test_route_uses_selected_scope(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg.json"
    runtime_config.save_runtime_config(runtime_config.UserRuntimeConfig(venue="binance", crypto_exec_mode="spot"), cfg)
    server = SimpleNamespace(runtime_config_path=cfg)
    monkeypatch.setattr(routes_research_os, "_research_paths", lambda s: (None, None, tmp_path / "db"))
    monkeypatch.setattr(fp, "fetch_real_agg_trades", lambda *a, **kw: (_rows(), "binance_vision_aggTrades"))
    results = []
    handler = SimpleNamespace(_send_json=lambda data, code: results.append((code, data)))
    for request in ({"symbol": "BTCUSDT"}, {"symbol": "BTCUSDT", "venue": "bybit", "product_type": "equity"},
                    {"symbol": "BTCUSDT", "market": "tradfi"}):
        assert routes_research_os.handle_research_os_post(handler, server, "/api/research/footprint", request)
    assert results[0][0] == 200 and results[0][1]["product_type"] == "spot"
    assert results[1][0] == results[2][0] == 400


def test_offline_clock_and_reuse(tmp_path, monkeypatch):
    service.clear_research_result_caches()
    calls = []

    def unavailable(*args, **kw):
        calls.append(True)
        return [], "unavailable"

    monkeypatch.setattr(fp, "fetch_real_agg_trades", unavailable)
    for _ in range(2):
        result = service.run_footprint_service(
            warehouse_path=tmp_path / "wh.db", venue="binance", product_type="perpetual",
        )
        assert not result["is_real_ticks"] and result["data_kind"] == "offline_benchmark"
        assert result["venue"] is None and result["product_type"] is None
    assert len(calls) == 1
    ticks = fp.generate_deterministic_tick_benchmark(count=500)
    times = [row["ts_ms"] for row in ticks]
    assert times == sorted(times) and max(times) <= time.time()*1000


@pytest.mark.parametrize("venue,key,value", [
    ("bybit", "symbol", "ETHUSDT"), ("bybit", "side", "Neither"), ("bybit", "execId", None),
    ("okx", "instId", "BTC-USDT"), ("okx", "side", "Neither"), ("okx", "tradeId", None),
    ("binance", "s", "BTCUSDC"), ("binance", "m", "false"),
])
def test_channel_rejects_contradictory_wire_identity(venue, key, value):
    stamp = int(time.time()*1000)-1000

    def get(url, timeout):
        if venue == "bybit":
            row = {"symbol": "BTCUSDT", "execId": "1", "price": "20", "size": "3", "time": stamp, "side": "Buy"}
            return {"retCode": 0, "result": {"category": "linear", "list": [{**row, key: value}]}}
        if venue == "okx":
            row = {"instId": "BTC-USDT-SWAP", "tradeId": "1", "px": "20", "sz": "3", "ts": stamp, "side": "buy"}
            return {"code": "0", "data": [{**row, key: value}]}
        return [{"a": 1, "p": "20", "q": "3", "T": stamp, "m": True, key: value}]

    rows, _ = fp.fetch_real_agg_trades("BTCUSDT", preferred_venue=venue, product_type="perpetual", http_get_json=get)
    assert not rows


def test_source_filter_runs_before_limit_and_checks_time(tmp_path, monkeypatch):
    db = tmp_path / "wh.db"
    now = int(time.time()*1000)
    src = "binance_fapi_aggTrades"
    fp.upsert_agg_trades_to_warehouse("BTCUSDT", _rows(), source=src, db_path=db, observed_ms=now)
    fp.upsert_agg_trades_to_warehouse("BTCUSDT", _rows(20.), source="bybit_v5_trades", db_path=db, observed_ms=now)
    monkeypatch.setattr(fp, "time", SimpleNamespace(time=lambda: now/1000))
    assert len(fp.load_agg_trades_from_warehouse("BTCUSDT", db_path=db, source=src, limit=200)) == 200
    for shift in (-1, 181):
        monkeypatch.setattr(fp, "time", SimpleNamespace(time=lambda shift=shift: now/1000+shift))
        assert not fp.load_agg_trades_from_warehouse("BTCUSDT", db_path=db, source=src)


def test_old_mixed_table_does_not_inherit_last_source(tmp_path, monkeypatch):
    db = tmp_path / "wh.db"
    with duckdb.connect(str(db)) as con:
        con.execute("""CREATE TABLE agg_trades AS SELECT 'BTCUSDT' AS symbol, i AS agg_id,
            i+1 AS ts_ms, 15. AS price, 1. AS qty, 15. AS quote_qty, TRUE AS is_buyer_maker,
            CASE WHEN i=499 THEN 'bybit_v5_trades' ELSE 'binance_vision_aggTrades' END AS source
            FROM range(500) t(i)""")
    monkeypatch.setattr(fp, "fetch_real_agg_trades", lambda *a, **kw: ([], "unavailable"))
    result = fp.run_footprint_analysis_service(symbol="BTCUSDT", db_path=db)
    assert not result["is_real_ticks"] and result["source"] == "offline_tick_benchmark"


@pytest.mark.parametrize("change", ["future", "partial", "same_id", "product", "bad_side", "negative_notional"])
def test_untrusted_batch_never_promotes(tmp_path, change):
    src = "bybit_v5_trades"
    rows = _rows()
    if change == "future":
        rows[0]["ts_ms"] = int(time.time()*1000)+60_000
    if change == "partial":
        rows[-1]["source"] = src
    if change == "same_id":
        rows[0]["agg_id"] = rows[-1]["agg_id"]
    if change == "product":
        rows[0]["product_type"] = "spot"
    if change == "bad_side":
        rows[0]["is_buyer_maker"] = "false"
    if change == "negative_notional":
        rows[-1]["quote_qty"] = -10.
    assert fp.upsert_agg_trades_to_warehouse("BTCUSDT", rows, source=src, db_path=tmp_path / "db") == 0
    result = fp.build_footprint_and_va_migration(rows, source=src)
    assert not result["ok"] and not result["is_real_ticks"]


@pytest.mark.parametrize("cache", ["memory", "disk"])
def test_wrong_cached_source_not_reused(tmp_path, monkeypatch, cache):
    service.clear_research_result_caches()
    db = tmp_path / "wh.db"
    args = dict(warehouse_path=db, venue="bybit", product_type="perpetual")
    calls = []

    def fetch(*a, **kw):
        calls.append(True)
        return _rows(), "bybit_v5_trades"

    monkeypatch.setattr(fp, "fetch_real_agg_trades", fetch)
    result = service.run_footprint_service(**args, force_fetch=True)
    assert result["ok"]
    key = next(k for k in service._GENERIC_RESULT_CACHE if k[0] == "fp")
    stamp, saved = service._GENERIC_RESULT_CACHE[key]
    bad = {**saved, "source": "okx_v5_trades", "venue": "okx"}
    if cache == "memory":
        service._GENERIC_RESULT_CACHE[key] = (stamp, bad)
    else:
        service._GENERIC_RESULT_CACHE.pop(key)
        path = service._disk_cache_path("fp", key[-1], db)
        service._write_disk_cache(path, bad, wh_fingerprint=service._warehouse_fingerprint(db))
    result = service.run_footprint_service(**args)
    assert len(calls) == 1 and result["source"] == "bybit_v5_trades" and result["venue"] == "bybit"


@pytest.mark.parametrize("change", ["ok", "different_symbol", "different_venue", "last_fraction"])
def test_broker_before_normalization(monkeypatch, change):
    from datetime import datetime, timezone

    edge = 1_735_732_800
    monkeypatch.setattr(fp, "time", SimpleNamespace(time=lambda: edge + .899))
    bars = [SimpleNamespace(
        timestamp=datetime.fromtimestamp(edge-60*i+.900, timezone.utc), open=99, high=101, low=98, close=100,
        symbol="QQQ" if change=="different_symbol" else "SPY", volume=100,
        venue="ibkr" if change=="different_venue" else "schwab",
    ) for i in range(80, 0, -1)]
    broker = SimpleNamespace(venue="schwab", minute_bars=lambda *a: bars)
    if change=="ok":
        monkeypatch.setattr(fp, "time", SimpleNamespace(time=lambda: edge+.9))
    rows, _ = fp.fetch_tradfi_intraday_bvc_ticks("SPY", preferred_venue="schwab", broker_client=broker)
    if change.startswith("different"):
        assert not rows
    else:
        assert max(row["ts_ms"] for row in rows) == edge*1000 + 900 - (60_000 if change=="last_fraction" else 0)


@pytest.mark.parametrize("change", ["ok", "symbol", "interval"])
def test_yahoo_metadata_before_classification(change):
    now = int(time.time()) - 10
    quote = {k:[value]*80 for k, value in (("open", 98), ("low", 97), ("high", 101), ("close", 100), ("volume", 100))}
    payload = {"chart":{"result":[{
        "timestamp":[now-i*60 for i in range(80,0,-1)], "indicators":{"quote":[quote]},
        "meta":{"symbol": "QQQ" if change=="symbol" else "SPY", "dataGranularity":"5m" if change=="interval" else "1m"},
    }]}}
    rows, _ = fp.fetch_tradfi_intraday_bvc_ticks("SPY", preferred_venue="yahoo", http_get_json=lambda *a: payload)
    assert bool(rows) is (change=="ok")


@pytest.mark.parametrize("replay", ["ok", "future", "old", "other", "missing"])
def test_reinserting_batch_keeps_first_observation(tmp_path, monkeypatch, replay):
    db = tmp_path / "wh.db"
    src = "bybit_v5_trades"
    fp.upsert_agg_trades_to_warehouse("BTCUSDT", _rows(), source=src, db_path=db)
    data = fp.load_agg_trades_from_warehouse("BTCUSDT", source=src, db_path=db)
    original = data[0]["observed_ms"]
    if replay=="missing":
        data[0].pop("observed_ms")
    when = original/1000 + {"future":-1, "old":181}.get(replay,1)
    monkeypatch.setattr(fp, "time", SimpleNamespace(time=lambda: when))
    sym = "ETHUSDT" if replay=="other" else "BTCUSDT"
    count = fp.upsert_agg_trades_to_warehouse(sym, data, source=src, db_path=db)
    assert count == (480 if replay=="ok" else 0)
    if count:
        loaded = fp.load_agg_trades_from_warehouse(sym, source=src, db_path=db)
        assert {r["observed_ms"] for r in loaded} == {original}


def test_opaque_execution_id_is_stable_and_unique(tmp_path):
    stamp = int(time.time()*1000) - 1000
    row = {"symbol": "BTCUSDT", "execId": "print-a", "price": "20", "size": "3", "time": stamp, "side": "Buy"}

    def get(*args):
        return {"retCode": 0, "result": {"category": "linear", "list": [row]*480}}

    result = fp.run_footprint_analysis_service(
        symbol="BTCUSDT", preferred_venue="bybit", product_type="perpetual", db_path=tmp_path/"db", http_get_json=get,
    )
    assert not result["ok"] or not result["is_real_ticks"]


def test_sweep_only_available_after_all_inputs_and_cached_end_checked(tmp_path,monkeypatch):
    rows = _rows()
    for i, row in enumerate(rows):
        row.update(price=100 if i%30<28 else 102, is_buyer_maker=i%30<28)
    monkeypatch.setattr(fp, "fetch_real_agg_trades", lambda *a, **k: (rows,"bybit_v5_trades"))
    args = dict(warehouse_path=tmp_path / "wh.db", venue="bybit", product_type="perpetual")
    result = service.run_footprint_service(**args, force_fetch=True)
    assert result["ok"] and result["stop_sweeps"]
    assert result["retrospective_only"] is True
    assert all(b["available_ms"] == result["observed_ms"] >= rows[-1]["ts_ms"] for b in result["footprint_bars"])
    for sweep in result["stop_sweeps"]:
        bar = next(b for b in result["footprint_bars"] if b["bar_idx"]==sweep["bar_idx"])
        assert sweep["ts_sec"] == bar["end_ms"]/1000
        assert bar["end_ms"] <= sweep["available_ms"] == result["observed_ms"]
    result["footprint_bars"][-1]["t_end"] += 60
    assert not fp.current_footprint(result, "BTCUSDT", ("bybit", "perpetual"))


@pytest.mark.parametrize("age", [179, 181])
def test_same_batch_refetch_keeps_original_observation(tmp_path, monkeypatch, age):
    rows = _rows()
    src = "bybit_v5_trades"
    monkeypatch.setattr(fp, "fetch_real_agg_trades", lambda *a, **k: (rows, src))
    db = tmp_path / "trades.db"
    args = dict(warehouse_path=db, venue="bybit", product_type="perpetual", force_fetch=True)
    first = service.run_footprint_service(**args)
    assert first["ok"] and first["is_real_ticks"]
    stamp = first["observed_ms"]
    monkeypatch.setattr(fp, "time", SimpleNamespace(time=lambda: stamp/1000 + age))
    second = service.run_footprint_service(**args)
    assert second["ok"] is (age <= 180)
    if second["ok"]:
        assert second["observed_ms"] == stamp
    with fp._connect_agg(db) as con:
        assert con.execute("SELECT DISTINCT observed_ms FROM footprint_trades_v2").fetchall() == [(stamp,)]


@pytest.mark.parametrize("days,remaining", [(7, 0), (9, 480)])
def test_existing_maintenance_applies_retention_to_display_cache_only(tmp_path, monkeypatch, days, remaining):
    from quant_system.research_os import data_warehouse as warehouse

    db = tmp_path / "trades.db"
    assert fp.upsert_agg_trades_to_warehouse("BTCUSDT", _rows(), source="bybit_v5_trades", db_path=db) == 480
    now = int(time.time()) + 8*86400
    monkeypatch.setattr(warehouse, "time", SimpleNamespace(time=lambda: now, time_ns=lambda: now * 10**9))
    report = warehouse.maintain_warehouse(db_path=db, max_agg_age_days=days)
    assert report["deleted_expired_ticks"] == 480 - remaining
    with fp._connect_agg(db) as con:
        assert con.execute("SELECT COUNT(*) FROM footprint_trades_v2").fetchone()[0] == remaining
