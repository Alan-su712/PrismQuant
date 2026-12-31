"""收盘批次只接假客户端和临时库。"""
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from quant_system.broker import schwab_oauth
from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.options import schwab_chain as chain
from quant_system.research_os import data_warehouse as wh, opra_defense
from tests.quant_system.test_opra_point_in_time import CLOSE, chain_data, run_collect


@pytest.mark.parametrize("nth", [1, 2])
def test_io_error_is_not_evidence_that_a_quote_was_replaced(tmp_path, monkeypatch, nth):
    with monkeypatch.context() as clock:
        assert run_collect(clock, tmp_path, chain_data())["quality"] == "verified"
    raw, db = tmp_path / "raw", tmp_path / "test.duckdb"
    target = next(raw.rglob("*.parquet"))
    original = Path.read_bytes
    calls = 0

    def read(path):
        nonlocal calls
        if path == target:
            calls += 1
            if calls == nth:
                raise PermissionError("暂时占用")
        return original(path)

    def proof():
        with wh.warehouse_connection(db) as con:
            return con.execute("SELECT available_ts, opra_proof FROM options_surface_snapshots").fetchall()

    before = proof()
    assert before[0][1]
    with monkeypatch.context() as transient:
        transient.setattr(Path, "read_bytes", read)
        try:
            chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True, force_recompute=True)
        except PermissionError:
            pass
        else:
            assert proof() == before
            pytest.fail("扫描不完整时需要报告失败")
    assert proof() == before
    chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True)
    assert proof() == before


def test_required_daily_price_has_priority_over_optional_symbol(tmp_path, monkeypatch):
    obj = AutopilotOrchestrator(runtime_config_path=tmp_path / "config.json", options_snapshots_dir=tmp_path / "raw")
    with wh.warehouse_connection(obj._resolve_warehouse_path()):
        pass
    now = CLOSE.replace(minute=59, second=58)
    order = []
    monkeypatch.setattr(obj, "_current_utc_now", lambda: now)
    monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse", lambda **kw: {"ok": True})
    monkeypatch.setattr(opra_defense, "verified_sessions",
                        lambda con, stamp, day: {day: dict.fromkeys(opra_defense.SYMBOLS)})
    monkeypatch.setattr(opra_defense, "missing_daily", lambda *a: [] if order else ["SPY"])
    monkeypatch.setattr(schwab_oauth, "client", object)

    def collect(**kw):
        nonlocal now
        order.extend(kw["symbols"])
        now += timedelta(seconds=2)
        return []

    def sync(client, names, stamp, db):
        assert wh._OPRA_NOWAIT.get()
        order.extend(names)
        return {"SPY": 120}

    monkeypatch.setattr(chain, "collect_live_option_snapshots", collect)
    monkeypatch.setattr(opra_defense, "sync_daily", sync)
    obj._job_tradfi_opra_options_sync()
    assert order == ["SPY", "MU"]
    assert not wh._OPRA_NOWAIT.get()


def test_close_does_not_mistake_a_row_count_for_a_complete_history(tmp_path, monkeypatch):
    obj = AutopilotOrchestrator(runtime_config_path=tmp_path / "config.json", options_snapshots_dir=tmp_path / "raw")
    stamp = CLOSE
    waiting = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return stamp.astimezone(tz)

    client = SimpleNamespace(Options=SimpleNamespace(StrikeRange=SimpleNamespace(ALL=object())),
                             get_option_chain=lambda *a, **kw: SimpleNamespace(status_code=200, json=chain_data))
    bind = chain._bind_archive
    upsert = wh.upsert_options_surface_snapshot

    def record(fn):
        def observe(*a, **kw):
            waiting.append(wh._OPRA_NOWAIT.get())
            return fn(*a, **kw)
        return observe

    monkeypatch.setattr(obj, "_current_utc_now", lambda: stamp)
    monkeypatch.setattr(chain, "datetime", Clock)
    monkeypatch.setattr(chain, "DEFAULT_OPTION_WATCHLIST", ("SPY",))
    monkeypatch.setattr(schwab_oauth, "client", lambda: client)
    monkeypatch.setattr(chain, "_bind_archive", record(bind))
    monkeypatch.setattr(wh, "upsert_options_surface_snapshot", record(upsert))
    monkeypatch.setattr(opra_defense, "sync_daily", lambda *a: {"SPY": 200})
    reply = obj._job_tradfi_opra_options_sync()
    assert reply["payload"]["symbols_count"] == 1
    assert (reply["payload"]["daily_missing"], waiting) == (1, [True, True])
    assert reply["payload"]["close_sample_ready"] is False
    assert not wh._OPRA_NOWAIT.get()


def test_unreadable_archive_directory_does_not_revoke_a_quote(tmp_path, monkeypatch):
    import os

    with monkeypatch.context() as clock:
        run_collect(clock, tmp_path, chain_data())
    raw, db = tmp_path / "raw", tmp_path / "test.duckdb"
    target = next(raw.rglob("*.parquet")).parent

    def guarded(fn):
        def listing(path):
            if Path(path) == target:
                raise PermissionError("目录暂时占用")
            return fn(path)
        return listing

    with monkeypatch.context() as fault:
        fault.setattr(os, "scandir", guarded(os.scandir))
        fault.setattr(os, "listdir", guarded(os.listdir))
        try:
            chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True)
        except PermissionError:
            pass
    with wh.warehouse_connection(db) as con:
        assert con.execute("SELECT count(opra_proof) FROM options_surface_snapshots").fetchone() == (1,)


def test_capture_while_scanner_is_waiting_is_not_lost(tmp_path, monkeypatch):
    from contextlib import contextmanager

    raw, db = tmp_path / "raw", tmp_path / "test.duckdb"
    with wh.warehouse_connection(db):
        pass
    original = wh.warehouse_connection
    called = []

    @contextmanager
    def before_lock(path):
        if not called:
            called.append(path)
            with monkeypatch.context() as clock:
                clock.setattr(wh, "warehouse_connection", original)
                run_collect(clock, tmp_path, chain_data())
        with original(path) as con:
            yield con

    monkeypatch.setattr(wh, "warehouse_connection", before_lock)
    chain.backfill_options_snapshots_to_warehouse(raw, db, incremental=True)
    assert called == [db]
    with original(db) as con:
        assert con.execute("SELECT count(opra_proof) FROM options_surface_snapshots").fetchone() == (1,)


def test_an_extra_symbol_cannot_delay_the_eighth_quote(tmp_path, monkeypatch):
    obj = AutopilotOrchestrator(runtime_config_path=tmp_path / "config.json", options_snapshots_dir=tmp_path / "raw")
    with wh.warehouse_connection(obj._resolve_warehouse_path()):
        pass
    stamp = CLOSE.replace(minute=59, second=58)
    calls = []
    monkeypatch.setattr(obj, "_current_utc_now", lambda: stamp)
    monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse", lambda **kw: {"ok": True})
    monkeypatch.setattr(opra_defense, "verified_sessions",
                        lambda con, now, day: {day: dict.fromkeys(opra_defense.SYMBOLS[:-1])})
    monkeypatch.setattr(opra_defense, "missing_daily", lambda *a: ["SPY"])
    monkeypatch.setattr(schwab_oauth, "client", object)

    def collect(**kw):
        calls.extend(kw["symbols"])
        return []

    def sync(*args):
        nonlocal stamp
        calls.append("补线")
        stamp += timedelta(seconds=2)

    monkeypatch.setattr(chain, "collect_live_option_snapshots", collect)
    monkeypatch.setattr(opra_defense, "sync_daily", sync)
    obj._job_tradfi_opra_options_sync()
    assert calls == ["AVGO", "补线"]


def test_daily_batch_stops_before_sending_next_request_after_close(tmp_path, monkeypatch):
    import time

    calls = []
    started = CLOSE.replace(minute=59, second=58)
    monkeypatch.setattr(time, "monotonic", lambda: len(calls)*2.)

    def request(symbol, **kw):
        calls.append(symbol)
        return SimpleNamespace(status_code=500)

    with wh.opra_warehouse_nowait():
        opra_defense.sync_daily(SimpleNamespace(get_price_history_every_day=request),
                                 ["SPY", "QQQ"], started, tmp_path / "sample.duckdb")
    assert calls == ["SPY"]
