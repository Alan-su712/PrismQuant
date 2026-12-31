"""用临时的模拟账本、合成面板和受控撤回检查最终写入。"""

import json
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from quant_system import runtime_config
from quant_system.dashboard import autopilot_orchestrator as jobs, routes_trading_settings as routes, status_builder
from tests.quant_system import test_status_and_autopilot_revocation as controls
from tests.quant_system.test_research_evidence_revocation import _factor_sample


scheduler = controls.scheduler


@pytest.mark.parametrize("route", ["/api/status", "/api/state"])
def test_late_read_cannot_restore_stale_status(tmp_path, monkeypatch, route):
    paths = ("status_path", "paper_ledger_path", "live_ledger_path", "validation_path", "kill_switch_path",
             "logs_dir", "risk_radar_path", "h19_watchlist_path", "options_snapshots_dir", "evolution_report_path",
             "alpha_state_path", "genome_path", "runtime_config_path", "secrets_path")
    srv = SimpleNamespace(**{k: tmp_path / k for k in paths}, security_vault=None, enable_background_feeds=True)
    runtime_config.save_runtime_config(runtime_config.UserRuntimeConfig(), srv.runtime_config_path)
    monkeypatch.setattr(routes, "_STATUS_SWR_CACHE", OrderedDict())
    monkeypatch.setattr(status_builder, "_JSON_FILE_CACHE", OrderedDict())
    srv.status_path.write_text("{}", encoding="utf-8")
    events = []

    def lookup(fresh=True):
        result = []
        handler = SimpleNamespace(_send_json=lambda data, code, **kw: result.append(data))
        routes.handle_trading_get(handler, srv, route, {"fresh": ["1"]} if fresh else {})
        return result[0]

    def read(path):
        events.append(path)
        if len(events) == 1:
            assert lookup() == {"revision": 2}
            return {"revision": 1}
        return {"revision": 2}

    monkeypatch.setattr(status_builder, "_read_json", read)
    monkeypatch.setattr(routes, "build_status_payload", lambda **kw: status_builder._read_json_cached_ro(
        srv.status_path, fresh=kw["fresh"],
    ))
    lookup()
    assert lookup(False) == {"revision": 2}
    assert status_builder._read_json_cached_ro(srv.status_path) == {"revision": 2}
    assert len(events) == 2


def _controller(tmp_path):
    return jobs.AutopilotOrchestrator(runtime_config_path=tmp_path / "cfg.json", kill_switch_path=tmp_path / "stop",
                                      auto_register_defaults=False)


@pytest.mark.parametrize("name", ["mind_auto_llm", "mind_debate_use_llm"])
@pytest.mark.parametrize("value", [True, False, "false", 1, None, "missing"])
def test_model_preferences_require_explicit_booleans(tmp_path, monkeypatch, name, value):
    from quant_system.dashboard import routes_prediction_lab as routes_lab

    app = _controller(tmp_path)
    monkeypatch.setattr(routes_lab, "_get_autopilot_orch", lambda srv: app)
    monkeypatch.setattr(routes_lab, "_build_autopilot_center_payload", lambda *a, **kw: {})
    responses = []
    handler = SimpleNamespace(_send_json=lambda data, code: responses.append(code))
    action = "set_" + name.replace("_use", "")
    setter = getattr(app, action)
    valid = type(value) is bool
    initial = value is False or value == "missing"
    assert setter(initial)["ok"]
    body = {"action": action}
    if value != "missing":
        body["enabled"] = value
    assert routes_lab.handle_prediction_lab_post(handler, object(), "/api/autopilot/control", body)
    assert responses == [200 if valid else 400]
    if not valid:
        assert not setter(value)["ok"]
    for current in (app, _controller(tmp_path)):
        assert getattr(current, "_" + name) is (value if valid else initial)
    app.prefs_path.write_text(json.dumps({name: value} if value != "missing" else {}), encoding="utf-8")
    restored = _controller(tmp_path)
    assert getattr(restored, "_" + name) is (value is True)
    if not valid and value != "missing":
        assert restored._global_paused


@pytest.mark.parametrize("case", ["damaged", "duplicate", "shape", "write", "concurrent", "stale"])
def test_pausing_never_reports_uncommitted_success(tmp_path, monkeypatch, case):
    app = _controller(tmp_path)
    assert app.resume_all()["ok"]
    if case in {"damaged", "duplicate", "shape"}:
        content = {"damaged": "{", "duplicate": '{"global_paused":true,"global_paused":false}',
                   "shape": '{"domain_paused":null}'}[case]
        app.prefs_path.write_text(content, encoding="utf-8")
        assert _controller(tmp_path)._global_paused
        assert app.prefs_path.read_text(encoding="utf-8") == content
        return
    if case == "stale":
        other = _controller(tmp_path)
        assert app.pause_all()["ok"]
        assert not other.resume_all()["ok"] and other._global_paused
    else:
        waiting, release = Event(), Event()
        write = Path.write_text

        def pause_io(path, payload, *args, **kwargs):
            if path.parent == tmp_path and "global_paused" in payload:
                if case == "write":
                    raise OSError("拒绝写入")
                if not json.loads(payload)["global_paused"]:
                    waiting.set()
                    assert release.wait(5)
            return write(path, payload, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", pause_io)
        if case == "write":
            assert not app.pause_all()["ok"] and app._global_paused
            return
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(app.resume_all)
            assert waiting.wait(5)
            second = pool.submit(app.pause_all)
            try:
                second.result(timeout=.2)
            except TimeoutError:
                pass
            finally:
                release.set()
            assert first.result(timeout=5)["ok"] and second.result(timeout=5)["ok"]
    assert _controller(tmp_path)._global_paused


def test_stop_releases_queued_job(tmp_path):
    app = _controller(tmp_path)
    app.register_job(job_id="waiting", label_cn="合成", label_en="waiting", interval_sec=60, initial_delay_sec=0,
                     fn=lambda: pytest.fail("被取消的排队任务不可执行"))
    release, stop = Event(), Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(release.wait, 5)
        app._pool = pool
        app._stop_evt = SimpleNamespace(is_set=stop.is_set, set=stop.set, wait=lambda **kw: stop.set())
        try:
            app._loop()
            assert app._jobs["waiting"].running
            app.stop()
        finally:
            release.set()
    assert not app._jobs["waiting"].running


@pytest.mark.parametrize("action", ["ok", "kill", "resume", "stop", "global", "domain"])
def test_paused_scan_cannot_replace_signal(scheduler, monkeypatch, action):
    from quant_system.prism_core.alpha_x import cross_venue_funding_arb, execution_fsm
    from quant_system.prism_core.realtime import ws_stream

    job = scheduler._jobs["crypto_carry_shadow"]
    job.enabled = job.running = True
    monkeypatch.setattr(scheduler, "_resolve_crypto_autopilot_venue", lambda: ("binance", SimpleNamespace()))
    monkeypatch.setattr(scheduler, "_build_carry_market_snapshots", lambda *a, **kw: {})
    monkeypatch.setattr(ws_stream, "get_realtime_feed", lambda *a, **kw: None)
    monkeypatch.setattr(jobs, "safe_read_json", lambda *a, **kw: {})
    monkeypatch.setattr(execution_fsm, "load_alpha_x_state", lambda *a, **kw: {})

    def scan(**kw):
        controls._withdraw(scheduler, job, action)
        return {"ok": True, "cash_and_carry_top": [{"symbol": "BTCUSDT", "eligible": True}]}

    monkeypatch.setattr(cross_venue_funding_arb, "scan_cross_venue_funding_opportunities", scan)
    scheduler._execute_job(job)
    assert scheduler._resolve_cross_venue_scan_cache_path().exists() is (action == "ok")
    assert job.ok_count == int(action == "ok")


@pytest.mark.parametrize("stage", ["ok", "launch", "reserve_cross", "cross", "foot", "mine", "child",
                                   "reserve_cta", "after_cross", "after_cta", "review", "evolution", "report"])
def test_research_withdrawal_keeps_only_committed_trials(scheduler, monkeypatch, tmp_path, stage):
    from quant_system.research_os import ai_central_dispatcher as dispatcher, asymmetric_scheduler, llm_analyst

    params = _factor_sample(tmp_path, verified=True)
    job = scheduler._jobs["research_os_central_cycle"]
    job.enabled = job.running = True
    cls = dispatcher.ResearchCentralDispatcher
    monkeypatch.setattr(cls, "audit_legacy_champions", lambda *a, **kw: {})
    app = cls(**params, runtime_config_path=scheduler.runtime_config_path, secrets_path=tmp_path / "unused")
    # 本组检查到期的币安任务在各步骤被撤回，明确指定合成样本所在的市场。
    monkeypatch.setattr(app, "start_daemon", lambda: None)
    app.update_config({"market_mode": "crypto", "auto_sync_if_stale": False, "auto_enabled": True, "use_llm": True})
    app._next_auto_ts = 0
    monkeypatch.setattr(scheduler, "_is_crypto_domain", lambda: (True, "binance", None))
    monkeypatch.setattr(dispatcher, "get_research_dispatcher", lambda **kw: app)
    save, status = dispatcher.atomic_write_json, app.get_status

    def withdraw(phase):
        if phase == stage:
            controls._withdraw(scheduler, job, "resume")

    calls = []
    reserved_from = []
    cross = dispatcher.run_cross_sectional_momentum_analysis
    cta = dispatcher.run_pure_math_cta_pipeline

    def strategy(*args, **kw):
        calls.append("cta")
        return cta(*args, **kw)

    def evaluate(*args, **kw):
        result = cross(*args, **kw)
        calls.append("cross")
        withdraw("cross")
        return result

    def scan(*args, **kw):
        calls.append("foot")
        withdraw("foot")
        return {"ok": False}

    def mine(**kw):
        calls.append("mine")
        withdraw("mine")
        return {"blueprints": []}

    def checked_status():
        result = status()
        withdraw("launch")
        return result

    def review(*a, **kw):
        withdraw("review")
        return {"report": {"grade": "PASS", "next_experiment_directive": {"id": "synthetic"}}}

    def write(path, data, **kw):
        if path == app.evolution_path and not data.get("generation"):
            before = app._committed_evolution["cumulative_trials"]
            if ((stage in {"reserve_cross", "after_cross"} and not before)
                    or (stage in {"reserve_cta", "after_cta"} and before and data["cumulative_trials"] == before + 1)):
                if stage.startswith("after_"):
                    result = save(path, data, **kw)
                    reserved_from.append(data["cumulative_trials"])
                    withdraw(stage)
                    return result
                reserved_from.append(before)
                withdraw(stage)
        if path == app.asymmetric_scheduler.ledger_path and data.get("generation", 0) > 0:
            withdraw("child")
        if path == app.evolution_path and data.get("generation", 0) > 0:
            withdraw("evolution")
        if path == app.state_path:
            withdraw("report")
        return save(path, data, **kw)

    monkeypatch.setattr(app, "get_status", checked_status)
    monkeypatch.setattr(dispatcher, "atomic_write_json", write)
    monkeypatch.setattr(asymmetric_scheduler, "atomic_write_json", write)
    monkeypatch.setattr(dispatcher, "run_llm_diagnose_service", review)
    monkeypatch.setattr(dispatcher, "run_cross_sectional_momentum_analysis", evaluate)
    monkeypatch.setattr(dispatcher, "run_pure_math_cta_pipeline", strategy)
    monkeypatch.setattr(dispatcher, "run_footprint_service", scan)
    monkeypatch.setattr(llm_analyst, "propose_llm_factor_blueprints", mine)
    result = scheduler._execute_job(job)
    assert result["skipped"] is (stage != "ok")
    assert job.ok_count == int(stage == "ok")
    reloaded = cls(**params)
    spent = reloaded._evolution["cumulative_trials"]
    assert (spent > 0) is (stage not in {"launch", "reserve_cross"})
    if stage.startswith(("reserve_", "after_")):
        assert reserved_from == [spent]
        assert stage.split("_")[-1] not in calls
    if stage in {"cross", "foot", "mine"}:
        assert calls[-1] == stage and spent == len(dispatcher.CS_FACTOR_SPECS)
        assert not app.asymmetric_scheduler.ledger_path.exists()
    assert app._evolution == reloaded._evolution
    assert json.loads(json.dumps(app._latest_report)) == reloaded._latest_report
    assert bool(app._latest_report) is (stage == "ok")
    assert app._evolution["generation"] == int(stage in {"ok", "report"})
    if stage == "child":
        child = json.loads(app.asymmetric_scheduler.ledger_path.read_bytes())
        assert child["generation"] == 0 and not child["pool"]
        assert 0 < child["cumulative_trials"] <= spent
    if spent:
        retry = reloaded.run_cycle_sync(market="crypto", trigger="autopilot_center")
        assert retry.get("idle") and reloaded._evolution["cumulative_trials"] == spent


@pytest.mark.parametrize("target", ["proposal", "arena", "marker", "deploy", "factor"])
def test_cancel_at_publication_keeps_previous_decision(tmp_path, monkeypatch, target):
    from quant_system.agent_bridge import proposal_queue
    from quant_system.research_os import factor_lab, shadow_paper_bridge

    queue = proposal_queue.ProposalQueue(path=tmp_path / "queue.json")
    bridge = shadow_paper_bridge.ShadowPaperBridge(base_dir=tmp_path)
    assert bridge.deploy_recipe({"recipe_id": "kept"})["ok"]
    assert bridge.enroll_arena_challenger({"recipe_id": "kept"})["ok"]
    previous = bridge._state["deployment_id"]
    factor = tmp_path / "factor.json"
    path = {
        "marker": bridge.state_generation_path, "deploy": bridge.state_path, "arena": bridge.arena_state_path,
        "proposal": queue.path, "factor": factor,
    }[target]
    saved = path.read_bytes() if path.exists() else None
    reached = False
    write = proposal_queue.atomic_write_json

    def revoke(p, *args, **kwargs):
        nonlocal reached
        if p == path:
            reached = True
        return write(p, *args, **kwargs)

    def guard():
        if reached:
            raise runtime_config.RuntimeConfigConflict()

    for module in (proposal_queue, shadow_paper_bridge, factor_lab):
        monkeypatch.setattr(module, "atomic_write_json", revoke)
    with pytest.raises(runtime_config.RuntimeConfigConflict):
        if target == "proposal":
            queue.create(actor="test", venue="schwab", symbol="SPY", side="BUY",
                         notional_usd=100., rationale="合成", commit_guard=guard)
        elif target == "arena":
            bridge.enroll_arena_challenger({"recipe_id": "blocked", "top_k": 1}, commit_guard=guard)
        elif target == "factor":
            factor_lab.save_factor_run({"formula": "close"}, path=factor,
                                       lock_path=tmp_path / "factor.lock", commit_guard=guard)
        else:
            bridge.deploy_recipe({"recipe_id": "blocked"}, commit_guard=guard)
    assert reached and (path.read_bytes() if path.exists() else None) == saved
    assert bridge._state_is_current() and bridge._state["deployment_id"] == previous
    assert bridge._arena_state == bridge._load_arena_state()


@pytest.mark.parametrize("fault", ["incomplete", "shape", "concurrent"])
def test_proposal_append_preserves_existing_reviews(tmp_path, monkeypatch, fault):
    from quant_system.agent_bridge.proposal_queue import ProposalQueue

    queue = ProposalQueue(path=tmp_path / "queue.json")
    args = dict(actor="test", venue="schwab", symbol="SPY", side="BUY", notional_usd=100., rationale="合成")
    first = queue.create(**args)
    if fault != "concurrent":
        contents = "{" if fault == "incomplete" else '[{},"bad"]'
        queue.path.write_text(contents, encoding="utf-8")
        with pytest.raises(ValueError):
            queue.create(**args)
        assert queue.path.read_text(encoding="utf-8") == contents
        return
    read, release = Event(), Event()
    save = queue._save_all

    def hold(*a, **kw):
        read.set()
        assert release.wait(5)
        return save(*a, **kw)

    monkeypatch.setattr(queue, "_save_all", hold)
    reviewer = ProposalQueue(path=queue.path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        creating = pool.submit(queue.create, **args)
        assert read.wait(5)
        deciding = pool.submit(reviewer.decide, first["proposal_id"], approve=False)
        try:
            deciding.result(timeout=.2)
        except TimeoutError:
            pass
        finally:
            release.set()
        deciding.result(timeout=5)
        creating.result(timeout=5)
    assert len(queue.list()) == 2 and queue.list()[0]["status"] == "REJECTED"


def test_nested_trial_cancelled_between_legs_is_not_charged(monkeypatch):
    from quant_system.research_os import nested_validation as nested

    charged = []
    calls = []

    def guard():
        if calls:
            raise runtime_config.RuntimeConfigConflict()

    def run(*a, **kw):
        calls.append(1)
        raise ArithmeticError("本次计算已发生")

    def evaluate():
        return nested._play({}, {}, [], 0., 1., "crypto", "1h", 8, [])

    monkeypatch.setattr(nested, "run_pure_math_cta_pipeline", run)
    with nested.account_nested_trials(charged.append, guard):
        with pytest.raises(ArithmeticError):
            evaluate()
        with pytest.raises(runtime_config.RuntimeConfigConflict):
            evaluate()
    with pytest.raises(ArithmeticError):
        evaluate()
    assert calls == [1, 1] and charged == [1]
