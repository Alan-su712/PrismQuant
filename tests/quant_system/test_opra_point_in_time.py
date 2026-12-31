"""期权链采集只使用合成响应。"""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from quant_system.broker import schwab_oauth
from quant_system.calendar import to_et
from quant_system.dashboard.autopilot_orchestrator import _is_us_equity_opra_window
from quant_system.options import schwab_chain as chain
from quant_system.research_os import data_warehouse as wh

CLOSE = datetime(2026, 6, 15, 19, 50, 0, 125000, tzinfo=timezone.utc)


def chain_data(sym="SPY", when=CLOSE):
    ms = int(when.timestamp() * 1000) - 1000
    raw = {"symbol": sym, "underlyingPrice": 100, "isDelayed": False,
           "underlying": {"symbol": sym, "quoteTime": ms}, "status": "SUCCESS"}
    for side in ("CALL", "PUT"):
        book = raw[side.lower() + "ExpDateMap"] = {}
        for dte in (30, 90):
            expiry = when.date() + timedelta(days=dte)
            strikes = book[f"{expiry}:{dte}"] = {}
            for k in (95, 100, 105):
                code = f"{sym:6s}{expiry:%y%m%d}{side[0]}{k*1000:08d}"
                strikes[str(k)] = [dict(symbol=code, putCall=side, strikePrice=k, daysToExpiration=dte,
                                        bid=3, ask=3.5, multiplier=100, nonStandard=False,
                                        volatility=24 if side == "PUT" else 18,
                                        quoteTimeInLong=ms, gamma=0.02, totalVolume=10,
                                        delta=-0.25 if side == "PUT" else 0.25, openInterest=500)]
    return raw


def run_collect(monkeypatch, tmp_path, raw, when=CLOSE, *, limited=False):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz)

    def reply(*args, **kwargs):
        return SimpleNamespace(status_code=200, json=lambda: raw)

    monkeypatch.setattr(chain, "datetime", Clock)
    client = SimpleNamespace(Options=SimpleNamespace(StrikeRange=SimpleNamespace(ALL=object())),
                             get_option_chain=reply)
    monkeypatch.setattr(schwab_oauth, "client", lambda: client)
    return chain.collect_live_option_snapshots(
        ["SPY"], snapshot_dir=tmp_path / "raw", warehouse_db_path=tmp_path / "test.duckdb",
        strike_count=24 if limited or not chain.close_window(when) else None,
    )[0]


def test_limited_chain_cannot_replace_the_full_close(monkeypatch, tmp_path):
    from quant_system.research_os.opra_defense import verified_sessions

    def sample(when, full):
        raw = chain_data(when=when)
        next(iter(raw["putExpDateMap"].values()))["100"][0]["openInterest"] = 800
        if full:
            calls = next(iter(raw["callExpDateMap"].values()))
            expiry = when.date() + timedelta(days=30)
            calls["120"] = [dict(calls["100"][0], symbol=f"SPY   {expiry:%y%m%d}C00120000",
                                 strikePrice=120, openInterest=6000, gamma=0.002)]
        return raw

    later = CLOSE + timedelta(seconds=3)
    limited = run_collect(monkeypatch, tmp_path, sample(CLOSE, False), limited=True)
    full = run_collect(monkeypatch, tmp_path, sample(later, True), later)
    assert limited["total_net_gex_m"] == pytest.approx(-0.06)
    assert full["total_net_gex_m"] == pytest.approx(0.06)
    assert limited["quality"] == "preview" and not limited.get("opra_proof")
    assert full["quality"] == "verified" and full["opra_proof"]["full_chain_requested"] is True
    raw, db = tmp_path / "raw", tmp_path / "test.duckdb"
    again = tmp_path / "replay.duckdb"
    chain.backfill_options_snapshots_to_warehouse(raw, again)
    for path in (db, again):
        with wh.warehouse_connection(path) as con:
            row = verified_sessions(con, later + timedelta(seconds=1), CLOSE.date())[CLOSE.date()]["SPY"]
            assert row["captured_utc"] == later.isoformat()
            assert row["total_net_gex_m"] == pytest.approx(0.06)
            assert con.execute("SELECT count(*), count(opra_proof) FROM options_surface_snapshots").fetchone() == (2, 1)
        assert wh.query_options_surface_history("SPY", db_path=path)[0]["captured_utc"] == later.isoformat()


@pytest.mark.parametrize("scope", [None, False, 1, "True", "mixed"])
def test_archive_scope_must_be_explicit_for_all_rows(tmp_path, scope):
    frame = chain.parse_schwab_chain(chain_data(), CLOSE.isoformat())
    if scope is not None:
        frame["full_chain_requested"] = [True] * (len(frame) - 1) + [False] if scope == "mixed" else scope
    db = tmp_path / "test.duckdb"
    chain._archive_frame(frame, tmp_path / "raw" / str(CLOSE.date()), "SPY", CLOSE)
    chain.backfill_options_snapshots_to_warehouse(tmp_path / "raw", db)
    assert not wh.query_options_surface_history("SPY", db_path=db)[0]["opra_verified"]
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(*), count(opra_proof) FROM options_surface_snapshots").fetchone() == (1, 0)


def test_detached_proof_never_fills_a_session(tmp_path, monkeypatch):
    from quant_system.research_os.opra_defense import verified_sessions

    row = run_collect(monkeypatch, tmp_path, chain_data())
    day = CLOSE.date()
    now = CLOSE + timedelta(seconds=1)
    db = tmp_path / "test.duckdb"
    empty = tmp_path / "missing.duckdb"
    assert wh.upsert_options_surface_snapshot(row, db_path=empty) == 1
    with wh.warehouse_connection(empty) as con:
        assert con.execute("SELECT count(opra_proof) FROM options_surface_snapshots").fetchone() == (0,)
    with wh.warehouse_connection(db) as con:
        assert "SPY" in verified_sessions(con, now, day)[day]
        con.execute("UPDATE opra_archive_files SET digest=repeat('0', 64)")
        assert not verified_sessions(con, now, day).get(day)
    assert not wh.query_options_surface_history("SPY", db_path=db)[0]["opra_verified"]


def test_close_needs_strikes_beyond_preview_range(tmp_path, monkeypatch):
    """两翼在常规预览之外时，尾盘自动任务应请求完整范围，不能改宽偏度门槛。"""
    from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator

    all_strikes = object()
    calls = []

    def get_chain(symbol, *, strike_count=None, strike_range=None, include_underlying_quote):
        calls.append((strike_count, strike_range, include_underlying_quote))
        data = chain_data(symbol)
        if strike_range is not all_strikes:
            for side in ("call", "put"):
                for strikes in data[side + "ExpDateMap"].values():
                    for rows in strikes.values():
                        rows[0]["delta"] *= 1.5
        return SimpleNamespace(status_code=200, json=lambda: data)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return CLOSE.astimezone(tz)

    client = SimpleNamespace(Options=SimpleNamespace(StrikeRange=SimpleNamespace(ALL=all_strikes)),
                             get_option_chain=get_chain)
    monkeypatch.setattr(schwab_oauth, "client", lambda: client)
    monkeypatch.setattr(chain, "datetime", Clock)
    monkeypatch.setattr(chain, "DEFAULT_OPTION_WATCHLIST", ("SPY",))
    limited = chain.collect_live_option_snapshots(["SPY"], snapshot_dir=tmp_path / "manual", persist_warehouse=False)
    assert limited[0]["quality"] == "preview"
    obj = AutopilotOrchestrator(options_snapshots_dir=tmp_path / "raw", runtime_config_path=tmp_path / "config.json")
    monkeypatch.setattr(obj, "_current_utc_now", lambda: CLOSE)
    result = obj._job_tradfi_opra_options_sync()
    assert result["payload"]["symbols"] == ["SPY"]
    assert calls == [(24, None, True), (None, all_strikes, True)]


def test_holiday_and_half_day():
    for iso in ("2026-12-25T14:51Z", "2026-12-24T18:09Z", "2026-07-03T14:00Z", "2026-06-15T20:02Z"):
        assert not _is_us_equity_opra_window(to_et(datetime.fromisoformat(iso)))
    assert _is_us_equity_opra_window(to_et(datetime.fromisoformat("2026-12-24T17:48Z")))


def test_wrong_symbol_never_archived(monkeypatch, tmp_path):
    rec = run_collect(monkeypatch, tmp_path, chain_data("QQQ"))
    assert rec.get("error")
    assert not list(tmp_path.rglob("*.parquet"))


def test_invalid_and_duplicate_quotes_do_not_change_indicators():
    raw = chain_data()
    valid = chain.parse_schwab_chain(raw, CLOSE.isoformat())
    bad = valid.iloc[:1].copy()
    bad["contract_symbol"] = "BAD"
    bad["bid"], bad["ask"], bad["gamma"], bad["iv"] = 15.0, 0.1, 100.0, 4
    mixed = pd.concat([valid, bad], ignore_index=True)
    assert chain.compute_chain_gex_and_tail(mixed) == chain.compute_chain_gex_and_tail(valid)
    assert chain.summarize_surface(mixed) == chain.summarize_surface(valid)
    doubled = pd.concat([valid, valid.iloc[:1]], ignore_index=True)
    assert chain.summarize_surface(doubled).n_contracts == len(valid) - 1


def test_two_captures_no_overwrite_and_rebuild(monkeypatch, tmp_path):
    first = run_collect(monkeypatch, tmp_path, chain_data())
    original = next(tmp_path.rglob("*.parquet"))
    before = original.read_bytes()
    later = CLOSE + timedelta(seconds=80)
    second = run_collect(monkeypatch, tmp_path, chain_data(when=later), later)
    assert before == original.read_bytes()
    assert len(list(tmp_path.rglob("*.parquet"))) == 2
    assert first["opra_proof"] and second["opra_proof"]
    assert first["available_ts"] > int(CLOSE.timestamp())
    assert first["captured_utc"] == CLOSE.isoformat()
    assert first["opra_proof"]["min_quote_ms"] == int(CLOSE.timestamp() * 1000) - 1000
    db = tmp_path / "rebuilt.duckdb"
    chain.backfill_options_snapshots_to_warehouse(tmp_path / "raw", db)
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(opra_proof) FROM options_surface_snapshots").fetchone()[0] == 2


@pytest.mark.parametrize("defect", ["delayed", "unproven", "stale", "future", "clockless", "spot", "duplicate", "identity"])
def test_bad_quotes_never_certified(monkeypatch, tmp_path, defect):
    raw = chain_data()
    if defect == "delayed":
        raw["isDelayed"] = True
    if defect == "unproven":
        del raw["isDelayed"]
    if defect == "spot":
        raw["underlying"]["quoteTime"] += 1001
    for book in (raw["callExpDateMap"], raw["putExpDateMap"]):
        for strikes in book.values():
            for contracts in strikes.values():
                c = contracts[0]
                if defect == "future":
                    c["quoteTimeInLong"] += 1001
                if defect == "clockless":
                    del c["quoteTimeInLong"]
                if defect == "stale":
                    c["quoteTimeInLong"] -= 1_000_000
                if defect == "duplicate":
                    contracts.append(c.copy())
                if defect == "identity":
                    c["symbol"] = c["symbol"].replace("SPY", "QQQ")
    rec = run_collect(monkeypatch, tmp_path, raw)
    assert "quality" in rec and not rec.get("opra_proof")


def test_legacy_diagnostics_not_certified(tmp_path):
    folder = tmp_path / "raw" / "2026-06-15"
    folder.mkdir(parents=True)
    old = chain.parse_schwab_chain(chain_data(), CLOSE.isoformat())
    old = old.drop(columns=[k for k in old if "quote" in k or "delay" in k])
    old.to_parquet(folder / "SPY.parquet")
    chain.backfill_options_snapshots_to_warehouse(tmp_path / "raw", tmp_path / "rebuild.duckdb")
    rec = json.loads((folder / "summary.json").read_text())["SPY"]
    assert rec.get("quality") and not rec.get("opra_proof")


def test_partial_replay_and_off_clock_are_not_mistaken_for_close(monkeypatch, tmp_path):
    raw = chain_data()
    one = next(iter(raw["callExpDateMap"].values()))["95"][0]
    one["quoteTimeInLong"] += 1001
    rec = run_collect(monkeypatch, tmp_path, raw)
    assert rec["n_contracts"] == 11
    assert rec["opra_proof"]
    early = CLOSE - timedelta(hours=2)
    assert not run_collect(monkeypatch, tmp_path, chain_data(when=early), early).get("opra_proof")

def test_replay_summary_alone_cannot_certify_a_session(tmp_path):
    day = tmp_path / "raw" / "2026-06-15"
    day.mkdir(parents=True)
    (day / "summary.json").write_text(json.dumps({"SPY": {
        "symbol": "SPY", "as_of_date": day.name, "captured_utc": CLOSE.isoformat(), "opra_proof": {"version": 1},
    }}))
    db = tmp_path / "replay.duckdb"
    chain.backfill_options_snapshots_to_warehouse(day.parent, db)
    assert wh.query_options_surface_history("SPY", db_path=db)
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(opra_proof) FROM options_surface_snapshots").fetchone()[0] == 0


def test_scheduler_honors_close_even_after_intraday_refresh(tmp_path, monkeypatch):
    from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
    from quant_system.options.opra import CLOSE_WINDOW

    obj = AutopilotOrchestrator(options_snapshots_dir=tmp_path)
    earlier = CLOSE - timedelta(hours=1)
    called = []
    monkeypatch.setattr(obj, "_current_utc_now", lambda: earlier)
    monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse", lambda **kw: {})
    monkeypatch.setattr(chain, "collect_live_option_snapshots", lambda **kw: called.append(1) or [])
    folder = tmp_path / "2026-06-15"
    folder.mkdir()
    (folder / "summary.json").write_text("{}")
    assert obj._job_tradfi_opra_options_sync()["skipped"]
    assert not called
    monkeypatch.setattr(obj, "_current_utc_now", lambda: CLOSE)
    obj._job_tradfi_opra_options_sync()
    assert called == [1]
    from quant_system.dashboard.autopilot_orchestrator import _opra_delay

    assert _opra_delay(earlier, 3600) == (CLOSE.replace(hour=20, minute=0, microsecond=0)
                                         - CLOSE_WINDOW - earlier).total_seconds()
    assert _opra_delay(CLOSE, 3600) < 600
    assert _opra_delay(CLOSE.replace(hour=21), 3600) == 3600


def test_price_replay_uses_stored_receipt_not_earlier_summary(tmp_path):
    raw = tmp_path / "raw" / "2026-06-15"
    raw.mkdir(parents=True)
    df = chain.parse_schwab_chain(chain_data(), CLOSE.isoformat())
    df["received_ts"] = int((CLOSE + timedelta(days=1)).timestamp())
    df.to_parquet(raw / "SPY.parquet")
    db = tmp_path / "test.duckdb"
    chain.backfill_options_snapshots_to_warehouse(raw.parent, db)
    assert not wh.query_options_surface_history("SPY", db_path=db, end_date="2026-06-15")
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(opra_proof) FROM options_surface_snapshots").fetchone()[0] == 0


def test_quote_identity_uses_canonical_occ_code():
    raw = chain_data()
    contracts = next(iter(raw["callExpDateMap"].values()))["95"]
    contracts.append(dict(contracts[0], symbol=contracts[0]["symbol"].replace(" ", "")))
    df = chain.parse_schwab_chain(raw, CLOSE.isoformat())
    assert len(chain.valid_quotes(df)) == 11
    assert chain.summarize_surface(df).n_contracts == 11


@pytest.mark.parametrize("defect", ["wrong_days", "no_near_delta", "before_window", "missing_multiplier",
                                   "wrong_strike", "bad_size", "no_standard_flag", "bad_coverage"])
def test_unfit_quotes_cannot_create_verified_days(monkeypatch, tmp_path, defect):
    when = CLOSE.replace(minute=45) if defect == "before_window" else CLOSE
    raw = chain_data(when=when)
    for side in ("callExpDateMap", "putExpDateMap"):
        terms = raw[side]
        if defect == "wrong_days":
            del terms[list(terms)[-1]]
            next(iter(terms.values()))["100"][0]["daysToExpiration"] = 90
        for rows in terms.values():
            for contracts in rows.values():
                contract = contracts[0]
                if defect == "wrong_strike":
                    contract["strikePrice"] += 0.0003
                if defect == "missing_multiplier":
                    contract.pop("multiplier", None)
                if defect == "no_standard_flag":
                    contract.pop("nonStandard", None)
                if defect == "no_near_delta" and side == "putExpDateMap":
                    contract["delta"] = -0.95
                if defect == "bad_size":
                    contract["openInterest"] = -0.8
                if defect == "bad_coverage" and 90 == contract["daysToExpiration"] and side == "putExpDateMap":
                    contract["isDelayed"] = True
    rec = run_collect(monkeypatch, tmp_path, raw, when)
    assert rec.get("quality") != "verified" and not rec.get("opra_proof")


def test_broker_volatility_always_in_percent():
    raw = chain_data()
    series = next(iter(raw["callExpDateMap"].values()))
    for row, iv in zip(series.values(), [2.9, 3.0, 3.01]):
        row[0]["volatility"] = iv
    np_iv = chain.parse_schwab_chain(raw).iloc[:3]["iv"].tolist()
    assert np_iv == pytest.approx([0.029, 0.03, 0.0301])


def test_later_preview_not_selected_over_close_capture(monkeypatch, tmp_path):
    first = run_collect(monkeypatch, tmp_path, chain_data())
    later = CLOSE + timedelta(minutes=13)
    run_collect(monkeypatch, tmp_path, chain_data(when=later), later)
    for end in (None, "2026-06-15"):
        row = wh.query_options_surface_history("SPY", db_path=tmp_path / "test.duckdb", end_date=end)[0]
        assert row["captured_utc"] == first["captured_utc"]
        assert row["opra_verified"] is True


def test_late_receipt_cannot_keep_original_proof(monkeypatch, tmp_path):
    raw = tmp_path / "raw"
    db = tmp_path / "test.duckdb"
    with monkeypatch.context() as clock:
        run_collect(clock, tmp_path, chain_data())
    path = next(raw.rglob("*.parquet"))
    chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True)
    df = pd.read_parquet(path)
    df["received_ts"] = int((CLOSE + timedelta(days=1)).timestamp())
    df.to_parquet(path)
    chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True)
    assert not wh.query_options_surface_history("SPY", db_path=db, end_date="2026-06-15")
    assert not wh.query_options_surface_history("SPY", db_path=db)[0]["opra_verified"]
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(opra_proof) FROM options_surface_snapshots").fetchone()[0] == 0


def test_auto_uses_current_warehouse_and_skips_non_proven_edfs(monkeypatch, tmp_path):
    from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator

    calls = []
    events = []
    obj = AutopilotOrchestrator(
        options_snapshots_dir=tmp_path / "options_snapshots", runtime_config_path=tmp_path / "config.json",
        edfs_scheduler=SimpleNamespace(enqueue_event=lambda event: events.append(event)),
    )
    monkeypatch.setattr(obj, "_current_utc_now", lambda: CLOSE)

    def recording(**kwargs):
        calls.append(kwargs.get("warehouse_db_path"))
        return {}
    monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse", recording)
    monkeypatch.setattr(chain, "collect_live_option_snapshots",
                        lambda **kw: recording(**kw) or [{"symbol": "SPY", "quality": "preview"}])
    output = obj._job_tradfi_opra_options_sync()
    assert output["payload"]["symbols_count"] == 0
    assert not events
    assert calls == [tmp_path / "research_os" / "market_warehouse.duckdb"] * 2


def test_preview_never_triggers_new_research_or_success_notice(monkeypatch, tmp_path):
    from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator

    events = []
    obj = AutopilotOrchestrator(
        options_snapshots_dir=tmp_path / "options_snapshots", runtime_config_path=tmp_path / "config.json",
        edfs_scheduler=SimpleNamespace(enqueue_event=lambda event: events.append(event)),
    )
    monkeypatch.setattr(obj, "_current_utc_now", lambda: CLOSE)
    monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse", lambda **kw: {})
    old = {"symbol": "SPY", "data_source": "schwab_opra_live", "n_contracts": 500}
    for row in (old, dict(old, quality="verified"), dict(old, quality="preview")):
        monkeypatch.setattr(chain, "collect_live_option_snapshots", lambda row=row, **kw: [row])
        output = obj._job_tradfi_opra_options_sync()
        assert output["payload"]["symbols_count"] == 0 and not events
        assert output["payload"]["preview_count"] == 1
    monkeypatch.setattr(chain, "collect_live_option_snapshots", lambda **kw: [{"symbol": "SPY", "error": "HTTP 500"}])
    output = obj._job_tradfi_opra_options_sync()
    assert output["skipped"] and output["payload"]["failed_count"] == 1
    assert "失败" in output["summary"] and not events


def bind_test_archive(row, db):
    stamp = datetime.fromisoformat(row["captured_utc"])
    name = f"captures/{stamp:%H%M%S%f}/SPY.parquet"
    row["opra_proof"].update(full_chain_requested=True, archive_file=name, archive_digest="a"*64)
    assert not chain._bind_archive(db, str(CLOSE.date()), {name: "a"*64})


def test_same_second_capture_uses_first_valid_observation(tmp_path):
    db = tmp_path / "tie.duckdb"
    first = chain._snapshot_record(chain.parse_schwab_chain(chain_data(), CLOSE.isoformat()),
                                   "SPY", "2026-06-15", "schwab_opra_live", CLOSE)
    later = CLOSE + timedelta(milliseconds=90)
    last = chain._snapshot_record(chain.parse_schwab_chain(chain_data(when=later), later.isoformat()),
                                  "SPY", "2026-06-15", "schwab_opra_live", later)
    for row in (last, first):
        bind_test_archive(row, db)
    wh.upsert_options_surface_snapshot([last, first], db_path=db)
    assert wh.query_options_surface_history("SPY", db_path=db)[0]["captured_utc"] == first["captured_utc"]


@pytest.mark.parametrize("defect", ["crossed", "future", "unreadable"])
def test_rejected_raw_replaces_no_other_proof(monkeypatch, tmp_path, defect):
    raw, db = tmp_path / "raw", tmp_path / "test.duckdb"
    with monkeypatch.context() as clock:
        run_collect(clock, tmp_path, chain_data())
    path = next(raw.rglob("*.parquet"))
    later = CLOSE + timedelta(minutes=1)
    with monkeypatch.context() as clock:
        run_collect(clock, tmp_path, chain_data(when=later), when=later)
    chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True)
    if defect == "unreadable":
        path.write_bytes(b"invalid")
    else:
        frame = pd.read_parquet(path)
        if defect == "crossed":
            frame["bid"] = frame["ask"] + 1
        else:
            frame["received_ts"] = int(datetime.now(timezone.utc).timestamp()) + 86400
        frame.to_parquet(path)
    out = chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True)
    assert out["rejected_files"] == 1
    with wh.warehouse_connection(db) as con:
        valid = con.execute("SELECT captured_utc FROM options_surface_snapshots WHERE opra_proof IS NOT NULL").fetchall()
    assert valid == [(later.isoformat(),)]


@pytest.mark.parametrize("shift", [timedelta(days=1), timedelta(minutes=2)])
def test_changed_archive_clock_cannot_keep_earlier_proof(monkeypatch, tmp_path, shift):
    with monkeypatch.context() as clock:
        run_collect(clock, tmp_path, chain_data())
    raw, db = tmp_path / "raw", tmp_path / "test.duckdb"
    path = next(raw.rglob("*.parquet"))
    later = CLOSE + timedelta(minutes=1)
    with monkeypatch.context() as clock:
        run_collect(clock, tmp_path, chain_data(when=later), when=later)
    chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True)
    frame = pd.read_parquet(path)
    frame["captured_utc"] = (CLOSE + shift).isoformat()
    frame.to_parquet(path)
    chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True)
    rows = wh.query_options_surface_history("SPY", db_path=db)
    assert rows[0]["captured_utc"] == later.isoformat()
    with wh.warehouse_connection(db) as con:
        assert not con.execute("""
            SELECT 1 FROM options_surface_snapshots WHERE opra_proof IS NOT NULL AND captured_utc = ?
        """, [CLOSE.isoformat()]).fetchone()


@pytest.mark.parametrize("age_ms,valid", [(299625, True), (300000, True), (300001, False), (-1, False)])
def test_quote_age_uses_receive_instant_not_rounded_release_second(age_ms, valid):
    raw = chain_data()
    frame = chain.parse_schwab_chain(raw, CLOSE.isoformat())
    frame["quote_ms"] = int(CLOSE.timestamp() * 1000) - age_ms
    rec = chain._snapshot_record(frame, "SPY", "2026-06-15", "schwab_opra_live", CLOSE)
    assert (rec["quality"] == "verified") is valid
    if valid:
        from quant_system.options.opra import eligible_snapshot
        assert not eligible_snapshot(rec, "SPY", "2026-06-15", CLOSE)
        assert eligible_snapshot(rec, "SPY", "2026-06-15", CLOSE + timedelta(seconds=1))


def test_later_receipt_excludes_only_old_contracts():
    frame = chain.parse_schwab_chain(chain_data(), CLOSE.isoformat())
    frame["received_ts"] = int(CLOSE.timestamp()) + 30
    frame.loc[0, "quote_ms"] = int(CLOSE.timestamp() * 1000) - 280000
    rec = chain._snapshot_record(frame, "SPY", "2026-06-15", "schwab_opra_parquet_backfill",
                                 CLOSE + timedelta(minutes=1))
    assert rec["quality"] == "verified"
    assert rec["rejected_count"] == 1


def test_corrupt_file_revoked_before_first_visible_second(monkeypatch, tmp_path):
    assert run_collect(monkeypatch, tmp_path, chain_data())["quality"] == "verified"
    raw, db = tmp_path / "raw", tmp_path / "test.duckdb"
    path = next(raw.rglob("*.parquet"))
    frame = pd.read_parquet(path)
    frame["bid"] = frame["ask"] + 1
    frame.to_parquet(path)
    # 采集时刻仍停在原来的毫秒。待下一秒才可用的证明也必须撤销。
    assert chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True)["rejected_files"] == 1
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(opra_proof) FROM options_surface_snapshots").fetchone()[0] == 0


def test_near_maturity_cannot_differ_between_skew_and_atm():
    frame = chain.parse_schwab_chain(chain_data(), CLOSE.isoformat())
    frame.loc[frame.dte == 30, "dte"] = 42
    base = chain.summarize_surface(frame)
    odd = frame.iloc[[0]].copy()
    odd["dte"], odd["strike"], odd["iv"], odd["contract_symbol"] = 19, 150., 1.8, "SPY   260704C00150000"
    check = chain.summarize_surface(pd.concat([frame, odd], ignore_index=True))
    assert check.iv_30d == base.iv_30d
    assert check.skew_25d == base.skew_25d


def test_ledger_cannot_certify_delayed_archive_with_fresh_capture_stamp():
    frame = chain.parse_schwab_chain(chain_data(), CLOSE.isoformat())
    frame["received_ts"] = int(CLOSE.timestamp()) + 400
    result = chain._snapshot_record(frame, "SPY", "2026-06-15", "schwab_opra_parquet_backfill",
                                    CLOSE + timedelta(minutes=9))
    assert result["quality"] == "preview"
    assert not result.get("opra_proof")


@pytest.mark.parametrize("defect", ["file", "folder", "root", "clock"])
def test_archive_loss_or_clock_change_revokes_proof(monkeypatch, tmp_path, defect):
    raw, db = tmp_path / "raw", tmp_path / "test.duckdb"
    with monkeypatch.context() as clock:
        run_collect(clock, tmp_path, chain_data())
    path = next(raw.rglob("*.parquet"))
    if defect == "clock":
        frame = pd.read_parquet(path)
        frame["captured_utc"] = (CLOSE - timedelta(milliseconds=890)).isoformat()
        frame.to_parquet(path)
    else:
        {"file": path, "folder": path.parent, "root": raw}[defect].rename(tmp_path / "moved")
    chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True)
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(opra_proof) FROM options_surface_snapshots").fetchone()[0] == 0


def test_single_day_scan_does_not_revoke_other_dates(monkeypatch, tmp_path):
    raw, db = tmp_path / "raw", tmp_path / "test.duckdb"
    with monkeypatch.context() as clock:
        run_collect(clock, tmp_path, chain_data())
    next(raw.rglob("*.parquet")).rename(tmp_path / "moved")
    result = chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True, session_day="2026-06-16")
    assert result["days_scanned"] == 0
    assert wh.query_options_surface_history("SPY", db_path=db)[0]["opra_verified"]


@pytest.mark.parametrize("field,value", [
    ("mini", True), ("expirationDate", "2030-03-15T20:00:00Z"), ("expiry_key", "31"),
])
def test_conflicting_standard_contract_is_never_certified(field, value):
    raw = chain_data()
    for side in ("call", "put"):
        book = raw[side+"ExpDateMap"]
        for key, strikes in list(book.items()):
            if field == "expiry_key":
                book[key.split(":")[0]+":"+value] = book.pop(key)
            else:
                for row in strikes.values():
                    row[0][field] = value
    frame = chain.parse_schwab_chain(raw, CLOSE.isoformat())
    assert not chain._snapshot_record(frame, "SPY", str(CLOSE.date()), "schwab_opra_live", CLOSE).get("opra_proof")


def test_independent_receipt_order_and_visible_second(monkeypatch, tmp_path):
    from quant_system.research_os.opra_defense import verified_sessions

    db = tmp_path / "clock.duckdb"
    second = CLOSE.replace(microsecond=0)
    after = CLOSE + timedelta(seconds=1)
    for capture, receipt in ((100, 950), (200, 250)):
        when = second + timedelta(milliseconds=capture)
        frame = chain.parse_schwab_chain(chain_data(when=when), when.isoformat())
        frame["received_ts"] = int(second.timestamp()) * 1000 + receipt
        row = chain._snapshot_record(frame, "SPY", str(CLOSE.date()), "schwab_opra_live", after)
        assert row["quality"] == "verified"
        bind_test_archive(row, db)
        wh.upsert_options_surface_snapshot(row, db_path=db)
    with wh.warehouse_connection(db) as con:
        chosen = verified_sessions(con, after, CLOSE.date())[CLOSE.date()]["SPY"]
    expected = second + timedelta(milliseconds=200)
    assert datetime.fromisoformat(chosen["captured_utc"]) == expected
    assert wh.query_options_surface_history("SPY", db_path=db)[0]["captured_utc"] == expected.isoformat()

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return CLOSE.astimezone(tz)

    monkeypatch.setattr(wh, "datetime", Clock)
    assert not wh.query_options_surface_history("SPY", end_date=str(CLOSE.date()), db_path=db)


@pytest.mark.parametrize("when", ["login", "retry"])
def test_auto_checks_real_clock_at_wire_send(monkeypatch, tmp_path, when):
    moment = CLOSE
    sent = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz)

    def send(symbol, **kwargs):
        nonlocal moment
        if when == "retry" and "include_underlying_quote" in kwargs:
            moment = CLOSE + timedelta(minutes=10)
            raise TypeError("include_underlying_quote")
        sent.append(symbol)
        return SimpleNamespace(status_code=200, json=chain_data)

    def client():
        nonlocal moment
        if when == "login":
            moment = CLOSE + timedelta(minutes=10)
        return SimpleNamespace(Options=SimpleNamespace(StrikeRange=SimpleNamespace(ALL=1)), get_option_chain=send)

    monkeypatch.setattr(chain, "datetime", Clock)
    monkeypatch.setattr(schwab_oauth, "client", client)
    result = chain.collect_live_option_snapshots(["SPY"], None, tmp_path, persist_warehouse=False)
    assert result[0].get("error") and not sent and not list(tmp_path.rglob("*.parquet"))
