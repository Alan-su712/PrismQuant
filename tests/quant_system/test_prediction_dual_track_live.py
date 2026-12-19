"""预测市场双轨实盘（Polymarket Polygon 私钥安全录入 + 币安 Web3 预测交易 SAPI）回归测试。"""

from __future__ import annotations

import hashlib
import hmac
import json
import urllib.parse
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from quant_system.prediction.binance_prediction_client import BinancePredictionClient
from quant_system.prediction.clob_live_executor import evaluate_prediction_live_gate
from quant_system.runtime_config import load_runtime_config
from quant_system.secrets_store import get_secret, get_vault_for_secrets_path
from quant_system.security import generate_recovery_key, generate_totp_secret
from quant_system.security.totp_qr import compute_totp
from quant_system.settings_service import apply_settings_update, build_settings_snapshot


def _enroll_and_unseal_vault(secrets_path: Path) -> tuple[Any, str]:
    vault = get_vault_for_secrets_path(secrets_path)
    totp_secret = generate_totp_secret()
    rec_key = generate_recovery_key()
    vault.enroll(
        master_password="StrongVaultPassword!2026",
        security_qa=[("第一只宠物的名字", "小橘"), ("出生的城市", "上海")],
        totp_secret_b32=totp_secret,
        totp_code=compute_totp(totp_secret),
        recovery_key=rec_key,
    )
    return vault, totp_secret


def test_binance_prediction_client_missing_credentials() -> None:
    client = BinancePredictionClient(api_key="", api_secret="")
    res = client.probe_account_readiness()
    assert res["ok"] is False
    assert res["code"] == "MISSING_BINANCE_CREDENTIALS"


def test_binance_prediction_client_hmac_and_probe_success() -> None:
    seen_reqs: list[tuple[str, str, dict[str, str]]] = []
    secret = "bn_test_secret_9876543210"
    api_key = "bn_test_key_1234567890"

    def fake_transport(
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> bytes:
        parsed = urllib.parse.urlparse(url)
        if parsed.path.endswith("/api/v3/time"):
            return json.dumps({"serverTime": 1_700_000_000_000}).encode("utf-8")
        seen_reqs.append((method, url, headers))
        assert headers.get("X-MBX-APIKEY") == api_key
        qs_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        sig = dict(qs_pairs).get("signature")
        unsigned = urllib.parse.urlencode([(k, v) for k, v in qs_pairs if k != "signature"])
        expected_sig = hmac.new(secret.encode(), unsigned.encode(), hashlib.sha256).hexdigest()
        assert sig == expected_sig
        if parsed.path.endswith("/wallet/list"):
            return json.dumps({
                "data": [
                    {"address": "0x1234567890abcdef1234567890abcdef12345678", "chain": "BSC", "status": "ACTIVE"}
                ]
            }).encode("utf-8")
        if parsed.path.endswith("/balance/payment-options"):
            return json.dumps({"data": [{"asset": "USDT", "available": "125.50"}]}).encode("utf-8")
        if parsed.path.endswith("/market/list"):
            return json.dumps({
                "data": [
                    {"marketId": "BN-PRED-1", "title": "BTC > $100k by Friday?", "status": "ACTIVE", "category": "CRYPTO"},
                    {"marketId": "BN-PRED-2", "title": "ETH > $4k by Friday?", "status": "ACTIVE", "category": "CRYPTO"},
                ]
            }).encode("utf-8")
        raise AssertionError(f"unexpected path: {parsed.path}")

    client = BinancePredictionClient(api_key=api_key, api_secret=secret, transport=fake_transport)
    probe = client.probe_account_readiness()
    assert probe["ok"] is True
    assert probe["wallet_count"] == 1
    assert probe["wallets"][0]["address_masked"] == "0x1234…5678"
    assert "1234567890abcdef1234567890abcdef" not in json.dumps(probe)
    assert secret not in json.dumps(probe)
    assert probe["market_count"] == 2
    assert len(seen_reqs) == 3

    # place_order_bundle 默认 dry_run=True，不发任何真实下单网络请求
    before_n = len(seen_reqs)
    dry = client.place_order_bundle(quote_id="q-1", wallet_address="0xabc", order_type="LIMIT")
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert len(seen_reqs) == before_n


def test_binance_prediction_client_permission_and_region_diagnostics() -> None:
    from quant_system.broker.base import BrokerError

    def err_401(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> bytes:
        if "/api/v3/time" in url:
            return json.dumps({"serverTime": 1_700_000_000_000}).encode("utf-8")
        raise BrokerError("auth", "HTTP 401 -2015 Invalid API-key, IP, or permissions for action")

    c1 = BinancePredictionClient(api_key="k", api_secret="s", transport=err_401)
    p1 = c1.probe_account_readiness()
    assert p1["ok"] is False
    assert "PREDICTION_TRADE" in str(p1.get("diagnostic") or "")

    def err_451(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> bytes:
        if "/api/v3/time" in url:
            return json.dumps({"serverTime": 1_700_000_000_000}).encode("utf-8")
        raise BrokerError("rejected", "HTTP 451 Service unavailable from a restricted location")

    c2 = BinancePredictionClient(api_key="k", api_secret="s", transport=err_451)
    p2 = c2.probe_account_readiness()
    assert p2["ok"] is False
    assert "451" in str(p2.get("diagnostic") or "") or "地区" in str(p2.get("diagnostic") or "")


def test_dual_track_live_gate_and_vault_settings(tmp_path: Path) -> None:
    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.json"
    _enroll_and_unseal_vault(sec_path)

    # 先仅配置币安 API（不填 Polymarket 私钥）
    apply_settings_update(
        {
            "config": {"prediction_live_provider": "binance_prediction"},
            "secrets": {
                "binance_api_key": "bn_live_key_abcdef123456",
                "binance_api_secret": "bn_live_secret_abcdef123456",
            },
        },
        config_path=cfg_path,
        secrets_path=sec_path,
    )

    cfg = load_runtime_config(cfg_path)
    assert cfg.prediction_live_provider == "binance_prediction"

    fake_ledger = {"settled": [], "brier_score": 0.10, "market_baseline_brier": 0.14, "realized_pnl_usd": 50.0}
    fake_auto = {"daily_loss_halted": False}

    # Polymarket 轨道缺私钥 -> vault_mfa_key 未通过
    gate_poly = evaluate_prediction_live_gate(
        ledger_state=fake_ledger,
        auto_status=fake_auto,
        cfg=cfg,
        secrets_path=sec_path,
        provider="polymarket",
    )
    poly_c3 = next(c for c in gate_poly["checks"] if c["id"] == "vault_mfa_key")
    assert poly_c3["passed"] is False
    assert "待录入私钥" in poly_c3["current"]

    # 币安预测轨道复用币安 API -> vault_mfa_key 直接通过
    gate_bn = evaluate_prediction_live_gate(
        ledger_state=fake_ledger,
        auto_status=fake_auto,
        cfg=cfg,
        secrets_path=sec_path,
        provider="binance_prediction",
    )
    bn_c3 = next(c for c in gate_bn["checks"] if c["id"] == "vault_mfa_key")
    assert bn_c3["passed"] is True
    assert "币安 API 就绪" in bn_c3["current"]
    assert gate_bn["provider"] == "binance_prediction"
    assert gate_bn["has_binance_keys"] is True
    assert gate_bn["has_polymarket_key"] is False

    # 录入 Polymarket Polygon 私钥并切回 Polymarket 轨道
    raw_pk = "0x" + ("a1b2c3d4" * 8)
    raw_funder = "0x" + ("99887766" * 5)
    apply_settings_update(
        {
            "config": {"prediction_live_provider": "polymarket"},
            "secrets": {
                "polymarket_private_key": raw_pk,
                "polymarket_funder_address": raw_funder,
            },
        },
        config_path=cfg_path,
        secrets_path=sec_path,
    )
    assert get_secret("polymarket_private_key", path=sec_path) == raw_pk

    # 快照绝不回显明文私钥
    snap = build_settings_snapshot(config_path=cfg_path, secrets_path=sec_path)
    snap_dump = json.dumps(snap, ensure_ascii=False)
    assert raw_pk not in snap_dump
    assert snap["prediction_credentials"]["provider"] == "polymarket"
    assert snap["prediction_credentials"]["polymarket_private_key"]["configured"] is True
    assert snap["prediction_credentials"]["polymarket_funder_address"]["configured"] is True

    # 再次校验 Polymarket 门禁已绿灯
    gate_poly_after = evaluate_prediction_live_gate(
        ledger_state=fake_ledger,
        auto_status=fake_auto,
        cfg=load_runtime_config(cfg_path),
        secrets_path=sec_path,
        provider="polymarket",
    )
    poly_c3_after = next(c for c in gate_poly_after["checks"] if c["id"] == "vault_mfa_key")
    assert poly_c3_after["passed"] is True
    assert "私钥就绪" in poly_c3_after["current"]


def test_dashboard_routes_binance_probe_and_dual_track_live_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    from quant_system.dashboard.routes_prediction_lab import handle_prediction_lab_post
    from quant_system.dashboard.routes_security import handle_security_post

    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.json"
    vault, totp_secret = _enroll_and_unseal_vault(sec_path)

    captured: list[tuple[int, dict[str, Any]]] = []
    audit_events: list[tuple[Any, ...]] = []

    class _DummyHandler:
        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            captured.append((status, payload))

    srv = types.SimpleNamespace(
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        security_vault=vault,
        security_audit=types.SimpleNamespace(record=lambda *a, **k: audit_events.append(a)),
        kill_switch_path=tmp_path / "KILL_SWITCH",
    )

    # 1. /api/prediction/binance/probe 路由测试（mock 客户端）
    with patch(
        "quant_system.prediction.binance_prediction_client.BinancePredictionClient.probe_account_readiness",
        return_value={"ok": True, "wallet_count": 1, "market_count": 3, "wallets": [], "sample_markets": []},
    ):
        handled = handle_prediction_lab_post(_DummyHandler(), srv, "/api/prediction/binance/probe", {})
    assert handled is True
    assert captured[-1][0] == 200
    assert captured[-1][1]["ok"] is True
    assert captured[-1][1]["market_count"] == 3

    # 2. /api/prediction/live-mode 路由测试：未达标先拦截 403，达标后携带 prediction_live_provider="binance_prediction" 持久化
    captured.clear()
    totp_code = compute_totp(totp_secret)
    live_body = {
        "mode": "live",
        "live_manual_read": True,
        "acknowledge_risk": True,
        "confirm_phrase": "CONFIRM LIVE",
        "prediction_max_stake_usd": 25,
        "prediction_live_provider": "binance_prediction",
        "totp_code": totp_code,
    }
    assert handle_security_post(_DummyHandler(), srv, "/api/prediction/live-mode", live_body) is True
    assert captured[-1][0] == 403 and captured[-1][1]["code"] == "PREDICTION_LIVE_GATE_BLOCKED"

    from quant_system.prediction import clob_live_executor as _pred_cle

    monkeypatch.setattr(
        _pred_cle,
        "evaluate_prediction_live_gate",
        lambda **kw: {"live_unlocked": True, "passed_count": 5, "total_count": 5, "checks": []},
    )
    captured.clear()
    handled_live = handle_security_post(
        _DummyHandler(),
        srv,
        "/api/prediction/live-mode",
        live_body,
    )
    assert handled_live is True
    status, resp = captured[-1]
    assert status == 200
    assert resp["ok"] is True
    assert resp["prediction_live_provider"] == "binance_prediction"
    assert "币安 Web3 预测" in resp["message"]
    assert load_runtime_config(cfg_path).prediction_live_provider == "binance_prediction"


def test_prediction_live_gate_and_unlock_without_vault_enrollment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """安全金库 MFA 为自愿可选：未注册金库时通过基础硬件加密托管凭据同样绿灯放行并允许免 MFA 解锁实盘。"""
    import types

    from quant_system.dashboard.routes_security import handle_security_post

    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.json"
    vault = get_vault_for_secrets_path(sec_path)
    assert vault.is_enrolled() is False

    raw_pk = "0x" + ("1234abcd" * 8)
    apply_settings_update(
        {
            "config": {"prediction_live_provider": "polymarket"},
            "secrets": {"polymarket_private_key": raw_pk},
        },
        config_path=cfg_path,
        secrets_path=sec_path,
    )
    gate = evaluate_prediction_live_gate(
        ledger_state={"settled": [], "brier_score": 0.10, "market_baseline_brier": 0.14, "realized_pnl_usd": 30.0},
        auto_status={"daily_loss_halted": False},
        cfg=load_runtime_config(cfg_path),
        secrets_path=sec_path,
        provider="polymarket",
    )
    c3 = next(c for c in gate["checks"] if c["id"] == "vault_mfa_key")
    assert c3["passed"] is True
    assert "基础加密托管" in c3["current"]

    captured: list[tuple[int, dict[str, Any]]] = []

    class _DummyHandler:
        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            captured.append((status, payload))

    srv = types.SimpleNamespace(
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        security_vault=vault,
        security_audit=types.SimpleNamespace(record=lambda *a, **k: None),
        kill_switch_path=tmp_path / "KILL_SWITCH",
    )
    from quant_system.prediction import clob_live_executor as _pred_cle

    monkeypatch.setattr(
        _pred_cle,
        "evaluate_prediction_live_gate",
        lambda **kw: {"live_unlocked": True, "passed_count": 5, "total_count": 5, "checks": []},
    )
    handled = handle_security_post(
        _DummyHandler(),
        srv,
        "/api/prediction/live-mode",
        {
            "mode": "live",
            "live_manual_read": True,
            "acknowledge_risk": True,
            "confirm_phrase": "CONFIRM LIVE",
            "prediction_max_stake_usd": 30,
            "prediction_live_provider": "polymarket",
        },
    )
    assert handled is True
    assert captured[-1][0] == 200
    assert captured[-1][1]["ok"] is True
    assert captured[-1][1]["prediction_live_enabled"] is True
