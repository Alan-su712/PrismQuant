"""预测开关的互斥与参数校验，仅使用临时配置和内存替身。"""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest

from quant_system import runtime_config as config
from quant_system.dashboard import routes_prediction_lab as auto
from quant_system.dashboard import routes_security as live
from quant_system.prediction import auto_runner, clob_live_executor, prediction_ledger


@pytest.fixture
def srv(monkeypatch, tmp_path):
    runner = SimpleNamespace(
        get_status=lambda cfg: {"enabled": cfg.prediction_auto_enabled, "running": False},
        sync_with_config=lambda cfg: {"enabled": cfg.prediction_auto_enabled},
    )
    monkeypatch.setattr(auto_runner, "get_prediction_auto_runner", lambda **kw: runner)
    monkeypatch.setattr(prediction_ledger, "load_prediction_paper_ledger", lambda **kw: {})
    monkeypatch.setattr(clob_live_executor, "evaluate_prediction_live_gate", lambda **kw: {"live_unlocked": True})
    return SimpleNamespace(
        runtime_config_path=tmp_path / "settings.json",
        kill_switch_path=tmp_path / "stop",
        secrets_path=tmp_path / "unused",
        security_vault=SimpleNamespace(is_enrolled=lambda: False),
        security_audit=SimpleNamespace(record=lambda *args: None),
        runner=runner,
    )


def _arm():
    return {"mode": "live", "live_manual_read": True, "acknowledge_risk": True, "confirm_phrase": "确认实盘"}


def _post(srv, route, payload):
    replies = []
    handler = SimpleNamespace(_send_json=lambda data, status: replies.append((status, data)))
    fn = auto.handle_prediction_lab_post if route == "auto-toggle" else live.handle_security_post
    assert fn(handler, srv, "/api/prediction/" + route, payload)
    (result,) = replies
    return result


@pytest.mark.parametrize("payload", [
    {}, {"irrelevant": 1}, {"enabled": False, "extra": 1}, {"enabled": "false"}, {"enabled": 1}, {"enabled": None},
    {"alpha_mode": "unknown"}, {"allow_mid_sl": "false"}, {"require_clob_l2": 0}, {"interval_sec": 0},
    {"interval_sec": 301}, {"interval_sec": 1.1}, {"interval_sec": True}, {"max_open_positions": 51},
    {"min_edge_pct": float("nan")}, {"min_edge_pct": 0}, {"early_tp_prob": 1}, {"daily_loss_cap_pct": float("inf")},
])
def test_invalid_auto_patch_does_not_toggle_or_persist(srv, payload):
    assert _post(srv, "auto-toggle", payload)[0] == 400
    assert not srv.runtime_config_path.exists()


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("change", [
    {"alpha_mode": "legacy_5m_twap"}, {"interval_sec": 8, "min_edge_pct": 5.5}, {"allow_mid_sl": True},
    {"max_open_positions": 1, "early_tp_prob": 0.8, "daily_loss_cap_pct": 12, "require_clob_l2": True},
])
def test_patch_only_keeps_auto_state(srv, enabled, change):
    config.save_runtime_config(config.UserRuntimeConfig(prediction_auto_enabled=enabled), srv.runtime_config_path)
    status, result = _post(srv, "auto-toggle", change)
    assert status == 200 and result["auto_status"]["enabled"] is enabled
    saved = config.load_runtime_config(srv.runtime_config_path)
    assert saved.prediction_auto_enabled is enabled
    if "interval_sec" in change:
        assert saved.prediction_auto_interval_sec == 8 and saved.prediction_auto_min_edge_pct == 5.5


@pytest.mark.parametrize("patch", [
    {"live_manual_read": "false"}, {"acknowledge_risk": "false"}, {"prediction_max_stake_usd": True},
    {"prediction_max_stake_usd": 0.99}, {"prediction_max_stake_usd": 50.01}, {"prediction_max_stake_usd": None},
    {"prediction_max_stake_usd": 10, "live_capital_cap_usd": 20}, {"prediction_live_provider": "unknown"},
])
def test_invalid_live_request_does_not_arm(srv, patch):
    assert _post(srv, "live-mode", {**_arm(), **patch})[0] == 400
    assert not srv.runtime_config_path.exists()


@pytest.mark.parametrize("payload", [{}, {"unrelated": True}, {"mode": None}])
def test_missing_mode_is_not_a_command(srv, payload):
    assert _post(srv, "live-mode", payload)[0] == 400
    assert not srv.runtime_config_path.exists()


@pytest.mark.parametrize("route", ["auto-toggle", "live-mode"])
@pytest.mark.parametrize("bad", [b"{", b"{}", b'{"prediction_auto_enabled":"false","prediction_live_enabled":false}'])
def test_damaged_settings_are_not_replaced(srv, route, bad):
    srv.runtime_config_path.write_bytes(bad)
    code, _ = _post(srv, route, _arm() if route == "live-mode" else {"enabled": True})
    assert code == 409
    assert srv.runtime_config_path.read_bytes() == bad
    assert not srv.runtime_config_path.with_suffix(".json.corrupt").exists()


def test_live_mode_honors_browser_fields_and_safe_shutdown(srv):
    payload = {**_arm(), "prediction_live_provider": "binance_prediction", "prediction_max_stake_usd": 25,
               "live_capital_cap_usd": 25, "unlock_all_strategies": False}
    code, data = _post(srv, "live-mode", payload)
    assert code == 200 and data["prediction_live_enabled"] is True
    assert data["prediction_live_provider"] == "binance_prediction" and data["prediction_max_stake_usd"] == 25
    assert _post(srv, "auto-toggle", {"enabled": True})[0] == 409
    srv.kill_switch_path.touch()
    assert _post(srv, "live-mode", {"mode": "paper"})[0] == 200
    assert not config.load_runtime_config(srv.runtime_config_path).prediction_live_enabled


def test_auto_on_blocks_live_without_disabling_auto(srv):
    assert _post(srv, "auto-toggle", {"enabled": True, "interval_sec": 8, "min_edge_pct": 5.5})[0] == 200
    assert _post(srv, "live-mode", _arm())[0] == 409
    current = config.load_runtime_config(srv.runtime_config_path)
    assert current.prediction_auto_enabled and not current.prediction_live_enabled
    srv.kill_switch_path.touch()
    assert _post(srv, "auto-toggle", {"enabled": False})[0] == 200
    assert not config.load_runtime_config(srv.runtime_config_path).prediction_auto_enabled


@pytest.mark.parametrize("route", ["auto-toggle", "live-mode"])
def test_conflicting_legacy_state_can_be_safely_disarmed(srv, route):
    config.save_runtime_config(config.UserRuntimeConfig(prediction_auto_enabled=True, prediction_live_enabled=True), srv.runtime_config_path)
    srv.kill_switch_path.touch()
    assert _post(srv, route, {"mode": "paper"} if route == "live-mode" else {"enabled": False})[0] == 200
    current = config.load_runtime_config(srv.runtime_config_path)
    assert current.prediction_auto_enabled is (route == "live-mode")
    assert current.prediction_live_enabled is (route == "auto-toggle")


@pytest.mark.parametrize("route", ["auto-toggle", "live-mode"])
def test_kill_during_write_queue_blocks_activation(srv, route, monkeypatch):
    def interleave(*args, **kwargs):
        srv.kill_switch_path.touch()
        return config.update_runtime_config_atomic(*args, **kwargs)

    monkeypatch.setattr(live if route == "live-mode" else auto, "update_runtime_config_atomic", interleave)
    code, result = _post(srv, route, _arm() if route == "live-mode" else {"enabled": True})
    assert code in (400, 403) and not result["ok"]
    assert not srv.runtime_config_path.exists()


@pytest.mark.parametrize("gate", [False, "false", 1])
def test_gate_requires_explicit_boolean_pass(srv, monkeypatch, gate):
    monkeypatch.setattr(clob_live_executor, "evaluate_prediction_live_gate", lambda **kw: {"live_unlocked": gate})
    code, data = _post(srv, "live-mode", _arm())
    assert code == 403 and data["code"] == "PREDICTION_LIVE_GATE_BLOCKED"
    assert not srv.runtime_config_path.exists()


def test_live_keeps_vault_and_existing_freeze_checks(srv):
    srv.security_vault.is_enrolled = lambda: True
    assert _post(srv, "live-mode", _arm())[1]["code"] == "MFA_CODE_REQUIRED"
    srv.security_vault.is_enrolled = lambda: False
    baseline = {"gate_90d_target_utc": "2099-01-01T00:00:00Z"}
    srv.runtime_config_path.with_name("paper_freeze_baseline.json").write_text(json.dumps(baseline), encoding="utf-8")
    assert _post(srv, "live-mode", _arm())[0] == 403
    assert not srv.runtime_config_path.exists()
    assert _post(srv, "live-mode", {"mode": "paper"})[0] == 200


@pytest.mark.parametrize("extra", [
    '"gate_90d_target_utc":"2099-01-01T00:00:00Z"', '"frozen_utc":false', '"gate_target_utc":""',
])
def test_conflicting_expiry_never_authorizes_live(srv, extra):
    path = srv.runtime_config_path.with_name("paper_freeze_baseline.json")
    path.write_text("{" + extra + ',"gate_90d_target_utc":"2020-01-01T00:00:00Z"}', encoding="utf-8")
    assert _post(srv, "live-mode", _arm())[0] == 403
    assert not srv.runtime_config_path.exists()
    assert _post(srv, "live-mode", {"mode": "paper"})[0] == 200


def test_gate_cannot_authorize_a_different_config(srv, monkeypatch):
    def change_before_approval(**kwargs):
        config.update_runtime_config_atomic(lambda current: {"prediction_max_stake_usd": 12}, srv.runtime_config_path)
        return {"live_unlocked": True}

    monkeypatch.setattr(clob_live_executor, "evaluate_prediction_live_gate", change_before_approval)
    assert _post(srv, "live-mode", _arm())[0] == 409
    current = config.load_runtime_config(srv.runtime_config_path)
    assert current.prediction_max_stake_usd == 12 and not current.prediction_live_enabled


def test_concurrent_live_and_auto_have_only_one_winner(srv, monkeypatch):
    barrier = Barrier(2, timeout=10)

    def overlap(*args, **kwargs):
        barrier.wait()
        return config.update_runtime_config_atomic(*args, **kwargs)

    monkeypatch.setattr(auto, "update_runtime_config_atomic", overlap)
    monkeypatch.setattr(live, "update_runtime_config_atomic", overlap)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(_post, srv, "auto-toggle", {"enabled": True})
        b = pool.submit(_post, srv, "live-mode", _arm())
        assert sorted([a.result()[0], b.result()[0]]) == [200, 409]
    current = config.load_runtime_config(srv.runtime_config_path)
    assert current.prediction_auto_enabled != current.prediction_live_enabled
