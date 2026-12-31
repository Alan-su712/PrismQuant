"""分区调度命令只用合成配置、可控调度状态与进程内行情替身。"""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace

import pytest

from quant_system import runtime_config
from quant_system.crypto_derivs import omni_scanner
from quant_system.dashboard import autopilot_orchestrator as autopilot
from quant_system.dashboard import routes_prediction_lab as routes
from quant_system.strategy import h19_watchlist


EXPECTED = {"venue": "schwab", "execution_mode": "paper"}
WATCH = "tradfi_h19_watchlist"
SCAN = "crypto_omni_autopilot"


@pytest.fixture
def local(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    stop = tmp_path / "stop"
    srv = SimpleNamespace(runtime_config_path=config, kill_switch_path=stop, secrets_path=tmp_path / "stub",
                          resolved_risk_radar_path=lambda: tmp_path / "radar", options_snapshots_dir=tmp_path / "opt",
                          paper_ledger_path=tmp_path / "paper", h19_watchlist_path=tmp_path / "watch.json")
    runtime_config.save_runtime_config(runtime_config.UserRuntimeConfig(), config)
    orch = autopilot.AutopilotOrchestrator(runtime_config_path=config, kill_switch_path=stop,
                                            h19_watchlist_path=tmp_path / "watch.json")
    # 保留调度器实际的运行中判断，不启动后台线程。
    orch._thread = SimpleNamespace(is_alive=lambda: True)
    original_get = routes._get_autopilot_orch
    monkeypatch.setattr(routes, "_get_autopilot_orch", lambda _: orch)
    monkeypatch.setattr(routes, "_build_autopilot_center_payload", lambda obj, domain: obj.get_status(domain=domain))
    monkeypatch.setattr(autopilot, "_get_process_rss_mb", lambda: 0)
    calls = []
    monkeypatch.setattr(h19_watchlist, "generate_h19_watchlist_pre2025",
                        lambda **kw: calls.append("watch") or {"holdings": []})
    monkeypatch.setattr(omni_scanner, "scan_crypto_omni_matrix",
                        lambda **kw: calls.append(kw["venue"]) or {"ok": True, "rows": []})

    def post(action, *, domain="tradfi", **payload):
        replies = []
        handler = SimpleNamespace(_send_json=lambda result, status: replies.append((status, result)))
        route = "/api/autopilot/" + ("run" if action == "run" else "control")
        if action != "run":
            payload["action"] = action
        body = dict(domain=domain, **payload)
        assert routes.handle_prediction_lab_post(handler, srv, route, body)
        return replies[0]

    return SimpleNamespace(config=config, stop=stop, orch=orch, calls=calls, post=post, get=original_get, srv=srv)


def _set(local, **patch):
    raw = json.loads(local.config.read_text(encoding="utf-8"))
    local.config.write_text(json.dumps({**raw, **patch}), encoding="utf-8")


@pytest.mark.parametrize("action", ["run", "run_now", "resume_domain"])
@pytest.mark.parametrize("case", ["ready", "kill", "global", "live", "auto", "prediction", "changed", "stopped", "invalid"])
def test_desktop_requires_same_paper_scope_before_activation(local, action, case):
    orch = local.orch
    resume = action == "resume_domain"
    if resume:
        orch.pause_domain("tradfi")
    if case == "kill":
        local.stop.touch()
    elif case == "global":
        orch.pause_all()
    elif case == "live":
        _set(local, execution_mode="live")
    elif case == "auto":
        _set(local, live_auto_trade_enabled=True)
    elif case == "prediction":
        _set(local, prediction_live_enabled=True)
    elif case == "changed":
        _set(local, venue="ibkr")
    elif case == "invalid":
        local.config.write_text("{", encoding="utf-8")
    elif case == "stopped":
        orch._thread = None
    status, data = local.post(action, expected=EXPECTED, **({} if resume else {"job_id": WATCH}))
    assert status == (200 if case == "ready" else 403 if case == "kill" else 409)
    assert data["ok"] is (case == "ready")
    assert local.calls == (["watch"] if not resume and case == "ready" else [])
    assert orch._domain_paused["tradfi"] is (resume and case != "ready")
    assert orch._global_paused is (case == "global")
    assert local.stop.exists() is (case == "kill")


@pytest.mark.parametrize("action", ["run", "run_now", "resume_domain", "run_domain_now", "resume_all", "resume_job"])
@pytest.mark.parametrize("case", ["kill", "live"])
def test_legacy_reopen_is_not_an_escape(local, action, case):
    if case == "kill":
        local.stop.touch()
    else:
        _set(local, execution_mode="live")
    if action == "resume_domain":
        local.orch.pause_domain("tradfi")
    if action == "resume_all":
        local.orch.pause_all()
    if action == "resume_job":
        local.orch.pause_job(WATCH)
    kwargs = {"job_id": WATCH} if action in ("run", "run_now", "resume_job") else {}
    status, _ = local.post(action, **kwargs)
    assert status in (403, 409) and not local.calls
    assert local.orch._domain_paused["tradfi"] is (action == "resume_domain")
    assert local.orch._global_paused is (action == "resume_all")
    assert local.orch._jobs[WATCH].enabled is (action != "resume_job")


@pytest.mark.parametrize("action", ["run", "run_now"])
@pytest.mark.parametrize("case", ["wrong_domain", "paused", "disabled", "global"])
def test_one_shot_cannot_cross_partitions_or_pauses(local, action, case):
    if case == "paused":
        local.orch.pause_domain("tradfi")
    elif case == "disabled":
        local.orch.pause_job(WATCH)
    elif case == "global":
        local.orch.pause_all()
    status, _ = local.post(action, domain="crypto" if case == "wrong_domain" else "tradfi", job_id=WATCH)
    assert status in (400, 409) and not local.calls


@pytest.mark.parametrize("case", ["kill", "live", "global"])
def test_pause_is_allowed_even_when_reopening_is_forbidden(local, case):
    if case == "kill":
        local.stop.touch()
    elif case == "live":
        _set(local, execution_mode="live")
    else:
        local.orch.pause_all()
    status, data = local.post("pause_domain")
    assert status == 200 and data["domain_paused"]
    assert local.orch._global_paused is (case == "global")
    assert local.stop.exists() is (case == "kill")


@pytest.mark.parametrize("expected", [None, {}, {**EXPECTED, "extra": 1}, {**EXPECTED, "execution_mode": "live"},
                                       {**EXPECTED, "venue": False}])
def test_invalid_expected_never_becomes_a_legacy_command(local, expected):
    status, _ = local.post("run", job_id=WATCH, expected=expected)
    assert status == 400 and not local.calls


def test_matched_crypto_scan_uses_only_the_requested_account(local):
    _set(local, venue="bybit", market_track="crypto_spot")
    status, data = local.post("run", domain="crypto", job_id=SCAN, expected={**EXPECTED, "venue": "bybit"})
    assert status == 200 and data["ok"] and set(local.calls) == {"bybit"}
    local.calls.clear()
    status, _ = local.post("run", domain="crypto", job_id=SCAN, expected={**EXPECTED, "venue": "binance"})
    assert status == 409 and not local.calls


@pytest.mark.parametrize("action", ["resume_domain", "run"])
@pytest.mark.parametrize("case", ["kill", "global", "changed", "stopped"])
def test_recheck_under_lock_before_applying_command(local, monkeypatch, action, case):
    if action == "resume_domain":
        local.orch.pause_domain("tradfi")

    def changed(_):
        if case == "kill":
            local.stop.touch()
        elif case == "global":
            local.orch.pause_all()
        elif case == "changed":
            _set(local, venue="ibkr")
        else:
            local.orch._stop_evt.set()
        return local.orch

    monkeypatch.setattr(routes, "_get_autopilot_orch", changed)
    status, _ = local.post(action, expected=EXPECTED, job_id=WATCH if action == "run" else "")
    assert status == (403 if case == "kill" else 409)
    assert local.orch._domain_paused["tradfi"] is (action == "resume_domain")
    assert not local.calls and not local.orch._jobs[WATCH].running


@pytest.mark.parametrize("extra", [{"venue": "ibkr"}, {"execution_mode": "live"}])
def test_conditional_scope_cannot_be_overridden_at_top_level(local, extra):
    status, _ = local.post("run", expected=EXPECTED, job_id=WATCH, **extra)
    assert status == 400 and not local.calls


def test_legacy_partition_command_does_not_reopen_paused_partition(local):
    local.orch.pause_domain("tradfi")
    status, _ = local.post("run_domain_now")
    assert status == 409 and local.orch._domain_paused["tradfi"] and not local.calls


def test_legacy_first_launch_and_conditional_stopped_server(local, tmp_path, monkeypatch):
    # 真实入口按配置路径取同一个调度器，首次使用时尚未保存配置，也没有线程。
    monkeypatch.setattr(autopilot, "_ORCH_INSTANCES", {})
    monkeypatch.setattr(routes, "_get_autopilot_orch", local.get)
    local.srv.runtime_config_path = tmp_path / "new.json"
    orch = local.get(local.srv)
    assert local.post("pause_domain")[0] == 200 and orch._domain_paused["tradfi"]
    assert local.post("resume_domain", expected=EXPECTED)[0] == 409 and orch._domain_paused["tradfi"]
    assert local.post("resume_domain")[0] == 200 and not orch._domain_paused["tradfi"]
    runtime_config.save_runtime_config(runtime_config.UserRuntimeConfig(), local.srv.runtime_config_path)
    assert local.post("run", expected=EXPECTED, job_id=WATCH)[0] == 409
    assert orch._thread is None and not local.calls
    assert local.post("run", job_id=WATCH)[0] == 200 and local.calls == ["watch"]


@pytest.mark.parametrize("case", ["ready", "venue", "kill", "live", "pause", "disable"])
def test_blocked_config_read_rechecks_manual_scan(local, monkeypatch, case):
    _set(local, venue="bybit", market_track="crypto_spot")
    lock = runtime_config.FileLock
    waiting = Event()

    @contextmanager
    def observe(*args, **kwargs):
        waiting.set()
        with lock(*args, **kwargs):
            yield

    monkeypatch.setattr(runtime_config, "FileLock", observe)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with lock(runtime_config._runtime_config_lock_path(local.config)):
            task = pool.submit(local.post, "run", domain="crypto", job_id=SCAN, expected={**EXPECTED, "venue": "bybit"})
            assert waiting.wait(5)
            if case == "venue":
                _set(local, venue="binance")
            elif case == "kill":
                local.stop.touch()
            elif case == "live":
                _set(local, execution_mode="live")
            elif case == "pause":
                local.orch.pause_domain("crypto")
            elif case == "disable":
                local.orch.pause_job(SCAN)
        status, _ = task.result(timeout=8)
    assert status == (200 if case == "ready" else 403 if case == "kill" else 409)
    assert set(local.calls) == ({"bybit"} if case == "ready" else set())
    assert not local.orch._jobs[SCAN].running


@pytest.mark.parametrize("case", ["ready", "venue", "auto", "prediction", "kill", "paused", "disabled", "stopped"])
def test_partition_keeps_original_scope_through_worker_queue(local, monkeypatch, case):
    orch = local.orch
    queued = []
    orch._pool = SimpleNamespace(submit=lambda work, job: queued.append((work, job)))
    for job in orch._jobs.values():
        job.enabled = job.job_id == WATCH
        job.next_run_mono = 1e30
    status, data = local.post("run_domain_now")
    assert status == 200 and data["queued_count"] == 1
    monkeypatch.setattr(orch._stop_evt, "wait", lambda **kwargs: orch._stop_evt.set())
    orch._loop()
    orch._stop_evt.clear()
    (work, job), = queued
    if case == "venue":
        _set(local, venue="ibkr")
    elif case == "auto":
        _set(local, live_auto_trade_enabled=True)
    elif case == "prediction":
        _set(local, prediction_live_enabled=True)
    elif case == "kill":
        local.stop.touch()
    elif case == "paused":
        orch.pause_all()
    elif case == "disabled":
        orch.pause_job(WATCH)
    elif case == "stopped":
        orch._stop_evt.set()
    work(job)
    assert local.calls == (["watch"] if case == "ready" else [])
    assert not job.running


def test_secondary_scan_observes_new_kill_switch(local, monkeypatch):
    _set(local, venue="binance", market_track="crypto_spot")

    def scan(**kwargs):
        local.calls.append(kwargs["venue"])
        local.stop.touch()
        return {"ok": True, "rows": []}

    monkeypatch.setattr(omni_scanner, "scan_crypto_omni_matrix", scan)
    status, _ = local.post("run", domain="crypto", job_id=SCAN, expected={**EXPECTED, "venue": "binance"})
    assert status == 403 and local.calls == ["binance"]
