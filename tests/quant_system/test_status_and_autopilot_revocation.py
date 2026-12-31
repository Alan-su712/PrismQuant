"""仅用临时状态、内存盘口与独立模拟账本检查强制刷新及撤销。"""

import json
import os
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from types import SimpleNamespace

import pytest

from quant_system import io_utils, runtime_config
from quant_system.dashboard import autopilot_orchestrator as jobs
from quant_system.dashboard import routes_trading_settings, status_builder
from quant_system.prediction import (
    auto_runner, calibration_engine, deribit_options_pricer, l2_tick_recorder,
    prediction_ledger, slow_lp_maker,
)
from tests.quant_system import test_prediction_deribit_execution as deribit_cases


deribit_scan = deribit_cases.scan


@pytest.mark.parametrize("route", ["/api/status", "/api/state"])
@pytest.mark.parametrize("background", [False, True])
def test_force_refresh_rereads_replaced_files(tmp_path, monkeypatch, route, background):
    monkeypatch.setattr(status_builder, "_system_info", lambda **kw: {"venue": "schwab"})
    paths = ("status_path", "paper_ledger_path", "live_ledger_path", "validation_path", "kill_switch_path",
             "logs_dir", "risk_radar_path", "h19_watchlist_path", "options_snapshots_dir", "evolution_report_path",
             "alpha_state_path", "genome_path", "runtime_config_path", "secrets_path")
    srv = SimpleNamespace(**{k: tmp_path / k for k in paths}, security_vault=None, enable_background_feeds=background)
    monkeypatch.setattr(routes_trading_settings, "_STATUS_SWR_CACHE", OrderedDict())

    def offline(**kw):
        kw["auto_start_feeds"] = False
        return status_builder.build_status_payload(**kw)

    monkeypatch.setattr(routes_trading_settings, "build_status_payload", offline)
    runtime_config.save_runtime_config(runtime_config.UserRuntimeConfig(), srv.runtime_config_path)
    results = []
    handler = SimpleNamespace(_send_json=lambda data, code, **kw: results.append((data, code, kw["enable_etag"])))
    start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=10)
    for i in (0, 1):
        beat = (start + timedelta(seconds=i)).isoformat()
        for path, entry in (
            (srv.status_path, {"heartbeat_utc": beat, "domain": "tradfi", "mode": "paper", "dry_run": True}),
            (srv.paper_ledger_path, {"cash": 100 + i}), (srv.live_ledger_path, {"cash": 200 + i}),
        ):
            new = tmp_path / "incoming"
            new.write_text(json.dumps(dict(entry, venue="schwab")), encoding="utf-8")
            if i:
                assert path.stat().st_size == new.stat().st_size
                old_time = path.stat().st_mtime_ns
                os.utime(new, ns=(old_time, old_time))
            os.replace(new, path)
        assert routes_trading_settings.handle_trading_get(handler, srv, route, {"fresh": [str(i)]})
        data, code, etag = results.pop()
        assert (code, etag) == (200, not i)
        assert (data["status"]["heartbeat_utc"], data["paper_ledger"]["cash"], data["live_ledger"]["cash"]) == (
            beat, 100 + i, 200 + i,
        )
    assert routes_trading_settings.handle_trading_get(handler, srv, route, {})
    data, code, etag = results.pop()
    assert (code, etag, data["live_ledger"]["cash"]) == (200, True, 201)
    srv.live_ledger_path.write_text('{"venue": "ibkr"}', encoding="utf-8")
    assert routes_trading_settings.handle_trading_get(handler, srv, route, {"fresh": ["1"]})
    data, code, etag = results.pop()
    assert (code, etag, data["live_ledger"], data["paper_ledger"], data["status"]) == (200, False, None, None, None)


@pytest.fixture
def scheduler(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg.json"
    runtime_config.save_runtime_config(runtime_config.UserRuntimeConfig(prediction_auto_enabled=True), cfg)
    monkeypatch.setattr(jobs.AutopilotOrchestrator, "_load_prefs", lambda s: None)
    monkeypatch.setattr(jobs.AutopilotOrchestrator, "_save_prefs", lambda s: None)
    monkeypatch.setattr(jobs, "_get_process_rss_mb", lambda: 0)
    obj = jobs.AutopilotOrchestrator(
        runtime_config_path=cfg, kill_switch_path=tmp_path / "stop",
        pred_slow_lp_path=tmp_path / "lp.json", pred_ledger_path=tmp_path / "pred.json",
    )
    obj._global_paused = False
    obj._domain_paused.clear()
    return obj


def _withdraw(scheduler, job, action):
    if action in {"job", "resume"}:
        assert scheduler.pause_job(job.job_id)["ok"]
        if action == "resume":
            assert scheduler.resume_job(job.job_id)["ok"]
    elif action == "domain":
        assert scheduler.pause_domain(job.domain)["ok"]
    elif action == "global":
        assert scheduler.pause_all()["ok"]
    elif action == "stop":
        scheduler._stop_evt.set()
    elif action == "kill":
        scheduler.kill_switch_path.touch()


@pytest.mark.parametrize("stage", ["queue", "write", "replace"])
@pytest.mark.parametrize("action", ["ok", "job", "domain", "global", "stop", "kill", "resume"])
def test_slow_paper_revocation(scheduler, monkeypatch, action, stage):
    job = scheduler._jobs["pred_slow_lp_maker"]
    job.enabled = job.running = True
    step = slow_lp_maker.step_slow_lp_paper_engine
    observed = []

    def check(phase):
        if stage == phase and not observed:
            observed.append(phase)
            _withdraw(scheduler, job, action)

    def offline(**kw):
        check("write")
        return step(client=SimpleNamespace(), raw_markets_override=[], clob_books_override={}, **kw)

    def persist(*args, **kw):
        check("replace")
        return io_utils.atomic_write_json(*args, **kw)

    monkeypatch.setattr(slow_lp_maker, "step_slow_lp_paper_engine", offline)
    monkeypatch.setattr(slow_lp_maker, "atomic_write_json", persist)
    check("queue")
    res = scheduler._execute_job(job)
    assert observed == [stage]
    assert scheduler.pred_slow_lp_path.exists() is (action == "ok")
    assert not job.running and job.fail_streak == 0
    assert job.ok_count == int(action == "ok")
    assert res["skipped"] is (action != "ok")
    if action == "resume":
        assert scheduler.run_job_now(job.job_id)["ok"]
        assert scheduler.pred_slow_lp_path.exists() and job.ok_count == 1


def test_failed_slow_paper_never_logs_success(scheduler, monkeypatch):
    job = scheduler._jobs["pred_slow_lp_maker"]
    job.enabled = True
    monkeypatch.setattr(slow_lp_maker, "step_slow_lp_paper_engine", lambda **kw: {"ok": False})
    assert scheduler.run_job_now(job.job_id)["ok"] is False
    assert job.ok_count == 0 and job.fail_streak == 1 and job.last_error
    assert scheduler._recent_events[0]["level"] == "err"


@pytest.mark.parametrize("action", ["ok", "domain", "global", "kill", "resume"])
def test_deribit_revocation_waiting_for_ledger(scheduler, monkeypatch, deribit_scan, action):
    job = scheduler._jobs["pred_deribit_surface"]
    job.enabled = job.running = True
    data = deribit_scan()
    monkeypatch.setattr(deribit_options_pricer, "scan_deribit_crypto_strike_opportunities", lambda **kw: data)
    monkeypatch.setattr(l2_tick_recorder, "record_barrier_l2_snapshots", lambda *a, **kw: {}, raising=False)
    monkeypatch.setattr(auto_runner, "load_prediction_auto_status", lambda **kw: {"brier_kelly_mult": 1})
    monkeypatch.setattr(calibration_engine, "compute_online_brier_guard", lambda *a, **kw: {"kelly_scale_mult": 1})
    lock = scheduler.pred_ledger_path.with_suffix(".lock")
    entered = Event()
    ledger = prediction_ledger.PredictionPaperLedger(scheduler.pred_ledger_path)
    monkeypatch.setattr(prediction_ledger, "PredictionPaperLedger", lambda **kw: ledger)

    def taking_lock(path):
        assert path == lock
        entered.set()
        return io_utils.FileLock(path)

    monkeypatch.setattr(prediction_ledger, "FileLock", taking_lock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with io_utils.FileLock(lock):
            work = pool.submit(scheduler._execute_job, job)
            assert entered.wait(3)
            _withdraw(scheduler, job, action)
        result = work.result(timeout=3)
    state = io_utils.safe_read_json(scheduler.pred_ledger_path, default={})
    assert len(state.get("positions", [])) == int(action == "ok")
    assert result["skipped"] is (action != "ok")
    assert job.ok_count == int(action == "ok")


@pytest.mark.parametrize("action", ["ok", "domain", "global", "kill", "resume"])
def test_carry_shadow_atomic_revocation(scheduler, monkeypatch, action):
    from quant_system.prism_core.alpha_x import carry_shadow_ledger, cross_venue_funding_arb, execution_fsm
    from quant_system.prism_core.realtime import ws_stream

    job = scheduler._jobs["crypto_carry_shadow"]
    job.enabled = job.running = True
    monkeypatch.setattr(scheduler, "_resolve_crypto_autopilot_venue", lambda: ("binance", SimpleNamespace()))
    monkeypatch.setattr(scheduler, "_build_carry_market_snapshots", lambda *a, **kw: {"BTCUSDT": {"mark_price": 100.}})
    monkeypatch.setattr(ws_stream, "get_realtime_feed", lambda *a, **kw: None)
    monkeypatch.setattr(jobs, "safe_read_json", lambda *a, **kw: {})
    monkeypatch.setattr(execution_fsm, "load_alpha_x_state", lambda *a, **kw: {})
    monkeypatch.setattr(cross_venue_funding_arb, "scan_cross_venue_funding_opportunities", lambda **kw: {})
    writes = []

    def persist(*args, **kw):
        writes.append(True)
        _withdraw(scheduler, job, action)
        return io_utils.atomic_write_json(*args, **kw)

    monkeypatch.setattr(carry_shadow_ledger, "atomic_write_json", persist)
    result = scheduler._execute_job(job)
    assert writes == [True]
    assert scheduler._resolve_carry_shadow_path().exists() is (action == "ok")
    assert result["skipped"] is (action != "ok")


@pytest.mark.parametrize("action", ["ok", "global", "kill", "resume"])
@pytest.mark.parametrize("phase", ["before_step", "before_sell_commit", "after_sell", "before_buy_commit"])
def test_forward_shadow_revocation(scheduler, monkeypatch, tmp_path, action, phase):
    from quant_system.broker import paper_broker
    from quant_system.broker.base import Quote
    from quant_system.research_os import shadow_paper_bridge as shadow

    job = scheduler._jobs["research_os_shadow_paper"]
    job.enabled = job.running = True
    bridge = shadow.ShadowPaperBridge(base_dir=tmp_path / "shadow", initial_capital=10_000)
    monkeypatch.setattr(shadow, "get_shadow_paper_bridge", lambda **kw: bridge)
    bridge.deploy_recipe({"market": "crypto", "interval": "15m"})
    stamp = datetime.now(timezone.utc) - timedelta(seconds=1)
    quotes = {s: Quote(symbol=s, bid=99., ask=101., last=100., timestamp=stamp) for s in ("BTCUSDT", "ETHUSDT")}
    panel = {s: [{"t": int(stamp.timestamp()) - 900, "c": 100., "v": 900.}] for s in quotes}
    broker = bridge._broker()
    broker.submit_limit("BTCUSDT", "BUY", 10., 101.)
    broker.sync(quotes)
    assert set(broker.positions()) == {"BTCUSDT"}
    monkeypatch.setattr(bridge, "_broker", lambda: broker)
    monkeypatch.setattr(bridge, "_cta_weights", lambda *a: {"ETHUSDT": .4})
    def resolve(**kw):
        if phase == "before_step":
            _withdraw(scheduler, job, action)
        return panel, {}

    monkeypatch.setattr(shadow, "resolve_universe_panel", resolve)
    step = bridge.step_forward_paper
    monkeypatch.setattr(bridge, "step_forward_paper", lambda **kw: step(
        panel_override=panel, quotes_override=quotes, **kw,
    ))
    sync = broker.sync
    write = paper_broker.atomic_write_json

    def before_replace(path, data, **kw):
        for order in data.get("open_orders", []):
            if phase == f"before_{order['side'].lower()}_commit":
                _withdraw(scheduler, job, action)
        return write(path, data, **kw)

    monkeypatch.setattr(paper_broker, "atomic_write_json", before_replace)

    def after_sell(*args):
        sync(*args)
        if phase == "after_sell" and not broker.positions():
            _withdraw(scheduler, job, action)

    monkeypatch.setattr(broker, "sync", after_sell)
    result = scheduler._execute_job(job)
    if phase == "before_step" and action != "ok":
        assert set(broker.positions()) == {"BTCUSDT"} and not broker.open_orders()
        assert not io_utils.safe_read_json(bridge.state_path)["parity_history"]
        assert result["skipped"]
        return
    kept = phase == "before_sell_commit" and action != "ok"
    expected = {"ETHUSDT"} if action == "ok" else ({"BTCUSDT"} if kept else set())
    assert set(broker.positions()) == expected
    assert not broker.open_orders()
    restored = shadow.ShadowPaperBridge(base_dir=tmp_path / "shadow", initial_capital=10_000)._broker()
    assert set(restored.positions()) == expected and not restored.open_orders()
    assert sum(io_utils.safe_read_json(bridge.ledger_path)["orders_by_day"].values()) == 1 + int(action == "ok")
    state = io_utils.safe_read_json(bridge.state_path)
    step_record = state["parity_history"][-1]
    assert step_record["orders"] == (2 if action == "ok" else int(not kept))
    assert step_record["ledger_id"] == bridge._evidence_id(io_utils.safe_read_json(bridge.ledger_path))
    assert result["ok"] is (action == "ok")
