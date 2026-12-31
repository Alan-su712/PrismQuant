"""设置页面的策略条件写入。所有文件均为临时合成样例。"""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace

import pytest

from quant_system import runtime_config as config
from quant_system import settings_service
from quant_system.dashboard.routes_trading_settings import handle_trading_post


@pytest.fixture
def srv(tmp_path, monkeypatch):
    def snapshot(*, config_path, secrets_path):
        return {"config": config.load_runtime_config(config_path).to_dict()}

    def forbidden(*args, **kwargs):
        pytest.fail("策略切换不能操作凭据")

    monkeypatch.setattr(settings_service, "build_settings_snapshot", snapshot)
    for name in ("set_secret", "delete_secret", "get_secret_masked"):
        monkeypatch.setattr(settings_service, name, forbidden)
    return SimpleNamespace(
        runtime_config_path=tmp_path / "settings.json",
        kill_switch_path=tmp_path / "stop",
        secrets_path=tmp_path / "unused",
        security_vault=SimpleNamespace(status=lambda: {}),
    )


def _request(target="pure_math_cta"):
    old = config.UserRuntimeConfig()
    return {
        "expected": {key: getattr(old, key) for key in ("venue", "execution_mode", "strategy_mode")},
        "config": {"strategy_mode": target},
    }


def _post(srv, payload):
    replies = []
    handler = SimpleNamespace(_send_json=lambda data, code: replies.append((code, data)))
    assert handle_trading_post(handler, srv, "/api/settings", payload)
    (result,) = replies
    return result


@pytest.mark.parametrize("payload", [_request(), _request()["config"], {"config": _request()["config"]}])
def test_first_strategy_write_and_legacy_payloads(srv, payload):
    assert not srv.runtime_config_path.exists()
    code, result = _post(srv, payload)
    assert code == 200 and result["ok"]
    assert result["settings"]["config"]["strategy_mode"] == "pure_math_cta"
    assert config.load_runtime_config(srv.runtime_config_path).strategy_mode == "pure_math_cta"


@pytest.mark.parametrize("change", [
    {"venue": "ibkr"}, {"execution_mode": "live"}, {"strategy_mode": "pure_math_cta"},
    {"execution_mode": "invalid"}, {"execution_mode": None}, {"live_auto_trade_enabled": True},
    {"prediction_live_enabled": True},
])
def test_changed_or_unsafe_current_state_is_not_overwritten(srv, change):
    current = config.UserRuntimeConfig().to_dict()
    current.update(change)
    before = json.dumps(current).encode()
    srv.runtime_config_path.write_bytes(before)
    code, result = _post(srv, _request())
    assert (code, result["code"]) == (409, "SETTINGS_CONFLICT")
    assert srv.runtime_config_path.read_bytes() == before


@pytest.mark.parametrize("data", [
    b"", b"{", b"[]", b"{}", b"\xff", b'{"venue":"schwab","strategy_mode":"core_index"}',
    b'{"execution_mode":"live","execution_mode":"paper","venue":"schwab","strategy_mode":"core_index"}',
    b'{"execution_mode":"paper","venue":"schwab","strategy_mode":"core_index","llm_temperature":NaN}',
])
def test_corrupt_or_incomplete_config_cannot_match_defaults(srv, data):
    srv.runtime_config_path.write_bytes(data)
    code, result = _post(srv, _request())
    assert (code, result["code"]) == (409, "SETTINGS_CONFLICT")
    assert srv.runtime_config_path.read_bytes() == data
    assert not srv.runtime_config_path.with_suffix(".json.corrupt").exists()


@pytest.mark.parametrize("change", [
    {"expected": None}, {"expected": {}}, {"expected": []},
    {"expected": {**_request()["expected"], "execution_mode": "live"}},
    {"expected": {**_request()["expected"], "extra": True}},
    {"expected": {**_request()["expected"], "strategy_mode": False}},
    {"config": {"strategy_mode": True}}, {"config": {"strategy_mode": ""}},
    {"config": {"strategy_mode": "x" * 65}},
    {"config": {"strategy_mode": "pure_math_cta", "venue": "ibkr"}},
    {"config": {"strategy_mode": "pure_math_cta", "execution_mode": "live"}},
    {"reset_overrides": True}, {"secrets": {}}, {"clear_secrets": []},
])
def test_bad_preconditions_cannot_fall_back_to_regular_write(srv, change):
    code, result = _post(srv, {**_request(), **change})
    assert (code, result["code"]) == (400, "INVALID_SETTINGS")
    assert not srv.runtime_config_path.exists()


def test_misplaced_expected_cannot_trigger_an_unconditional_update(srv):
    code, result = _post(srv, {"config": {**_request()["config"], "expected": _request()["expected"]}})
    assert (code, result["code"]) == (400, "INVALID_SETTINGS")
    assert not srv.runtime_config_path.exists()


@pytest.mark.parametrize("case", ["stop", "freeze", "other"])
def test_guard_changes_while_waiting_for_file_lock(srv, monkeypatch, case):
    original = config.update_runtime_config_atomic

    def interleave(mutator, path, **kwargs):
        if case == "stop":
            srv.kill_switch_path.touch()
        elif case == "freeze":
            baseline = {"gate_90d_target_utc": "2099-01-01T00:00:00Z", "tradfi_strategy_locked": "core_index"}
            path.with_name("paper_freeze_baseline.json").write_text(json.dumps(baseline), encoding="utf-8")
        else:
            original(lambda old: {"language": "zh-CN"}, path)
        return original(mutator, path, **kwargs)

    monkeypatch.setattr(config, "update_runtime_config_atomic", interleave)
    code, result = _post(srv, _request())
    if case == "other":
        assert code == 200
        assert result["settings"]["config"]["language"] == "zh-CN"
        assert result["settings"]["config"]["strategy_mode"] == "pure_math_cta"
    else:
        assert code == 403
        assert result["code"] == ("KILL_SWITCH_ACTIVE" if case == "stop" else "LEFT_TRACK_FROZEN")
        assert not srv.runtime_config_path.exists()


def test_two_clients_only_one_can_replace_the_same_strategy(srv, monkeypatch):
    config.save_runtime_config(config.UserRuntimeConfig(), srv.runtime_config_path)
    original = config.update_runtime_config_atomic
    barrier = Barrier(2, timeout=10)

    def overlap(*args, **kwargs):
        barrier.wait()
        return original(*args, **kwargs)

    monkeypatch.setattr(config, "update_runtime_config_atomic", overlap)
    targets = ["pure_math_cta", "broad_quant_50"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda target: _post(srv, _request(target)), targets))
    assert sorted(code for code, _ in results) == [200, 409]
    for target, (code, result) in zip(targets, results):
        if code == 409:
            assert result["code"] == "SETTINGS_CONFLICT"
        else:
            assert config.load_runtime_config(srv.runtime_config_path).strategy_mode == target


@pytest.mark.parametrize("flat", [True, False])
@pytest.mark.parametrize("blocked", ["live", "kill"])
def test_legacy_strategy_write_cannot_bypass_guards(srv, flat, blocked):
    current = config.UserRuntimeConfig(execution_mode="live" if blocked == "live" else "paper")
    config.save_runtime_config(current, srv.runtime_config_path)
    if blocked == "kill":
        srv.kill_switch_path.touch()
    before = srv.runtime_config_path.read_bytes()
    patch = {**_request()["config"], "language": "zh-CN"}
    code, _ = _post(srv, patch if flat else {"config": patch})
    assert code == (403 if blocked == "kill" else 409)
    assert srv.runtime_config_path.read_bytes() == before
    # 老版设置抽屉整包回传未变的策略时，仍允许编辑普通设置。
    patch["strategy_mode"] = current.strategy_mode
    assert _post(srv, {"config": patch})[0] == 200
    assert config.load_runtime_config(srv.runtime_config_path).language == "zh-CN"


@pytest.mark.parametrize("case", ["corrupt", "old_alias", "too_early", "bad_clock", "expired"])
def test_existing_strategy_freeze_requires_proven_expiry(srv, case):
    now = datetime.now(timezone.utc)
    data = {"tradfi_strategy_locked": "core_index", "gate_target_utc": (now + timedelta(days=1)).isoformat()}
    if case in {"too_early", "expired"}:
        data["frozen_utc"] = (now - timedelta(days=100 if case == "expired" else 2)).isoformat()
        data["gate_90d_target_utc"] = (now - timedelta(days=1)).isoformat()
        del data["gate_target_utc"]
    elif case == "bad_clock":
        data["gate_90d_target_utc"] = "2020-01-01T00:00:00+00:70"
        del data["gate_target_utc"]
    path = srv.runtime_config_path.with_name("paper_freeze_baseline.json")
    path.write_text("{" if case == "corrupt" else json.dumps(data), encoding="utf-8")
    assert _post(srv, _request())[0] == (200 if case == "expired" else 403)
    assert srv.runtime_config_path.exists() is (case == "expired")
    assert _post(srv, {"config": {"language": "zh-CN"}})[0] == 200


@pytest.mark.parametrize("case", ["overflow", "wrong_track", "crypto", "unregistered", "alias"])
def test_conditional_strategy_cannot_be_reinterpreted(srv, case):
    initial = config.UserRuntimeConfig().to_dict()
    request = _request()
    if case == "overflow":
        initial["llm_temperature"] = "overflow"
    elif case == "wrong_track":
        initial["market_track"] = "crypto_spot"
    elif case == "crypto":
        initial.update(venue="binance", market_track="crypto_spot")
        request["expected"]["venue"] = "binance"
    else:
        request["config"]["strategy_mode"] = "prismflow_ast_rmt" if case == "alias" else "unregistered"
    before = json.dumps(initial).replace('"overflow"', "1e999").encode()
    srv.runtime_config_path.write_bytes(before)
    assert _post(srv, request)[0] == 409
    assert srv.runtime_config_path.read_bytes() == before


@pytest.mark.parametrize("fields", [
    '"gate_90d_target_utc":"2099-01-01T00:00:00Z"',
    '"gate_90d_target_utc":"2099-01-01T00:00:00Z","tradfi_strategy_locked":""',
    '"gate_90d_target_utc":"2099-01-01T00:00:00Z","gate_90d_target_utc":"2020-01-01T00:00:00Z"',
    '"gate_90d_target_utc":"2020-01-01T00:00:00Z","gate_target_utc":""',
    '"gate_90d_target_utc":"2020-01-01T00:00:00Z","frozen_utc":false',
])
def test_ambiguous_freeze_rejects_strategy_change_only(srv, fields):
    path = srv.runtime_config_path.with_name("paper_freeze_baseline.json")
    path.write_text("{" + fields + "}", encoding="utf-8")
    assert _post(srv, _request())[0] == 403
    assert _post(srv, _request()["config"])[0] == 403
    assert not srv.runtime_config_path.exists()
    assert _post(srv, {"config": {"language": "zh-CN", "strategy_mode": "core_index"}})[0] == 200


def test_legacy_only_accepts_registered_strategy_or_known_migration(srv):
    assert _post(srv, {"strategy_mode": "no_such_strategy"})[0] == 409
    assert not srv.runtime_config_path.exists()
    code, result = _post(srv, {"strategy_mode": "prismflow_ast_rmt"})
    assert code == 200 and result["settings"]["config"]["strategy_mode"] == "pure_math_cta"


def _venue(target="binance", current="schwab"):
    return {"config": {"venue": target}, "expected": {"venue": current, "execution_mode": "paper"}}


def test_conditional_venue_affects_only_requested_market_and_preserves_settings(srv):
    cfg = config.UserRuntimeConfig(language="zh-CN")
    config.save_runtime_config(cfg, srv.runtime_config_path)
    for current, target, track, partition in (
        ("schwab", "binance", "crypto_spot", "crypto_omni"),
        ("binance", "ibkr", "us_equity", "us_equity"),
    ):
        code, data = _post(srv, _venue(target, current))
        assert code == 200
        result = data["settings"]["config"]
        assert (result["venue"], result["market_track"], result["workspace_partition"]) == (target, track, partition)
        assert result["execution_mode"] == "paper" and result["language"] == "zh-CN"
        assert result["strategy_mode"] == cfg.strategy_mode


@pytest.mark.parametrize("change", [
    {"venue": "ibkr"}, {"execution_mode": "live"}, {"live_auto_trade_enabled": True},
    {"prediction_live_enabled": True}, {"execution_mode": None}, {"market_track": "crypto_spot"},
])
def test_venue_rechecks_under_lock(srv, monkeypatch, change):
    before = json.dumps({**config.UserRuntimeConfig().to_dict(), **change}).encode()
    original = config.update_runtime_config_atomic

    def interleave(mutator, path, **kwargs):
        path.write_bytes(before)
        return original(mutator, path, **kwargs)

    monkeypatch.setattr(config, "update_runtime_config_atomic", interleave)
    code, result = _post(srv, _venue())
    assert (code, result["code"]) == (409, "SETTINGS_CONFLICT")
    assert srv.runtime_config_path.read_bytes() == before


def test_venue_obeys_stop_and_stale_window(srv):
    srv.kill_switch_path.touch()
    assert _post(srv, _venue())[0] == 403
    assert not srv.runtime_config_path.exists()
    srv.kill_switch_path.unlink()
    assert _post(srv, _venue())[0] == 200
    assert _post(srv, _venue("ibkr"))[0] == 409
    assert config.load_runtime_config(srv.runtime_config_path).venue == "binance"


@pytest.mark.parametrize("change", [
    {"expected": _request()["expected"]}, {"expected": {"venue": "schwab"}},
    {"config": {"venue": "ibkr", "execution_mode": "live"}},
    {"config": {"venue": " ibkr"}}, {"config": {"venue": "unknown"}},
    {"config": {"venue": False}}, {"config": {"venue": []}},
    {"config": {"venue": "IBKR"}}, {"clear_secrets": []}, {"reset_param_group": "all"},
])
def test_venue_expected_is_narrow(srv, change):
    assert _post(srv, {**_venue(), **change})[0] == 400
    assert not srv.runtime_config_path.exists()


@pytest.mark.parametrize("patch", [
    {"venue": "okx"}, {"venue": "okx", "venue_base_url": ""},
    {"config": {"venue": "okx"}}, {"venue": "okx", "config": {"venue_base_url": ""}},
])
def test_channel_probe_cannot_inherit_another_custom_endpoint(srv, patch):
    config.save_runtime_config(config.UserRuntimeConfig(
        venue="binance", venue_base_url="https://api.binance.com",
    ), srv.runtime_config_path)
    calls, replies = [], []
    srv.venue_tester = lambda venue, cfg, **kw: calls.append((venue, cfg.venue_base_url)) or {"ok": True}
    handler = SimpleNamespace(_send_json=lambda data, status: replies.append(status))
    assert handle_trading_post(handler, srv, "/api/test-venue", patch)
    assert replies == [200] and calls == [("okx", "")]


@pytest.mark.parametrize("payload", [
    {"venue": "bybit", "config": {"venue": "binance"}}, {"venue": ""}, {"venue": "invalid"},
    {"venue": "binance", "config": {"venue_base_url": ""}, "venue_base_url": "https://example.invalid"},
])
def test_ambiguous_channel_probe_fails_before_transport(srv, payload):
    replies = []
    srv.venue_tester = lambda *a, **kw: pytest.fail("目标不明时不能启动连接测试")
    handler = SimpleNamespace(_send_json=lambda data, status: replies.append(status))
    assert handle_trading_post(handler, srv, "/api/test-venue", payload)
    assert replies == [400]
