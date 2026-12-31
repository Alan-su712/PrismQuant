"""只在隔离文件和内存权限回执下复核切换时序。"""
import json
from types import SimpleNamespace

import pytest

from quant_system import runtime_config as config
from quant_system.dashboard import routes_security as live

KEYS = (
    "venue", "execution_mode", "strategy_mode", "crypto_strategy_mode", "live_auto_trade_enabled",
    "live_unlock_all_strategies", "live_tradfi_capital_cap_usd", "futures_live_capital_cap_usd", "updated_at",
)


@pytest.fixture
def srv(tmp_path, monkeypatch):
    path = tmp_path / "test.json"
    config.save_runtime_config(config.UserRuntimeConfig(), path)
    vault = SimpleNamespace(status=lambda: {}, is_enrolled=lambda: False)
    monkeypatch.setattr(live, "_extract_unsealed_venue_creds", lambda *a, **kw: (True, {}))
    return SimpleNamespace(
        runtime_config_path=path, kill_switch_path=tmp_path / "stop", secrets_path=tmp_path / "unused",
        security_vault=vault, security_audit=None, scope_transport=None,
        api_scope_auditor=lambda *a, **kw: {"safe_for_live": True, "withdraw_enabled": False},
    )


def arm(srv):
    current = config.load_runtime_config(srv.runtime_config_path)
    return {
        "mode": "live", "acknowledge_risk": True, "live_manual_read": True, "confirm_phrase": "确认实盘",
        "live_capital_cap_usd": 43.21, "unlock_all_strategies": False,
        "expected": {key: getattr(current, key) for key in KEYS},
    }


def post(srv, body):
    replies = []
    handler = SimpleNamespace(_send_json=lambda data, code: replies.append((code, data)))
    assert live.handle_security_post(handler, srv, "/api/execution-mode", body)
    (result,) = replies
    return result


@pytest.mark.parametrize("venue", ["schwab", "binance"])
def test_confirmed_venue_and_paper_off(srv, venue):
    path = srv.runtime_config_path
    config.save_runtime_config(config.UserRuntimeConfig(venue=venue), path)
    request = arm(srv)
    status, row = post(srv, request)
    assert status == 200 and row["venue"] == venue
    assert row["live_capital_cap_usd"] == 43.21 and row["live_auto_trade_enabled"] is True
    saved = config.load_runtime_config(path)
    assert saved.live_auto_trade_enabled and saved.execution_mode == "live"
    assert (saved.futures_live_capital_cap_usd if venue == "binance" else saved.live_tradfi_capital_cap_usd) == 43.21
    assert post(srv, request)[0] == 409
    srv.kill_switch_path.touch()
    status, row = post(srv, {"mode": "paper"})
    assert status == 200 and row["live_auto_trade_enabled"] is False
    assert config.load_runtime_config(path).execution_mode == "paper"


@pytest.mark.parametrize("change", [
    {"venue": "ibkr"}, {"execution_mode": "live"}, {"strategy_mode": "pure_math_cta"},
    {"crypto_strategy_mode": "unknown"}, {"live_unlock_all_strategies": True},
    {"live_auto_trade_enabled": True}, {"futures_live_capital_cap_usd": 15},
    {"live_tradfi_capital_cap_usd": 25}, {"live_tradfi_capital_cap_usd": True},
])
def test_mismatch_before_permission_check(srv, change):
    request = arm(srv)
    request["expected"].update(change)
    srv.api_scope_auditor = lambda *a, **kw: pytest.fail("确认内容已变化，不能核验授权")
    assert post(srv, request)[0] in (400, 409)
    assert config.load_runtime_config(srv.runtime_config_path).execution_mode == "paper"


@pytest.mark.parametrize("case", [
    "venue", "strategy", "mode", "limit", "cancel", "stop", "freeze", "bad_freeze",
    "expired_alias", "replaced", "sealed", "corrupt", "unrelated_limit", "unlock",
])
@pytest.mark.parametrize("legacy", [False, True])
def test_source_must_survive_until_final_write(srv, case, legacy, monkeypatch):
    path = srv.runtime_config_path
    body = arm(srv)
    if legacy:
        body.pop("expected")
    snapshots = []

    def during(*args, **kwargs):
        changes = {
            "venue": {"venue": "ibkr"}, "strategy": {"strategy_mode": "pure_math_cta"},
            "mode": {"execution_mode": "live"}, "limit": {"live_tradfi_capital_cap_usd": 3.0},
            "unrelated_limit": {"futures_live_capital_cap_usd": 9.0}, "unlock": {"live_unlock_all_strategies": True},
        }
        if case in changes:
            config.update_runtime_config_atomic(lambda old: changes[case], path)
        elif case == "cancel":
            assert post(srv, {"mode": "paper"})[0] == 200
        elif case == "stop":
            srv.kill_switch_path.touch()
        elif case in ("freeze", "bad_freeze", "expired_alias"):
            future = "2099-01-01T00:00:00Z"
            fields = {"gate_90d_target_utc": future}
            if case == "bad_freeze":
                fields.update(gate_90d_target_utc="2000-01-01")
            if case == "expired_alias":
                fields.update(gate_90d_target_utc="2000-01-01T00:00:00Z", gate_target_utc=future)
            path.with_name("paper_freeze_baseline.json").write_text(json.dumps(fields), encoding="utf-8")
        elif case == "replaced":
            monkeypatch.setattr(live, "_extract_unsealed_venue_creds", lambda *a, **kw: (False, {}))
        elif case == "sealed":
            srv.security_vault.is_enrolled = lambda: True
            srv.security_vault.status = lambda: {"sealed": True}
        else:
            path.write_bytes(b"{")
        snapshots.append(path.read_bytes())
        return {"safe_for_live": True, "withdraw_enabled": False}

    srv.api_scope_auditor = during
    assert post(srv, body)[0] == (403 if case in {"stop", "freeze", "bad_freeze", "expired_alias", "sealed", "replaced"} else 409)
    assert snapshots == [path.read_bytes()]


@pytest.mark.parametrize("patch", [
    {"expected": None}, {"expected": {}}, {"expected": []}, {"acknowledge_risk": "false"},
    {"live_manual_read": 1}, {"unlock_all_strategies": "false"}, {"live_capital_cap_usd": 0.12},
    {"live_capital_cap_usd": 23.996}, {"live_capital_cap_usd": True}, {"live_capital_cap_usd": None},
])
def test_ambiguous_request_rejected_before_audit(srv, patch):
    srv.api_scope_auditor = lambda *a, **kw: pytest.fail("参数错误时不能发起审计")
    assert post(srv, {**arm(srv), **patch})[0] == 400


@pytest.mark.parametrize("audit", [
    {"safe_for_live": "false", "withdraw_enabled": False},
    {"safe_for_live": True, "withdraw_enabled": False, "venue": "ibkr"},
    {"safe_for_live": True, "withdraw_enabled": None},
])
def test_incomplete_audit_not_a_grant(srv, audit):
    srv.api_scope_auditor = lambda *a, **kw: audit
    assert post(srv, arm(srv))[0] == 403
    assert config.load_runtime_config(srv.runtime_config_path).execution_mode == "paper"


@pytest.mark.parametrize("guard", ["stop", "freeze"])
@pytest.mark.parametrize("after", [False, True])
def test_guard_during_commit_is_not_reported_as_armed(srv, monkeypatch, guard, after):
    original = config.atomic_write_json

    def insert_guard():
        if guard == "stop":
            srv.kill_switch_path.touch()
        else:
            srv.runtime_config_path.with_name("paper_freeze_baseline.json").write_text(
                '{"gate_90d_target_utc":"2099-01-01T00:00:00Z"}', encoding="utf-8",
            )

    def write(path, candidate, **kwargs):
        should_stop = candidate.get("execution_mode") == "live"
        if should_stop and not after:
            insert_guard()
        original(path, candidate, **kwargs)
        if should_stop and after:
            insert_guard()

    monkeypatch.setattr(config, "atomic_write_json", write)
    status, data = post(srv, arm(srv))
    assert status == 403 and data["ok"] is False
    state = config.load_runtime_config(srv.runtime_config_path)
    assert state.execution_mode == "paper" and not state.live_auto_trade_enabled


@pytest.mark.parametrize("change", [
    {"crypto_exec_mode": "spot"}, {"crypto_trade_scope": "both"}, {"futures_leverage": 7},
    {"crypto_leverage_mode": "fixed"}, {"dry_run_orders": False},
])
def test_modal_binds_config_version(srv, change):
    cfg = config.UserRuntimeConfig(venue="binance", dry_run_orders=True)
    config.save_runtime_config(cfg, srv.runtime_config_path)
    body = arm(srv)
    config.update_runtime_config_atomic(lambda _: change, srv.runtime_config_path)
    assert post(srv, body)[0] == 409
    assert config.load_runtime_config(srv.runtime_config_path).execution_mode == "paper"


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("field,value", [
    ("market_track", None), ("prediction_live_enabled", None), ("crypto_strategy_mode", "unknown"),
    ("crypto_exec_mode", "other"), ("updated_at", "bad"), ("updated_at", ""),
    ("updated_at", "2099-01-01T00:00:00+00:00"), ("dry_run_orders", "false"),
    ("futures_live_capital_cap_usd", False), ("live_unlock_all_strategies", 0),
    ("futures_leverage", 3.5), ("crypto_trade_scope", "other"), ("futures_margin_mode", ""),
])
def test_raw_consent_fields_cannot_be_inferred(srv, legacy, field, value):
    path = srv.runtime_config_path
    raw = json.loads(path.read_bytes())
    if value is None:
        del raw[field]
    else:
        raw[field] = value
    path.write_text(json.dumps(raw), encoding="utf-8")
    request = arm(srv)
    if legacy:
        del request["expected"]
    before = path.read_bytes()
    srv.api_scope_auditor = lambda *a, **kw: pytest.fail("无法核实原始授权配置时必须在权限审计之前停止")
    assert post(srv, request)[0] == 409
    assert path.read_bytes() == before


@pytest.mark.parametrize("operation", ["theme", "disable_prediction", "save"])
@pytest.mark.parametrize("missing", [None, "live_tradfi_capital_cap_usd", "dry_run_orders", "updated_at"])
def test_unrelated_save_does_not_restore_missing_live_consent(srv, operation, missing):
    path = srv.runtime_config_path
    config.save_runtime_config(config.UserRuntimeConfig(
        execution_mode="live", live_auto_trade_enabled=True, dry_run_orders=False, live_tradfi_capital_cap_usd=14.,
    ), path)
    if missing:
        raw = config.read_strict_settings_json(path)
        del raw[missing]
        path.write_text(json.dumps(raw), encoding="utf-8")
    if operation == "theme":
        config.update_runtime_config_atomic(lambda _: {"theme_pref": "dark"}, path)
    elif operation == "save":
        config.save_runtime_config(config.load_runtime_config(path), path)
    else:
        answers = []
        handler = SimpleNamespace(_send_json=lambda data, status: answers.append(status))
        assert live.handle_security_post(handler, srv, "/api/prediction/live-mode", {"mode": "paper"})
        assert answers == [200]
    result = config.load_runtime_config(path)
    assert not result.prediction_live_enabled
    assert result.live_auto_trade_enabled is (missing is None)
    assert result.execution_mode == ("paper" if missing else "live")


@pytest.mark.parametrize("change", ["none", "seal", "remove", "replace", "unregister"])
@pytest.mark.parametrize("after", [False, True])
def test_vault_or_credentials_change_during_authorization(srv, monkeypatch, change, after):
    phase = "none"
    vault = srv.security_vault
    vault.is_enrolled = lambda: phase != "unregister"
    vault.status = lambda: {"sealed": phase == "seal"}
    vault.verify_step_up_mfa = lambda *a: None
    monkeypatch.setattr(live, "_resolve_unseal_factors", lambda *a: (object(), None, None, None, None))
    monkeypatch.setattr(live, "_extract_unsealed_venue_creds",
                        lambda *a, **k: (phase != "remove", {"revision": int(phase == "replace")}))
    original = config.atomic_write_json

    def delayed(path, candidate, **kwargs):
        nonlocal phase
        if candidate.get("execution_mode") == "live" and not after:
            phase = change
        original(path, candidate, **kwargs)
        if candidate.get("execution_mode") == "live" and after:
            phase = change

    monkeypatch.setattr(config, "atomic_write_json", delayed)
    status, _ = post(srv, arm(srv))
    assert status == (200 if change == "none" else 403)
    assert config.load_runtime_config(srv.runtime_config_path).live_auto_trade_enabled is (change == "none")


@pytest.mark.parametrize("revoke_at", [1, 2, 3, 4, None])
def test_each_credential_read_must_still_be_authorized(srv, monkeypatch, revoke_at):
    calls = 0

    def read(*args, **kwargs):
        nonlocal calls
        calls += 1
        return calls != revoke_at, {}

    monkeypatch.setattr(live, "_extract_unsealed_venue_creds", read)
    status, _ = post(srv, arm(srv))
    assert calls == (revoke_at or 4)
    assert (status == 200) is (revoke_at is None)
    cfg = config.load_runtime_config(srv.runtime_config_path)
    assert cfg.live_auto_trade_enabled is (revoke_at is None)


@pytest.mark.parametrize("kind", ["live", "prediction", "cap"])
def test_stale_whole_config_cannot_restore_a_prior_grant(srv, kind):
    path = srv.runtime_config_path
    config.update_runtime_config_atomic(lambda _: {
        "live_auto_trade_enabled": kind != "prediction", "execution_mode": "paper" if kind == "prediction" else "live",
        "prediction_live_enabled": kind == "prediction", "live_tradfi_capital_cap_usd": 90.,
    }, path)
    stale = config.load_runtime_config(path)
    config.update_runtime_config_atomic(lambda _: {
        "execution_mode": "live" if kind == "cap" else "paper", "live_auto_trade_enabled": kind == "cap",
        "prediction_live_enabled": False, "live_tradfi_capital_cap_usd": 5.,
    }, path)
    original = path.read_bytes()
    stale.theme_pref = "dark"
    with pytest.raises(config.RuntimeConfigConflict):
        config.save_runtime_config(stale, path)
    assert path.read_bytes() == original


def test_guarded_grant_cannot_succeed_on_invalidated_consent(srv):
    path = srv.runtime_config_path

    def mutate(cfg):
        # 模拟未遵守文件锁的另一个写入者，不得覆盖被撤回的证据。
        raw = config.read_strict_settings_json(path)
        del raw["dry_run_orders"]
        path.write_text(json.dumps(raw), encoding="utf-8")
        return {"execution_mode": "live", "live_auto_trade_enabled": True}

    with pytest.raises(config.RuntimeConfigConflict):
        config.update_runtime_config_atomic(mutate, path, strict_live=True, commit_guard=lambda: None)
    assert "dry_run_orders" not in config.read_strict_settings_json(path)
