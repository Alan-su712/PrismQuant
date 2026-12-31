"""调度授权、异步撤回和跨实例写入的离线反证。"""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier
from types import SimpleNamespace

import pytest

from quant_system import runtime_config
from quant_system.dashboard import autopilot_orchestrator
from quant_system.research_os import ai_central_dispatcher as dispatch, edfs, llm_analyst
from tests.quant_system.test_research_evidence_revocation import _factor_sample


Conflict = runtime_config.RuntimeConfigConflict


@pytest.fixture
def pair(tmp_path, monkeypatch):
    cls = dispatch.ResearchCentralDispatcher
    monkeypatch.setattr(cls, "start_daemon", lambda self: None)
    monkeypatch.setattr(edfs, "create_default_edfs_scheduler", lambda: SimpleNamespace(get_status=lambda: {}))
    params = dict(base_dir=tmp_path / "research_os", runtime_config_path=tmp_path / "settings.json",
                  proposals_path=tmp_path / "proposals.json", secrets_path=tmp_path / "unused")
    first, second = cls(**params), cls(**params)
    called = []
    monkeypatch.setattr(first, "_execute_cycle_internal", lambda **kw: called.append(kw) or {"ok": True})
    return first, second, called


def queued(first, monkeypatch, **kwargs):
    work = []
    monkeypatch.setattr(dispatch, "threading", SimpleNamespace(Thread=lambda **kw: SimpleNamespace(start=lambda: work.append(kw["target"]))))
    result = first.run_now_async(**kwargs)
    assert result["ok"] and len(work) == 1
    return work[0]


def test_legacy_patches_merge_and_first_use_is_off(pair, monkeypatch):
    a, b, calls = pair
    queued(a, monkeypatch)()
    assert calls[0]["use_llm"] is False
    a.update_config({"market_mode": "crypto", "use_llm": False})
    config = b.update_config({"allow_factor_incubation": True, "limit": 2500})
    assert config["use_llm"] is False and config["market_mode"] == "crypto"
    assert a.get_status()["config"] == config


@pytest.mark.parametrize("field", [
    "auto_enabled", "use_llm", "auto_propose_if_pass", "allow_factor_incubation", "auto_shadow_sync",
    "auto_sync_if_stale", "cross_asset_hard_gate",
])
@pytest.mark.parametrize("value", ["false", 0, None])
def test_boolean_config_not_coerced(pair, field, value):
    a, _, _ = pair
    with pytest.raises(ValueError):
        a.update_config({field: value})
    assert not a.config_path.exists()


@pytest.mark.parametrize("args", [{"use_llm": "false"}, {"use_llm": 1}, {"force_sync": "true"}])
def test_invalid_single_run_flags(pair, monkeypatch, args):
    a, _, called = pair
    with pytest.raises(ValueError):
        queued(a, monkeypatch, **args)
    with pytest.raises(ValueError):
        a.run_cycle_sync(**args)
    assert not called


def test_conditional_run_cannot_infer_explicit_model_flag(pair, monkeypatch):
    a, _, called = pair
    a.update_config({"use_llm": True})
    rev = a.get_status()["config_revision"]
    with pytest.raises(ValueError):
        queued(a, monkeypatch, expected_revision=rev)
    queued(a, monkeypatch, use_llm=False, expected_revision=rev)()
    assert len(called) == 1 and called[0]["use_llm"] is False


@pytest.mark.parametrize("fault", ["missing", "integer", "duplicate", "list", "overflow", "truncated"])
def test_invalid_persisted_config_is_inert(pair, monkeypatch, fault):
    a, b, called = pair
    config = a.update_config({"use_llm": True})
    payload = json.dumps(config)
    if fault == "missing":
        config.pop("use_llm")
        payload = json.dumps(config)
    elif fault == "integer":
        payload = json.dumps({**config, "auto_enabled": 1})
    elif fault == "duplicate":
        payload = payload[:-1] + ',"use_llm":true}'
    elif fault == "overflow":
        payload = payload[:-1] + ',"x":1e999}'
    else:
        payload = "[]" if fault == "list" else "{"
    a.config_path.write_text(payload, encoding="utf8")
    state = b.get_status()
    assert not state["config_valid"] and not state["config_revision"]
    assert not state["config"]["use_llm"] and not state["config"]["auto_enabled"]
    with pytest.raises(Conflict):
        queued(a, monkeypatch)
    with pytest.raises(Conflict):
        b.update_config({"market_mode": "crypto"})
    assert a.config_path.read_text(encoding="utf8") == payload and not called


def test_one_revision_cannot_win_twice(pair):
    a, b, _ = pair
    initial = a.get_status()["config_revision"]
    assert initial == b.get_status()["config_revision"] and len(initial) == 32
    barrier = Barrier(2)

    def write(app, patch):
        barrier.wait()
        try:
            app.update_config(patch, expected_revision=initial)
        except Conflict:
            return False
        return True

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(write, a, {"use_llm": True}), pool.submit(write, b, {"limit": 2100})]
    assert sum(f.result() for f in futures) == 1
    x, y = a.get_status(), b.get_status()
    assert x["config_revision"] == y["config_revision"] != initial
    assert x["config"] == y["config"] and set(x["config"]) == set(a._default_config())


def test_write_failure_neither_starts_nor_mutates(pair, monkeypatch):
    a, _, _ = pair
    starts = []
    monkeypatch.setattr(a, "start_daemon", lambda: starts.append(True))

    def fail(*args, **kw):
        raise OSError("写入失败")

    monkeypatch.setattr(dispatch, "atomic_write_json", fail)
    with pytest.raises(OSError):
        a.update_config({"auto_enabled": True})
    assert not starts and not a._config["auto_enabled"] and not a.config_path.exists()


@pytest.mark.parametrize("change", ["revoke", "aba", "delete", "kill", "other", "manual"])
def test_deferred_worker_revalidates_just_before_start(pair, monkeypatch, tmp_path, change):
    a, b, calls = pair
    a.update_config({"use_llm": True})
    worker = queued(a, monkeypatch, use_llm=True)
    if change == "delete":
        a.config_path.unlink()
    elif change == "kill":
        (tmp_path / "KILL_SWITCH").touch()
    elif change == "other":
        b.update_config({"market_mode": "crypto"})
    elif change == "manual":
        d = json.loads(a.config_path.read_text(encoding="utf8"))
        a.config_path.write_text(json.dumps({**d, "use_llm": False}), encoding="utf8")
    else:
        b.update_config({"use_llm": False})
        if change == "aba":
            b.update_config({"use_llm": True})
    worker()
    assert not calls and not a._running and a.get_status()["active_run"]["status"] == "failed"


def test_model_explicitly_disabled_and_stale_request(pair, monkeypatch):
    a, b, calls = pair
    a.update_config({"use_llm": True})
    stamp = a.get_status()["config_revision"]
    b.update_config({"use_llm": False})
    with pytest.raises(Conflict):
        queued(a, monkeypatch, expected_revision=stamp, use_llm=False)
    with pytest.raises(Conflict):
        queued(a, monkeypatch, use_llm=True)
    with pytest.raises(Conflict):
        a.run_cycle_sync(use_llm=True)
    assert not calls


def test_no_start_after_last_ledger_check(pair, tmp_path):
    a, _, calls = pair
    a.update_config({"use_llm": True})
    with pytest.raises(Conflict):
        a.run_cycle_sync(commit_guard=lambda: (tmp_path / "KILL_SWITCH").touch())
    assert not calls


def test_automatic_rechecks_old_instance(pair, monkeypatch):
    a, b, calls = pair
    a.update_config({"auto_enabled": True})
    a._next_auto_ts = 0
    b.update_config({"auto_enabled": False})
    monkeypatch.setattr(a._stop_evt, "wait", lambda _: a.stop_daemon())
    a._daemon_loop()
    assert not calls


def test_center_does_not_skip_midflight_revocation(pair, monkeypatch, tmp_path):
    a, b, calls = pair
    a.update_config({"auto_enabled": True, "use_llm": True})
    job = SimpleNamespace(
        runtime_config_path=tmp_path / "settings.json", kill_switch_path=tmp_path / "KILL_SWITCH",
        secrets_path=tmp_path / "unused", _is_crypto_domain=lambda: (True, None, None),
        _is_manual_trigger=lambda: False,
    )
    monkeypatch.setattr(dispatch, "get_research_dispatcher", lambda **kw: a)
    monkeypatch.setattr(autopilot_orchestrator, "_check_ledger_write", lambda _: b.update_config({"auto_enabled": False}))
    with pytest.raises(Conflict):
        autopilot_orchestrator.AutopilotOrchestrator._job_research_os_central_cycle(job)
    assert not calls


@pytest.mark.parametrize("enabled,allow", [(False,True), (False,False), (True,False), (True,True)])
def test_model_call_counts_from_real_dispatcher(tmp_path, monkeypatch, enabled, allow):
    app = dispatch.ResearchCentralDispatcher(**_factor_sample(tmp_path, verified=True),
                                           runtime_config_path=tmp_path / "settings.json", secrets_path=tmp_path / "unused")
    app.update_config({"use_llm": enabled, "allow_factor_incubation": allow, "auto_sync_if_stale": False})
    calls = []

    def review(**kw):
        calls.append("review")
        raise RuntimeError("合成模型停止")

    def propose(**kw):
        calls.append("propose")
        return {"blueprints": []}

    monkeypatch.setattr(llm_analyst, "propose_llm_factor_blueprints", propose)
    monkeypatch.setattr(llm_analyst, "call_chat_completion", review)
    result = app.run_cycle_sync(market="crypto", interval="1h")
    assert result["ok"]
    assert calls == ((["propose"] if allow else []) + ["review"] if enabled else [])




@pytest.mark.parametrize("name", ["use_llm", "auto_enabled"])
def test_last_moment_stop_cannot_enable_but_can_revoke(pair, tmp_path, monkeypatch, name):
    app, _, _ = pair
    previous = app.update_config({"use_llm": False})
    original = dispatch.atomic_write_json

    def stop(path, value, **kw):
        (tmp_path / "KILL_SWITCH").touch()
        original(path, value, **kw)

    monkeypatch.setattr(dispatch, "atomic_write_json", stop)
    with pytest.raises(Conflict):
        app.update_config({name: True})
    assert app.get_status()["config"] == previous
    assert not app.update_config({name: False})[name]


@pytest.mark.parametrize("action", ["stop", "change"])
def test_running_worker_rechecks_before_model_and_keeps_ledger_guard(pair, monkeypatch, tmp_path, action):
    app, control, _ = pair
    app.update_config({"use_llm": True})
    ledger, external = [], []

    def staged(**kwargs):
        if action == "stop":
            (tmp_path / "KILL_SWITCH").touch()
        else:
            control.update_config({"use_llm": False})
        kwargs["commit_guard"]()
        external.append(True)

    monkeypatch.setattr(app, "_execute_cycle_internal", staged)
    with pytest.raises(Conflict):
        app.run_cycle_sync(commit_guard=lambda: ledger.append(True))
    assert ledger == [True, True] and not external




@pytest.mark.parametrize("case", [
    "not_paused", "global", "job", "other", "invalid", "missing_flag",
    "during_global", "during_job", "pause_resume", "in_memory",
])
def test_embedded_timer_obeys_autopilot_pause_without_blocking_manual(pair, tmp_path, monkeypatch, case):
    app, _, calls = pair
    app.update_config({"auto_enabled": True, "use_llm": True})
    app._next_auto_ts = 0
    prefs = tmp_path / "autopilot_prefs.json"
    job = "research_os_central_cycle"

    def save(global_stop=False, jobs=()):
        prefs.write_text(json.dumps({"global_paused": global_stop, "paused_jobs": jobs}), encoding="utf-8")

    if case == "invalid":
        prefs.write_text('{"global_paused":true,"global_paused":false,"paused_jobs":[]}', encoding="utf-8")
    elif case == "missing_flag":
        prefs.write_text('{"paused_jobs":[]}', encoding="utf-8")
    elif case == "in_memory":
        active = autopilot_orchestrator.AutopilotOrchestrator(
            runtime_config_path=app.runtime_config_path, kill_switch_path=tmp_path / "KILL_SWITCH",
            pred_slow_lp_path=tmp_path / "lp.json", pred_ledger_path=tmp_path / "pred.json",
        )
        monkeypatch.setattr(autopilot_orchestrator, "peek_existing_orchestrator", lambda *_: active)
        monkeypatch.setattr(active, "_save_prefs", lambda: False)
        assert not active.pause_all()["ok"] and not prefs.exists()
    elif case in {"global", "job", "other"}:
        save(case == "global", [job] if case == "job" else ["another"])

    def stage(**kwargs):
        calls.append("first")
        if case in ("during_global", "during_job", "pause_resume"):
            save(case == "during_global", [job])
            if case == "pause_resume":
                save()
        kwargs["commit_guard"]()
        calls.append("model")

    monkeypatch.setattr(app, "_execute_cycle_internal", stage)
    monkeypatch.setattr(app._stop_evt, "wait", lambda _: app.stop_daemon())
    app._daemon_loop()
    if case in ("not_paused", "other"):
        assert calls == ["first", "model"]
    elif case in ("during_global", "during_job", "pause_resume"):
        assert calls == ["first"]
    else:
        assert not calls
    # 只暂停自动轮询时，研究台仍允许明确请求的离线单次诊断。
    monkeypatch.setattr(app, "_execute_cycle_internal", lambda **kw: {"ok": not kw["use_llm"]})
    assert app.run_cycle_sync(use_llm=False)["ok"] is True
