"""在模拟行情和临时配置下验证后台任务最终入账的互斥条件。"""

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from quant_system import runtime_config as config
from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.prediction import auto_runner, calibration_engine, deribit_options_pricer, slow_lp_maker


@pytest.fixture
def bot(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    config.save_runtime_config(config.UserRuntimeConfig(prediction_auto_enabled=True), path)
    instance = auto_runner.PredictionAutoRunner(
        runtime_config_path=path, ledger_path=tmp_path / "ledger.json", status_path=tmp_path / "status.json",
        scan_path=None, client=SimpleNamespace(),
    )
    instance.kill_switch_path = tmp_path / "stop"
    monkeypatch.setattr(auto_runner, "record_prediction_l2_snapshot", lambda *a, **kw: {})
    monkeypatch.setattr(auto_runner, "summarize_l2_recorder_status", lambda *a, **kw: {})
    monkeypatch.setattr(auto_runner, "load_prediction_auto_status", lambda **kw: {"brier_kelly_mult": 1.0})
    return instance


def _change(bot, situation):
    if situation == "kill":
        bot.kill_switch_path.touch()
    elif situation == "corrupt":
        bot.runtime_config_path.write_text("{", encoding="utf-8")
    elif situation == "deleted":
        bot.runtime_config_path.unlink()
    elif situation == "changed":
        config.update_runtime_config_atomic(lambda cfg: {"prediction_max_stake_usd": 16}, bot.runtime_config_path)
    elif situation != "ok":
        config.update_runtime_config_atomic(lambda cfg: {
            "prediction_live_enabled": situation in {"live", "both"},
            "prediction_auto_enabled": situation == "both",
        }, bot.runtime_config_path)


@pytest.mark.parametrize("situation", ["ok", "live", "both", "off", "kill", "corrupt", "deleted"])
def test_late_toggle_and_loop_respect_current_state(bot, monkeypatch, situation):
    old = config.load_runtime_config(bot.runtime_config_path)
    _change(bot, situation)
    started, cycles = [], []
    monkeypatch.setattr(bot, "start", lambda: started.append(True))
    monkeypatch.setattr(bot, "run_once", lambda **kw: (cycles.append(True), bot._stop_evt.set()))
    status = bot.sync_with_config(old)
    assert status["enabled"] is (situation == "ok")
    assert started == ([True] if situation == "ok" else [])
    bot._stop_evt.clear()
    bot._loop()
    assert cycles == started


@pytest.mark.parametrize("situation", ["live", "both", "off", "kill", "corrupt", "deleted", "changed"])
def test_direct_cycle_does_not_scan_with_stale_authority(bot, monkeypatch, situation):
    old = config.load_runtime_config(bot.runtime_config_path)
    _change(bot, situation)
    monkeypatch.setattr(auto_runner, "scan_prediction_opportunities", lambda **kw: pytest.fail("不应启动扫描"))
    assert bot.run_once(cfg=old)["skipped"]


@pytest.mark.parametrize("situation", ["ok", "both", "off", "kill", "corrupt", "changed"])
def test_change_after_scan_stops_final_shadow_write(bot, monkeypatch, situation):
    row = {"is_crypto_short": True, "market_id": "one", "seconds_to_expiry": 120,
           "short_interval_sec": 300, "action": "BET_YES", "book_source": "CLOB_L2"}
    monkeypatch.setattr(auto_runner, "scan_prediction_opportunities", lambda **kw: {"rows": [row]})
    written = []

    def before_entry(*args):
        _change(bot, situation)
        return True

    monkeypatch.setattr(auto_runner, "_can_trade", before_entry)
    monkeypatch.setattr(auto_runner.PredictionPaperLedger, "record_shadow_observation",
                        lambda *a, **kw: written.append(True) or {"ok": False})
    bot.run_once(now=datetime(2024, 1, 3, tzinfo=timezone.utc))
    assert written == ([True] if situation == "ok" else [])


def test_stopping_during_scan_keeps_paper_status_off(bot, monkeypatch):
    def stop_in_scan(**kwargs):
        _change(bot, "off")
        bot.stop()
        return {"rows": []}

    monkeypatch.setattr(auto_runner, "scan_prediction_opportunities", stop_in_scan)
    bot._loop()
    status = bot.get_status()
    assert status["enabled"] is False and status["next_cycle_utc"] == ""


@pytest.mark.parametrize("situation", ["ok", "live", "both", "off", "kill", "corrupt", "deleted", "changed"])
def test_deribit_revalidates_after_calibration(bot, monkeypatch, situation):
    job = SimpleNamespace(runtime_config_path=bot.runtime_config_path, pred_ledger_path=bot.ledger_path,
                          pred_deribit_path=None, kill_switch_path=bot.kill_switch_path)
    written = []
    monkeypatch.setattr(deribit_options_pricer, "scan_deribit_crypto_strike_opportunities", lambda **kw: {"ok": True, "rows": []})
    monkeypatch.setattr(deribit_options_pricer, "execute_deribit_surface_paper_entries",
                        lambda *a, **kw: written.append(True) or [])

    def gate(*args, **kwargs):
        _change(bot, situation)
        return {"kelly_scale_mult": 1.0}

    monkeypatch.setattr(calibration_engine, "compute_online_brier_guard", gate)
    AutopilotOrchestrator._job_pred_deribit_surface(job)
    assert written == ([True] if situation == "ok" else [])


@pytest.mark.parametrize("situation", ["ok", "both", "off", "kill", "corrupt", "changed"])
def test_slow_lp_revalidates_before_persisting(bot, monkeypatch, situation):
    job = SimpleNamespace(runtime_config_path=bot.runtime_config_path, pred_slow_lp_path=bot.ledger_path,
                          kill_switch_path=bot.kill_switch_path)
    original = slow_lp_maker.step_slow_lp_paper_engine

    def offline(**kwargs):
        _change(bot, situation)
        return original(client=SimpleNamespace(), raw_markets_override=[], clob_books_override={}, **kwargs)

    monkeypatch.setattr(slow_lp_maker, "step_slow_lp_paper_engine", offline)
    AutopilotOrchestrator._job_pred_slow_lp_maker(job)
    assert bot.ledger_path.exists() is (situation == "ok")
