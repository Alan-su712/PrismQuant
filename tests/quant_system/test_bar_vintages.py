"""只用受控时钟和临时仓库检查首次接收、盘中快照及修订。"""
import pytest

from quant_system.research_os import data_warehouse as wh


T = 1704153600
NS = 1_000_000_000


def bar(t=T, c=10):
    return {"t": t, "o": 10, "h": 14, "l": 8, "c": c, "v": 100}


@pytest.fixture
def warehouse(tmp_path, monkeypatch):
    db = tmp_path / "bars.duckdb"
    clock = [T * NS]
    monkeypatch.setattr(wh, "_receipt_ns", lambda: clock[0], raising=False)

    def write(when, *rows):
        clock[0] = when
        return wh.upsert_rich_bars("crypto", "ABC", "1m", rows, db_path=db, source="binance_fapi_rich")

    def read(cutoff):
        args = {"market": "crypto", "interval": "1m", "db_path": db, "as_of_ts": cutoff}
        single = wh.load_rich_bars_from_warehouse(symbol="ABC", **args)
        many = wh.load_rich_bars_many(symbols=["ABC"], **args)
        assert single == many["ABC"]
        return single

    return db, write, read


def test_revision_after_decision_preserves_previous_view(warehouse):
    db, write, read = warehouse
    write((T+61)*NS+1, bar())
    assert not read(T+61)
    first = read(T+62)
    assert first[0]["c"] == 10
    write((T+63)*NS, bar())
    write((T+122)*NS, bar(c=12), bar(T+60, 13))
    assert read(T+62) == first
    assert [v["c"] for v in read(T+122)] == [12, 13]
    assert [v["c"] for v in wh.load_rich_bars_many("crypto", ["ABC"], "1m", db_path=db)["ABC"]] == [12, 13]
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT COUNT(*) FROM rich_bar_versions").fetchone()[0] == 3


def test_unfinished_bar_cannot_become_final_without_new_observation(warehouse):
    _, write, read = warehouse
    write((T+10)*NS, bar())
    assert not read(T+65)
    write((T+70)*NS, bar())
    assert not read(T+69)
    assert read(T+70)[0]["c"] == 10


def test_backfill_is_not_a_historical_receipt_and_legacy_rows_stay_diagnostic(warehouse):
    db, write, read = warehouse
    with wh.warehouse_connection(db) as con:
        con.execute("INSERT INTO rich_bars (market,symbol,interval,ts,o,h,l,c,v) VALUES ('crypto','ABC','1m',?,10,14,8,9,1)", [T])
    assert not read(T+10000)
    write((T+10000)*NS, dict(bar(), available_ts=T+60, received_ts=T+60, timing_verified=True))
    assert not read(T+100)
    assert read(T+10000)[0]["c"] == 10
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(*) FROM rich_bar_versions WHERE c=9").fetchone()[0] == 1


def test_clock_regression_or_same_timestamp_conflict_rolls_back(warehouse):
    _, write, read = warehouse
    write((T+100)*NS, bar())
    for delay in (99, 100):
        with pytest.raises(ValueError):
            write((T+delay)*NS, bar(c=12))
        assert read(T+200)[0]["c"] == 10


def test_input_cannot_override_late_receipt_and_invalid_cutoff_never_means_latest(warehouse):
    _, write, read = warehouse
    write((T+70)*NS, dict(bar(), received_ts=T+90))
    assert not read(T+89)
    assert read(T+90)[0]["c"] == 10
    for invalid in ("broken", True, 0, -100, float("nan")):
        with pytest.raises(ValueError):
            read(invalid)


def test_clock_rollback_after_duplicate_cannot_change_old_data(warehouse):
    _, write, read = warehouse
    write((T+70)*NS, bar())
    write((T+100)*NS, bar())
    before = read(T+85)
    with pytest.raises(ValueError):
        write((T+80)*NS, bar(c=12))
    assert read(T+85) == before


def test_end_ts_alone_does_not_leak_revisions(warehouse):
    db, write, _ = warehouse
    write((T+61)*NS, bar())
    write((T+122)*NS, bar(c=12))
    view = wh.load_rich_bars_from_warehouse("crypto", "ABC", "1m", end_ts=T+62, db_path=db)
    assert view[0]["c"] == 10


def test_maintenance_never_resurrects_invalid_timeframe(tmp_path, monkeypatch):
    db = tmp_path / "bad.duckdb"
    monkeypatch.setattr(wh, "_receipt_ns", lambda: (T+86400)*NS)
    wh.upsert_rich_bars("tradfi", "ABC", "4h", [bar()], source="test_1d_bvc", db_path=db)
    wh.maintain_warehouse(db_path=db)
    assert not wh.load_rich_bars_from_warehouse("tradfi", "ABC", "4h", as_of_ts=T+86500, db_path=db)


def test_promotion_proof_rejects_backfill_and_does_not_trust_input_flags(warehouse):
    db, write, read = warehouse
    write((T+61)*NS, bar())
    first = read(T+70)
    def proof(bars):
        return wh.check_panel_timing({"ABC": bars}, "crypto", "1m", db_path=db)
    assert proof(first)["verified"]
    assert not proof([dict(first[0], c=13, timing_verified=True)])["verified"]
    assert not proof([first[0], first[0]])["verified"]
    write((T+500)*NS, bar(c=12))
    assert not proof(read(T+501))["verified"]
    assert not proof(first)["verified"]


def test_first_seen_revision_right_at_next_close_is_too_late(warehouse):
    db, write, read = warehouse
    write((T+120)*NS, bar())
    check = wh.check_panel_timing({"ABC": read(T+121)}, "crypto", "1m", db_path=db)
    assert not check["verified"] and check["late"] == 1


@pytest.mark.parametrize("market,fallback,primary", [
    ("crypto", "binance_vision_rich", "binance_fapi_rich"),
    ("tradfi", "yahoo_1m_bvc", "schwab_1m_bvc"),
])
@pytest.mark.parametrize("mode", ["maintain", "sync"])
def test_source_cleanup_visibility_and_reingestion(tmp_path, monkeypatch, market, fallback, primary, mode):
    db = tmp_path / "versions.duckdb"
    clock = [(T + 61) * NS]
    monkeypatch.setattr(wh, "_receipt_ns", lambda: clock[0])
    monkeypatch.setattr(wh, "_probe_binance_fapi_reachable", lambda *_: False)

    def write(row, origin):
        wh.upsert_rich_bars(market, "ABC", "1m", [row], db_path=db, source=origin)

    def view(when):
        rows = wh.load_rich_bars_from_warehouse(market, "ABC", "1m", db_path=db, as_of_ts=T+when)
        assert wh.load_rich_bars_many(market, ["ABC"], "1m", db_path=db, as_of_ts=T+when)["ABC"] == rows
        return [r["source"] for r in rows]

    write(bar(), fallback)
    clock[0] = (T + 121) * NS + 1
    if mode == "maintain":
        write(bar(T + 60), primary)
        clock[0] = (T + 125) * NS + 1
        assert not wh.check_panel_timing(
            {"ABC": wh.load_rich_bars_from_warehouse(market, "ABC", "1m", db_path=db)}, market, "1m", db_path=db,
        )["verified"]
        assert wh.maintain_warehouse(db_path=db)["purged_mixed_source_bars"] == 1
        assert view(125) == [fallback, primary]
    else:
        fn = "_fetch_crypto_platform_rich_klines" if market == "crypto" else "_fetch_tradfi_deep_bars"
        monkeypatch.setattr(wh, fn, lambda *a, **kw: ([bar(T + 60)], primary))
        result = wh.sync_rich_universe_to_warehouse(
            market=market, symbols=["ABC"], interval="1m", db_path=db, include_derivatives=False,
            preferred_venue="binance" if market == "crypto" else "schwab",
            http_get_json=lambda *_: pytest.fail("测试禁止联网"),
        )
        assert result["ok"] and view(121) == [fallback]
    assert view(62) == [fallback] and view(126) == [primary]
    clock[0] = (T + 130) * NS + 1
    write(bar(), fallback)
    assert view(130) == [primary] and view(131) == [fallback, primary]
    clock[0] = (T + 135) * NS
    assert wh.maintain_warehouse(db_path=db)["purged_mixed_source_bars"] == 1
    assert view(131) == [fallback, primary] and view(135) == [primary]
    assert view(62) == [fallback]


@pytest.mark.parametrize("market,interval,source,verified", [
    ("tradfi", "1d", "yahoo_1d_bvc", True), ("tradfi", "1m", "schwab_1m_bvc", True),
    ("tradfi", "15m", "schwab_1m_5m_bvc", True), ("tradfi", "1h", "ibkr_15m_30m_bvc", True),
    ("tradfi", "4h", "yahoo_1h_4h_bvc", True), ("crypto", "1m", "binance_vision_rich", True),
    ("crypto", "15m", "bitget_perp_rich", True), ("crypto", "1h", "okx_v5_rich", True),
    ("tradfi", "1d", "schwab_1m_bvc", False), ("tradfi", "1m", "yahoo_1d_bvc", False),
    ("tradfi", "15m", "schwab_1m_yahoo_5m_bvc", False), ("tradfi", "1d", "schwab_bogus_bvc", False),
    ("crypto", "1m", "", False), ("crypto", "1m", "generated", False),
    ("crypto", "1m", "offline", False), ("crypto", "1m", "schwab_1m_bvc", False),
    ("tradfi", "1m", "binance_fapi_rich", False), ("crypto", "1m", "bogus_perp_rich", False),
])
def test_timing_proof_needs_recognized_market_interval_and_source(
    tmp_path, monkeypatch, market, interval, source, verified,
):
    db = tmp_path / "source.duckdb"
    monkeypatch.setattr(wh, "_receipt_ns", lambda: (T + wh._INTERVAL_SEC[interval] + 2) * NS)
    wh.upsert_rich_bars(market, "ABC", interval, [bar()], source=source, db_path=db)
    panel = wh.load_rich_bars_many(market, ["ABC"], interval, db_path=db)
    assert wh.check_panel_timing(panel, market, interval, db_path=db)["verified"] is verified


@pytest.mark.parametrize("bad", [T + 0.002, T + 0.9999, True, 0, -1, T * 1000, "invalid"])
def test_invalid_or_fractional_open_time_never_rounds_down(warehouse, bad):
    _, write, read = warehouse
    with pytest.raises(ValueError):
        write((T + 60) * NS, bar(bad))
    assert not read(T + 61)


def test_repeated_clocks_and_same_values_keep_first_proven_receipt(warehouse):
    db, write, read = warehouse
    write((T + 60) * NS + 1, bar())
    write((T + 69) * NS, bar())
    write((T + 70) * NS, bar(c=11))
    write((T + 80) * NS, bar())
    write((T + 90) * NS, bar())
    assert not read(T + 60)
    assert [read(T + i)[0]["c"] for i in (61, 75, 81, 95)] == [10, 11, 10, 10]
    with pytest.raises(ValueError):
        write((T + 85) * NS, bar(c=13))
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(*) FROM rich_bar_versions").fetchone()[0] == 3


@pytest.mark.parametrize("origin", ["missing", "synthetic", "different", "unknown_market"])
def test_aggregate_label_cannot_supply_missing_or_conflicting_proof(tmp_path, monkeypatch, origin):
    db = tmp_path / "mixed.duckdb"
    monkeypatch.setattr(wh, "_receipt_ns", lambda: (T + 121) * NS)
    prior = dict(bar(), source="binance_fapi_rich")
    batch = "binance_fapi_rich"
    row = bar(T + 60)
    market = "crypto"
    if origin == "missing":
        batch = ""
    elif origin == "synthetic":
        row["source"] = "offline_deterministic_benchmark"
    elif origin == "different":
        row["source"] = "binance_vision_rich"
    else:
        market = "unknown"
    wh.upsert_rich_bars("crypto", "ABC", "1m", [row, prior], db_path=db, source=batch)
    rows = wh.load_rich_bars_from_warehouse("crypto", "ABC", "1m", db_path=db)
    assert not wh.check_panel_timing({"ABC": rows[-1:]}, market, "1m", db_path=db)["verified"]


def test_source_retirement_is_atomic_when_new_batch_is_invalid(tmp_path, monkeypatch):
    db = tmp_path / "rollback.duckdb"
    clock = [(T + 61) * NS]
    monkeypatch.setattr(wh, "_receipt_ns", lambda: clock[0])
    wh.upsert_rich_bars("crypto", "ABC", "1m", [bar()], db_path=db, source="binance_vision_rich")
    clock[0] = (T + 65) * NS
    monkeypatch.setattr(wh, "_probe_binance_fapi_reachable", lambda *_: False)
    rows = [bar(c=11), bar(c=12)]
    monkeypatch.setattr(wh, "_fetch_crypto_platform_rich_klines", lambda *a, **kw: (rows, "binance_fapi_rich"))
    args = dict(market="crypto", symbols=["ABC"], interval="1m", db_path=db, include_derivatives=False,
                preferred_venue="binance", http_get_json=lambda *_: pytest.fail("测试禁止联网"))
    with pytest.raises(ValueError):
        wh.sync_rich_universe_to_warehouse(**args)
    for cutoff in (None, T + 70):
        assert wh.load_rich_bars_from_warehouse("crypto", "ABC", "1m", db_path=db, as_of_ts=cutoff)[0]["c"] == 10
    rows.pop()
    clock[0] = (T + 63) * NS + 1
    assert wh.sync_rich_universe_to_warehouse(**args)["ok"]
    for cutoff, expected in ((T + 63, 10), (T + 64, 11)):
        assert wh.load_rich_bars_from_warehouse("crypto", "ABC", "1m", db_path=db, as_of_ts=cutoff)[0]["c"] == expected
    clock[0] = (T + 63) * NS
    with pytest.raises(ValueError):
        wh.maintain_warehouse(db_path=db)


def test_prior_schema_keeps_versions_without_earlier_release(tmp_path, monkeypatch):
    import duckdb

    db = tmp_path / "prior.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute(wh._CREATE_SCHEMA_SQL)
        con.execute("""
            INSERT INTO rich_bars (market, symbol, interval, ts, o, h, l, c, v, source)
            VALUES ('crypto', 'ABC', '1m', ?, 9, 11, 8, 10, 100, 'binance_fapi_rich')
        """, [T])
        con.execute("INSERT INTO rich_bar_versions SELECT *, ?, ? FROM rich_bars", [(T + 61) * NS + 1, T + 61])
    monkeypatch.setattr(wh, "_receipt_ns", lambda: (T + 65) * NS)
    assert not wh.load_rich_bars_from_warehouse("crypto", "ABC", "1m", db_path=db, as_of_ts=T + 61)
    wh.upsert_rich_bars("crypto", "ABC", "1m", [bar(c=12)], db_path=db, source="binance_fapi_rich")
    assert wh.load_rich_bars_from_warehouse("crypto", "ABC", "1m", db_path=db, as_of_ts=T + 65)[0]["c"] == 12
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(*) FROM rich_bar_versions").fetchone()[0] == 2


def test_receipt_proof_binds_both_clocks_and_detects_changes_not_row_order(tmp_path, monkeypatch):
    db = tmp_path / "proof.duckdb"
    clock = [(T + 61) * NS + 7]
    monkeypatch.setattr(wh, "_receipt_ns", lambda: clock[0])
    for name in ("B", "A"):
        wh.upsert_rich_bars("crypto", name, "1m", [bar()], source="binance_vision_rich", db_path=db)
    clock[0] = (T + 72) * NS
    panel = wh.load_rich_bars_many("crypto", ["B", "A"], "1m", db_path=db, as_of_ts=T+70)

    def evidence(data):
        return wh.check_panel_timing(data, "crypto", "1m", db_path=db, as_of_ts=T+70, include_receipts=True)

    assert "receipts_id" not in wh.check_panel_timing(panel, "crypto", "1m", db_path=db)
    assert evidence({})["receipts_id"] is None
    proof = evidence(panel)
    assert proof["verified"] and len(proof["receipts_id"]) == 64
    assert evidence(dict(reversed(list(panel.items())))) == proof
    wh.upsert_rich_bars("crypto", "B", "1m", [bar()], source="binance_vision_rich", db_path=db)
    clock[0] = (T + 121) * NS
    wh.upsert_rich_bars("crypto", "A", "1m", [bar(T + 60)], source="binance_fapi_rich", db_path=db)
    clock[0] = (T + 130) * NS
    wh.maintain_warehouse(db_path=db)
    assert evidence(panel) == proof
    with wh.warehouse_connection(db) as con:
        con.execute("UPDATE rich_bar_versions SET received_ns = received_ns + 1 WHERE symbol='A' AND ts=?", [T])
    changed = evidence(panel)
    assert changed["verified"] and changed["receipts_id"] != proof["receipts_id"]
    with wh.warehouse_connection(db) as con:
        con.execute("UPDATE rich_bar_versions SET available_ts = available_ts + 1 WHERE symbol='B'")
    assert evidence(panel)["receipts_id"] != changed["receipts_id"]


def test_previous_cleanup_without_retirement_clock_cannot_reappear(tmp_path):
    import duckdb

    db = tmp_path / "retired.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute(wh._CREATE_SCHEMA_SQL)
        con.execute("""
            INSERT INTO rich_bars (market,symbol,interval,ts,o,h,l,c,v,source)
            VALUES ('crypto','ABC','1m',?,9,11,8,10,100,'binance_vision_rich'),
                   ('crypto','ABC','1m',?,9,12,8,11,100,'binance_fapi_rich')
        """, [T, T+60])
        con.execute("INSERT INTO rich_bar_versions SELECT *, (ts+61)*1000000000, ts+61 FROM rich_bars")
        con.execute("DELETE FROM rich_bars WHERE ts=?", [T])
    rows = wh.load_rich_bars_from_warehouse("crypto", "ABC", "1m", db_path=db, as_of_ts=T+122)
    assert [r["source"] for r in rows] == ["binance_fapi_rich"]
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(*) FROM rich_bar_versions").fetchone()[0] == 2


def test_inconsistent_receipt_before_close_cannot_verify(warehouse):
    db, write, read = warehouse
    write((T+61)*NS, bar())
    view = read(T+61)
    with wh.warehouse_connection(db) as con:
        con.execute("UPDATE rich_bar_versions SET received_ns = ?", [(T+60)*NS - 1])
    result = wh.check_panel_timing({"ABC": view}, "crypto", "1m", db_path=db, include_receipts=True)
    assert not result["verified"] and result["receipts_id"] is None


@pytest.mark.parametrize("source", ["not_real_perp_rich", "schwab_unknown"])
def test_unknown_source_cannot_retire_genuine_fallback(tmp_path, monkeypatch, source):
    db = tmp_path / "stock.duckdb"
    market, valid = ("tradfi", "yahoo_1m_bvc") if source.startswith("schwab") else ("crypto", "binance_vision_rich")
    monkeypatch.setattr(wh, "_receipt_ns", lambda: (T+181)*NS)
    wh.upsert_rich_bars(market, "ABC", "1m", [bar()], db_path=db, source=valid)
    wh.upsert_rich_bars(market, "ABC", "1m", [bar(T+60)], db_path=db, source=source)
    assert wh.maintain_warehouse(db_path=db)["purged_mixed_source_bars"] == 0
    rows = wh.load_rich_bars_from_warehouse(market, "ABC", "1m", db_path=db)
    assert rows[0]["source"] == valid


@pytest.mark.parametrize("market, fallback, primary", [
    ("crypto", "binance_vision_rich", "binance_fapi_rich"),
    ("tradfi", "yahoo_1m_bvc", "schwab_1m_bvc"),
])
@pytest.mark.parametrize("phase", ["maintain", "sync"])
@pytest.mark.parametrize("kind", ["future", "unfinished", "ready"])
def test_fallback_cleanup_requires_visible_primary(tmp_path, monkeypatch, market, fallback, primary, phase, kind):
    db = tmp_path / "visible.duckdb"
    clock = [(T + 61) * NS]
    monkeypatch.setattr(wh, "_receipt_ns", lambda: clock[0])
    monkeypatch.setattr(wh, "_probe_binance_fapi_reachable", lambda *_: False)
    wh.upsert_rich_bars(market, "ABC", "1m", [bar()], db_path=db, source=fallback)

    def view(second):
        rows = wh.load_rich_bars_from_warehouse(market, "ABC", "1m", db_path=db, as_of_ts=T + second)
        return [v["source"] for v in rows]

    row = bar(T + (120 if kind == "unfinished" else 60))
    if kind == "future":
        row["available_ts"] = T + 130
    clock[0] = (T + 121) * NS
    if phase == "sync":
        name = "_fetch_crypto_platform_rich_klines" if market == "crypto" else "_fetch_tradfi_deep_bars"
        monkeypatch.setattr(wh, name, lambda *a, **kw: ([row], primary))
        assert wh.sync_rich_universe_to_warehouse(
            market=market, symbols=["ABC"], interval="1m", db_path=db, include_derivatives=False,
            preferred_venue="binance" if market == "crypto" else "schwab",
            http_get_json=lambda *_: pytest.fail("禁止联网"),
        )["ok"]
    else:
        wh.upsert_rich_bars(market, "ABC", "1m", [row], source=primary, db_path=db)
        before = view(121)
        wh.maintain_warehouse(db_path=db)
        assert view(121) == before
        clock[0] += 1
        wh.maintain_warehouse(db_path=db)
    assert view(120) == [fallback]
    assert view(122) == ([primary] if kind == "ready" else [fallback])
    if kind == "future":
        clock[0] = (T + 130) * NS
        wh.maintain_warehouse(db_path=db)
        assert view(129) == [fallback] and view(130) == [primary]


def test_same_clock_maintenance_cannot_retire_a_newly_received_fallback(tmp_path, monkeypatch):
    db = tmp_path / "same_tick.duckdb"
    clock = [(T + 61) * NS]
    monkeypatch.setattr(wh, "_receipt_ns", lambda: clock[0])
    wh.upsert_rich_bars("tradfi", "ABC", "1m", [bar()], source="schwab_1m_bvc", db_path=db)
    clock[0] = (T + 121) * NS
    wh.upsert_rich_bars("tradfi", "ABC", "1m", [bar(T + 60)], source="yahoo_1m_bvc", db_path=db)

    def count():
        return len(wh.load_rich_bars_from_warehouse("tradfi", "ABC", "1m", as_of_ts=T + 121, db_path=db))

    assert count() == 2
    wh.maintain_warehouse(db_path=db)
    assert count() == 2
