"""安全哨兵、防篡改哈希审计链、API 提币权限熔断器与深度脱敏测试套件。"""

from __future__ import annotations

import json
import ssl
import threading
from pathlib import Path

import pytest

from quant_system.broker.base import BrokerError
from quant_system.engine.journal import Journal, _sanitize_obj, sanitize_text
from quant_system.security.api_scope_auditor import (
    OrderVelocityBreaker,
    audit_exchange_api_permissions,
)
from quant_system.security.audit_chain import GENESIS_PREV_HASH, TamperEvidentAuditChain
from quant_system.security.host_sentinel import HostSecuritySentinel


def test_audit_chain_append_verify_and_tamper_detection(tmp_path: Path) -> None:
    chain_path = tmp_path / "security_audit_chain.jsonl"
    chain = TamperEvidentAuditChain(chain_path)

    empty_res = chain.verify_chain()
    assert empty_res["valid"] is True
    assert empty_res["entries_checked"] == 0
    assert empty_res["head_hash"] == GENESIS_PREV_HASH
    assert empty_res["tampered_seq"] is None

    e1 = chain.append(
        "KEY_VAULT_ACCESS",
        "INFO",
        {
            "key": "PQSK-99887766-ABCDEF",
            "passphrase": "my-secret-passphrase",
            "uri": "otpauth://totp/PrismQuant:alice?secret=JBSWY3DPEHPK3PXP",
            "note": "https://api.binance.com/api/v3/order?signature=0123456789abcdef0123456789abcdef",
        },
    )
    e2 = chain.append("ORDER_CHECK", "WARNING", {"symbol": "BTCUSDT", "qty": 0.25})
    e3 = chain.append("LIVE_GATE_PASS", "INFO", {"venue": "binance", "totp": "123456"})

    assert e1["seq"] == 1
    assert e1["prev_hash"] == GENESIS_PREV_HASH
    assert e2["seq"] == 2
    assert e2["prev_hash"] == e1["entry_hash"]
    assert e3["seq"] == 3
    assert e3["prev_hash"] == e2["entry_hash"]

    # 确保敏感凭据在链上零明文残留
    raw_text = chain_path.read_text(encoding="utf-8")
    assert "PQSK-99887766" not in raw_text
    assert "my-secret-passphrase" not in raw_text
    assert "otpauth://" not in raw_text
    assert "0123456789abcdef0123456789abcdef" not in raw_text
    assert "123456" not in raw_text

    ok_res = chain.verify_chain()
    assert ok_res["valid"] is True
    assert ok_res["entries_checked"] == 3
    assert ok_res["head_hash"] == e3["entry_hash"]
    assert ok_res["tampered_seq"] is None

    assert len(chain.recent_entries(limit=2)) == 2
    assert [row["seq"] for row in chain.recent_entries(limit=2)] == [2, 3]

    # 场景 A：篡改第 2 行 details，应精准定位 tampered_seq == 2
    lines = chain_path.read_text(encoding="utf-8").splitlines()
    tampered_row = json.loads(lines[1])
    tampered_row["details"]["qty"] = 999.0
    tampered_lines = [lines[0], json.dumps(tampered_row, ensure_ascii=False), lines[2]]
    chain_path.write_text("\n".join(tampered_lines) + "\n", encoding="utf-8")

    tamper_res = chain.verify_chain()
    assert tamper_res["valid"] is False
    assert tamper_res["tampered_seq"] == 2

    # 场景 B：删除中间第 2 行，seq 跳变为 1 -> 3，应精准定位 tampered_seq == 2
    deleted_lines = [lines[0], lines[2]]
    chain_path.write_text("\n".join(deleted_lines) + "\n", encoding="utf-8")

    delete_res = chain.verify_chain()
    assert delete_res["valid"] is False
    assert delete_res["tampered_seq"] == 2


def test_audit_chain_concurrent_atomic_append(tmp_path: Path) -> None:
    chain = TamperEvidentAuditChain(tmp_path / "concurrent_chain.jsonl")
    errors: list[Exception] = []

    def _worker(tid: int) -> None:
        try:
            for idx in range(5):
                chain.append("THREAD_EVT", "INFO", {"tid": tid, "idx": idx})
        except Exception as err:  # noqa: BLE001
            errors.append(err)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    res = chain.verify_chain()
    assert res["valid"] is True
    assert res["entries_checked"] == 20


def test_api_scope_auditor_blocks_withdrawals_and_allows_trade_only(tmp_path: Path) -> None:
    chain = TamperEvidentAuditChain(tmp_path / "scope_audit.jsonl")

    # Binance: 开启提币 -> 100% 拦截
    b_bad = audit_exchange_api_permissions(
        "binance",
        permissions_payload={"enableWithdrawals": True, "enableSpotAndMarginTrading": True},
        audit_chain=chain,
    )
    assert b_bad["safe_for_live"] is False
    assert b_bad["withdraw_enabled"] is True

    # Binance: 纯现货交易 -> 放行
    b_ok = audit_exchange_api_permissions(
        "binance",
        permissions_payload={
            "enableWithdrawals": False,
            "enableInternalTransfer": False,
            "permitsUniversalTransfer": False,
            "enableSpotAndMarginTrading": True,
            "enableReading": True,
        },
        audit_chain=chain,
    )
    assert b_ok["safe_for_live"] is True
    assert b_ok["withdraw_enabled"] is False

    # Binance: /sapi 受限降级到只读 /api/v3/account
    def _binance_fallback_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
        if "/sapi/v1/account/apiRestrictions" in url:
            raise BrokerError("rejected", "SAPI endpoint disabled on restricted domain")
        assert "/api/v3/account" in url
        return {"canTrade": True, "canWithdraw": False, "balances": []}

    b_fb = audit_exchange_api_permissions(
        "binance",
        api_key="k",
        api_secret="s",
        transport=_binance_fallback_tx,
    )
    assert b_fb["safe_for_live"] is True
    assert b_fb["withdraw_enabled"] is False

    # Bybit: Wallet 含 Withdraw 或 SubMemberTransfer -> 100% 拦截
    by_bad_withdraw = audit_exchange_api_permissions(
        "bybit",
        permissions_payload={"result": {"permissions": {"Spot": ["SpotTrade"], "Wallet": ["Withdraw"]}}},
    )
    assert by_bad_withdraw["safe_for_live"] is False
    assert by_bad_withdraw["withdraw_enabled"] is True

    by_bad_sub = audit_exchange_api_permissions(
        "bybit",
        permissions_payload={"result": {"permissions": {"Spot": ["SpotTrade"], "Wallet": ["SubMemberTransfer"]}}},
    )
    assert by_bad_sub["safe_for_live"] is False
    assert by_bad_sub["withdraw_enabled"] is True

    # Bybit: 纯交易权限 -> 放行
    by_ok = audit_exchange_api_permissions(
        "bybit",
        permissions_payload={"retCode": 0, "result": {"permissions": {"Spot": ["SpotTrade"], "Wallet": []}}},
    )
    assert by_ok["safe_for_live"] is True
    assert by_ok["withdraw_enabled"] is False

    # OKX: perm 含 withdraw -> 100% 拦截
    okx_bad = audit_exchange_api_permissions(
        "okx",
        permissions_payload={"code": "0", "data": [{"perm": "read_only,trade,withdraw"}]},
    )
    assert okx_bad["safe_for_live"] is False
    assert okx_bad["withdraw_enabled"] is True

    # OKX: 纯交易 -> 放行
    okx_ok = audit_exchange_api_permissions(
        "okx",
        permissions_payload={"code": "0", "data": [{"perm": "read_only,trade"}]},
    )
    assert okx_ok["safe_for_live"] is True
    assert okx_ok["withdraw_enabled"] is False
    assert okx_ok["scope_verifiable"] is True
    assert okx_ok["verification_mode"] == "exchange_api_restrictions"
    assert b_ok["scope_verifiable"] is True
    assert b_ok["verification_mode"] == "exchange_api_restrictions"

    # Schwab / IBKR 传统券商基线放行，但诚实披露无远程提款权限自省接口
    schwab_res = audit_exchange_api_permissions("schwab")
    ibkr_res = audit_exchange_api_permissions("ibkr")
    for broker_res in (schwab_res, ibkr_res):
        assert broker_res["safe_for_live"] is True
        assert broker_res["withdraw_enabled"] is False
        assert broker_res["scope_verifiable"] is False
        assert broker_res["verification_mode"] == "broker_oauth_session"
        assert "scope_verifiable=False" in broker_res["reason"]
    assert chain.verify_chain()["valid"] is True


def test_order_velocity_breaker_fat_finger_and_runaway_kill_switch(tmp_path: Path) -> None:
    ks_path = tmp_path / "KILL_SWITCH"
    chain = TamperEvidentAuditChain(tmp_path / "breaker_audit.jsonl")
    breaker = OrderVelocityBreaker(
        venue="binance",
        max_orders_per_minute=8,
        max_deviation_pct=3.0,
        kill_switch_path=ks_path,
        audit_chain=chain,
    )

    # 1. 肥手指偏离度超过 3.0% 精准拦截，且不触发 KILL_SWITCH
    ok_ff, msg_ff = breaker.check_and_record_order("BTCUSDT", 104.0, 100.0, now=1000.0)
    assert ok_ff is False
    assert "FAT_FINGER" in msg_ff
    assert not ks_path.exists()
    assert breaker.recent_count(now=1000.0) == 0

    # 2. 60 秒窗口内前 8 笔正常放行
    for i in range(8):
        ok_n, msg_n = breaker.check_and_record_order("BTCUSDT", 101.0, 100.0, now=1000.0 + i)
        assert ok_n is True
        assert msg_n == "OK"
    assert not ks_path.exists()

    # 3. 第 9 笔超频触发 RUNAWAY_ORDER_LOOP 并拉闸 KILL_SWITCH
    ok_9, msg_9 = breaker.check_and_record_order("BTCUSDT", 100.5, 100.0, now=1010.0)
    assert ok_9 is False
    assert msg_9 == "RUNAWAY_ORDER_LOOP"
    assert ks_path.is_file()
    assert "RUNAWAY_ORDER_LOOP" in ks_path.read_text(encoding="utf-8")

    # 4. 滑动窗口过期（>= 60s）后恢复配额
    ok_after, _ = breaker.check_and_record_order("BTCUSDT", 100.5, 100.0, now=1061.0)
    assert ok_after is True
    assert chain.verify_chain()["valid"] is True


def test_host_sentinel_ssl_tofu_and_posture_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel = HostSecuritySentinel(pin_store_path=tmp_path / "pins.json")

    ctx_strict = sentinel.create_hardened_ssl_context(verify_cert=True)
    assert ctx_strict.minimum_version == ssl.TLSVersion.TLSv1_2
    assert ctx_strict.verify_mode == ssl.CERT_REQUIRED
    assert ctx_strict.check_hostname is True
    if hasattr(ssl, "OP_NO_COMPRESSION"):
        assert bool(ctx_strict.options & ssl.OP_NO_COMPRESSION)

    ctx_unverified = sentinel.create_hardened_ssl_context(verify_cert=False)
    assert ctx_unverified.verify_mode == ssl.CERT_NONE
    assert ctx_unverified.check_hostname is False

    # TOFU 第一次受信任连接锁定指纹 -> 正常匹配 -> 突变为未知自签名 CA 触发 MITM 告警
    state = {"mode": "legit"}

    def _mock_fetcher(host: str, port: int, timeout: float) -> dict:
        if state["mode"] == "legit":
            return {
                "der_bytes": b"LEGIT-BINANCE-CERT-DER-V1",
                "issuer": "CN=DigiCert Global Root G2",
                "subject": f"CN={host}",
                "tls_version": "TLSv1.3",
                "cipher": "TLS_AES_256_GCM_SHA384",
                "cert_verified": True,
                "self_signed": False,
            }
        return {
            "der_bytes": b"ROGUE-MITM-CERT-DER",
            "issuer": "CN=Unknown Self-Signed Proxy Root",
            "subject": "CN=Unknown Self-Signed Proxy Root",
            "tls_version": "TLSv1.2",
            "cipher": "ECDHE-RSA-AES128-GCM-SHA256",
            "cert_verified": False,
            "verify_error": "self signed certificate in certificate chain",
            "self_signed": True,
        }

    r1 = sentinel.inspect_tls_endpoint("api.binance.com", cert_fetcher=_mock_fetcher)
    assert r1["ok"] is True
    assert r1["tofu_status"] == "trusted_first_use"
    assert r1["mitm_suspected"] is False

    r2 = sentinel.inspect_tls_endpoint("api.binance.com", cert_fetcher=_mock_fetcher)
    assert r2["ok"] is True
    assert r2["tofu_status"] == "matched"
    assert r2["mitm_suspected"] is False

    state["mode"] = "mitm"
    r3 = sentinel.inspect_tls_endpoint("api.binance.com", cert_fetcher=_mock_fetcher)
    assert r3["ok"] is False
    assert r3["mitm_suspected"] is True
    assert r3["tofu_status"] == "mitm_suspected"
    assert r3["pin_changed"] is True

    # 宿主机环境巡检：先清除可能存在的敏感环境变量确保基线干净
    for key in list(__import__("os").environ):
        if key.endswith(("_API_SECRET", "_PRIVATE_KEY", "_PASSPHRASE")) or key in {
            "DEEPSEEK_API_KEY",
            "OPENAI_API_KEY",
            "OPENROUTER_API_KEY",
            "GEMINI_API_KEY",
            "DASHSCOPE_API_KEY",
            "SILICONFLOW_API_KEY",
            "CUSTOM_LLM_API_KEY",
        }:
            monkeypatch.delenv(key, raising=False)

    clean_ws = tmp_path / "clean_ws"
    clean_ws.mkdir()
    vault_dir = tmp_path / "vault"
    vault_dir.mkdir()

    clean_posture = sentinel.inspect_host_posture(workspace_root=clean_ws, secrets_dir=vault_dir)
    assert clean_posture["ok"] is True
    assert clean_posture["score"] == 100
    assert clean_posture["grade"] == "A"
    assert clean_posture["passed_live_baseline"] is True
    assert clean_posture["warnings"] == []

    # 写入临时明文 .env 后应自动扣分并预警
    (clean_ws / ".env").write_text("BINANCE_API_SECRET=plain-secret\n", encoding="utf-8")
    monkeypatch.setenv("BINANCE_API_SECRET", "plain-env-secret")
    dirty_posture = sentinel.inspect_host_posture(
        workspace_root=clean_ws,
        secrets_dir=vault_dir,
        check_network_clock=True,
        network_time_fetcher=lambda: 1000.0,
    )
    assert dirty_posture["ok"] is True
    assert dirty_posture["score"] < 75
    assert dirty_posture["passed_live_baseline"] is False
    assert any(".env" in w for w in dirty_posture["warnings"])
    assert any("金库" in w for w in dirty_posture["warnings"])


def test_journal_sanitizes_pqsk_otpauth_signature_and_sensitive_keys(tmp_path: Path) -> None:
    sample_text = (
        "key=PQSK-2026-ALPHA-9999 "
        "totp=otpauth://totp/PrismQuant:demo?secret=ABCDEFGHIJKLMNOP&issuer=PrismQuant "
        "url=https://api.binance.com/sapi/v1/test?timestamp=123&signature=deadbeef0123456789abcdef"
    )
    cleaned = sanitize_text(sample_text)
    assert "PQSK-2026-ALPHA-9999" not in cleaned
    assert "otpauth://" not in cleaned
    assert "deadbeef0123456789abcdef" not in cleaned
    assert cleaned.count("[已脱敏]") == 3

    sanitized_obj = _sanitize_obj(
        {
            "passphrase": "okx-pass-value",
            "totp": "654321",
            "mfa": "backup-code",
            "recovery_key": "rk-xyz",
            "security_answer": "fluffy",
            "pqkey": "pq-12345",
            "nested": ["PQSK-INNER-123", "ok-plain"],
        }
    )
    for k in ("passphrase", "totp", "mfa", "recovery_key", "security_answer", "pqkey"):
        assert sanitized_obj[k] == "[已脱敏]"
    assert sanitized_obj["nested"] == ["[已脱敏]", "ok-plain"]

    journal = Journal(tmp_path / "logs")
    journal.record(
        "security_smoke",
        {
            "pq_token": "PQSK-ABC-123",
            "mfa_uri": "otpauth://totp/PQ?secret=XYZ",
            "passphrase": "raw-passphrase",
        },
    )
    log_text = next((tmp_path / "logs").glob("*.jsonl")).read_text(encoding="utf-8")
    assert "PQSK-ABC-123" not in log_text
    assert "otpauth://" not in log_text
    assert "raw-passphrase" not in log_text


def test_audit_chain_keyed_hmac_defeats_hash_recomputation_and_preserves_legacy_v1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from quant_system.security.audit_chain import _canonical_details_json, _compute_entry_hash

    monkeypatch.setenv("PRISMQUANT_MASTER_KEY", "audit-hmac-secret-key-alpha")
    chain_file = tmp_path / "hmac_chain.jsonl"

    # 1) 先手工写入一条无 HMAC 的历史 v1 记录，再追加两条带 entry_hmac 的 v2 记录（验证平滑混合升级）
    legacy_details = {"mode": "legacy_v1"}
    legacy_h1 = _compute_entry_hash(
        1,
        "2026-01-01T00:00:00+00:00",
        "LEGACY_BOOT",
        "INFO",
        GENESIS_PREV_HASH,
        _canonical_details_json(legacy_details),
    )
    legacy_entry = {
        "seq": 1,
        "ts_utc": "2026-01-01T00:00:00+00:00",
        "event": "LEGACY_BOOT",
        "severity": "INFO",
        "details": legacy_details,
        "prev_hash": GENESIS_PREV_HASH,
        "entry_hash": legacy_h1,
    }
    chain_file.write_text(json.dumps(legacy_entry) + "\n", encoding="utf-8")

    chain = TamperEvidentAuditChain(chain_file)
    assert chain.verify_chain()["valid"] is True

    e2 = chain.append("LIVE_UNLOCK", "INFO", {"venue": "binance"})
    e3 = chain.append("ORDER_SUBMIT", "INFO", {"symbol": "ETHUSDT", "qty": 1.5})
    assert e2["schema_version"] == 2
    assert len(e2["entry_hmac"]) == 64
    assert len(e3["entry_hmac"]) == 64
    assert chain.verify_chain()["valid"] is True
    assert chain.verify_chain()["entries_checked"] == 3

    # 2) 攻击者在无密钥情况下篡改第 2 行并完整重算第 2、3 行的 SHA-256 哈希链 -> entry_hmac 必拦截！
    orig_lines = chain_file.read_text(encoding="utf-8").splitlines()
    forged_2 = json.loads(orig_lines[1])
    forged_3 = json.loads(orig_lines[2])
    forged_2["details"] = {"venue": "attacker_venue"}
    forged_2["entry_hash"] = _compute_entry_hash(
        forged_2["seq"],
        forged_2["ts_utc"],
        forged_2["event"],
        forged_2["severity"],
        forged_2["prev_hash"],
        _canonical_details_json(forged_2["details"]),
    )
    forged_3["prev_hash"] = forged_2["entry_hash"]
    forged_3["entry_hash"] = _compute_entry_hash(
        forged_3["seq"],
        forged_3["ts_utc"],
        forged_3["event"],
        forged_3["severity"],
        forged_3["prev_hash"],
        _canonical_details_json(forged_3["details"]),
    )
    chain_file.write_text(
        "\n".join([orig_lines[0], json.dumps(forged_2), json.dumps(forged_3)]) + "\n",
        encoding="utf-8",
    )
    recomputed_attack_res = chain.verify_chain()
    assert recomputed_attack_res["valid"] is False
    assert recomputed_attack_res["tampered_seq"] == 2

    # 3) 剥离 v2 记录的 entry_hmac 字段（降级剥离攻击） -> 必被拦截！
    stripped_2 = json.loads(orig_lines[1])
    stripped_2.pop("entry_hmac", None)
    chain_file.write_text(
        "\n".join([orig_lines[0], json.dumps(stripped_2), orig_lines[2]]) + "\n",
        encoding="utf-8",
    )
    stripped_res = chain.verify_chain()
    assert stripped_res["valid"] is False
    assert stripped_res["tampered_seq"] == 2

    # 4) 恢复正常链但更换错误的 PRISMQUANT_MASTER_KEY -> HMAC 验签失败
    chain_file.write_text("\n".join(orig_lines) + "\n", encoding="utf-8")
    assert chain.verify_chain()["valid"] is True
    monkeypatch.setenv("PRISMQUANT_MASTER_KEY", "wrong-audit-master-key")
    wrong_key_res = chain.verify_chain()
    assert wrong_key_res["valid"] is False
    assert wrong_key_res["tampered_seq"] == 2


def test_host_sentinel_expired_cert_weak_tls_and_suspicious_proxy_ca(tmp_path: Path) -> None:
    pin_path = tmp_path / "clean_pins.json"
    # 预埋脏记录与已过期记录，验证 pin store 自动清洗
    pin_path.write_text(
        json.dumps(
            {
                "stale.example.com:443": {
                    "fingerprint_sha256": "a" * 64,
                    "issuer": "CN=DigiCert",
                    "not_after": "2020-01-01T00:00:00+00:00",
                },
                "corrupt_entry": {"fingerprint_sha256": "not-hex"},
            }
        ),
        encoding="utf-8",
    )
    sentinel = HostSecuritySentinel(pin_store_path=pin_path)

    # 1) 已过期证书 (notAfter 过期) 即使 cert_verified=True 也必须拦截且不写入 pin
    r_exp = sentinel.inspect_tls_endpoint(
        "api.bybit.com",
        cert_fetcher=lambda h, p, t: {
            "der_bytes": b"EXPIRED-CERT-DER",
            "issuer": "CN=DigiCert TLS RSA SHA256 2020 CA1",
            "subject": f"CN={h}",
            "not_after": "2020-05-01T00:00:00+00:00",
            "tls_version": "TLSv1.3",
            "cipher": "TLS_AES_256_GCM_SHA384",
            "cert_verified": True,
            "self_signed": False,
        },
    )
    assert r_exp["ok"] is False
    assert r_exp["cert_expired"] is True
    assert r_exp["tofu_status"] == "cert_expired"

    cleaned_pins = json.loads(pin_path.read_text(encoding="utf-8"))
    assert "stale.example.com:443" not in cleaned_pins
    assert "corrupt_entry" not in cleaned_pins
    assert "api.bybit.com:443" not in cleaned_pins

    # 2) 低于 TLSv1.2 的弱协议必被拒绝
    r_weak = sentinel.inspect_tls_endpoint(
        "api.okx.com",
        cert_fetcher=lambda h, p, t: {
            "der_bytes": b"WEAK-TLS-CERT",
            "issuer": "CN=DigiCert Global G2",
            "subject": f"CN={h}",
            "not_after": "2035-01-01T00:00:00+00:00",
            "tls_version": "TLSv1.1",
            "cipher": "AES128-SHA",
            "cert_verified": True,
            "self_signed": False,
        },
    )
    assert r_weak["ok"] is False
    assert r_weak["tofu_status"] == "weak_tls_protocol"

    # 3) 收紧后的可疑中间人代理根证书（如 PortSwigger / mitmproxy / Zscaler）拦截
    for proxy_ca in ("CN=PortSwigger CA", "O=mitmproxy", "CN=Zscaler Intermediate Root CA"):
        r_proxy = sentinel.inspect_tls_endpoint(
            "api.binance.com",
            cert_fetcher=lambda h, p, t, ca=proxy_ca: {
                "der_bytes": f"PROXY-{ca}".encode("utf-8"),
                "issuer": ca,
                "subject": f"CN={h}",
                "not_after": "2035-01-01T00:00:00+00:00",
                "tls_version": "TLSv1.3",
                "cipher": "TLS_AES_256_GCM_SHA384",
                "cert_verified": True,
                "self_signed": False,
            },
        )
        assert r_proxy["ok"] is False
        assert r_proxy["mitm_suspected"] is True


def test_runtime_config_atomic_concurrent_updates_and_safe_read_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from quant_system.runtime_config import (
        UserRuntimeConfig,
        load_runtime_config,
        save_runtime_config,
        update_runtime_config_atomic,
    )

    cfg_file = tmp_path / "user_config.json"
    init_cfg = UserRuntimeConfig(venue="okx", us_custom_universe=())
    save_runtime_config(init_cfg, path=cfg_file)
    assert (tmp_path / "user_config.lock").exists() or cfg_file.is_file()

    # 1) 6 线程并发原子读-改-写，绝不丢失任何一个线程的更新
    tickers = ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META"]
    barrier = threading.Barrier(len(tickers))
    errs: list[Exception] = []

    def _add_ticker(sym: str) -> None:
        try:
            barrier.wait(timeout=5.0)

            def _mut(c: UserRuntimeConfig) -> None:
                existing = list(c.us_custom_universe)
                if sym not in existing:
                    existing.append(sym)
                c.us_custom_universe = tuple(existing)

            update_runtime_config_atomic(_mut, path=cfg_file)
        except Exception as exc:  # noqa: BLE001
            errs.append(exc)

    workers = [threading.Thread(target=_add_ticker, args=(s,)) for s in tickers]
    for w in workers:
        w.start()
    for w in workers:
        w.join()

    assert errs == []
    final_cfg = load_runtime_config(cfg_file)
    assert final_cfg.venue == "okx"
    assert set(final_cfg.us_custom_universe) == set(tickers)

    # 2) Windows 瞬态 PermissionError 自动重试，绝不静默返回空默认值覆盖用户设置
    real_read_text = Path.read_text
    attempts = {"count": 0}

    def _flaky_read_text(self: Path, *args, **kwargs) -> str:
        if self == cfg_file and attempts["count"] < 2:
            attempts["count"] += 1
            raise PermissionError("Simulated transient Windows file sharing violation")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _flaky_read_text)
    loaded_after_retry = load_runtime_config(cfg_file)
    assert attempts["count"] == 2
    assert loaded_after_retry.venue == "okx"
    assert set(loaded_after_retry.us_custom_universe) == set(tickers)
    monkeypatch.undo()

    # 3) 真实损坏 JSON 自动生成 .corrupt 备份并安全回退至默认值
    cfg_file.write_text("{corrupt-json", encoding="utf-8")
    fallback_cfg = load_runtime_config(cfg_file)
    assert isinstance(fallback_cfg, UserRuntimeConfig)
    assert list(tmp_path.glob("user_config.json.corrupt*")) != []
