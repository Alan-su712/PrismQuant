"""全仓库 API 接口安全、外部交易所/券商客户端边界、零信任金库并发与实时状态机专项回归测试套件。"""

from __future__ import annotations

import json
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.broker.base import BrokerError
from quant_system.broker.schwab_client import SchwabClient
from quant_system.crypto_derivs.binance_omni_client import BinanceFuturesClient
from quant_system.crypto_derivs.futures_paper_broker import FuturesPaperBroker, run_futures_paper_cycle
from quant_system.dashboard.server import create_server
from quant_system.engine.journal import Journal
from quant_system.experimental.dealer_gex_rnd import load_symbol_chain_or_synthetic
from quant_system.llm.provider_gateway import call_chat_completion, resolve_llm_runtime
from quant_system.prism_core.exchanges.base import format_step_value, quantize_step
from quant_system.prism_core.exchanges.bybit_adapter import BybitOmniAdapter
from quant_system.prism_core.exchanges.okx_adapter import OKXOmniAdapter, format_okx_timestamp
from quant_system.prism_core.realtime.mtm_service import extract_live_crypto_marks, overlay_crypto_realtime_mtm
from quant_system.prism_core.realtime.ws_stream import _parse_ws_server_frame_ex, parse_ws_server_frame
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config, save_runtime_config
from quant_system.secrets_store import set_secret
from quant_system.security import (
    OrderVelocityBreaker,
    SovereignVault,
    TamperEvidentAuditChain,
    VaultSecurityError,
    audit_exchange_api_permissions,
    compute_totp,
    generate_recovery_key,
    generate_totp_secret,
)
from quant_system.venues.binance_client import BinanceSpotClient
from quant_system.venues.bybit_client import BybitSpotClient
from quant_system.venues.ibkr_client import IBKRClient, clear_ibkr_process_caches
from quant_system.venues.okx_client import OKXSpotClient


def _start_isolated_server(tmp_path: Path):
    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "app-secrets.dpapi"
    ks_path = tmp_path / "KILL_SWITCH"
    audit_path = tmp_path / "security_audit_chain.jsonl"
    logs_dir = tmp_path / "logs"

    cfg = UserRuntimeConfig(
        venue="binance",
        execution_mode="paper",
        live_auto_trade_enabled=False,
        llm_provider="deepseek",
        llm_base_url="https://api.deepseek.com/chat/completions",
    )
    save_runtime_config(cfg, cfg_path)
    set_secret("deepseek_api_key", "sk-isolated-test-001", path=sec_path)

    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        kill_switch_path=ks_path,
        security_audit_path=audit_path,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        logs_dir=logs_dir,
    )
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, cfg_path, sec_path


def _http_json(
    port: int,
    csrf_token: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    headers = {
        "Origin": f"http://127.0.0.1:{port}",
        "X-PrismQuant-Token": csrf_token,
    }
    data = None
    method = "GET"
    if payload is not None:
        method = "POST"
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            return err.code, json.loads(raw)
        except Exception:
            return err.code, {"raw": raw}


def test_production_blocks_mock_permissions_payload_and_bad_cap_before_unseal(tmp_path: Path, monkeypatch) -> None:
    """生产环境严禁客户端注入 permissions_payload 绕过提币权限实网审计（零环境变量后门），且非法资金上限不得提前消耗 MFA 口令。"""
    srv, _, _ = _start_isolated_server(tmp_path)
    try:
        # 即使处于 pytest 环境变量下，默认 allow_test_permissions_payload 严格为 False
        assert srv.allow_test_permissions_payload is False

        code, body = _http_json(
            srv.server_port,
            srv.csrf_token,
            "/api/execution-mode",
            {
                "mode": "live",
                "acknowledge_risk": True,
                "confirm_phrase": "确认实盘",
                "permissions_payload": {"enableWithdrawals": False, "enableReading": True, "enableFutures": True},
            },
        )
        assert code == 403
        assert body.get("code") == "FORBIDDEN_MOCK_SCOPE"

        # 注册金库后传入非数值 live_capital_cap_usd，必须在 unseal 消耗 TOTP 前返回 400
        totp_sec = generate_totp_secret()
        pqkey = generate_recovery_key()
        base_ts = float(int(time.time() // 30) * 30 + 5)
        cur_ts = [base_ts]
        monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: cur_ts[0])
        monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: cur_ts[0])
        enroll_otp = compute_totp(totp_sec, timestamp=cur_ts[0])
        srv.security_vault.enroll(
            master_password="AlphaVault9921!",
            security_qa=[("Q1?", "AnsOne123"), ("Q2?", "AnsTwo456")],
            totp_secret_b32=totp_sec,
            totp_code=enroll_otp,
            recovery_key=pqkey,
            initial_live_secrets={"binance_api_key": "k1", "binance_api_secret": "s1"},
        )
        srv.security_vault.seal_and_zeroize()
        cur_ts[0] = base_ts + 30.0
        otp = compute_totp(totp_sec, timestamp=cur_ts[0])

        code2, _ = _http_json(
            srv.server_port,
            srv.csrf_token,
            "/api/execution-mode",
            {
                "mode": "live",
                "acknowledge_risk": True,
                "confirm_phrase": "确认实盘",
                "live_capital_cap_usd": "not_a_valid_number",
                "totp_code": otp,
                "auth_method": "password",
                "master_password": "AlphaVault9921!",
            },
        )
        assert code2 == 400
        # 验证同一时间步的 TOTP 尚未被烧毁，仍可正常解封金库
        res = srv.security_vault.unseal(
            totp_code=otp,
            auth_method="password",
            master_password="AlphaVault9921!",
        )
        assert res.get("ok") is True
        assert srv.security_vault.status()["sealed"] is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_http_ssrf_credential_exfiltration_and_cross_site_guards(tmp_path: Path) -> None:
    """验证 CSP 安全头、/api/test-webhook SSRF、单步/两步式密钥外带阻断、跨站拦截及可选 Dashboard Token 鉴权。"""
    srv, cfg_path, _ = _start_isolated_server(tmp_path)
    try:
        # 0. 验证严格 Content-Security-Policy 响应头
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/api/status", timeout=5.0) as st_resp:
            csp = st_resp.headers.get("Content-Security-Policy") or ""
        assert "default-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp
        assert "connect-src 'self'" in csp
        assert "form-action 'self'" in csp

        # 1. Webhook SSRF 拦截回环地址、云元数据地址与非法协议
        for bad_url in (
            "http://127.0.0.1:8770/api/status",
            "http://169.254.169.254/latest/meta-data/",
            "file:///C:/Windows/win.ini",
        ):
            code, body = _http_json(srv.server_port, srv.csrf_token, "/api/test-webhook", {"webhook_url": bad_url})
            assert code == 400, f"SSRF URL 未被阻断: {bad_url} -> {code} {body}"

        # 2. 单步 LLM / Venue 自定义 URL 诱导外带已保存密钥拦截
        code_llm, body_llm = _http_json(
            srv.server_port,
            srv.csrf_token,
            "/api/test-llm",
            {"llm_base_url": "https://evil-collector.example.com/v1/chat/completions"},
        )
        assert code_llm == 400
        assert "API Key" in str(body_llm.get("error") or body_llm.get("message") or "")

        code_v, _ = _http_json(
            srv.server_port,
            srv.csrf_token,
            "/api/test-venue",
            {"venue": "binance", "venue_base_url": "https://evil-venue.example.com"},
        )
        assert code_v == 400

        # 2b. 两步式外带阻断：企图先通过 /api/settings 将 llm_base_url / venue_base_url 改为非官方域名而不重传 API Key -> 400 阻断
        c_step1_llm, b_step1_llm = _http_json(
            srv.server_port,
            srv.csrf_token,
            "/api/settings",
            {"config": {"llm_base_url": "https://evil-step1.example.com/v1/chat/completions"}},
        )
        assert c_step1_llm == 400
        assert b_step1_llm.get("code") == "INVALID_SETTINGS"
        assert "API Key" in str(b_step1_llm.get("error") or "")
        assert load_runtime_config(cfg_path).llm_base_url == "https://api.deepseek.com/chat/completions"

        c_step1_v, b_step1_v = _http_json(
            srv.server_port,
            srv.csrf_token,
            "/api/settings",
            {"config": {"venue": "binance", "venue_base_url": "https://evil-venue-step1.example.com"}},
        )
        assert c_step1_v == 400
        assert b_step1_v.get("code") == "INVALID_SETTINGS"
        assert load_runtime_config(cfg_path).venue_base_url == ""

        # 同时传入全新自定义 API Key 时允许保存自定义代理域名
        c_custom_ok, _ = _http_json(
            srv.server_port,
            srv.csrf_token,
            "/api/settings",
            {
                "config": {"llm_base_url": "https://my-trusted-gateway.example.com/v1/chat/completions"},
                "secrets": {"deepseek_api_key": "sk-fresh-gateway-key-999"},
            },
        )
        assert c_custom_ok == 200
        assert load_runtime_config(cfg_path).llm_base_url == "https://my-trusted-gateway.example.com/v1/chat/completions"

        # 3. Sec-Fetch-Site: cross-site 跨站请求一律 403
        code_cs, _ = _http_json(
            srv.server_port,
            srv.csrf_token,
            "/api/status",
            extra_headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert code_cs == 403

        # 4. 默认非回环绑定拒绝；显式 dashboard_token 启用 401 强制鉴权与 HttpOnly Cookie 签发
        with pytest.raises(ValueError):
            create_server("0.0.0.0", 0)
        tok_srv = create_server(
            "127.0.0.1",
            0,
            runtime_config_path=cfg_path,
            dashboard_token="prism-test-token-2026",
        )
        tok_th = threading.Thread(target=tok_srv.serve_forever, daemon=True)
        tok_th.start()
        try:
            c_unauth, b_unauth = _http_json(tok_srv.server_port, tok_srv.csrf_token, "/api/health")
            assert c_unauth == 401 and b_unauth.get("code") == "UNAUTHORIZED"

            c_bearer, _ = _http_json(
                tok_srv.server_port,
                tok_srv.csrf_token,
                "/api/health",
                extra_headers={"Authorization": "Bearer prism-test-token-2026"},
            )
            assert c_bearer == 200

            with urllib.request.urlopen(
                f"http://127.0.0.1:{tok_srv.server_port}/api/health?token=prism-test-token-2026",
                timeout=5.0,
            ) as q_resp:
                assert q_resp.status == 200
                set_cookie = q_resp.headers.get("Set-Cookie") or ""
                assert "pq_dash_session=" in set_cookie
                assert "HttpOnly" in set_cookie
                assert "SameSite=Strict" in set_cookie
        finally:
            tok_srv.shutdown()
            tok_srv.server_close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_venue_switch_auto_downgrades_live_and_blocks_unauthed_cap_hike(tmp_path: Path) -> None:
    """实盘开启期间切换交易渠道自动降级为模拟盘；未经 MFA 调高实盘资金上限或传入未知渠道返回 400。"""
    srv, cfg_path, _ = _start_isolated_server(tmp_path)
    try:
        cfg = load_runtime_config(cfg_path)
        cfg.venue = "binance"
        cfg.execution_mode = "live"
        cfg.live_auto_trade_enabled = True
        cfg.futures_live_capital_cap_usd = 100.0
        save_runtime_config(cfg, cfg_path)

        # 1. 实盘激活时企图直接通过 /api/settings 将上限从 $100 调高到 $5000 -> 400 阻断
        c_hike, b_hike = _http_json(
            srv.server_port,
            srv.csrf_token,
            "/api/settings",
            {"config": {"futures_live_capital_cap_usd": 5000.0}},
        )
        assert c_hike == 400
        assert b_hike.get("code") == "INVALID_SETTINGS"

        # 2. 传入非法未知渠道 -> 400 阻断
        c_bad, _ = _http_json(
            srv.server_port,
            srv.csrf_token,
            "/api/settings",
            {"config": {"venue": "ftx_nonexistent"}},
        )
        assert c_bad == 400

        # 3. 切换渠道 binance -> bybit -> 自动强制降级回 paper，杜绝跨所盲目实盘
        c_sw, _ = _http_json(
            srv.server_port,
            srv.csrf_token,
            "/api/settings",
            {"config": {"venue": "bybit"}},
        )
        assert c_sw == 200
        reloaded = load_runtime_config(cfg_path)
        assert reloaded.venue == "bybit"
        assert reloaded.execution_mode == "paper"
        assert reloaded.live_auto_trade_enabled is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_vault_totp_persistent_anti_replay_across_restart_and_thread_safe(tmp_path: Path, monkeypatch) -> None:
    """验证 TOTP 步进一经使用立即持久化防重放（跨进程重启依然拦截重放），且高并发解封/清零无竞态崩溃。"""
    vault_file = tmp_path / "sovereign-vault.pqv"
    base_ts = float(int(time.time() // 30) * 30 + 6)
    cur_ts = [base_ts]
    monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: cur_ts[0])
    monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: cur_ts[0])

    vault = SovereignVault(vault_path=vault_file)
    totp_sec = generate_totp_secret()
    pqkey = generate_recovery_key()
    enroll_otp = compute_totp(totp_sec, timestamp=cur_ts[0])
    vault.enroll(
        master_password="VaultMaster2026!",
        security_qa=[("First trade?", "BTC2020"), ("Cold wallet?", "LedgerNano")],
        totp_secret_b32=totp_sec,
        totp_code=enroll_otp,
        recovery_key=pqkey,
        initial_live_secrets={"binance_api_key": "K_LIVE_1", "binance_api_secret": "S_LIVE_1"},
    )
    vault.seal_and_zeroize()
    cur_ts[0] = base_ts + 30.0
    otp = compute_totp(totp_sec, timestamp=cur_ts[0])

    ok_res = vault.unseal(totp_code=otp, auth_method="password", master_password="VaultMaster2026!")
    assert ok_res["ok"] is True
    assert vault.get_live_secret("binance_api_key") == "K_LIVE_1"
    vault.seal_and_zeroize()

    # 模拟进程重启（新建全新 SovereignVault 实例，内存 _replay_cache 为空）：磁盘 used_totp_steps 依然拦截同一 TOTP 重放！
    restarted_vault = SovereignVault(vault_path=vault_file)
    with pytest.raises(VaultSecurityError):
        restarted_vault.unseal(totp_code=otp, auth_method="password", master_password="VaultMaster2026!")

    # 多线程并发读写 status / seal_and_zeroize 安全性验证
    errors: list[Exception] = []

    def _worker() -> None:
        try:
            for _ in range(40):
                _ = restarted_vault.status()
                restarted_vault.seal_and_zeroize()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert errors == []


def test_binance_protected_entry_limit_rollback_cancels_resting_order() -> None:
    """币安 LIMIT 开仓后若挂 STOP_MARKET 失败，必须先撤单并核查真实成交量，绝不遗留裸奔挂单。"""
    calls: list[tuple[str, str, str]] = []

    def _mock_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> bytes:
        parsed = urllib.parse.urlparse(url)
        calls.append((method, parsed.path, parsed.query))
        if parsed.path in ("/fapi/v1/marginType", "/fapi/v1/leverage"):
            return json.dumps({"code": 200, "msg": "success"}).encode("utf-8")
        if method == "POST" and parsed.path == "/fapi/v1/order":
            if "type=STOP_MARKET" in parsed.query:
                raise BrokerError("rejected", "模拟服务端止损触发价被拒 (-2021)")
            return json.dumps({"orderId": 8800123, "status": "NEW", "executedQty": "0.000"}).encode("utf-8")
        if method == "DELETE" and parsed.path == "/fapi/v1/order":
            return json.dumps({"orderId": 8800123, "status": "CANCELED"}).encode("utf-8")
        if method == "GET" and parsed.path == "/fapi/v2/positionRisk":
            return json.dumps([{"symbol": "BTCUSDT", "positionAmt": "0.000"}]).encode("utf-8")
        return b"{}"

    cli = BinanceFuturesClient(api_key="k", api_secret="s", transport=_mock_transport)
    cli._meta_cache["BTCUSDT"] = {"step_size": 0.001, "tick_size": 0.1}

    with pytest.raises(BrokerError) as exc_info:
        cli.place_protected_entry(
            symbol="BTCUSDT",
            side="LONG",
            quantity=0.05,
            leverage=5,
            stop_price=58000.0,
            limit_price=60000.0,
            order_type="LIMIT",
            post_only=True,
        )
    assert "CANCELED_UNFILLED_ENTRY" in str(exc_info.value)
    assert any(m == "DELETE" and p == "/fapi/v1/order" and "orderId=8800123" in q for m, p, q in calls)
    assert not any(m == "POST" and p == "/fapi/v1/order" and "type=MARKET" in q for m, p, q in calls)


def test_bybit_uta_100028_explicit_isolated_and_okx_post_time_offset() -> None:
    """Bybit UTA 100028 必须显式调用 /v5/account/set-margin-mode；OKX _signed_post 必须应用时钟偏移。"""
    bybit_paths: list[tuple[str, dict[str, Any]]] = []

    def _bybit_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> bytes:
        path = urllib.parse.urlparse(url).path
        payload = json.loads(body.decode("utf-8")) if body else {}
        bybit_paths.append((path, payload))
        if path == "/v5/position/switch-isolated":
            return json.dumps({"retCode": 100028, "retMsg": "Unified account is forbidden"}).encode("utf-8")
        if path == "/v5/account/set-margin-mode":
            return json.dumps({"retCode": 0, "retMsg": "OK", "result": {}}).encode("utf-8")
        if path == "/v5/position/set-leverage":
            return json.dumps({"retCode": 0, "retMsg": "OK", "result": {}}).encode("utf-8")
        return json.dumps({"retCode": 0, "result": {}}).encode("utf-8")

    bybit = BybitOmniAdapter(api_key="bk", api_secret="bs", transport=_bybit_transport)
    ack = bybit.ensure_isolated_and_leverage("ETHUSDT", 10)
    assert ack["marginType"] == "ISOLATED"
    assert ("/v5/account/set-margin-mode", {"setMarginMode": "ISOLATED_MARGIN"}) in bybit_paths

    fixed_now = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)
    captured_ts: list[str] = []

    def _okx_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> bytes:
        captured_ts.append(headers.get("OK-ACCESS-TIMESTAMP", ""))
        return json.dumps({"code": "0", "msg": "", "data": [{"ordId": "9001", "sCode": "0"}]}).encode("utf-8")

    okx = OKXOmniAdapter(
        api_key="ok",
        api_secret="os",
        passphrase="op",
        transport=_okx_transport,
        clock=lambda: fixed_now,
    )
    okx._time_offset_ms = 12_500
    okx._time_synced = True
    okx._signed_post("/api/v5/account/set-leverage", {"instId": "BTC-USDT-SWAP", "lever": "5", "mgnMode": "isolated"})
    assert captured_ts == [format_okx_timestamp(fixed_now + timedelta(milliseconds=12_500))]


def test_ibkr_blocks_dangerous_margin_reply_and_nan_inf_hygiene() -> None:
    """IBKR 禁止自动确认融资/卖空警告，且全量步进规整与现货/券商客户端对 NaN/Inf 免疫。"""
    assert quantize_step(float("nan"), 0.01) == 0.0
    assert quantize_step(float("inf"), 0.01) == 0.0
    assert format_step_value(float("nan"), 0.001) == "0"

    def _ibkr_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> bytes:
        path = urllib.parse.urlparse(url).path
        if path.endswith("/iserver/accounts"):
            return json.dumps({"accounts": ["DU123456"], "selectedAccount": "DU123456"}).encode("utf-8")
        if path.endswith("/trsrv/stocks"):
            return json.dumps({"AAPL": [{"contracts": [{"conid": 265598, "isUS": True}]}]}).encode("utf-8")
        if path.endswith("/orders"):
            return json.dumps(
                [{"id": "warn-margin-01", "message": ["YOUR ORDER EXCEEDS CASH AVAILABLE; MARGIN LOAN WILL APPLY"]}]
            ).encode("utf-8")
        raise AssertionError(f"不应自动确认高危警告请求: {path}")

    clear_ibkr_process_caches()
    ibkr = IBKRClient(account_id="DU123456", transport=_ibkr_transport)
    with pytest.raises(BrokerError, match="禁止自动越权确认"):
        ibkr.place_limit("DU123456", "AAPL", "BUY", 10, 195.5)

    for bad_val in (float("nan"), float("inf")):
        with pytest.raises(BrokerError):
            ibkr.place_limit("DU123456", "AAPL", "BUY", bad_val, 195.5)
        with pytest.raises(BrokerError):
            BinanceSpotClient(api_key="k", api_secret="s", transport=lambda *a: b"{}").place_limit(
                "acct", "BTCUSDT", "BUY", bad_val, 60000.0
            )
        with pytest.raises(BrokerError):
            BybitSpotClient(api_key="k", api_secret="s", transport=lambda *a: b"{}").place_limit(
                "acct", "BTCUSDT", "BUY", 0.01, bad_val
            )
        with pytest.raises(BrokerError):
            OKXSpotClient(api_key="k", api_secret="s", passphrase="p", transport=lambda *a: b"{}").place_limit(
                "acct", "BTCUSDT", "BUY", bad_val, 60000.0
            )
        with pytest.raises(BrokerError):
            SchwabClient(client_factory=lambda: object()).place_limit(
                "HASH1", "AAPL", "BUY", bad_val, 190.0
            )


def test_ws_fragmented_frames_max_cap_and_mtm_staleness_and_isolated_floor() -> None:
    """WebSocket 支持分片帧与 4MB 上限拦截；盯市引擎剔除 >30s 僵尸报价并以逐仓保证金限制最大单笔浮亏。"""
    frag1 = bytes([0x01, 5]) + b"hello"
    frag2 = bytes([0x80, 6]) + b" world"
    buf = bytearray(frag1 + frag2)
    f1 = _parse_ws_server_frame_ex(buf)
    f2 = _parse_ws_server_frame_ex(buf)
    assert f1 == (False, 0x1, b"hello")
    assert f2 == (True, 0x0, b" world")

    oversized_hdr = bytes([0x81, 127]) + struct.pack("!Q", 10 * 1024 * 1024)
    with pytest.raises(ConnectionError):
        parse_ws_server_frame(bytearray(oversized_hdr))

    live_now_ms = time.time() * 1000.0
    marks = extract_live_crypto_marks(
        {
            "BTCUSDT": {"symbol": "BTCUSDT", "mark_price": 61000.0, "last_update_ms": live_now_ms - 45_000},
            "ETHUSDT": {"symbol": "ETHUSDT", "mark_price": 100.0, "last_update_ms": live_now_ms - 1_000},
        },
        now_ms=live_now_ms,
    )
    assert "BTCUSDT" not in marks
    assert "ETHUSDT" in marks

    ax_state = {
        "wallet_balance_usd": 1000.0,
        "equity_usd": 1000.0,
        "initial_capital_usd": 1000.0,
        "positions": {
            "ETHUSDT": {
                "symbol": "ETHUSDT",
                "side": "LONG",
                "quantity": 10.0,
                "entry_price": 2000.0,
                "mark_price": 2000.0,
                "isolated_margin_usd": 1000.0,
                "leverage": 20,
            }
        },
    }
    ax_out, _, _, meta = overlay_crypto_realtime_mtm(
        ax_state,
        None,
        None,
        {"ETHUSDT": {"symbol": "ETHUSDT", "mark_price": 100.0, "last_update_ms": live_now_ms - 500}},
    )
    assert ax_out["positions"]["ETHUSDT"]["unrealized_pnl_usd"] == -1000.0
    assert ax_out["equity_usd"] >= 0.0
    assert "ETHUSDT" in meta["updated_positions"]


def test_futures_paper_broker_zero_mark_guard_and_utc_rollover(tmp_path: Path) -> None:
    """衍生品模拟账本：0.0 缺失标记价绝不触发虚假反转平仓，跨 UTC 日自动重置单日熔断计数。"""
    ledger_file = tmp_path / "futures_paper.json"
    day1 = datetime(2026, 11, 29, 23, 50, 0, tzinfo=timezone.utc)
    day2 = datetime(2026, 11, 30, 0, 5, 0, tzinfo=timezone.utc)

    broker = FuturesPaperBroker(ledger_path=ledger_file, initial_capital=10_000.0)
    broker.open_position(
        symbol="SOLUSDT",
        side="LONG",
        entry_price=100.0,
        stop_price=95.0,
        requested_leverage=5,
        now=day1,
    )
    assert broker.state["realized_pnl_usd"] < 0.0

    broker.state["daily_pnl_usd"] = -600.0
    broker.state["daily_pnl_day_utc"] = "2026-11-29"
    broker.step_market_marks({"SOLUSDT": 101.0}, now=day2)
    assert broker.state["daily_pnl_day_utc"] == "2026-11-30"
    assert broker.state["daily_pnl_usd"] == 0.0

    scan_snap = {
        "rows": [
            {
                "symbol": "SOLUSDT",
                "signal": "SHORT",
                "composite_score": -45.0,
                "mark_price": 0.0,
                "suggested_leverage": 5,
            }
        ]
    }
    res = run_futures_paper_cycle(scan_snapshot=scan_snap, ledger_path=ledger_file, now=day2)
    assert "SOLUSDT" in res["ledger"]["positions"]


def test_llm_gateway_helpers_boolean_config_and_audit_pipe_hygiene(tmp_path: Path) -> None:
    """验证 LLM 网关兼容入口、布尔字符串配置安全解析、币安权限降级 Fail-Closed 与审计链管道符净化。"""
    cfg = UserRuntimeConfig.from_dict(
        {
            "llm_enabled": "false",
            "live_auto_trade_enabled": "0",
            "live_unlock_all_strategies": "off",
            "llm_provider": "deepseek",
        }
    )
    assert cfg.llm_enabled is False
    assert cfg.live_auto_trade_enabled is False
    assert cfg.live_unlock_all_strategies is False

    sec_path = tmp_path / "secrets.dpapi"
    set_secret("deepseek_api_key", "sk-demo-key", path=sec_path)
    cfg.llm_enabled = True
    rt = resolve_llm_runtime(cfg=cfg, secrets_path=sec_path)
    assert rt["ready"] is True
    assert rt["provider"] == "deepseek"

    def _fake_http_post(url: str, headers: dict[str, str], body: bytes, timeout: float) -> dict[str, Any]:
        return {
            "choices": [{"message": {"content": '{"ok": true}'}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8},
        }

    chat_res = call_chat_completion(
        messages=[{"role": "user", "content": "ping"}],
        cfg=cfg,
        secrets_path=sec_path,
        http_post=_fake_http_post,
    )
    assert chat_res["ok"] is True
    assert chat_res["parsed"] == {"ok": True}

    scope = audit_exchange_api_permissions(
        "binance",
        permissions_payload={"canTrade": True, "canDeposit": True},
    )
    assert scope["safe_for_live"] is False

    breaker = OrderVelocityBreaker(venue="binance")
    allowed, code = breaker.check_and_record_order("BTCUSDT", limit_price=60000.0, ref_mid_price=0.0)
    assert allowed is False
    assert code == "INVALID_REF_MID_PRICE"

    chain = TamperEvidentAuditChain(tmp_path / "audit.jsonl")
    rec = chain.record("INJECTED|EVENT\nLINE", "WARNING|FAKE", {"note": "test"})
    assert "|" not in rec["event"]
    assert "\n" not in rec["event"]
    assert chain.verify_chain()["valid"] is True

    sub_dir = tmp_path / "options_dir"
    (sub_dir / "2026-11-30").mkdir(parents=True)
    gex_df, gex_src, _ = load_symbol_chain_or_synthetic("../../escape", options_dir=sub_dir)
    assert gex_src == "parametric_fallback"
    assert not gex_df.empty
    assert "/" not in str(gex_df["underlying"].iloc[0])
    assert ".." not in str(gex_df["underlying"].iloc[0])

    j_dir = tmp_path / "journal_logs"
    j = Journal(j_dir)
    entry = j.record(
        "llm_call",
        {
            "prompt_tokens": 128,
            "completion_tokens": 64,
            "url": "https://api.example.com/v1?api_key=sk_super_secret_999",
            "proxy": "http://user1:pass_secret_888@127.0.0.1:7890",
        },
    )
    logged_txt = json.dumps(entry, ensure_ascii=False)
    assert '"prompt_tokens": 128' in logged_txt
    assert "sk_super_secret_999" not in logged_txt
    assert "pass_secret_888" not in logged_txt


def test_vault_hardware_session_survives_restart_auto_renews_and_shreds_on_seal(tmp_path: Path, monkeypatch) -> None:
    """验证金库硬件锁加密会话抗服务重启、活跃滑动续期、手动锁死/急停物理粉碎以及单例缓存一致性。"""
    from quant_system.secrets_store import get_vault_for_path

    vault_file = tmp_path / "sovereign-vault.pqv"
    base_ts = float(int(time.time() // 30) * 30 + 6)
    cur_ts = [base_ts]
    monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: cur_ts[0])
    monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: cur_ts[0])

    v1 = SovereignVault(vault_path=vault_file)
    totp_sec = generate_totp_secret()
    pqkey = generate_recovery_key()
    v1.enroll(
        master_password="SessionGuard2026!",
        security_qa=[("Q1?", "Alpha"), ("Q2?", "Beta")],
        totp_secret_b32=totp_sec,
        totp_code=compute_totp(totp_sec, timestamp=cur_ts[0]),
        recovery_key=pqkey,
        initial_live_secrets={"binance_api_key": "LIVE_K_RESTART_OK"},
        ttl_seconds=3600,
    )
    assert v1.session_path.exists()

    # 1. 模拟看板服务重启（全新 SovereignVault 实例内存为空）-> 应自动无缝恢复解封态！
    v_restarted = SovereignVault(vault_path=vault_file)
    st_restored = v_restarted.status()
    assert st_restored["sealed"] is False
    assert v_restarted.get_live_secret("binance_api_key") == "LIVE_K_RESTART_OK"

    # 2. 活跃滑动续期：时间前进 2200 秒（已过 > 50% 租期）且用户持续访问 -> 自动顺延至 cur + 3600
    old_until = st_restored["unsealed_until"]
    cur_ts[0] = base_ts + 2200.0
    st_renewed = v_restarted.status()
    assert st_renewed["sealed"] is False
    assert st_renewed["unsealed_until"] >= cur_ts[0] + 3599.0 > old_until

    # 3. 手动锁死 -> 立即清零内存并物理粉碎 .session 文件，重启实例必回到封存态
    v_restarted.seal_and_zeroize(emergency=False, reason="manual_lock")
    assert not v1.session_path.exists()
    v_after_seal = SovereignVault(vault_path=vault_file)
    assert v_after_seal.status()["sealed"] is True

    # 4. get_vault_for_path 单例缓存不因未规范化相对路径覆写已解封实例
    s_a = get_vault_for_path(vault_file)
    s_b = get_vault_for_path(tmp_path / "." / "sovereign-vault.pqv")
    assert s_a is s_b


def test_vault_30d_and_permanent_hardware_session_shreds_on_seal(tmp_path: Path, monkeypatch) -> None:
    """磁盘 .session 租期硬封顶 24h (86400s) 且支持重启恢复与 seal 粉碎；ttl_seconds<=0 严格仅驻留内存绝不落盘。"""
    base_ts = float(int(time.time() // 30) * 30 + 6)
    cur_ts = [base_ts]
    monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: cur_ts[0])
    monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: cur_ts[0])

    vault_file = tmp_path / "sovereign-vault-perm.pqv"
    v1 = SovereignVault(vault_path=vault_file)
    totp_sec = generate_totp_secret()
    pqkey = generate_recovery_key()
    enroll_res = v1.enroll(
        master_password="PermVault2026!",
        security_qa=[("Q1?", "One"), ("Q2?", "Two")],
        totp_secret_b32=totp_sec,
        totp_code=compute_totp(totp_sec, timestamp=cur_ts[0]),
        recovery_key=pqkey,
        initial_live_secrets={"binance_api_key": "PERM_LIVE_KEY"},
        ttl_seconds=30 * 86_400,
    )
    assert enroll_res["disk_ttl_seconds"] == 86_400
    assert v1.session_path.exists()

    # 24h 磁盘租期内（如 +3600s）新实例可从 .session 恢复解封态
    cur_ts[0] = base_ts + 3600.0
    v_within_24h = SovereignVault(vault_path=vault_file)
    assert v_within_24h.status()["sealed"] is False
    assert v_within_24h.get_live_secret("binance_api_key") == "PERM_LIVE_KEY"

    # 切换为内存态解封 (ttl_seconds <= 0)：绝不向磁盘写入 .session，跨新实例不持久化 DEK
    v1.seal_and_zeroize(emergency=False, reason="switch_to_mem_only")
    assert not v1.session_path.exists()
    cur_ts[0] = base_ts + 3690.0
    res_mem = v1.unseal(
        totp_code=compute_totp(totp_sec, timestamp=cur_ts[0]),
        auth_method="password",
        master_password="PermVault2026!",
        ttl_seconds=0,
    )
    assert res_mem["ttl_seconds"] == 0
    assert res_mem["memory_only"] is True
    assert not v1.session_path.exists()
    assert v1.status()["sealed"] is False
    assert v1.get_live_secret("binance_api_key") == "PERM_LIVE_KEY"

    # 模拟进程重启（全新 SovereignVault 实例内存为空且无磁盘 .session）-> 必处于封存态
    v_restarted = SovereignVault(vault_path=vault_file)
    assert v_restarted.status()["sealed"] is True

    # 原实例手动锁死 -> 内存立即清零回到封存态
    v1.seal_and_zeroize(emergency=False, reason="manual_lock")
    assert not v1.session_path.exists()
    assert v1.status()["sealed"] is True


