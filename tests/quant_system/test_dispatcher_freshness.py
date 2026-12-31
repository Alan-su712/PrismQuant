"""已有资料条数充足时也要核对最新收件。检查过和实际做了试验要分开。"""
from datetime import datetime, timezone

import pytest

from quant_system.dashboard import autopilot_orchestrator as autopilot
from quant_system.research_os import ai_central_dispatcher as dispatch
from quant_system.research_os import edfs


@pytest.fixture
def app(tmp_path, monkeypatch):
    work = tmp_path / "research_os"
    orch = autopilot.AutopilotOrchestrator(runtime_config_path=tmp_path / "test.json",
                                            options_snapshots_dir=tmp_path / "quotes")
    monkeypatch.setattr(autopilot, "peek_existing_orchestrator", lambda path: orch)
    factory = edfs.create_default_edfs_scheduler
    monkeypatch.setattr(edfs, "create_default_edfs_scheduler", lambda: factory(repo_root=tmp_path))
    instance = dispatch.ResearchCentralDispatcher(
        base_dir=work, runtime_config_path=orch.runtime_config_path, proposals_path=tmp_path / "test.json",
    )
    monkeypatch.setattr(instance, "start_daemon", lambda: None)
    return instance, orch


def _stamp(utc):
    return int(datetime.fromisoformat(utc).timestamp())


def _rows(market, interval, latest, count):
    pool = dispatch.CRYPTO_BROAD_36_UNIVERSE if market == "crypto" else dispatch.TRADFI_BROAD_50_UNIVERSE
    return [dict(symbol=symbol, market=market, interval=interval, richness_level="L2_REAL_ORDERFLOW",
                 max_ts=_stamp(latest), synced_utc=latest) for symbol in pool[:count]]


def _syncs(app, monkeypatch, rows, *, enabled=True, market="crypto", iv="1h", now="2026-12-28T17:19:00Z"):
    class StopBeforePrices(Exception):
        pass

    calls = []
    def stop(**kwargs):
        raise StopBeforePrices

    monkeypatch.setattr(dispatch.time, "time", lambda: float(_stamp(now)))
    monkeypatch.setattr(dispatch, "get_warehouse_status", lambda **kw: {"datasets": rows})
    monkeypatch.setattr(dispatch, "run_warehouse_sync_service",
                        lambda **kw: calls.append((kw["market"], kw["interval"])) or {"ok": True})
    monkeypatch.setattr(dispatch, "resolve_universe_panel", stop)
    pool = "crypto_broad" if market == "crypto" else "tradfi_50"
    with pytest.raises(StopBeforePrices):
        app[0]._run_stage1_warehouse(
            market_mode=pool, primary_market=pool, db_market=market,
            anchor_sym="BTCUSDT" if market == "crypto" else "SPY",
            interval=iv, limit=4500, force_sync=False, auto_sync=enabled, stage_warnings=[],
        )
    return calls


def test_enough_series_with_old_clock_still_need_new_bars(app, monkeypatch):
    rows = _rows("crypto", "1h", "2026-12-27T22:00:00Z", 23)
    assert _syncs(app, monkeypatch, rows) == [("crypto_broad", "1h")]
    assert not _syncs(app, monkeypatch, rows, enabled=False)
    for r in rows:
        r.update(max_ts=_stamp("2026-12-28T16:00:00Z"), synced_utc="2026-12-28T17:01:00Z")
    assert not _syncs(app, monkeypatch, rows)


def test_scheduled_checks_do_not_overwrite_report_or_advance_trials(app, monkeypatch):
    d, _ = app
    for flag, expected in ((False, "unchanged"), (True, "revalidation")):
        monkeypatch.setattr(d, "_execute_cycle_internal", lambda **kw: {
            "ok": True, "idle": True, "requires_revalidation": flag,
            "market": "crypto", "interval": "1h",
        })
        d.run_cycle_sync(trigger="scheduled_autopilot", use_llm=False)
        state = d.get_status()
        assert state["last_check"]["status"] == expected
        assert state["last_check"]["market"] == "crypto"
        assert datetime.fromisoformat(state["last_check"]["finished_utc"]).tzinfo
        assert state["evolution"]["cumulative_trials"] == 0
        assert not state["latest_report"] and not state["history"]


def test_edfs_shared_with_producer_and_no_invented_trials(app, monkeypatch):
    from quant_system.prism_core.alpha_x import paper_drift_audit as audit
    from quant_system.research_os.edfs.models import TriggerEvent, TriggerEventType

    dispatcher, orch = app
    monkeypatch.setattr(orch, "_resolve_crypto_autopilot_venue", lambda: ("binance", {}))
    def drift(*, venue, persist, edfs_scheduler):
        ev = TriggerEvent(event_id="drift-test", event_type=TriggerEventType.PAPER_DRIFT, priority=0,
                          timestamp_utc=datetime.now(timezone.utc), payload={})
        queued, note = edfs_scheduler.enqueue_event(ev)
        return {"edfs_enqueued": queued, "drift_detected": True, "edfs_note": note}
    monkeypatch.setattr(audit, "audit_alpha_x_paper_drift", drift)
    job = orch._job_crypto_paper_drift_audit()
    assert job["payload"]["edfs_enqueued"]
    assert not orch.edfs_scheduler.get_status()["pending_events"]
    status = dispatcher.get_status()["edfs"]
    assert status["last_event"]["event_type"] == "PAPER_DRIFT"
    assert status["last_action"] == "paper_drift_audited" and status["exploration_suspended"]
    assert status["daily_l1_trials"] == 0


def test_calendar_and_partial_bar_are_not_new_research():
    expect = dispatch._last_closed_open
    # 半日市后的下一个交易日尚未收盘，不能把当天的日线当成终版。
    for now in ("2026-12-25T01:00:00Z", "2026-12-28T17:19:00Z", "2026-12-28T23:59:59Z"):
        assert expect("tradfi", "1d", _stamp(now)) == _stamp("2026-12-24T00:00:00Z")
    assert expect("tradfi", "1d", _stamp("2026-12-29T00:00:00Z")) == _stamp("2026-12-28T00:00:00Z")
    assert expect("tradfi", "1h", _stamp("2026-12-25T01:00:00Z")) == _stamp("2026-12-24T17:00:00Z")
    assert expect("crypto", "1h", _stamp("2026-12-28T17:19:00Z")) == _stamp("2026-12-28T16:00:00Z")
    assert expect("crypto", "4h", _stamp("2026-12-28T17:19:00Z")) == _stamp("2026-12-28T12:00:00Z")


def test_same_symbol_wrong_market_or_early_receipt_does_not_count_as_coverage(app, monkeypatch):
    rows = _rows("crypto", "1h", "2026-12-28T16:00:00Z", 16)
    assert _syncs(app, monkeypatch, rows)
    for r in rows:
        r.update(synced_utc="2026-12-28T17:01:00Z")
    for change in ({"market": "tradfi"}, {"interval": "1d"}, {"symbol": "NOT_IN_POOL"},
                   {"synced_utc": "2026-12-28T17:20:00Z"}, {"max_ts": _stamp("2026-12-28T18:00:00Z")}):
        assert _syncs(app, monkeypatch, [*rows[:-1], dict(rows[-1], **change), rows[1]])


def test_failure_or_pause_only_updates_check(app, monkeypatch):
    d, _ = app
    def failure(**kw):
        raise TimeoutError("不应展示异常原文")

    monkeypatch.setattr(d, "_execute_cycle_internal", failure)
    with pytest.raises(TimeoutError):
        d.run_cycle_sync(trigger="scheduled_autopilot", use_llm=False)
    assert d.get_status()["last_check"]["status"] == "failed"
    assert "不应展示异常原文" not in str(d.get_status())

    def pause():
        raise dispatch.RuntimeConfigConflict()

    with pytest.raises(dispatch.RuntimeConfigConflict):
        d.run_cycle_sync(trigger="scheduled_autopilot", use_llm=False, commit_guard=pause)
    assert d.get_status()["last_check"]["status"] == "blocked"
    assert not d.state_path.exists() and not d.evolution_path.exists()


def test_edfs_new_data_consumed_once_without_tasks(app, monkeypatch):
    from quant_system.research_os.edfs.models import TriggerEvent, TriggerEventType

    dispatcher, orch = app
    scheduler = orch._resolve_edfs_scheduler()
    ev = TriggerEvent(event_id="data-test", event_type=TriggerEventType.DATA_INGESTED, priority=1,
                      timestamp_utc=datetime.now(timezone.utc), payload={})
    assert scheduler.enqueue_event(ev)[0]
    assert dispatcher.get_status()["edfs"]["pending_events"] == 1
    assert orch._process_edfs_event(scheduler, ev.event_id) == "triaged_no_tasks"
    assert not scheduler.enqueue_event(ev)[0]
    state = dispatcher.get_status()["edfs"]
    assert state["last_action"] == "triaged_no_tasks"
    assert state["last_event"]["event_type"] == "DATA_INGESTED"
    assert state["daily_l1_trials"] == state["pending_events"] == 0


@pytest.mark.parametrize("trigger", ["scheduled_autopilot", "autopilot_center"])
def test_unavailable_after_refresh_does_not_call_model_or_write_trials(app, monkeypatch, trigger):
    d, _ = app
    d.update_config({"market_mode": "crypto", "interval": "1h", "auto_sync_if_stale": True, "use_llm": True})
    calls = []

    def sync(**kw):
        calls.append(kw["market"])
        raise TimeoutError("不向外展示")

    monkeypatch.setattr(dispatch, "run_warehouse_sync_service", sync)
    monkeypatch.setattr(dispatch, "resolve_research_candles", lambda **kw: pytest.fail("无新基准不能补用旧数据"))
    monkeypatch.setattr(dispatch, "run_llm_diagnose_service", lambda **kw: pytest.fail("不能调用模型"))
    result = d.run_cycle_sync(trigger=trigger)
    assert result["idle"] and result["stale"] and not result["evolution"]["promoted"]
    assert calls == ["crypto"]
    status = d.get_status()
    assert status["last_check"]["status"] == "stale"
    assert not status["history"] and not status["latest_report"]
    assert status["evolution"]["cumulative_trials"] == 0
    assert not d.evolution_path.exists() and not d.state_path.exists()


def test_guard_after_sync_prevents_second_market_and_experiment(app, monkeypatch):
    d, _ = app
    d.update_config({"market_mode": "both", "auto_sync_if_stale": True, "use_llm": False})
    calls = []

    def guard():
        if calls:
            raise dispatch.RuntimeConfigConflict("已暂停")

    monkeypatch.setattr(dispatch, "run_warehouse_sync_service",
                        lambda **kw: calls.append(kw["market"]) or {"ok": True})
    with pytest.raises(dispatch.RuntimeConfigConflict):
        d.run_cycle_sync(trigger="scheduled_autopilot", commit_guard=guard)
    assert len(calls) == 1
    assert d.get_status()["last_check"]["status"] == "blocked"


def test_closed_bars_only_with_real_versioned_storage(app, monkeypatch):
    from quant_system.research_os import data_warehouse as warehouse

    d, _ = app
    now = _stamp("2026-12-28T17:19:00Z")
    closed = _stamp("2026-12-28T16:00:00Z")
    monkeypatch.setattr(dispatch.time, "time", lambda: float(now))
    monkeypatch.setattr(warehouse, "_receipt_ns", lambda: (now - 2) * 10**9)
    symbols = dispatch.CRYPTO_RICH_UNIVERSE[:4]
    bars = [dict(t=closed-i*3600, o=100, h=102, l=99, c=101, v=100) for i in range(169, -2, -1)]
    for symbol in symbols:
        warehouse.upsert_rich_bars("crypto", symbol, "1h", bars,
                                   db_path=d.warehouse_path, source="binance_fapi_rich")

    monkeypatch.setattr(dispatch, "run_warehouse_sync_service", lambda **kw: {"ok": True})
    params = dict(market_mode="crypto", primary_market="crypto", db_market="crypto", anchor_sym="BTCUSDT",
                  interval="1h", limit=180, force_sync=False, auto_sync=True,
                  stage_warnings=[], scheduled=True)
    stage = d._run_stage1_warehouse(**params)
    assert set(stage["panel"]) == set(symbols)
    assert {rows[-1]["t"] for rows in stage["panel"].values()} == {closed}
    assert stage["anchor_bars"] == stage["panel"]["BTCUSDT"]
    # 下一小时已过，之前收过的半成品不能随时钟前进自行变成收盘数据。
    monkeypatch.setattr(dispatch.time, "time", lambda: float(now + 3600))
    assert d._run_stage1_warehouse(**params)["stale"]


def test_opra_collect_delivers_accepted_event_to_real_queue_once(app, monkeypatch):
    from quant_system.options import schwab_chain

    dispatcher, orch = app
    day = datetime(2026, 6, 15, 19, 50, tzinfo=timezone.utc)
    ms = int(day.timestamp()) * 1000 - 500
    monkeypatch.setattr(orch, "_current_utc_now", lambda: day)
    monkeypatch.setattr(schwab_chain, "backfill_options_snapshots_to_warehouse", lambda **kw: {"ok": True})
    entry = dict(quality="verified", spot=100, captured_utc=day.isoformat(), symbol="SPY",
                 as_of_date="2026-06-15", data_source="schwab_opra_live", n_contracts=80,
                 iv_30d=.24, iv_90d=.2, term_ratio_30_90=1.2, skew_25d=.04, total_net_gex_m=-2,
                 left_tail_prob=.08, daily_bars=120, opra_proof=dict(version=1, realtime=True,
                 min_quote_ms=ms, max_quote_ms=ms, spot_quote_ms=ms, contracts=80))
    monkeypatch.setattr(schwab_chain, "collect_live_option_snapshots", lambda **kw: [entry])
    result = orch._job_tradfi_opra_options_sync()["payload"]
    assert result["edfs_enqueued"] and result["edfs_action"] == "triaged_no_tasks"
    status = dispatcher.get_status()["edfs"]
    assert status["last_action"] == "triaged_no_tasks" and status["pending_events"] == 0
    assert not orch._job_tradfi_opra_options_sync()["payload"].get("edfs_enqueued")
    assert not status["daily_l1_trials"]


def test_two_pools_refresh_independently(app, monkeypatch):
    d, _ = app
    now = _stamp("2026-12-28T17:19:00Z")
    monkeypatch.setattr(dispatch.time, "time", lambda: float(now))
    current = _rows("tradfi", "1d", "2026-12-24T00:00:00Z", 20)
    for row in current:
        row["synced_utc"] = "2026-12-25T01:00:00Z"
    monkeypatch.setattr(dispatch, "get_warehouse_status", lambda **kw: {"datasets": current})
    calls = []
    monkeypatch.setattr(dispatch, "run_warehouse_sync_service",
                        lambda **kw: calls.append((kw["market"], kw["interval"])) or {"ok": False})
    result = d._run_stage1_warehouse(market_mode="both", primary_market="tradfi_50", db_market="tradfi",
                                     anchor_sym="SPY", interval="1d", limit=180, force_sync=False,
                                     auto_sync=True, stage_warnings=[], scheduled=True)
    assert result["stale"]
    assert calls == [("crypto_broad", "1h")]


def test_central_timer_honors_both_market_settings(app, monkeypatch):
    d, orch = app
    d.update_config({"market_mode": "both", "auto_enabled": True, "tradfi_interval": "1d",
                     "tradfi_market_pool": "tradfi_50", "interval": "1h", "use_llm": False})
    monkeypatch.setattr(orch, "_is_crypto_domain", lambda: (False, "schwab", None))
    monkeypatch.setattr(dispatch, "get_research_dispatcher", lambda **kw: d)
    calls = []

    def run(**kw):
        calls.append(d._resolve_domain_profile(market_mode=kw["market_mode"], interval_override=kw["interval"],
                                               trigger=kw["trigger"]))
        return {"ok": True, "idle": True, "stale": True}

    monkeypatch.setattr(d, "_execute_cycle_internal", run)
    d._next_auto_ts = 0
    result = orch._job_research_os_central_cycle()
    assert calls == [("tradfi_50", "tradfi", "1d")]
    assert "行情尚未收齐" in result["summary"]


@pytest.mark.parametrize("mode", ["tradfi_50", "crypto_broad", "both"])
def test_central_keeps_configured_pool_and_same_minimum_as_daemon(app, monkeypatch, mode):
    d, orch = app
    d.update_config({"market_mode": mode, "auto_enabled": True, "use_llm": False})
    monkeypatch.setattr(orch, "_is_crypto_domain", lambda: (mode != "crypto_broad", "venue", None))
    monkeypatch.setattr(dispatch, "get_research_dispatcher", lambda **kw: d)
    seen = []

    def run(**kw):
        seen.append(kw["market_mode"])
        return {"ok": True, "idle": True}

    monkeypatch.setattr(d, "_execute_cycle_internal", run)
    d._next_auto_ts = 0
    assert orch._job_research_os_central_cycle()["ok"]
    assert seen == [mode]


def test_automatic_local_only_rejects_missing_receipts_or_synthetic_fallback(app, monkeypatch):
    d, _ = app
    d.update_config({"auto_enabled": True, "auto_sync_if_stale": False, "use_llm": True})
    monkeypatch.setattr(dispatch, "run_warehouse_sync_service", lambda **kw: pytest.fail("禁止联网"))
    monkeypatch.setattr(dispatch, "resolve_research_candles", lambda **kw: pytest.fail("禁止补价"))
    monkeypatch.setattr(dispatch, "run_llm_diagnose_service", lambda **kw: pytest.fail("禁止调用模型"))
    result = d.run_cycle_sync(trigger="scheduled_autopilot")
    assert result["idle"] and result["stale"]
    assert not d.state_path.exists() and not d.evolution_path.exists()


def test_shared_timer_and_config_changes_while_active(app, monkeypatch):
    d, orch = app
    d.update_config({"auto_enabled": True, "cycle_minutes": 240, "use_llm": False})
    monkeypatch.setattr(dispatch, "get_research_dispatcher", lambda **kw: d)
    calls = []

    def change(**kw):
        d.update_config({"cycle_minutes": 600})
        calls.append(d._next_auto_ts)
        kw["commit_guard"]()

    monkeypatch.setattr(d, "_execute_cycle_internal", change)
    assert orch._job_research_os_central_cycle()["skipped"] and not calls
    d._next_auto_ts = 0
    with pytest.raises(dispatch.RuntimeConfigConflict):
        orch._job_research_os_central_cycle()
    assert calls == [d._next_auto_ts]
    assert d.run_cycle_sync(trigger="scheduled_autopilot", honor_timer=True)["not_due"]
    assert orch._job_research_os_central_cycle()["skipped"]
    assert d.get_status()["last_check"]["status"] == "blocked"


def test_crossing_the_hour_cannot_mature_a_partial_fetch(app, monkeypatch):
    from quant_system.research_os import data_warehouse as warehouse

    d, _ = app
    end = _stamp("2026-12-28T18:00:00Z")
    clock = [end - 3]
    monkeypatch.setattr(warehouse, "_receipt_ns", lambda: clock[0] * 10**9)
    monkeypatch.setattr(warehouse, "_probe_binance_fapi_reachable", lambda *a: True)
    monkeypatch.setattr(warehouse, "_resolve_active_crypto_venue", lambda *a: "binance")

    def fetch(*args, **kwargs):
        clock[0] = end + 1
        return [dict(t=end - i*3600, o=100, h=103, l=99, c=101, v=100) for i in (2, 1)], "binance_fapi_rich"

    monkeypatch.setattr(warehouse, "_fetch_crypto_platform_rich_klines", fetch)
    kw = dict(market="crypto", symbols=["BTCUSDT"], interval="1h",
              db_path=d.warehouse_path, include_derivatives=False)
    assert warehouse.sync_rich_universe_to_warehouse(**kw)["ok"]

    def closes():
        bars = warehouse.load_rich_bars_many("crypto", ["BTCUSDT"], "1h", db_path=d.warehouse_path,
                                              as_of_ts=end + 10)
        return [row["t"] for row in bars["BTCUSDT"]]

    assert closes() == [end - 7200]
    clock[0] += 1
    monkeypatch.setattr(warehouse, "_fetch_crypto_platform_rich_klines",
                        lambda *a, **k: ([dict(t=end - 3600, o=100, h=103, l=99, c=101, v=100)], "binance_fapi_rich"))
    assert warehouse.sync_rich_universe_to_warehouse(**kw)["ok"]
    assert closes() == [end - 7200, end - 3600]


def test_priority_drift_not_misreported_as_option_event(app):
    from quant_system.research_os.edfs.models import TriggerEvent, TriggerEventType

    d, orch = app
    q = orch._resolve_edfs_scheduler()
    now = datetime.now(timezone.utc)
    for key, kind, priority in (("opra", TriggerEventType.DATA_INGESTED, 1),
                                ("audit", TriggerEventType.PAPER_DRIFT, 0)):
        assert q.enqueue_event(TriggerEvent(event_id=key, event_type=kind, priority=priority,
                                            timestamp_utc=now, payload={}))[0]
    assert not orch._process_edfs_event(q, "opra")
    status = d.get_status()["edfs"]
    assert status["last_event"]["event_id"] == "audit"
    assert status["exploration_suspended"] and status["pending_events"] == 1
    assert not orch._process_edfs_event(q, "audit")
    # 入库通知可以归类，暂停期间不执行新探索。
    assert q.get_status()["last_action"] == "triaged_no_tasks"
    assert q.get_status()["last_event"]["event_id"] == "opra"
    assert q.get_status()["exploration_suspended"] and q.get_status()["pending_events"] == 0
    assert q.enqueue_event(TriggerEvent(event_id="manual", event_type=TriggerEventType.MANUAL_HYPOTHESIS,
                                        priority=3, timestamp_utc=now, payload={}))[0]
    assert not orch._process_edfs_event(q, "manual") and q.get_status()["pending_events"] == 1
    assert not q.get_status()["daily_l1_trials"]


def test_complete_report_and_check_are_distinct_across_two_timers(app, monkeypatch):
    d, orch = app
    d.update_config({"market_mode": "crypto", "auto_enabled": True, "use_llm": False})
    d._next_auto_ts = 0
    monkeypatch.setattr(dispatch, "get_research_dispatcher", lambda **kw: d)
    calls = []
    monkeypatch.setattr(d, "_execute_cycle_internal",
                        lambda **kw: calls.append(kw["trigger"]) or {"ok": True, "idle": True, "market": "crypto"})
    assert orch._job_research_os_central_cycle()["ok"]
    first = d.get_status()["last_check"]
    assert d.run_cycle_sync(trigger="scheduled_autopilot", honor_timer=True)["not_due"]
    assert orch._job_research_os_central_cycle()["skipped"]
    assert d.get_status()["last_check"] == first
    assert calls == ["autopilot_center"] and not d.get_status()["latest_report"]


def test_dispatch_does_not_consume_later_events(app):
    from quant_system.research_os.edfs.models import TriggerEvent, TriggerEventType

    _, orch = app
    queue = orch._resolve_edfs_scheduler()
    calls = []
    queue.task_provider = lambda ev: calls.append(ev.event_id) or []
    now = datetime(2026, 6, 15, 19, 50, tzinfo=timezone.utc)
    later = now.replace(microsecond=1)
    assert queue.enqueue_event(TriggerEvent("late", TriggerEventType.DATA_INGESTED, 1, later))[0]
    assert queue.tick(now_utc=now)["action"] == "idle_sleeping"
    assert not calls and queue.trigger_queue.pending_count() == 1
    assert queue.enqueue_event(TriggerEvent("due", TriggerEventType.MANUAL_HYPOTHESIS, 2, now))[0]
    assert queue.tick(now_utc=now)["action"] == "triaged_no_tasks"
    assert calls == ["due"]
    assert queue.tick(now_utc=later)["action"] == "triaged_no_tasks"
    assert queue.tick(now_utc=later)["action"] == "idle_sleeping"
    assert calls == ["due", "late"]


@pytest.mark.parametrize("advance", [False, True])
def test_opra_waits_for_actual_availability(app, monkeypatch, advance):
    from datetime import timedelta
    from quant_system.options import schwab_chain

    _, orch = app
    capture = datetime(2026, 6, 15, 19, 50, 0, 250000, tzinfo=timezone.utc)
    now = capture
    calls = []

    def wait(seconds):
        nonlocal now
        assert 0 < seconds <= 1
        if advance:
            now += timedelta(seconds=seconds)

    def notify(event):
        calls.append((event.timestamp_utc, now))
        return True, "accepted"

    monkeypatch.setattr(orch, "_current_utc_now", lambda: now)
    monkeypatch.setattr(autopilot.time, "sleep", wait)
    monkeypatch.setattr(orch._resolve_edfs_scheduler(), "enqueue_event", notify)
    monkeypatch.setattr(schwab_chain, "backfill_options_snapshots_to_warehouse", lambda **kw: {"ok": True})
    ms = int(capture.timestamp()) * 1000 - 500
    entry = dict(quality="verified", spot=100, captured_utc=capture.isoformat(), symbol="SPY",
                 as_of_date="2026-06-15", data_source="schwab_opra_live", n_contracts=80,
                 iv_30d=.24, iv_90d=.2, term_ratio_30_90=1.2, skew_25d=.04, total_net_gex_m=-2,
                 left_tail_prob=.08, daily_bars=120, opra_proof=dict(version=1, realtime=True,
                 min_quote_ms=ms, max_quote_ms=ms, spot_quote_ms=ms, contracts=80))
    monkeypatch.setattr(schwab_chain, "collect_live_option_snapshots", lambda **kw: [entry])
    result = orch._job_tradfi_opra_options_sync()["payload"]
    assert result["edfs_enqueued"] is advance
    assert calls == ([(now, now)] if advance else [])


def test_event_time_zone(app):
    from quant_system.research_os.edfs.models import TriggerEvent, TriggerEventType

    _, orch = app
    scheduler = orch._resolve_edfs_scheduler()
    queue = scheduler.trigger_queue
    now = datetime(2026, 6, 15, 19, 50)
    later = now.replace(microsecond=1)
    assert scheduler.enqueue_event(TriggerEvent("naive", TriggerEventType.DATA_INGESTED, 1, later))[0]
    assert queue.pop_next(now_utc=now) is None
    assert queue.pending_count() == 1
    assert scheduler.tick(now_utc=now)["action"] == "idle_sleeping"
    assert scheduler.tick(now_utc=later)["action"] == "triaged_no_tasks"
