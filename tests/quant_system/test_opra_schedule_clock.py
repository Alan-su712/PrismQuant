"""离线回放收盘前后调度，禁止向真实行情发请求。"""
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.broker import schwab_oauth
from quant_system.dashboard import autopilot_orchestrator as scheduler
from quant_system.options import schwab_chain as chain
from quant_system.research_os import data_warehouse as warehouse

JOB = "tradfi_opra_options_sync"
CLOSE = datetime(2026, 12, 28, 21, tzinfo=timezone.utc)
HALF_DAY = datetime(2026, 12, 24, 18, tzinfo=timezone.utc)


@pytest.fixture
def replay(monkeypatch, tmp_path):
    clock = SimpleNamespace(now=CLOSE - timedelta(seconds=90))
    calls = []
    events = []
    obj = scheduler.AutopilotOrchestrator(
        runtime_config_path=tmp_path / "config.json", options_snapshots_dir=tmp_path / "raw",
        edfs_scheduler=SimpleNamespace(enqueue_event=events.append),
    )
    monkeypatch.setattr(obj, "_current_utc_now", lambda: clock.now)
    monkeypatch.setattr(chain, "collect_live_option_snapshots",
                        lambda **kw: calls.append(kw) or [{"symbol": "SPY", "quality": "preview"}])
    monkeypatch.setattr(schwab_oauth, "client", lambda: pytest.fail("不应访问实际行情"))
    return obj, clock, calls, events


@pytest.mark.parametrize("close", [CLOSE, HALF_DAY])
@pytest.mark.parametrize("recent", [True, False])
def test_refresh_clock_after_backfill(replay, monkeypatch, close, recent):
    obj, clock, calls, _ = replay
    clock.now = close - timedelta(minutes=15, seconds=5)
    if recent:
        summary = obj.options_snapshots_dir / str(close.date()) / "summary.json"
        summary.parent.mkdir(parents=True)
        summary.write_text("{}", encoding="utf8")
        os.utime(summary, (clock.now.timestamp() - 60,) * 2)

    def backfill(**kw):
        clock.now += timedelta(seconds=10)
        return {"ok": True}

    monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse", backfill)
    obj._job_tradfi_opra_options_sync()
    assert len(calls) == 1 and calls[0]["strike_count"] is None
    assert calls[0]["symbols"] == list(chain.DEFAULT_OPTION_WATCHLIST)


@pytest.mark.parametrize("stage", ["回灌", "读库"])
def test_wait_crosses_close(replay, monkeypatch, stage):
    obj, clock, calls, _ = replay
    db = obj._resolve_warehouse_path()
    db.parent.mkdir(parents=True)
    db.touch()

    def backfill(**kw):
        if stage == "回灌":
            clock.now = CLOSE
        return {"ok": True}

    def blocked(*args):
        clock.now = CLOSE
        raise TimeoutError

    monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse", backfill)
    monkeypatch.setattr(warehouse, "warehouse_connection", blocked)
    result = obj._job_tradfi_opra_options_sync()
    assert not calls and result["skipped"]


@pytest.mark.parametrize("close", [CLOSE, HALF_DAY])
def test_archive_before_retry_on_locked_warehouse(replay, monkeypatch, close):
    obj, clock, calls, events = replay
    clock.now = close - timedelta(seconds=90)
    db = obj._resolve_warehouse_path()
    db.parent.mkdir(parents=True)
    db.touch()
    scans = []

    def blocked(*args):
        raise TimeoutError

    monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse",
                        lambda **kw: scans.append(kw.get("session_day")) or {"ok": True})
    monkeypatch.setattr(warehouse, "warehouse_connection", blocked)
    job = obj._jobs[JOB]
    result = obj._execute_job(job)
    assert len(calls) == 1 and not calls[0]["persist_warehouse"] and calls[0]["strike_count"] is None
    assert scans == [str(close.date())]
    assert not result["ok"] and "待补录" in result["summary"] and not events
    assert job.last_payload["symbols_count"] == 0 and job.last_payload["archived_count"] == 1
    assert 0 < job.next_run_mono - scheduler.time.monotonic() < 90


@pytest.mark.parametrize("code", [401, 503])
def test_all_requests_failed_are_not_a_success(replay, monkeypatch, code):
    obj, clock, _, _ = replay
    monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse", lambda **kw: {"ok": True})
    monkeypatch.setattr(chain, "collect_live_option_snapshots",
                        lambda **kw: [{"symbol": s, "error": f"HTTP {code}"} for s in kw["symbols"]])
    job = obj._jobs[JOB]
    job.last_payload = {"symbols_count": 8}
    result = obj._execute_job(job)
    assert not result["ok"] and not result["skipped"]
    assert job.fail_streak == 1 and job.ok_count == 0 and job.last_error
    assert job.last_payload["symbols_count"] == 0
    assert job.last_payload["failed_count"] == len(chain.DEFAULT_OPTION_WATCHLIST)
    assert 0 < job.next_run_mono - scheduler.time.monotonic() < (CLOSE - clock.now).total_seconds()


def test_recover_archived_snapshot_without_another_request(tmp_path, monkeypatch):
    """首轮锁忙只留原件。恢复后重建证明，缺哪条日线只补哪条。"""
    from tests.quant_system.test_opra_point_in_time import CLOSE as sample_time, chain_data
    from quant_system.research_os import opra_defense

    obj = scheduler.AutopilotOrchestrator(
        runtime_config_path=tmp_path / "config.json", options_snapshots_dir=tmp_path / "raw",
    )
    db = obj._resolve_warehouse_path()
    with warehouse.warehouse_connection(db):
        pass
    requests = []
    prices = []
    stamp = sample_time

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return stamp.astimezone(tz)

    def blocked(*args):
        raise TimeoutError

    def reply(symbol, **kw):
        requests.append(symbol)
        return SimpleNamespace(status_code=200, json=lambda: chain_data(symbol))

    def sync(client, names, now, path):
        prices.extend(names)
        return {s: 0 for s in names}

    client = SimpleNamespace(Options=SimpleNamespace(StrikeRange=SimpleNamespace(ALL=object())),
                             get_option_chain=reply)
    monkeypatch.setattr(obj, "_current_utc_now", lambda: stamp)
    monkeypatch.setattr(schwab_oauth, "client", lambda: client)
    monkeypatch.setattr(chain, "datetime", Clock)
    monkeypatch.setattr(chain, "DEFAULT_OPTION_WATCHLIST", ("SPY",))
    monkeypatch.setattr(opra_defense, "sync_daily", sync)
    with monkeypatch.context() as outage:
        outage.setattr(warehouse, "warehouse_connection", blocked)
        first = obj._job_tradfi_opra_options_sync()
    assert not first["ok"] and len(list(obj.options_snapshots_dir.rglob("*.parquet"))) == 1
    assert requests == ["SPY"] and not prices
    stamp += timedelta(minutes=3)
    second = obj._job_tradfi_opra_options_sync()
    assert requests == ["SPY"] and prices == ["SPY"]
    assert second["payload"]["daily_missing"] == 1
    with warehouse.warehouse_connection(db) as con:
        assert "SPY" in opra_defense.verified_sessions(con, stamp, stamp.date())[stamp.date()]


def test_cancel_during_backfill_prevents_dispatch(replay, monkeypatch):
    obj, _, calls, _ = replay
    job = obj._jobs[JOB]

    def cancel(**kw):
        job.cancelled = True
        return {"ok": True}

    monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse", cancel)
    result = obj._execute_job(job)
    assert result["skipped"] and not calls


def test_failed_fetch_clears_old_payload(replay, monkeypatch):
    obj, _, _, _ = replay
    job = obj._jobs[JOB]
    job.last_payload = {"symbols_count": 8}

    def fail(**kw):
        raise TimeoutError

    monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse", lambda **kw: {"ok": True})
    monkeypatch.setattr(chain, "collect_live_option_snapshots", fail)
    result = obj._execute_job(job)
    assert not result["ok"] and job.last_error and not job.last_payload


@pytest.mark.parametrize("close", [CLOSE, HALF_DAY])
def test_restarting_scheduler_during_close_does_not_wait_past_deadline(monkeypatch, tmp_path, close):
    monkeypatch.setattr(scheduler.AutopilotOrchestrator, "_current_utc_now",
                        lambda self: close - timedelta(seconds=20))
    obj = scheduler.AutopilotOrchestrator(runtime_config_path=tmp_path / "config.json")
    assert obj._jobs[JOB].next_run_mono <= scheduler.time.monotonic()


def test_progress_observed_after_lock_wait_is_not_fetched_twice(replay, monkeypatch):
    from contextlib import contextmanager
    from quant_system.research_os import opra_defense

    obj, clock, calls, _ = replay
    db = obj._resolve_warehouse_path()
    db.parent.mkdir(parents=True)
    db.touch()
    available = clock.now + timedelta(seconds=5)

    @contextmanager
    def waited(path):
        clock.now += timedelta(seconds=10)
        yield None

    def progress(con, now, day):
        return {day: dict.fromkeys(chain.DEFAULT_OPTION_WATCHLIST)} if now >= available else {}

    monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse", lambda **kw: {"ok": True})
    monkeypatch.setattr(warehouse, "warehouse_connection", waited)
    monkeypatch.setattr(opra_defense, "verified_sessions", progress)
    monkeypatch.setattr(opra_defense, "missing_daily", lambda *args: [])
    result = obj._job_tradfi_opra_options_sync()
    assert not calls and result["payload"]["reason"] == "close_complete"


@pytest.mark.parametrize("stage", ["回灌", "读库"])
def test_same_process_writer_does_not_block_closing_capture(replay, monkeypatch, stage):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    obj, _, calls, events = replay
    with warehouse.warehouse_connection(obj._resolve_warehouse_path()):
        pass
    received = Event()

    def capture(**kwargs):
        calls.append(kwargs)
        received.set()
        return [{"symbol": "SPY", "quality": "preview"}]

    if stage == "读库":
        monkeypatch.setattr(chain, "backfill_options_snapshots_to_warehouse", lambda **kw: {"ok": True})
    monkeypatch.setattr(chain, "collect_live_option_snapshots", capture)
    with ThreadPoolExecutor(max_workers=1) as workers:
        with warehouse._DUCKDB_LOCK:
            result = workers.submit(obj._job_tradfi_opra_options_sync)
            before_release = received.wait(timeout=2)
        response = result.result(timeout=5)
    assert before_release and len(calls) == 1 and not calls[0]["persist_warehouse"]
    assert not response["ok"] and response["payload"]["archived_count"] == 1 and not events
