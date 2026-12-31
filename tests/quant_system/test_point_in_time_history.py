"""验证同一观测的多次修订、迟到数据和错误时点。只使用临时合成数据。"""
from datetime import datetime, timezone

import numpy as np
import pytest

from quant_system.research_os import data_warehouse as wh
from quant_system.research_os import institutional_portfolio_engine as engine
from quant_system.research_os import tradfi_alt_factors as alt
from quant_system.research_os.sec_event_alpha_engine import _resolve_event_available_ts


def at(day, hour=0):
    return int(datetime(2024, 1, day, hour, tzinfo=timezone.utc).timestamp())


OBS = {"series_id": "DGS2", "obs_date": "2024-01-02", "value": 3.0}
FILED = {"symbol": "ABC", "form_type": "8-K", "filed_date": "2024-01-02",
         "accession_no": "report-1", "event_type": "BUYBACK"}
CAPTURE = {"captured_utc": "2024-01-04T15:00:00+00:00", "as_of_date": "2024-01-02",
           "us_symbol": "ABC", "perp_symbol": "ABCUSDT", "symbol": "ABC", "spot": 100}


@pytest.mark.parametrize("cutoff", ["", "2024-02-30", "2024-12-31bad", "invalid"])
def test_bad_cutoff_never_removes_filter(tmp_path, cutoff):
    db = tmp_path / "warehouse.duckdb"
    wh.upsert_macro_pit_series(OBS, db_path=db)
    wh.upsert_sec_pit_filings(FILED, db_path=db)
    wh.upsert_sec_structured_events(FILED, db_path=db)
    wh.upsert_tradfi_shadow_perp_snapshots(CAPTURE, db_path=db)
    wh.upsert_options_surface_snapshot(CAPTURE, db_path=db)
    assert not wh.query_macro_pit_series(as_of_date=cutoff, db_path=db)
    assert not wh.query_sec_pit_filings(as_of_date=cutoff, db_path=db)
    assert not wh.query_sec_structured_events(as_of_date=cutoff, db_path=db)
    assert not wh.query_tradfi_shadow_perp_snapshots(as_of_date=cutoff, db_path=db)["rows"]
    assert not wh.query_options_surface_history("ABC", end_date=cutoff, db_path=db)


def test_late_capture_is_not_available_on_label_date(tmp_path):
    db = tmp_path / "warehouse.duckdb"
    wh.upsert_tradfi_shadow_perp_snapshots(CAPTURE, db_path=db)
    wh.upsert_options_surface_snapshot(CAPTURE, db_path=db)
    early = wh.query_tradfi_shadow_perp_snapshots(as_of_date="2024-01-03", db_path=db)
    assert not early["rows"] and not early["symbols"] and not early["distinct_dates"]
    assert not wh.query_options_surface_history("ABC", end_date="2024-01-03", db_path=db)
    assert wh.query_tradfi_shadow_perp_snapshots(as_of_date="2024-01-04", db_path=db)["rows"]
    assert wh.query_options_surface_history("ABC", end_date="2024-01-04", db_path=db)


@pytest.mark.parametrize("column", [None, "trans_date"])
def test_transaction_date_or_missing_date_is_not_a_filing(tmp_path, column):
    import pandas as pd

    path = tmp_path / "insiders.parquet"
    row = {"ticker": "ABC", "trans_code": "P", "dollar_value": 42}
    if column:
        row[column] = "2024-01-02"
    pd.DataFrame([row]).to_parquet(path)
    assert not alt._load_sec_form4_local_summary(["ABC"], as_of_date="2024-01-04", parquet_path=path)


def test_macro_revision_must_not_replace_earlier_vintage(tmp_path):
    db = tmp_path / "warehouse.duckdb"
    wh.upsert_macro_pit_series(OBS, db_path=db)
    before = wh.query_macro_pit_series("DGS2", as_of_date="2024-01-03", db_path=db)
    assert before["DGS2"][0]["value"] == 3.0
    wh.upsert_macro_pit_series({**OBS, "available_date": "2024-01-05", "value": 8.0}, db_path=db)
    assert wh.query_macro_pit_series("DGS2", as_of_date="2024-01-03", db_path=db) == before
    latest = wh.query_macro_pit_series("DGS2", as_of_date="2024-01-05", db_path=db)
    assert len(latest["DGS2"]) == 1 and latest["DGS2"][0]["value"] == 8.0


def test_intraday_release_and_receipt_survive_storage(tmp_path):
    db = tmp_path / "warehouse.duckdb"
    time_fields = {"available_ts": at(3, 12), "received_ts": at(3, 13)}
    wh.upsert_macro_pit_series({**OBS, **time_fields}, db_path=db)
    wh.upsert_sec_structured_events({**FILED, **time_fields}, db_path=db)
    series = wh.query_macro_pit_series("DGS2", db_path=db)["DGS2"]
    events = wh.query_sec_structured_events(db_path=db)
    assert series[0]["available_ts"] == events[0]["available_ts"] == at(3, 13)
    aligned = engine._forward_align_macro_pit_series(np.array([at(3, 13)-1, at(3, 13)]),
                                                    engine._parse_macro_pit_points(series))
    assert np.isnan(aligned[0]) and aligned[1] == 3.0


def test_an_early_timestamp_cannot_override_a_later_date_or_receipt():
    fields = {"available_ts": at(1), "available_date": "2024-01-04", "received_ts": at(4, 12)}
    assert _resolve_event_available_ts({**FILED, **fields}) == at(4, 12)
    assert engine._parse_macro_pit_points([{**OBS, **fields}]) == [(at(4, 12), 3.0)]


def test_revision_of_obsolete_observation_cannot_displace_latest():
    rows = [OBS, {**OBS, "obs_date": "2024-01-03", "value": 4.0},
            {**OBS, "available_ts": at(5, 10), "value": 100.0}]
    points = engine._parse_macro_pit_points(rows)
    prior = engine._forward_align_macro_pit_series(np.array([at(3), at(4), at(5, 11)]), points)
    np.testing.assert_array_equal(prior, [3.0, 4.0, 4.0])


def test_legacy_warehouse_remains_intact_and_replay_reads_all_vintages(tmp_path):
    import duckdb
    from quant_system.research_os.hypothesis_registry import _load_macro_pit_series_readonly

    db = tmp_path / "old.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute("""CREATE TABLE macro_pit_series (
            series_id TEXT, obs_date TEXT, available_date TEXT, value DOUBLE, source TEXT, updated_utc TEXT,
            PRIMARY KEY (series_id, obs_date))""")
        con.execute("INSERT INTO macro_pit_series VALUES ('DGS2','2024-01-02','2024-01-03',3,'legacy','')")
    rev = {**OBS, "available_ts": at(5, 9), "received_ts": at(5, 10), "value": 8}
    wh.upsert_macro_pit_series(rev, db_path=db)
    wh.upsert_macro_pit_series(rev, db_path=db)
    series = _load_macro_pit_series_readonly(db)["DGS2"]
    assert len(series) == 2
    assert engine._parse_macro_pit_points(series) == [(at(3), 3), (at(5, 10), 8)]
    assert not series[0]["timing_verified"] and series[1]["timing_verified"]
    assert wh.get_altdata_warehouse_summary(db_path=db)["macro_series_counts"]["DGS2"] == 1


def test_fresh_download_cannot_rewrite_a_past_observation(tmp_path):
    db = tmp_path / "history.duckdb"
    wh.upsert_macro_pit_series(OBS, db_path=db)
    wh.upsert_macro_pit_series(dict(OBS, value=100), db_path=db)
    old = wh.query_macro_pit_series(as_of_date="2024-02-01", db_path=db)
    assert old["DGS2"][0]["value"] == 3
    assert not old["DGS2"][0]["timing_verified"]


@pytest.mark.parametrize("raw", [True, -1, "not-a-time", float("inf")])
def test_broken_availability_is_not_a_midnight_release(raw):
    assert _resolve_event_available_ts({**FILED, "available_ts": raw}) is None
    assert not engine._parse_macro_pit_points([{**OBS, "available_ts": raw}])


def test_fractional_receipt_rounds_up_at_both_consumers():
    bounds = {"available_ts": at(3, 15), "received_ts": at(3, 15) * 1000 + 1}
    assert _resolve_event_available_ts({**FILED, **bounds}) == at(3, 15)+1
    assert engine._parse_macro_pit_points([{**OBS, **bounds}]) == [(at(3, 15)+1, 3)]


@pytest.mark.parametrize("store,read", [
    (wh.upsert_sec_pit_filings, wh.query_sec_pit_filings),
    (wh.upsert_sec_structured_events, wh.query_sec_structured_events),
])
def test_filing_first_receipt_is_binding_and_immutable(tmp_path, store, read):
    db = tmp_path / "events.duckdb"
    row = dict(FILED, available_ts=at(3, 10), received_ts=at(5, 13), net_insider_usd=10)
    store(row, db_path=db)
    assert not read(as_of_date="2024-01-04", db_path=db)
    visible = read(as_of_date="2024-01-05", db_path=db)
    assert visible[0]["available_ts"] == at(5, 13)
    assert visible[0]["release_ts"] == at(3, 10)
    assert visible[0]["timing_verified"]
    store(dict(row, received_ts=at(3, 14), net_insider_usd=500), db_path=db)
    assert not read(as_of_date="2024-01-04", db_path=db)
    assert read(as_of_date="2024-01-05", db_path=db) == visible


@pytest.mark.parametrize("store,read", [
    (wh.upsert_sec_pit_filings, wh.query_sec_pit_filings),
    (wh.upsert_sec_structured_events, wh.query_sec_structured_events),
])
def test_filing_broken_clock_fails_closed_and_missing_proof_stays_unverified(tmp_path, store, read):
    db = tmp_path / "events.duckdb"
    for key in ("filed_date", "available_date", "available_ts", "received_ts"):
        assert not store({**FILED, key: "2024-01-02?"}, db_path=db)["upserted"]
    store(FILED, db_path=db)
    assert not read(as_of_date="2024-01-02", db_path=db)
    item = read(as_of_date="2024-01-03", db_path=db)[0]
    assert item["available_ts"] == at(3)
    assert not item["timing_verified"]


def test_late_options_revision_does_not_remove_the_previous_snapshot(tmp_path):
    db = tmp_path / "options.duckdb"
    first = {**CAPTURE, "captured_utc": "2024-01-02T12:00:00Z", "spot": 8}
    wh.upsert_options_surface_snapshot(first, db_path=db)
    before = wh.query_options_surface_history("ABC", end_date="2024-01-02", db_path=db)
    wh.upsert_options_surface_snapshot(CAPTURE, db_path=db)
    assert before[0]["spot"] == 8
    assert wh.query_options_surface_history("ABC", end_date="2024-01-02", db_path=db) == before
    assert wh.query_options_surface_history("ABC", end_date="2024-01-04", db_path=db)[0]["spot"] == 100
    assert len(wh.query_options_surface_history("ABC", db_path=db)) == 1


@pytest.mark.parametrize("fields,visible", [
    ({"captured_utc": "2024-01-02T21:00:00-05:00"}, False),
    ({"captured_utc": "2024-01-02T20:00:00"}, False),
    ({"captured_utc": "2024-01-02T20:00:00Z", "received_ts": at(3, 13)}, False),
    ({"captured_utc": "2024-01-02T20:00:00Z", "received_ts": at(2, 21)}, True),
    ({"captured_utc": "2024-01-02T20:00:00Z", "as_of_date": "2024-01-02?"}, False),
])
def test_shadow_and_option_snapshots_obey_all_time_bounds(tmp_path, fields, visible):
    db = tmp_path / "snapshots.duckdb"
    row = {**CAPTURE, **fields}
    wh.upsert_tradfi_shadow_perp_snapshots(row, db_path=db)
    wh.upsert_options_surface_snapshot(row, db_path=db)
    assert bool(wh.query_options_surface_history("ABC", end_date="2024-01-02", db_path=db)) is visible
    shadow = wh.query_tradfi_shadow_perp_snapshots(as_of_date="2024-01-02", db_path=db)
    assert bool(shadow["rows"]) is visible
    assert bool(shadow["symbols"]) is visible


def test_old_option_directory_cannot_backdate_late_summary_or_parquet(tmp_path, monkeypatch):
    import json
    import pandas as pd
    from quant_system.options import schwab_chain

    day = tmp_path / "2024-01-02"
    day.mkdir()
    (day / "summary.json").write_text(json.dumps({"ABC": CAPTURE}), encoding="utf-8")
    assert not alt._load_local_opra_gex("ABC", tmp_path, as_of_date="2024-01-03")
    assert alt._load_local_opra_gex("ABC", tmp_path, as_of_date="2024-01-04")["spot"] == 100
    visited = []
    monkeypatch.setattr(schwab_chain, "summarize_surface", lambda *args: visited.append(1))
    pd.DataFrame([CAPTURE]).to_parquet(day / "XYZ.parquet")
    assert not alt._load_local_opra_gex("XYZ", tmp_path, as_of_date="2024-01-03")
    assert not visited


def test_cached_filings_do_not_bypass_warehouse_delay(tmp_path):
    import json
    import pandas as pd

    filing = {"filing_date": "2024-01-02", "is_material": True, "received_ts": at(4, 12)}
    (tmp_path / "ABC.json").write_text(json.dumps({"filings": [filing]}), encoding="utf-8")
    path = tmp_path / "form4.parquet"
    pd.DataFrame([{**filing, "ticker": "ABC", "trans_code": "P", "dollar_value": 42}]).to_parquet(path)
    for cutoff, visible in (("2024-01-03", False), ("2024-01-04", True)):
        flags = alt._load_sec_8k_cache_flags(["ABC"], as_of_date=cutoff, cache_dir=tmp_path)
        assert flags["ABC"]["has_material_8k"] is visible
        rows = alt._load_sec_form4_local_summary(["ABC"], as_of_date=cutoff, parquet_path=path)
        assert bool(rows) is visible


def test_option_backfill_does_not_invent_a_capture_time(tmp_path):
    import json
    from quant_system.options.schwab_chain import backfill_options_snapshots_to_warehouse

    day = tmp_path / "2024-01-02"
    day.mkdir()
    (day / "summary.json").write_text(json.dumps({"ABC": {"spot": 15}}), encoding="utf-8")
    db = tmp_path / "options.duckdb"
    backfill_options_snapshots_to_warehouse(snapshot_dir=tmp_path, warehouse_db_path=db)
    assert not wh.query_options_surface_history("ABC", end_date="2024-01-02", db_path=db)


def test_legacy_options_and_perpetual_tables_survive_a_late_revision(tmp_path):
    import duckdb

    db = tmp_path / "legacy.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute(wh._OPTIONS_SCHEMA.replace("    available_ts BIGINT,", "").replace(
            "PRIMARY KEY (as_of_date, symbol, captured_utc)", "PRIMARY KEY (as_of_date, symbol)"))
        con.execute("""INSERT INTO options_surface_snapshots (as_of_date, symbol, captured_utc, spot)
                       VALUES ('2024-01-02', 'ABC', '2024-01-02T13:00:00Z', 8)""")
        con.execute(wh._CREATE_SCHEMA_SQL)
        con.execute("ALTER TABLE tradfi_shadow_perp_snapshots DROP COLUMN available_ts")
        con.execute("""INSERT INTO tradfi_shadow_perp_snapshots (captured_utc, as_of_date, us_symbol, perp_symbol, venue)
                       VALUES ('2024-01-03T00:00:00+00:00', '2024-01-02','ABC','ABCUSDT','test')""")
    wh.upsert_options_surface_snapshot(CAPTURE, db_path=db)
    assert wh.query_options_surface_history("ABC", end_date="2024-01-02", db_path=db)[0]["spot"] == 8
    assert not wh.query_tradfi_shadow_perp_snapshots(as_of_date="2024-01-02", db_path=db)["rows"]
    assert wh.query_tradfi_shadow_perp_snapshots(as_of_date="2024-01-03", db_path=db)["rows"]
    with duckdb.connect(str(db)) as con:
        assert con.execute("SELECT spot FROM options_surface_snapshots_v1").fetchall() == [(8,)]


def test_nano_receipts_at_day_end_cannot_move_into_previous_day(tmp_path):
    from quant_system.research_os.availability import timestamp_ceiling

    ts = "2024-01-03T23:59:59.000000001Z"
    assert timestamp_ceiling(ts) == at(4)
    db = tmp_path / "options.duckdb"
    wh.upsert_options_surface_snapshot(dict(CAPTURE, captured_utc=ts), db_path=db)
    assert not wh.query_options_surface_history("ABC", end_date="2024-01-03", db_path=db)


def test_conflicting_filing_clocks_use_later_constraint(tmp_path):
    import pandas as pd

    db = tmp_path / "events.duckdb"
    row = dict(FILED, filing_date="2024-01-04", filed_at="2024-01-05")
    wh.upsert_sec_pit_filings(row, db_path=db)
    wh.upsert_sec_structured_events(row, db_path=db)
    assert not wh.query_sec_pit_filings(as_of_date="2024-01-04", db_path=db)
    assert not wh.query_sec_structured_events(as_of_date="2024-01-04", db_path=db)
    assert _resolve_event_available_ts(row) == at(6)
    path = tmp_path / "form4.parquet"
    pd.DataFrame([dict(row, trans_code="P", dollar_value=10)]).to_parquet(path)
    assert not alt._load_sec_form4_local_summary(["ABC"], as_of_date="2024-01-04", parquet_path=path)
    assert alt._load_sec_form4_local_summary(["ABC"], as_of_date="2024-01-06", parquet_path=path)


def test_option_backfill_keeps_later_summary_date_and_receipt(tmp_path):
    import json
    from quant_system.options.schwab_chain import backfill_options_snapshots_to_warehouse

    day = tmp_path / "2024-01-02"
    day.mkdir()
    data = dict(CAPTURE, captured_utc="2024-01-02T10:00:00Z", as_of_date="2024-01-05")
    (day / "summary.json").write_text(json.dumps({"ABC":data}), encoding="utf-8")
    db = tmp_path / "options.duckdb"
    backfill_options_snapshots_to_warehouse(snapshot_dir=tmp_path, warehouse_db_path=db)
    assert not wh.query_options_surface_history("ABC", end_date="2024-01-04", db_path=db)
    assert wh.query_options_surface_history("ABC", end_date="2024-01-05", db_path=db)


def test_source_of_identical_capture_cannot_be_rewritten_in_the_past(tmp_path):
    db = tmp_path / "options.duckdb"
    wh.upsert_options_surface_snapshot(dict(CAPTURE, data_source="first"), db_path=db)
    wh.upsert_options_surface_snapshot(dict(CAPTURE, data_source="second", received_ts=at(5)), db_path=db)
    rows = wh.query_options_surface_history("ABC", end_date="2024-01-04", db_path=db)
    assert rows[0]["data_source"] == "first"


def test_older_macro_version_cannot_be_silently_overwritten_or_ignored(tmp_path):
    db = tmp_path / "old.duckdb"
    a = dict(OBS, available_ts=at(3), received_ts=at(3))
    b = dict(OBS, available_ts=at(4), received_ts=at(4), value=11)
    wh.upsert_macro_pit_series([a, b], db_path=db)
    with pytest.raises(ValueError):
        wh.upsert_macro_pit_series(dict(a, value=9), db_path=db)
    with pytest.raises(ValueError):
        engine._parse_macro_pit_points([a, b, dict(a, value=9)])


@pytest.mark.parametrize("offset", ["+00:60", "+08:99", "-05:80", "+24:00"])
def test_invalid_timezone_never_carries_into_another_hour(offset):
    from quant_system.research_os.availability import snapshot_available_ts, timestamp_ceiling

    raw = "2024-01-03T00:00:00.000000001" + offset
    with pytest.raises(ValueError):
        timestamp_ceiling(raw)
    assert snapshot_available_ts({"captured_utc": raw}) is None


@pytest.mark.parametrize("stamp", [
    "2024-01-03T23:59:59.000000001Z", "2024-01-04T07:59:59.000000001+08:00",
    "1704326399000000001", "1704326399.000000001",
])
def test_receipt_bound_conversions_preserve_nanoseconds(stamp):
    from quant_system.research_os.availability import timestamp_ceiling

    assert timestamp_ceiling(stamp) == at(4)


def test_legacy_precise_timestamp_migration_preserves_day_boundary(tmp_path):
    import duckdb

    db = tmp_path / "nanos.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute(wh._OPTIONS_SCHEMA.replace("    available_ts BIGINT,", "").replace(
            "PRIMARY KEY (as_of_date, symbol, captured_utc)", "PRIMARY KEY (as_of_date, symbol)"))
        con.execute("""INSERT INTO options_surface_snapshots (as_of_date, symbol, captured_utc, spot)
                       VALUES ('2024-01-03', 'ABC', '2024-01-03T23:59:59.000000001Z', 8)""")
        con.execute(wh._CREATE_SCHEMA_SQL)
        con.execute("ALTER TABLE tradfi_shadow_perp_snapshots DROP COLUMN available_ts")
        con.execute("""INSERT INTO tradfi_shadow_perp_snapshots (captured_utc, as_of_date, us_symbol, perp_symbol, venue)
                       VALUES ('2024-01-04T07:59:59.000000001+08:00', '2024-01-03','ABC','ABCUSDT','test')""")
    assert not wh.query_options_surface_history("ABC", end_date="2024-01-03", db_path=db)
    assert not wh.query_tradfi_shadow_perp_snapshots(as_of_date="2024-01-03", db_path=db)["rows"]
    assert wh.query_options_surface_history("ABC", end_date="2024-01-04", db_path=db)[0]["spot"] == 8
    assert wh.query_tradfi_shadow_perp_snapshots(as_of_date="2024-01-04", db_path=db)["rows"]


@pytest.mark.parametrize("old,new", [
    ("2024-01-03T13:00:00.000000001Z", "2024-01-03T13:00:00.000000002Z"),
    ("2024-01-03T23:00:00+08:00", "2024-01-03T17:00:00+00:00"),
    ("2024-01-03T13:00:00Z", "2024-01-03T13:00:00.000000001Z"),
])
def test_snapshot_order_uses_actual_utc_nanoseconds(tmp_path, old, new):
    db = tmp_path / "order.duckdb"
    records = [dict(CAPTURE, captured_utc=old, spot=10, mark_price=10),
               dict(CAPTURE, captured_utc=new, spot=20, mark_price=20)]
    wh.upsert_options_surface_snapshot(records, db_path=db)
    wh.upsert_tradfi_shadow_perp_snapshots(records, db_path=db)
    assert wh.query_options_surface_history("ABC", end_date="2024-01-03", db_path=db)[0]["spot"] == 20
    result = wh.query_tradfi_shadow_perp_snapshots("ABC", as_of_date="2024-01-03", limit=1, db_path=db)
    assert result["latest_captured_utc"] == new and result["rows"][0]["mark_price"] == 20
    assert wh.get_altdata_warehouse_summary(db_path=db)["shadow_perp_latest_utc"] == new


@pytest.mark.parametrize("stamp", ["2024-01-04T23:00:00.000000001+08:00", "2024-01-04T15:00:00.0000000010Z"])
def test_same_nanosecond_replay_cannot_backdate_or_relabel_snapshot(tmp_path, stamp):
    db = tmp_path / "identity.duckdb"
    first = dict(CAPTURE, captured_utc="2024-01-04T15:00:00.000000001Z", received_ts=at(5),
                 data_source="first", mark_price=10)
    replay = dict(CAPTURE, captured_utc=stamp, data_source="changed", mark_price=20)
    for rec in (first, replay, dict(replay, received_ts=at(5))):
        wh.upsert_options_surface_snapshot(rec, db_path=db)
        wh.upsert_tradfi_shadow_perp_snapshots(rec, db_path=db)
    assert not wh.query_options_surface_history("ABC", end_date="2024-01-04", db_path=db)
    assert not wh.query_tradfi_shadow_perp_snapshots("ABC", as_of_date="2024-01-04", db_path=db)["rows"]
    assert wh.query_options_surface_history("ABC", end_date="2024-01-05", db_path=db)[0]["data_source"] == "first"
    assert wh.query_options_surface_history("ABC", db_path=db)[0]["data_source"] == "changed"
    rows = wh.query_tradfi_shadow_perp_snapshots("ABC", as_of_date="2024-01-05", db_path=db)["rows"]
    assert len(rows) == 1 and rows[0]["mark_price"] == 10 and rows[0]["captured_utc"] == first["captured_utc"]


def test_legacy_timestamp_aliases_keep_raw_records_without_earlier_access(tmp_path):
    import duckdb

    db = tmp_path / "old.duckdb"
    with duckdb.connect(str(db)) as con:
        con.execute(wh._CREATE_SCHEMA_SQL)
        for stamp, released, value in [
            ("2024-01-04T15:00:00Z", at(5), 100),
            ("2024-01-04T23:00:00.00+08:00", at(4, 15), 200),
        ]:
            con.execute("""INSERT INTO options_surface_snapshots
                (as_of_date, symbol, captured_utc, available_ts, spot, data_source)
                VALUES ('2024-01-02', 'ABC', ?, ?, ?, 'original')""", [stamp, released, value])
            con.execute("""INSERT INTO tradfi_shadow_perp_snapshots
                (captured_utc, as_of_date, us_symbol, perp_symbol, venue, available_ts, mark_price)
                VALUES (?, '2024-01-02', 'ABC', 'ABCUSDT', 'binance', ?, ?)""", [stamp, released, value])
    for stamp in ("2024-01-04T15:00:00.000Z", "2024-01-04T23:00:00.00+08:00"):
        wh.upsert_options_surface_snapshot(dict(CAPTURE, captured_utc=stamp), db_path=db)
        wh.upsert_tradfi_shadow_perp_snapshots(dict(CAPTURE, captured_utc=stamp), db_path=db)
    assert not wh.query_options_surface_history("ABC", end_date="2024-01-04", db_path=db)
    assert not wh.query_tradfi_shadow_perp_snapshots("ABC", as_of_date="2024-01-04", db_path=db)["rows"]
    assert wh.query_options_surface_history("ABC", end_date="2024-01-05", db_path=db)[0]["spot"] == 100
    rows = wh.query_tradfi_shadow_perp_snapshots("ABC", as_of_date="2024-01-05", db_path=db)["rows"]
    assert len(rows) == 1 and rows[0]["mark_price"] == 100
    with duckdb.connect(str(db)) as con:
        for table in ("options_surface_snapshots", "tradfi_shadow_perp_snapshots"):
            assert con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 2
