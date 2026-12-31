"""条件保存只使用临时配置和内存凭据替身。"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system import runtime_config as config
from quant_system import secrets_store as store
from quant_system import settings_service as service
from quant_system.broker import schwab_oauth
from quant_system.dashboard.routes_trading_settings import handle_trading_post
from quant_system.security.sovereign_vault import SovereignVault, VaultSealedError
from quant_system.strategy import dynamic_universe

_REAL_SNAPSHOT = service.build_settings_snapshot


@pytest.fixture
def srv(tmp_path, monkeypatch):
    cfg = tmp_path / "settings.json"
    values, writes = {}, []
    vault = object.__new__(SovereignVault)
    vault.vault_path = tmp_path / "vault"
    vault._lock = threading.RLock()
    server = SimpleNamespace(
        runtime_config_path=cfg, secrets_path=tmp_path / "unused", kill_switch_path=tmp_path / "stop",
        security_vault=SimpleNamespace(status=lambda: {}), vault=vault, values=values, writes=writes, fail=False,
    )

    def snapshot(*, config_path, secrets_path):
        assert config_path == cfg and secrets_path == server.secrets_path
        return {
            "config": config.load_runtime_config(config_path).to_dict(),
            "github_update_credentials": {"token": {"configured": "github_update_token" in values}},
        }

    def forbidden(*args, **kwargs):
        pytest.fail("不得调用单项写入或访问实际凭据")

    def save(new_values, target):
        assert target == server.secrets_path
        writes.append("legacy")
        if server.fail:
            raise store.SecretStoreError("模拟存储故障")
        values.clear()
        values.update(new_values)

    def vault_save(payload):
        writes.append("vault")
        if server.fail:
            raise OSError("模拟存储故障")
        values.clear()
        values.update(payload["mock"])

    monkeypatch.setattr(service, "build_settings_snapshot", snapshot)
    for name in ("set_secret", "delete_secret", "get_secret_masked"):
        monkeypatch.setattr(service, name, forbidden)
    monkeypatch.setattr(store, "get_vault_for_secrets_path", lambda *a, **kw: vault)
    monkeypatch.setattr(store, "_read_all_unlocked", lambda target: {} if vault.is_enrolled() else values.copy())
    monkeypatch.setattr(store, "_write_all_unlocked", save)
    monkeypatch.setattr(vault, "_check_unsealed", lambda **kw: object())
    monkeypatch.setattr(vault, "_read_vault_unlocked", lambda: {"emergency_locked": False})
    monkeypatch.setattr(vault, "_decrypt_secrets_map", lambda payload, dek: values.copy())
    monkeypatch.setattr(vault, "_encrypt_secrets_map", lambda payload, new, dek: payload.update(mock=new))
    monkeypatch.setattr(vault, "_write_vault_unlocked", vault_save)
    return server


def _post(srv, payload):
    answers = []
    handler = SimpleNamespace(_send_json=lambda data, code: answers.append((code, data)))
    assert handle_trading_post(handler, srv, "/api/settings", payload)
    (result,) = answers
    return result


def _request(srv, **payload):
    path = srv.runtime_config_path
    cfg = config.load_runtime_config(path)
    return {"expected_settings": {k: getattr(cfg, k) for k in ("venue", "execution_mode", "updated_at")},
            **(payload or {"config": {"language": "zh-CN"}})}


def _existing(srv, **changes):
    cfg = config.UserRuntimeConfig(**changes)
    config.save_runtime_config(cfg, srv.runtime_config_path)
    return json.loads(srv.runtime_config_path.read_bytes())


def test_initial_write_then_stale_replay(srv):
    req = _request(srv)
    assert req["expected_settings"]["updated_at"] == ""
    code, data = _post(srv, req)
    assert code == 200 and data["settings"]["config"]["language"] == "zh-CN"
    first = srv.runtime_config_path.read_bytes()
    assert _post(srv, req)[0] == 409
    assert srv.runtime_config_path.read_bytes() == first
    req = _request(srv, config={"dry_run_orders": False, "futures_live_capital_cap_usd": 54.25})
    assert _post(srv, req)[0] == 200
    assert _post(srv, req)[0] == 409


@pytest.mark.parametrize("change", [
    {"venue": "ibkr"}, {"market_track": "crypto_spot"}, {"execution_mode": "live"},
    {"live_auto_trade_enabled": True}, {"live_auto_trade_enabled": 0}, {"prediction_live_enabled": True},
    {"prediction_live_enabled": "false"}, {"prediction_auto_enabled": 1}, {"dry_run_orders": 1},
    {"updated_at": ""}, {"updated_at": "bad"}, {"updated_at": "2025-01-02T00:00:00+00:65"},
    {"updated_at": "2099-01-01T00:00:00+00:00"}, {"updated_at": "2025-01-02T00:00:00"},
    {"updated_at": "2020-12-01T00:00:00+00:00"},
])
def test_changed_source_kept_intact(srv, change):
    raw = _existing(srv)
    req = _request(srv)
    raw.update(change)
    before = json.dumps(raw).encode()
    srv.runtime_config_path.write_bytes(before)
    assert _post(srv, req)[0] == 409
    assert srv.runtime_config_path.read_bytes() == before and not srv.writes


@pytest.mark.parametrize("field", [
    "venue", "execution_mode", "updated_at", "live_auto_trade_enabled", "prediction_live_enabled",
    "prediction_auto_enabled", "market_track", "dry_run_orders", "strategy_mode", "crypto_strategy_mode",
    "crypto_exec_mode", "crypto_trade_scope", "live_unlock_all_strategies", "futures_live_capital_cap_usd",
    "live_tradfi_capital_cap_usd", "futures_leverage", "futures_margin_mode",
])
def test_missing_source_field(srv, field):
    raw = _existing(srv)
    req = _request(srv)
    del raw[field]
    before = json.dumps(raw).encode()
    srv.runtime_config_path.write_bytes(before)
    assert _post(srv, req)[0] == 409
    assert srv.runtime_config_path.read_bytes() == before


@pytest.mark.parametrize("bad", [
    b"", b"{", b"\xff", b"[]", b"{}", b'{"venue":"binance","venue":"schwab"}',
    b'{"gain":NaN}', b'{"gain":1e999}',
])
def test_broken_file_never_becomes_fresh_install(srv, bad):
    req = _request(srv)
    srv.runtime_config_path.write_bytes(bad)
    assert _post(srv, req)[0] == 409
    assert srv.runtime_config_path.read_bytes() == bad and not srv.writes
    assert not list(srv.runtime_config_path.parent.glob("*.corrupt*"))


@pytest.mark.parametrize("change", [
    {"venue": 1}, {"venue": " unknown "}, {"venue": "futu"}, {"execution_mode": "Paper"},
    {"execution_mode": False}, {"updated_at": 0}, {"updated_at": None}, {"updated_at": " "},
    {"updated_at": "2023-05-01T11:11:11"}, {"other": "field"},
])
def test_expected_is_strict(srv, change):
    req = _request(srv)
    req["expected_settings"].update(change)
    assert _post(srv, req)[0] == 400
    assert not srv.runtime_config_path.exists()


@pytest.mark.parametrize("bad", [
    {"expected_settings": None}, {"expected_settings": {}}, {"expected": {}},
    {"config": None}, {"config": {}}, {"config": {"expected_settings": {}}},
    {"config": {"venue": "ibkr"}}, {"config": {"market_track": "us_equity"}},
    {"config": {"strategy_mode": "pure_math_cta"}}, {"config": {"other": 1}},
    {"config": {"execution_mode": "live"}}, {"config": {"live_auto_trade_enabled": True}},
    {"config": {"live_unlock_all_strategies": True}}, {"config": {"prediction_live_enabled": True}},
    {"config": {"prediction_auto_enabled": True}}, {"config": {"dry_run_orders": "false"}},
    {"config": {"dry_run_orders": 1}}, {"config": {"dry_run_orders": None}},
    {"config": {"futures_live_capital_cap_usd": True}}, {"config": {"futures_live_capital_cap_usd": float("nan")}},
    {"config": {"venue_base_url": "https://api.binance.com"}}, {"config": {"language": " zh-CN"}},
    {"reset_overrides": True}, {"replace_overrides": 1}, {"venue": "schwab"},
    {"secrets": {"github_update_token": "TEST_ONLY"}}, {"clear_secrets": ["github_update_token"]},
])
def test_reject_mixed_or_ambiguous_patch(srv, bad):
    req = _request(srv)
    req.update(bad)
    assert _post(srv, req)[0] == 400
    assert not srv.runtime_config_path.exists() and not srv.writes


@pytest.mark.parametrize("body", [
    {"config": {"expected_settings": {}, "language": "zh-CN"}},
    {"secrets": None, "expected_settings": None}, {"config": {"live_auto_trade_enabled": True}},
    {"config": {"prediction_auto_enabled": True}}, {"config": {"prediction_live_enabled": True}},
    {"config": {"live_unlock_all_strategies": True}}, {"config": {"execution_mode": "live"}},
])
def test_no_implicit_fallback_to_legacy(srv, body):
    assert _post(srv, body)[0] in (400, 409)
    assert not srv.runtime_config_path.exists() and not srv.writes


@pytest.mark.parametrize("key,value", [("dry_run_orders", False), ("us_custom_universe", ["SPY"]),
                                      ("crypto_exec_mode", "future"), ("reset_overrides", True)])
def test_legacy_cannot_change_trading_when_live(srv, key, value):
    _existing(srv, execution_mode="live", live_auto_trade_enabled=True, dry_run_orders=True)
    before = srv.runtime_config_path.read_bytes()
    body = {key: value} if key == "reset_overrides" else {"config": {key: value}}
    assert _post(srv, body)[0] in (400, 409)
    assert srv.runtime_config_path.read_bytes() == before


def test_preserve_prediction_paper_and_legacy_interface(srv):
    _existing(srv, prediction_auto_enabled=True)
    assert _post(srv, {})[0] == 200
    assert _post(srv, {"config": {"prediction_auto_enabled": True, "theme_pref": "dark"}})[0] == 200
    req = _request(srv)
    assert _post(srv, req)[0] == 200
    assert config.load_runtime_config(srv.runtime_config_path).prediction_auto_enabled is True
    assert _post(srv, {"config": {"prediction_auto_enabled": False}})[0] != 200


@pytest.mark.parametrize("field", [
    "https://api.bybit.com", "https://user@api.binance.com", "https://api.binance.com@invalid.example",
    "https:api.binance.com", "http://api.binance.com", "https://api.binance.com:99999",
])
def test_gateway_belongs_to_current_venue(srv, field):
    _existing(srv, venue="binance")
    req = _request(srv, config={"venue_base_url": field})
    before = srv.runtime_config_path.read_bytes()
    assert _post(srv, req)[0] in (400, 409)
    assert srv.runtime_config_path.read_bytes() == before


def test_same_channel_gateway_and_replace_overrides(srv):
    _existing(srv, venue="binance")
    req = _request(srv, config={"venue_base_url": "https://api.binance.com"})
    assert _post(srv, req)[0] == 200
    req = _request(srv, config={"risk_overrides": {"max_positions": 6}}, replace_overrides=True)
    code, data = _post(srv, req)
    assert code == 200 and data["settings"]["config"]["risk_overrides"] == {"max_positions": 6}


@pytest.mark.parametrize("legacy", [True, False])
def test_broker_gateway_does_not_accept_another_venues_address(srv, legacy):
    _existing(srv, venue="ibkr")
    body = {"config": {"ibkr_gateway_url": "https://api.binance.com"}}
    assert _post(srv, body if legacy else _request(srv, **body))[0] == 400
    body["config"]["ibkr_gateway_url"] = "https://127.0.0.1:5001/v1/api"
    assert _post(srv, body if legacy else _request(srv, **body))[0] == 200


@pytest.mark.parametrize("what", ["config", "secrets"])
def test_competing_writers_only_once(srv, what):
    _existing(srv)
    req = _request(srv, **{what: {"github_update_token": "TEST_ONLY"} if what == "secrets" else {"theme_pref": "dark"}})
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: _post(srv, req)[0], range(2)))
    assert sorted(results) == [200, 409]
    assert len(srv.writes) == (what == "secrets")


@pytest.mark.parametrize("case", ["config", "secrets"])
@pytest.mark.parametrize("stop", ["kill", "other", "io"])
def test_conflict_before_atomic_replace(srv, monkeypatch, case, stop):
    _existing(srv)
    req = _request(srv, **{case: {"github_update_token": "TEST_ONLY"} if case == "secrets" else {"theme_pref": "dark"}})
    before = srv.runtime_config_path.read_bytes()
    atomic = config.atomic_write_json

    def delay(path, data, **kwargs):
        if stop == "kill":
            srv.kill_switch_path.touch()
        if stop == "other":
            raw = json.loads(before)
            raw["execution_mode"] = "live"
            path.write_text(json.dumps(raw))
        if stop == "io":
            raise OSError("模拟写入故障")
        return atomic(path, data, **kwargs)

    monkeypatch.setattr(config, "atomic_write_json", delay)
    code, _ = _post(srv, req)
    assert code >= 400 and not srv.writes
    if stop == "other":
        assert json.loads(srv.runtime_config_path.read_bytes())["execution_mode"] == "live"
    else:
        assert srv.runtime_config_path.read_bytes() == before


@pytest.mark.parametrize("bad", [
    {"secrets": {}}, {"secrets": []}, {"secrets": {"unknown": "TEST_ONLY"}},
    {"secrets": {"github_update_token": " "}}, {"secrets": {"github_update_token": 1}},
    {"clear_secrets": []}, {"clear_secrets": ["invalid"]},
    {"secrets": {"github_update_token": "TEST_ONLY"}, "clear_secrets": ["github_update_token"]},
    {"clear_secrets": ["github_update_token", "github_update_token"]},
    {"clear_secrets": ["github_update_token", "binance_api_key"]},
])
def test_invalid_credential_group(srv, bad):
    assert _post(srv, _request(srv, **bad))[0] == 400
    assert not srv.runtime_config_path.exists() and not srv.writes


def test_credential_receipt_and_clear(srv):
    saved = _existing(srv)
    first = _request(srv, secrets={"github_update_token": "TEST_ONLY"})
    code, data = _post(srv, first)
    assert code == 200 and data["settings"]["github_update_credentials"]["token"]["configured"] is True
    assert "TEST_ONLY" not in json.dumps(data)
    raw = json.loads(srv.runtime_config_path.read_bytes())
    assert raw.pop("updated_at") != saved.pop("updated_at")
    assert raw == saved
    assert _post(srv, first)[0] == 409 and srv.writes == ["legacy"]
    code, data = _post(srv, _request(srv, clear_secrets=["github_update_token"]))
    assert code == 200 and data["settings"]["github_update_credentials"]["token"]["configured"] is False


@pytest.mark.parametrize("enrolled", [True, False])
@pytest.mark.parametrize("failure", [True, False])
def test_atomic_group_save_or_clear(srv, enrolled, failure):
    _existing(srv, venue="binance")
    if enrolled:
        srv.vault.vault_path.touch()
    srv.fail = failure
    srv.values.update(binance_api_key="OLD_TEST_ONLY", binance_api_secret="OLD_TEST_ONLY")
    req = _request(srv, secrets={"binance_api_key": "TEST_ONLY", "binance_api_secret": "TEST_ONLY"})
    code, data = _post(srv, req)
    assert "TEST_ONLY" not in json.dumps(data)
    assert srv.writes == (["vault"] if enrolled else ["legacy"])
    assert (code == 200) is not failure
    assert len(srv.values) == 2 and set(srv.values.values()) == ({"OLD_TEST_ONLY"} if failure else {"TEST_ONLY"})
    assert _post(srv, req)[0] == 409
    if not failure:
        code, _ = _post(srv, _request(srv, clear_secrets=list(srv.values)))
        assert code == 200 and not srv.values and len(srv.writes) == 2


@pytest.mark.parametrize("case", ["sealed", "mixed", "duplicate"])
def test_cross_store_or_sealed_refuses_without_writing(srv, monkeypatch, case):
    _existing(srv)
    srv.vault.vault_path.touch()
    updates = {"polymarket_private_key": "TEST_ONLY"}
    if case == "sealed":
        def sealed(**kwargs):
            raise VaultSealedError("未解封")
        monkeypatch.setattr(srv.vault, "_check_unsealed", sealed)
    if case == "mixed":
        updates["polymarket_funder_address"] = "TEST_ONLY"
    if case == "duplicate":
        monkeypatch.setattr(store, "_read_all_unlocked", lambda path: {"polymarket_private_key": "OLD_TEST_ONLY"})
    code, _ = _post(srv, _request(srv, secrets=updates))
    assert code in (400, 403, 409)
    assert not srv.writes and not srv.values


def test_explicit_timezone_round_trip(srv):
    raw = _existing(srv)
    stamp = (datetime.now(timezone(timedelta(hours=8))) - timedelta(hours=1)).isoformat()
    raw["updated_at"] = stamp
    srv.runtime_config_path.write_text(json.dumps(raw))
    req = _request(srv)
    req["expected_settings"]["updated_at"] = datetime.fromisoformat(stamp).astimezone(timezone.utc).isoformat()
    assert _post(srv, req)[0] == 409
    assert _post(srv, _request(srv))[0] == 200


@pytest.mark.parametrize("change", ["empty", "duplicate", "bad_mode", "bad_authority"])
def test_legacy_trading_edit_cannot_rebuild_or_normalize_invalid_state(srv, change):
    raw = _existing(srv, dry_run_orders=True)
    if change == "bad_mode":
        raw["execution_mode"] = "invalid"
    if change == "bad_authority":
        raw["live_auto_trade_enabled"] = "no"
    before = json.dumps(raw)
    if change == "duplicate":
        before = '{"execution_mode":"live",' + before[1:]
    if change == "empty":
        before = ""
    srv.runtime_config_path.write_text(before)
    assert _post(srv, {"config": {"dry_run_orders": False}})[0] == 409
    assert srv.runtime_config_path.read_text() == before


def test_legacy_credential_must_not_run_before_lock_recheck(srv, monkeypatch):
    _existing(srv)
    original = service._validate_endpoint_exfiltration_guard

    def stale(*args, **kwargs):
        original(*args, **kwargs)
        raw = json.loads(srv.runtime_config_path.read_bytes())
        raw.update(execution_mode="live", live_auto_trade_enabled=True)
        srv.runtime_config_path.write_text(json.dumps(raw))

    monkeypatch.setattr(service, "_validate_endpoint_exfiltration_guard", stale)
    monkeypatch.setattr(service, "set_secret", lambda *a, **kw: srv.writes.append("old"))
    code, _ = _post(srv, {"secrets": {"github_update_token": "TEST_ONLY"}})
    assert code == 409 and not srv.writes


def test_credentials_cannot_follow_another_venues_gateway(srv):
    _existing(srv, venue="binance", venue_base_url="https://api.bybit.com")
    before = srv.runtime_config_path.read_bytes()
    code, _ = _post(srv, _request(srv, secrets={"binance_api_key": "TEST_ONLY"}))
    assert code in (400, 409) and not srv.writes and srv.runtime_config_path.read_bytes() == before


def test_pre_existing_legacy_gateway_does_not_unlock_other_channels(srv):
    _existing(srv, venue="binance", venue_base_url="https://api.bybit.com")
    answer = _post(srv, {"config": {"venue_base_url": "https://api.bybit.com"}})
    assert answer[0] in (400, 409)


def test_legacy_unchanged_display_and_safe_switch_still_work(srv):
    _existing(srv, venue="binance", execution_mode="live", live_auto_trade_enabled=True)
    assert _post(srv, {"config": {"theme_pref": "dark"}})[0] == 200
    assert _post(srv, {"config": {"futures_live_capital_cap_usd": 5000}})[0] == 400
    assert _post(srv, {"config": {"venue": "bybit"}})[0] == 200
    saved = config.load_runtime_config(srv.runtime_config_path)
    assert saved.venue == "bybit" and saved.execution_mode == "paper" and not saved.live_auto_trade_enabled


@pytest.mark.parametrize("field", [
    "updated_at", "dry_run_orders", "live_unlock_all_strategies", "crypto_strategy_mode",
    "live_tradfi_capital_cap_usd", "futures_live_capital_cap_usd", "crypto_exec_mode",
])
def test_display_edit_cannot_reconstitute_missing_authority(srv, field):
    raw = _existing(srv, execution_mode="live", live_auto_trade_enabled=True)
    del raw[field]
    before = json.dumps(raw).encode()
    srv.runtime_config_path.write_bytes(before)
    assert _post(srv, {"config": {"theme_pref": "dark"}})[0] == 409
    assert srv.runtime_config_path.read_bytes() == before


@pytest.mark.parametrize("field", ["moomoo_unlock_pwd", "moomoo_account_id"])
@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("enrolled", [True, False])
def test_venue_without_vault_migration(srv, monkeypatch, field, legacy, enrolled):
    _existing(srv, venue="moomoo")
    if enrolled:
        srv.vault.vault_path.touch()
    srv.secrets_path.touch()
    monkeypatch.setattr(service, "set_secret", store.set_secret)
    monkeypatch.setattr(service, "delete_secret", store.delete_secret)
    monkeypatch.setattr(store, "_read_all_unlocked", lambda path: srv.values.copy())
    srv.values[field] = "OLD_TEST_ONLY"
    before = srv.runtime_config_path.read_bytes()
    body = {"secrets": {field: "TEST_ONLY"}}
    code, _ = _post(srv, body if legacy else _request(srv, **body))
    if enrolled:
        assert code in (400, 403) and not srv.writes
        assert srv.runtime_config_path.read_bytes() == before
        assert srv.values[field] == "OLD_TEST_ONLY"
    else:
        assert code == 200 and srv.writes == ["legacy"]
        assert srv.values[field] == "TEST_ONLY"
    clear = {"clear_secrets": [field]}
    assert _post(srv, clear if legacy else _request(srv, **clear))[0] == 200
    assert not srv.values


def test_legacy_other_changes_do_not_precede_refused_venue(srv, monkeypatch):
    _existing(srv)
    srv.vault.vault_path.touch()
    monkeypatch.setattr(service, "set_secret", store.set_secret)
    body = {"secrets": {"github_update_token": "TEST_ONLY", "moomoo_unlock_pwd": "TEST_ONLY"}}
    code, _ = _post(srv, body)
    assert code in (400, 403) and not srv.writes and not srv.values


@pytest.mark.parametrize("field", ["moomoo_unlock_pwd", "moomoo_account_id", "github_update_token", "binance_api_key"])
@pytest.mark.parametrize("mode", ["conditional", "legacy_paper", "legacy_live"])
def test_explicit_clear_remains_available_after_enrollment(srv, monkeypatch, field, mode):
    live = mode == "legacy_live"
    _existing(srv, execution_mode="live" if live else "paper", live_auto_trade_enabled=live)
    srv.vault.vault_path.touch()
    srv.secrets_path.touch()
    srv.values.update({field: "OLD_TEST_ONLY", "unrelated": "PRESERVE_TEST_ONLY"})
    monkeypatch.setattr(service, "delete_secret", store.delete_secret)
    if field not in store.LIVE_TRADING_SECRET_KEYS:
        monkeypatch.setattr(store, "_read_all_unlocked", lambda path: srv.values.copy())
    body = {"clear_secrets": [field]}
    code, _ = _post(srv, _request(srv, **body) if mode == "conditional" else body)
    assert code == 200 and srv.values == {"unrelated": "PRESERVE_TEST_ONLY"}
    assert len(srv.writes) == 1
    saved = config.load_runtime_config(srv.runtime_config_path)
    active = live and field == "github_update_token"
    assert saved.execution_mode == ("live" if active else "paper") and saved.live_auto_trade_enabled is active


@pytest.mark.parametrize("changes", [
    {"config": {"dry_run_orders": False}}, {"secrets": {"github_update_token": "TEST_ONLY"}},
    {"clear_secrets": ["moomoo_unlock_pwd", "moomoo_unlock_pwd"]}, {"clear_secrets": ["unknown"]},
])
def test_legacy_live_clear_must_be_narrow(srv, changes):
    _existing(srv, execution_mode="live", live_auto_trade_enabled=True, dry_run_orders=True)
    srv.vault.vault_path.touch()
    before = srv.runtime_config_path.read_bytes()
    body = {"clear_secrets": ["moomoo_unlock_pwd"], **changes}
    assert _post(srv, body)[0] in (400, 409)
    assert not srv.writes and srv.runtime_config_path.read_bytes() == before


@pytest.mark.parametrize("field", [
    "alert_webhook_url", "kline_tradfi_api_key", "kline_crypto_api_key", "cloud_executor_secret",
    "github_update_token", "github_webhook_secret", "polymarket_funder_address", "openai_api_key",
    "schwab_client_id", "binance_api_key",
])
def test_credential_status_in_full_receipt(srv, monkeypatch, field):
    _existing(srv)
    monkeypatch.setattr(service, "build_settings_snapshot", _REAL_SNAPSHOT)
    monkeypatch.setattr(schwab_oauth, "ready", lambda: False)
    monkeypatch.setattr(dynamic_universe, "resolve_active_dynamic_universe", lambda: {})
    monkeypatch.setattr(store, "_read_all", lambda path: srv.values.copy())
    monkeypatch.setattr(service, "get_secret_masked", lambda key, **kw: store.get_secret_masked(key, path=srv.secrets_path))

    def status(snap):
        aliases = {
            "alert_webhook_url": snap["webhook_status"],
            "kline_tradfi_api_key": snap["kline_sources"]["tradfi_api_key"],
            "kline_crypto_api_key": snap["kline_sources"]["crypto_api_key"],
            "github_update_token": snap["github_update_credentials"]["token"],
            "github_webhook_secret": snap["github_update_credentials"]["webhook_secret"],
            "cloud_executor_secret": snap["cloud_executor"]["secret_status"],
            "polymarket_funder_address": snap["prediction_credentials"]["polymarket_funder_address"],
            "openai_api_key": snap["llm_presets"]["openai"]["key_status"],
        }
        for venue in snap["venue_presets"].values():
            aliases.update({row["key"]: row["status"] for row in venue["secret_fields"]})
        return aliases[field]["configured"]

    for payload in ({"secrets": {field: "TEST_VALUE_ONLY"}}, {"clear_secrets": [field]}):
        code, data = _post(srv, _request(srv, **payload))
        assert code == 200 and status(data["settings"]) is ("secrets" in payload)
        assert "TEST_VALUE_ONLY" not in json.dumps(data)
        fresh = _REAL_SNAPSHOT(config_path=srv.runtime_config_path, secrets_path=srv.secrets_path)
        assert status(fresh) is status(data["settings"])
