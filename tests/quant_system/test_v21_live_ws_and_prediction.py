"""PrismQuant v2.1 回归测试：预测市场中文化/去假Edge、全策略实盘解锁、双保险实盘总开关与零依赖秒级 WebSocket 实时流。"""

from __future__ import annotations

import json
import struct
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.dashboard.server import create_server
from quant_system.prediction.polymarket_client import PolymarketClient
from quant_system.prediction.superforecaster import evaluate_prediction_market, translate_market_question_zh
from quant_system.prism_core.realtime.ws_stream import (
    LiveMicroTick,
    build_ws_client_frame,
    ingest_exchange_message,
    parse_ws_server_frame,
)
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config, save_runtime_config
from quant_system.secrets_store import get_secret, get_secret_masked, set_secret
from quant_system.security import compute_totp


def test_prediction_near_term_filter_dedup_and_no_fake_longshot_edge() -> None:
    """Polymarket 默认优先 60 天内事件、多候选人事件去重、中文摘要翻译，且不再给 4% 冷门候选人造假 BET_YES。"""
    now = datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc)
    near_end = (now + timedelta(days=14)).isoformat()
    far_end = (now + timedelta(days=710)).isoformat()

    mock_events = [
        {
            "slug": "2028-us-election",
            "title": "2028 US Presidential Election Winner",
            "category": "Politics",
            "endDate": far_end,
            "markets": [
                {
                    "id": f"cand-{i}",
                    "question": f"Will Candidate {i} win the 2028 US Presidential Election?",
                    "outcomes": ["Yes", "No"],
                    "outcomePrices": [str(0.045 + i * 0.01), str(0.955 - i * 0.01)],
                    "volumeNum": 15000000,
                    "liquidityNum": 300000,
                    "endDate": far_end,
                }
                for i in range(6)
            ],
        },
        {
            "slug": "btc-100k-dec",
            "title": "Will Bitcoin reach $100,000 before December 31?",
            "category": "Crypto",
            "endDate": near_end,
            "markets": [
                {
                    "id": "btc-100k",
                    "question": "Will Bitcoin reach $100,000 before December 31?",
                    "outcomes": ["Yes", "No"],
                    "outcomePrices": ["0.52", "0.48"],
                    "volumeNum": 850000,
                    "liquidityNum": 120000,
                    "endDate": near_end,
                }
            ],
        },
    ]

    pc = PolymarketClient(transport=lambda m, u, h, b, t: mock_events)
    near_rows = pc.fetch_active_markets(limit=10, max_days_to_expiry=60.0, max_per_event=2, now=now)
    # 近期事件必须排第一，且多候选人远期事件最多只保留 2 个领跑项而非 6 个刷屏
    assert near_rows[0]["market_id"] == "btc-100k"
    assert near_rows[0]["horizon_tag"] == "NEAR_TERM"
    cand_rows = [r for r in near_rows if r["market_id"].startswith("cand-")]
    assert len(cand_rows) == 2

    # 中文翻译可读
    q_zh, sum_zh = translate_market_question_zh(near_rows[0])
    assert "比特币" in q_zh
    assert "结算" in sum_zh

    # 多候选人冷门 (5%) 不再无脑生成 46% 先验和假 BET_YES
    cold_cand = {
        "market_id": "cold-1",
        "question": "Will Candidate 0 win the 2028 US Presidential Election?",
        "market_prob_yes": 0.045,
        "market_prob_no": 0.955,
        "spread_prob": 0.01,
        "days_to_expiry": 710.0,
        "liquidity_usd": 300000.0,
        "is_multi_outcome": True,
        "sibling_count": 10,
    }
    ev = evaluate_prediction_market(cold_cand, use_llm=False)
    assert ev["action"] == "PASS"
    assert ev["blind_prior_yes"] <= 0.15
    assert "美国总统大选" in ev["question_zh"]


def test_ws_frame_codec_and_three_exchange_realtime_ingest() -> None:
    """验证零依赖 RFC 6455 帧编解码与 Binance / Bybit / OKX 逐笔实时盘口 + 15 秒 CVD 聚合。"""
    # 客户端掩码帧
    cli_frame = build_ws_client_frame('{"op":"ping"}')
    assert (cli_frame[0] & 0x0F) == 0x1
    assert (cli_frame[1] & 0x80) == 0x80

    # 服务端未掩码帧解析
    body = b'{"e":"bookTicker","s":"SOLUSDT","b":"180.1","a":"180.2"}'
    srv_frame = bytearray(bytes([0x81, len(body)]) + body)
    parsed = parse_ws_server_frame(srv_frame)
    assert parsed is not None
    assert parsed[0] == 0x1
    assert parsed[1] == body
    assert len(srv_frame) == 0

    # Binance bookTicker + aggTrade -> 15s CVD
    ticks: dict[str, LiveMicroTick] = {}
    win: dict[str, Any] = {}
    t_now = 1_764_250_000_000
    ingest_exchange_message("binance", {"data": {"e": "bookTicker", "s": "SOLUSDT", "b": "180.0", "a": "180.1", "E": t_now - 120}}, ticks, win, now_ms=t_now)
    ingest_exchange_message("binance", {"data": {"e": "aggTrade", "s": "SOLUSDT", "p": "180.1", "q": "100", "m": False, "E": t_now - 100}}, ticks, win, now_ms=t_now)
    ingest_exchange_message("binance", {"data": {"e": "aggTrade", "s": "SOLUSDT", "p": "180.0", "q": "20", "m": True, "E": t_now - 90}}, ticks, win, now_ms=t_now)
    assert ticks["SOLUSDT"].mid == 180.05
    assert ticks["SOLUSDT"].cvd_ratio_15s > 4.0
    assert ticks["SOLUSDT"].latency_ms == 90.0

    # Bybit tickers & OKX tickers
    ingest_exchange_message("bybit", {"topic": "tickers.BTCUSDT", "ts": t_now - 80, "data": {"symbol": "BTCUSDT", "bid1Price": "92000", "ask1Price": "92010", "markPrice": "92005"}}, ticks, win, now_ms=t_now)
    assert ticks["BTCUSDT"].mark_price == 92005.0

    ingest_exchange_message("okx", {"arg": {"channel": "tickers", "instId": "ETH-USDT-SWAP"}, "data": [{"instId": "ETH-USDT-SWAP", "bidPx": "3400", "askPx": "3401", "last": "3400.5", "ts": str(t_now - 70)}]}, ticks, win, now_ms=t_now)
    assert ticks["ETHUSDT"].mark_price == 3400.5
    # OKX mark-price 频道应优先于 tickers 的 last 成交价
    ingest_exchange_message("okx", {"arg": {"channel": "mark-price", "instId": "ETH-USDT-SWAP"}, "data": [{"instId": "ETH-USDT-SWAP", "markPx": "3402.25", "ts": str(t_now - 50)}]}, ticks, win, now_ms=t_now)
    ingest_exchange_message("okx", {"arg": {"channel": "tickers", "instId": "ETH-USDT-SWAP"}, "data": [{"instId": "ETH-USDT-SWAP", "bidPx": "3400", "askPx": "3401", "last": "3399.0", "ts": str(t_now - 40)}]}, ticks, win, now_ms=t_now)
    assert ticks["ETHUSDT"].mark_price == 3402.25

    # 时钟偏移校准：即便本机时钟快 +2150ms，校准后延迟仍为真实毫秒级 (~40-60ms)，且 >15s 快照判为过期
    from quant_system.prism_core.realtime.ws_stream import is_tick_fresh

    clock_state = {"rtt_ms": 80.0}
    skewed_now = t_now + 2150
    ingest_exchange_message("binance", {"data": {"e": "markPriceUpdate", "s": "BTCUSDT", "p": "92100", "E": t_now}}, ticks, win, now_ms=skewed_now, clock_state=clock_state)
    ingest_exchange_message("binance", {"data": {"e": "markPriceUpdate", "s": "BTCUSDT", "p": "92105", "E": t_now + 100}}, ticks, win, now_ms=skewed_now + 115, clock_state=clock_state)
    assert 35.0 <= ticks["BTCUSDT"].latency_ms <= 80.0
    assert is_tick_fresh(ticks["BTCUSDT"], max_age_ms=15_000, now_ms=skewed_now + 5_000) is True
    assert is_tick_fresh(ticks["BTCUSDT"], max_age_ms=15_000, now_ms=skewed_now + 20_000) is False


def test_live_auto_trade_two_step_guard_and_kill_reverts_to_paper(tmp_path: Path, monkeypatch) -> None:
    """验证零信任实盘金库 + MFA 门禁、/api/execution-mode 双保险校验、/api/kill 瞬时清零与 MFA /api/resume 恢复。"""
    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.json"
    ks_path = tmp_path / "KILL_SWITCH"
    save_runtime_config(UserRuntimeConfig(venue="binance"), cfg_path)

    # 模拟时间基准，确保 TOTP 窗口推进稳定无边界抖动
    real_now = time.time
    anchor = real_now()
    base_clock = 1_764_300_005.0  # 余数 5s，远离 30s 边界
    clock_shift = [0.0]
    monkeypatch.setattr(time, "time", lambda: base_clock + clock_shift[0] + (real_now() - anchor))

    # 预写入实盘密钥与普通非交易 AI 密钥到 secrets.json，以及环境变量干扰项
    set_secret("binance_api_key", "test_key_live_guard", path=sec_path)
    set_secret("binance_api_secret", "test_sec_live_guard", path=sec_path)
    set_secret("deepseek_api_key", "sk-paper-ai-key-keep", path=sec_path)
    monkeypatch.setenv("BINANCE_API_KEY", "env_bypass_should_be_blocked")
    monkeypatch.setenv("BINANCE_API_SECRET", "env_sec_bypass_should_be_blocked")

    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        kill_switch_path=ks_path,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        logs_dir=tmp_path / "logs",
        allow_test_permissions_payload=True,
    )
    port = srv.server_port
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    def _post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{port}",
                "X-AIQ-Token": srv.csrf_token,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def _get(path: str) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            headers={"Host": f"127.0.0.1:{port}"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    try:
        # 1) 错误确认短语必须 400 拒绝
        c1, d1 = _post("/api/execution-mode", {"mode": "live", "acknowledge_risk": True, "confirm_phrase": "随便"})
        assert c1 == 400 and d1["ok"] is False

        # 2) 未勾选风险声明必须 400 拒绝
        c2, d2 = _post("/api/execution-mode", {"mode": "live", "acknowledge_risk": False, "confirm_phrase": "确认实盘"})
        assert c2 == 400 and d2["ok"] is False

        # 2.5) 未注册安全金库时（基础硬件加密模式）允许免 MFA 解锁实盘，随后切回模拟盘测试主动升级金库后的 MFA 强制校验
        c_no_vault, d_no_vault = _post(
            "/api/execution-mode",
            {"mode": "live", "acknowledge_risk": True, "confirm_phrase": "确认实盘"},
        )
        assert c_no_vault == 200 and d_no_vault["ok"] is True
        c_revert, d_revert = _post("/api/execution-mode", {"mode": "paper"})
        assert c_revert == 200 and d_revert["ok"] is True

        # 3) 调用 /api/security/enroll-init 与 /api/security/enroll-confirm 完成四要素绑定
        ci, di = _post("/api/security/enroll-init", {})
        assert ci == 200 and di["ok"] is True
        totp_secret = di["totp_secret"]
        pqkey_content = di["pqkey_content"]
        assert "<svg" in di["qr_svg"]
        assert "otpauth://totp/" in di["otpauth_uri"]

        code_enroll = compute_totp(totp_secret, timestamp=time.time())
        cc, dc = _post(
            "/api/security/enroll-confirm",
            {
                "master_password": "PrismVault2026Strong!",
                "security_qa": [
                    {"question": "你的第一只猫叫什么？", "answer": "Luna"},
                    {"question": "你出生的城市？", "answer": "Shanghai"},
                ],
                "totp_code": code_enroll,
                "ack_saved_key": True,
            },
        )
        assert cc == 200 and dc["ok"] is True
        assert "binance_api_key" in dc["migrated_keys"]
        assert "binance_api_secret" in dc["migrated_keys"]
        # 非交易 AI 密钥保持正常读取
        assert get_secret("deepseek_api_key", path=sec_path) == "sk-paper-ai-key-keep"

        # 4) 用 compute_totp 生成动态码开启实盘成功
        code_live = compute_totp(totp_secret, timestamp=time.time())
        c3, d3 = _post(
            "/api/execution-mode",
            {
                "mode": "live",
                "acknowledge_risk": True,
                "confirm_phrase": "确认实盘",
                "totp_code": code_live,
                "live_capital_cap_usd": 55.0,
                "unlock_all_strategies": True,
            },
        )
        assert c3 == 200 and d3["ok"] is True
        cfg_live = load_runtime_config(cfg_path)
        assert cfg_live.execution_mode == "live"
        assert cfg_live.live_auto_trade_enabled is True
        assert cfg_live.live_unlock_all_strategies is True
        assert cfg_live.futures_live_capital_cap_usd == 55.0

        # 5) 按 /api/kill 立即熔断、强制切回 paper 并瞬间清零内存密钥
        ck, dk = _post("/api/kill", {})
        assert ck == 200 and dk["kill_switch"] is True and dk["execution_mode"] == "paper"
        cfg_after_kill = load_runtime_config(cfg_path)
        assert cfg_after_kill.execution_mode == "paper"
        assert cfg_after_kill.live_auto_trade_enabled is False
        assert srv.security_vault.status()["sealed"] is True
        assert srv.security_vault.status()["emergency_locked"] is True
        # 封存/强锁态下绝不允许通过旧文件或环境变量读取实盘 API 密钥
        assert get_secret("binance_api_key", env_var="BINANCE_API_KEY", path=sec_path) == ""
        masked_st = get_secret_masked("binance_api_key", env_var="BINANCE_API_KEY", path=sec_path)
        assert masked_st["configured"] is True and masked_st["source"] == "vault_sealed" and masked_st["sealed"] is True

        # 6) 无 MFA 调 /api/resume 必须被 403 MFA_RESUME_REQUIRED 拦截
        cr_no_mfa, dr_no_mfa = _post("/api/resume", {})
        assert cr_no_mfa == 403 and dr_no_mfa["code"] == "MFA_RESUME_REQUIRED"

        # 7) 推进下一个 30s 时间步，配合 .pqkey 安全密钥 + 新动态码成功解除急停恢复
        clock_shift[0] += 35.0
        code_resume = compute_totp(totp_secret, timestamp=time.time())
        cr_ok, dr_ok = _post(
            "/api/resume",
            {
                "totp_code": code_resume,
                "auth_method": "recovery_key",
                "recovery_key": pqkey_content,
            },
        )
        assert cr_ok == 200 and dr_ok["ok"] is True and dr_ok["kill_switch"] is False
        assert srv.security_vault.status()["sealed"] is False
        assert srv.security_vault.status()["emergency_locked"] is False
        assert get_secret("binance_api_key", path=sec_path) == "test_key_live_guard"

        # 8) 验证 /api/security/status 与审计链完整性
        cs, ds = _get("/api/security/status")
        assert cs == 200 and ds["ok"] is True
        assert ds["audit_chain"]["verify"]["valid"] is True
        assert ds["audit_chain"]["verify"]["entries_checked"] >= 4

        # 9) 验证加密模拟盘默认初始本金为 $10,000，且用户通过重置接口自定义本金会同步持久化
        monkeypatch.setattr("quant_system.paths.CRYPTO_ROOT_DIR", tmp_path / "crypto")
        assert UserRuntimeConfig().crypto_paper_capital_usd == 10_000.0
        assert UserRuntimeConfig().crypto_risk_profile == "standard"
        cr, dr = _post("/api/crypto/alpha-x/step", {"action": "reset", "venue": "binance", "capital_usd": 25000.0})
        assert cr == 200 and dr["ok"] is True
        assert dr["state"]["initial_capital_usd"] == 25000.0
        assert load_runtime_config(cfg_path).crypto_paper_capital_usd == 25000.0
    finally:
        srv.shutdown()
        srv.server_close()


def test_security_gateway_endpoints_secrets_isolation_and_cli_vault(tmp_path: Path, monkeypatch, capsys) -> None:
    """全面验证 secrets_store 金库隔离、安全中心端点、提币阻断、运行期速率断路器及 pquant vault 子命令。"""
    import pytest
    from quant_system.__main__ import main as cli_main
    from quant_system.prism_core.alpha_x import crypto_runner
    from quant_system.secrets_store import SecretStoreError, delete_secret, get_vault_for_secrets_path

    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.json"
    ks_path = tmp_path / "KILL_SWITCH"
    save_runtime_config(UserRuntimeConfig(venue="binance"), cfg_path)

    real_now = time.time
    anchor = real_now()
    base_clock = 1_764_301_005.0
    clock_shift = [0.0]
    monkeypatch.setattr(time, "time", lambda: base_clock + clock_shift[0] + (real_now() - anchor))

    set_secret("binance_api_key", "key_init_1234", path=sec_path)
    set_secret("binance_api_secret", "sec_init_5678", path=sec_path)
    set_secret("deepseek_api_key", "sk-ds-unsealed-ok", path=sec_path)

    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        kill_switch_path=ks_path,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        logs_dir=tmp_path / "logs",
        allow_test_permissions_payload=True,
    )
    port = srv.server_port
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    def _post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{port}",
                "X-PrismQuant-Token": srv.csrf_token,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    try:
        # 1) 绑定金库
        ci, di = _post("/api/security/enroll-init", {})
        assert ci == 200
        totp_secret = di["totp_secret"]
        cc, dc = _post(
            "/api/security/enroll-confirm",
            {
                "master_password": "VaultPass2026Secure!",
                "security_qa": [["宠物名", "Mochi"], ["小学", "Nanshan"]],
                "totp_code": compute_totp(totp_secret, timestamp=time.time()),
                "ack_saved_key": True,
            },
        )
        assert cc == 200 and dc["ok"] is True

        # 2) 解封态可读写实盘键；遇到提币权限开启必须返回 403 API_SCOPE_BLOCKED
        set_secret("binance_api_key", "key_updated_9999", path=sec_path)
        assert get_secret("binance_api_key", path=sec_path) == "key_updated_9999"

        clock_shift[0] += 35.0
        c_scope_bad, d_scope_bad = _post(
            "/api/execution-mode",
            {
                "mode": "live",
                "acknowledge_risk": True,
                "confirm_phrase": "确认实盘",
                "totp_code": compute_totp(totp_secret, timestamp=time.time()),
                "permissions_payload": {"enableWithdrawals": True, "enableSpotAndMarginTrading": True},
            },
        )
        assert c_scope_bad == 403 and d_scope_bad["code"] == "API_SCOPE_BLOCKED"

        # 3) 合法权限开启实盘，随后 /api/security/seal 强制封存并切回 paper
        clock_shift[0] += 35.0
        c_live, _ = _post(
            "/api/execution-mode",
            {
                "mode": "live",
                "acknowledge_risk": True,
                "confirm_phrase": "确认实盘",
                "totp_code": compute_totp(totp_secret, timestamp=time.time()),
            },
        )
        assert c_live == 200

        c_seal, d_seal = _post("/api/security/seal", {})
        assert c_seal == 200 and d_seal["sealed"] is True and d_seal["execution_mode"] == "paper"
        assert load_runtime_config(cfg_path).execution_mode == "paper"

        # 封存态写/删实盘密钥必须抛 SecretStoreError，读返回 ""，非交易 AI 密钥不受影响
        with pytest.raises(SecretStoreError, match="已封存"):
            set_secret("binance_api_key", "should_fail", path=sec_path)
        with pytest.raises(SecretStoreError, match="已封存"):
            delete_secret("binance_api_key", path=sec_path)
        assert get_secret("binance_api_key", path=sec_path) == ""
        assert get_secret("deepseek_api_key", path=sec_path) == "sk-ds-unsealed-ok"
        assert get_secret_masked("binance_api_key", path=sec_path)["source"] == "vault_sealed"

        # 4) /api/security/unseal 错误因子 403 VAULT_AUTH_FAILED；正确安全问答解封 200
        clock_shift[0] += 35.0
        c_bad_unseal, d_bad_unseal = _post(
            "/api/security/unseal",
            {
                "totp_code": compute_totp(totp_secret, timestamp=time.time()),
                "auth_method": "password",
                "master_password": "WrongPassword123",
            },
        )
        assert c_bad_unseal == 403 and d_bad_unseal["code"] == "VAULT_AUTH_FAILED"

        clock_shift[0] += 35.0
        c_good_unseal, d_good_unseal = _post(
            "/api/security/unseal",
            {
                "totp_code": compute_totp(totp_secret, timestamp=time.time()),
                "auth_method": "questions",
                "security_answers": ["mochi", "nanshan"],
            },
        )
        assert c_good_unseal == 200 and d_good_unseal["vault"]["sealed"] is False

        # 5) /api/security/audit-verify 体检
        c_av, d_av = _post("/api/security/audit-verify", {})
        assert c_av == 200 and d_av["audit_chain"]["verify"]["valid"] is True
        assert d_av["host_posture"]["ok"] is True

        # 6) /api/security/factory-wipe 错误短语 400；未带恢复密钥 403；正确恢复密钥销毁金库且绝不清除活跃 KILL_SWITCH
        c_w_bad, _ = _post("/api/security/factory-wipe", {"confirm_phrase": "错"})
        assert c_w_bad == 400
        c_w_no_auth, d_w_no_auth = _post("/api/security/factory-wipe", {"confirm_phrase": "WIPE VAULT"})
        assert c_w_no_auth == 403 and d_w_no_auth["code"] == "VAULT_WIPE_AUTH_REQUIRED"

        _post("/api/kill", {})
        assert ks_path.exists()
        c_w_ok, d_w_ok = _post(
            "/api/security/factory-wipe",
            {"confirm_phrase": "WIPE VAULT", "recovery_key": di["recovery_key"]},
        )
        assert c_w_ok == 200 and d_w_ok["wiped"] is True and d_w_ok["vault"]["enrolled"] is False
        assert d_w_ok["kill_switch"] is True and ks_path.exists()
        # 金库销毁后未注册状态下可正常解除急停以便后续验证速率断路器
        c_res_clean, _ = _post("/api/resume", {})
        assert c_res_clean == 200 and not ks_path.exists()

        # 7) 测试模块级 OrderVelocityBreaker 超频触发写 KILL_SWITCH 并清零金库
        crypto_runner._ORDER_VELOCITY_BREAKER.reset()
        crypto_runner._ORDER_VELOCITY_BREAKER.kill_switch_path = ks_path
        v = get_vault_for_secrets_path(sec_path)
        clock_shift[0] += 35.0
        v.enroll(
            master_password="VaultPass2026Secure!",
            security_qa=[("Q1", "A1"), ("Q2", "A2")],
            totp_secret_b32=totp_secret,
            totp_code=compute_totp(totp_secret, timestamp=time.time()),
            recovery_key=di["recovery_key"],
            initial_live_secrets={"binance_api_key": "live_k", "binance_api_secret": "live_s"},
        )
        for _i in range(8):
            ok_v, _ = crypto_runner._ORDER_VELOCITY_BREAKER.check_and_record_order(
                "BTCUSDT", 90000.0, 90000.0, now=time.time(), venue="binance"
            )
            assert ok_v is True
        ok_9, reason_9 = crypto_runner._ORDER_VELOCITY_BREAKER.check_and_record_order(
            "BTCUSDT", 90000.0, 90000.0, now=time.time(), venue="binance"
        )
        assert ok_9 is False and reason_9 == "RUNAWAY_ORDER_LOOP"
        assert ks_path.exists()
        v.seal_and_zeroize(emergency=True, reason="order_velocity_breaker")
        assert v.status()["emergency_locked"] is True

        # 8) 测试 CLI `pquant vault --action status|seal|wipe`
        cli_sec_dir = tmp_path / "cli_sec"
        cli_sec_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("PRISMQUANT_SECRETS_DIR", str(cli_sec_dir))
        monkeypatch.setattr("quant_system.runtime_config.DEFAULT_RUNTIME_CONFIG_PATH", tmp_path / "cli_cfg.json")
        monkeypatch.setattr("quant_system.paths.KILL_SWITCH_PATH", tmp_path / "CLI_KILL")
        monkeypatch.setattr("quant_system.security.audit_chain.DEFAULT_AUDIT_CHAIN_PATH", tmp_path / "cli_audit.jsonl")
        cli_vault = get_vault_for_secrets_path(cli_sec_dir / "app-secrets.dpapi")
        clock_shift[0] += 35.0
        cli_vault.enroll(
            master_password="VaultPass2026Secure!",
            security_qa=[("Q1", "A1"), ("Q2", "A2")],
            totp_secret_b32=totp_secret,
            totp_code=compute_totp(totp_secret, timestamp=time.time()),
            recovery_key=di["recovery_key"],
        )
        assert cli_main(["vault", "--action", "status"]) == 0
        out_status = json.loads(capsys.readouterr().out)
        assert out_status["vault"]["enrolled"] is True and out_status["vault"]["sealed"] is False

        assert cli_main(["vault", "--action", "seal"]) == 0
        out_seal = json.loads(capsys.readouterr().out)
        assert out_seal["sealed"] is True and out_seal["vault"]["sealed"] is True

        assert cli_main(["vault", "--action", "wipe", "--confirm", "WIPE VAULT"]) == 0
        out_wipe = json.loads(capsys.readouterr().out)
        assert out_wipe["wiped"] is True and out_wipe["vault"]["enrolled"] is False
    finally:
        crypto_runner._ORDER_VELOCITY_BREAKER.reset()
        srv.shutdown()
        srv.server_close()
