"""测试可选本地管理员账户认证、美股 23H 夜盘 extended 报价合并与 CTA 策略配置规范。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from quant_system.dashboard.auth import DashboardAuthManager
from quant_system.dashboard.server import create_server
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config, save_runtime_config
from quant_system.trading_terminal.service import TradingTerminalService


def test_dashboard_auth_manager_lifecycle_and_lockout(tmp_path: Path) -> None:
    auth_path = tmp_path / "dashboard_auth.json"
    mgr = DashboardAuthManager(auth_path)

    # 默认免登，全新目录触发引导
    st0 = mgr.status(None, is_fresh_workspace=True)
    assert st0["enabled"] is False
    assert st0["authenticated"] is True
    assert st0["should_show_onboarding"] is True

    # 启用管理员账户（scrypt 加盐哈希，绝不落盘明文）
    code, res, tok = mgr.setup_account(
        enabled=True,
        username="quant_admin",
        display_name="Quant Lead",
        password="StrongPassword123",
    )
    assert code == 200
    assert res["ok"] is True
    assert tok
    raw_text = auth_path.read_text(encoding="utf-8")
    assert "StrongPassword123" not in raw_text
    assert mgr.is_enabled() is True
    assert mgr.is_authenticated(tok) is True
    assert mgr.is_authenticated("bad-token") is False

    # 登出后原 token 失效
    mgr.logout(tok)
    assert mgr.is_authenticated(tok) is False

    # 错误密码连续 5 次触发 429 防爆破锁定
    for i in range(4):
        c, _, _ = mgr.login(username="quant_admin", password="wrong")
        assert c == 401
    c5, r5, _ = mgr.login(username="quant_admin", password="wrong")
    assert c5 == 429
    assert r5["code"] == "AUTH_LOCKED"

    # 重置锁定窗口后正确登录通过
    mgr._lockout_until = 0.0
    c_ok, r_ok, tok2 = mgr.login(username="quant_admin", password="StrongPassword123")
    assert c_ok == 200
    assert r_ok["authenticated"] is True
    assert tok2 and mgr.is_authenticated(tok2) is True

    # 完成引导持久化
    ob = mgr.update_onboarding(completed=True, launch_mode="zero_api")
    assert ob["onboarding_completed"] is True
    assert ob["launch_mode"] == "zero_api"
    st1 = mgr.status(tok2, is_fresh_workspace=True)
    assert st1["should_show_onboarding"] is False

    # 防删文件绕过测试：恶意删除 dashboard_auth.json 不得退回免登，必须进入防篡改锁态！
    auth_path.unlink()
    assert mgr.is_tamper_locked() is True
    assert mgr.is_enabled() is True
    assert mgr.is_authenticated(tok2) is False
    st_tamper = mgr.status(tok2)
    assert st_tamper["tamper_locked"] is True
    assert st_tamper["authenticated"] is False

    # 通过 Authenticator TOTP 在线重置密码并自动恢复正常登录
    c_rst, r_rst, tok3 = mgr.reset_password_with_totp(
        username="quant_admin",
        totp_code="123456",
        new_password="ResetPassword888",
        verify_totp_fn=lambda code: code == "123456",
    )
    assert c_rst == 200
    assert r_rst["authenticated"] is True
    assert tok3 and mgr.is_authenticated(tok3) is True
    assert mgr.is_tamper_locked() is False

    # 恢复出厂设置：必须准确输入 RESET-PRISMQUANT 且彻底清空所有敏感密钥文件
    dummy_secret = tmp_path / "secrets.json"
    dummy_vault = tmp_path / "prism_vault.json"
    dummy_secret.write_text('{"api_key":"secret"}', encoding="utf-8")
    dummy_vault.write_text('{"vault":"sealed"}', encoding="utf-8")
    c_bad, _ = mgr.factory_reset(confirm_phrase="wrong", wipe_paths=[dummy_secret, dummy_vault])
    assert c_bad == 400
    assert dummy_secret.is_file()

    c_wipe, r_wipe = mgr.factory_reset(confirm_phrase="RESET-PRISMQUANT", wipe_paths=[dummy_secret, dummy_vault])
    assert c_wipe == 200
    assert r_wipe["enabled"] is False
    assert not dummy_secret.is_file()
    assert not dummy_vault.is_file()
    assert not auth_path.is_file()
    assert mgr.is_tamper_locked() is False


def test_password_login_and_vault_reset_are_separate(tmp_path):
    from secrets import token_urlsafe
    from quant_system.security import sovereign_vault as module
    from quant_system.security.totp_qr import compute_totp, generate_totp_secret
    import time

    srv = create_server("127.0.0.1", 0, status_path=tmp_path / "status.json",
                        paper_ledger_path=tmp_path / "paper.json", live_ledger_path=tmp_path / "live.json",
                        validation_path=tmp_path / "val.json", kill_switch_path=tmp_path / "KILL",
                        logs_dir=tmp_path / "logs", runtime_config_path=tmp_path / "runtime_config.json",
                        secrets_path=tmp_path / "secrets.json", vault_path=tmp_path / "vault.json",
                        security_audit_path=tmp_path / "audit.jsonl", enable_background_feeds=False)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"

    def send(path, **fields):
        req = urllib.request.Request(base + "/api/auth/" + path,
            data=json.dumps(dict(username="offline", **fields)).encode(),
            headers={"Content-Type": "application/json", "Origin": base, "X-PrismQuant-Token": srv.pre_auth_token})
        try:
            with urllib.request.urlopen(req, timeout=6) as r:
                return r.status, json.loads(r.read()).get("authenticated"), r.headers.get("Set-Cookie", "").split(";")[0]
        except urllib.error.HTTPError as exc:
            return exc.code, False, ""

    try:
        old, new = token_urlsafe(20), token_urlsafe(20)
        srv.auth_manager.setup_account(enabled=True, username="offline", password=old)
        seed = generate_totp_secret()
        earlier = time.time() - 120
        srv.security_vault.enroll(master_password=token_urlsafe(24) + "Aa1!",
            security_qa=[("a1", "sample"), ("b2", "other")], totp_secret_b32=seed,
            totp_code=compute_totp(seed, timestamp=earlier), recovery_key=module.generate_recovery_key(), now=earlier)
        with urllib.request.urlopen(base + "/api/auth/status", timeout=6) as r:
            flags = json.loads(r.read())
            assert flags["totp_enrolled"] and not flags["login_mfa_required"]
        status, authenticated, prior = send("login", password=old)
        assert status == 200 and authenticated and bool(prior)
        assert send("reset-totp", new_password=new, totp_code="")[0] in (400, 403)
        code = compute_totp(seed)
        status, authenticated, current = send("reset-totp", new_password=new, totp_code=code)
        assert status == 200 and authenticated and bool(current) and prior != current
        with urllib.request.urlopen(urllib.request.Request(base + "/api/auth/status", headers={"Cookie": prior}), timeout=6) as r:
            assert not json.loads(r.read())["authenticated"]
        assert send("reset-totp", new_password=old, totp_code=code)[0] == 403
        assert send("login", password=old)[0] == 401
        assert send("login", password=new)[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()


def test_dashboard_http_optional_admin_auth_guard(tmp_path: Path) -> None:
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        validation_path=tmp_path / "val.json",
        kill_switch_path=tmp_path / "KILL",
        logs_dir=tmp_path / "logs",
        runtime_config_path=tmp_path / "runtime_config.json",
        secrets_path=tmp_path / "secrets.json",
        vault_path=tmp_path / "vault.json",
        security_audit_path=tmp_path / "audit.jsonl",
        enable_background_feeds=False,
    )
    port = srv.server_port
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{port}"
        # 1. 默认免登，/api/auth/status 返回 enabled=False
        with urllib.request.urlopen(f"{base}/api/auth/status", timeout=5) as r:
            d0 = json.loads(r.read())
            assert d0["enabled"] is False
            assert d0["authenticated"] is True

        # 2. 通过 POST /api/auth/setup 开启管理员锁屏
        req_setup = urllib.request.Request(
            f"{base}/api/auth/setup",
            data=json.dumps({
                "enabled": True,
                "username": "boss",
                "display_name": "Boss",
                "password": "MySecretPassword9",
            }).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": base,
                "X-PrismQuant-Token": srv.csrf_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req_setup, timeout=5) as r:
            setup_res = json.loads(r.read())
            assert setup_res["enabled"] is True

        # 3. 无 Cookie 访问受保护接口 /api/settings 应返回 401 ADMIN_AUTH_REQUIRED
        try:
            urllib.request.urlopen(f"{base}/api/settings", timeout=5)
            raise AssertionError("Expected 401 when admin auth is enabled without cookie")
        except urllib.error.HTTPError as err:
            assert err.code == 401
            body = json.loads(err.read())
            assert body["code"] == "ADMIN_AUTH_REQUIRED"

        # 4. 登录获取 HttpOnly Cookie 后可正常访问 /api/settings
        req_login = urllib.request.Request(
            f"{base}/api/auth/login",
            data=json.dumps({"username": "boss", "password": "MySecretPassword9"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": base,
                "X-PrismQuant-Token": srv.csrf_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req_login, timeout=5) as r:
            cookie_hdr = r.headers.get("Set-Cookie", "")
            assert "pq_admin_session=" in cookie_hdr
            cookie_pair = cookie_hdr.split(";", 1)[0]

        req_authed = urllib.request.Request(f"{base}/api/settings", headers={"Cookie": cookie_pair})
        with urllib.request.urlopen(req_authed, timeout=5) as r:
            assert r.status == 200

        # 5. /evidence 与 /evidence/ 必须同样受本地管理员认证保护，禁止匿名泄漏证据账本 HTML
        for ev_path in ("/evidence", "/evidence/"):
            try:
                urllib.request.urlopen(f"{base}{ev_path}", timeout=5)
                raise AssertionError(f"Expected 401 for {ev_path} when admin auth is enabled without cookie")
            except urllib.error.HTTPError as err:
                assert err.code == 401
                body = json.loads(err.read())
                assert body["code"] == "ADMIN_AUTH_REQUIRED"

            req_ev_authed = urllib.request.Request(f"{base}{ev_path}", headers={"Cookie": cookie_pair})
            with urllib.request.urlopen(req_ev_authed, timeout=5) as r:
                assert r.status == 200
                html_text = r.read().decode("utf-8", errors="replace")
                assert "<html" in html_text.lower() or "<!doctype html" in html_text.lower()
    finally:
        srv.shutdown()
        srv.server_close()


def test_tradfi_terminal_merges_newer_schwab_extended_quote(tmp_path: Path, monkeypatch) -> None:
    svc = TradingTerminalService(runtime_dir=tmp_path)

    stale_quote_ts = 1796864399165   # 08:59:59 冻结盘后时间
    live_ext_ts = 1796885247102      # 14:47:27 实时夜盘时间

    fake_node = {
        "quote": {
            "bidPrice": 134.35,
            "askPrice": 134.40,
            "lastPrice": 134.40,
            "bidSize": 500,
            "askSize": 600,
            "lastSize": 5,
            "quoteTime": stale_quote_ts,
            "securityStatus": "Normal",
            "closePrice": 129.86,
        },
        "extended": {
            "bidPrice": 133.16,
            "askPrice": 133.19,
            "lastPrice": 133.18,
            "bidSize": 120,
            "askSize": 95,
            "lastSize": 18,
            "quoteTime": live_ext_ts,
        },
        "regular": {"regularMarketLastPrice": 132.82, "regularMarketPercentChange": 2.28},
        "reference": {"exchangeName": "Nasdaq"},
    }

    monkeypatch.setattr(svc, "_fetch_schwab_raw_quote", lambda _sym: fake_node)
    monkeypatch.setattr(
        "quant_system.trading_terminal.service.fetch_market_klines",
        lambda **_kw: {"candles": [{"t": stale_quote_ts // 1000 - 60, "o": 134.3, "h": 134.47, "l": 134.22, "c": 134.39, "v": 10000}]},
    )

    book = svc._fetch_tradfi_book_and_trades("NVDA")
    assert book["feed_source"] == "schwab_l1_reference"
    assert not book["realtime"] and not book["quote_executable"]
    assert book["bid"] == 133.16
    assert book["ask"] == 133.19
    assert book["last_price"] == 133.18
    assert book["quote_time_ms"] == live_ext_ts
    assert book["recent_trades"][0]["price"] == 133.18
    assert book["recent_trades"][0]["ts_ms"] == live_ext_ts


def test_cta_strategy_guide_overrides_persist_and_sanitize(tmp_path: Path) -> None:
    cfg_path = tmp_path / "runtime_config.json"
    cfg = UserRuntimeConfig(
        strategy_mode="pure_math_cta",
        strategy_overrides={
            "cta_profile": "conservative",
            "cta_lookback_days": 40,
            "cta_target_vol_pct": 10.0,
            "cta_rebalance_bars": 12,
            "cta_turnover_buffer": 0.4,
            "cta_corr_cluster_damping": 0.85,
        },
    )
    save_runtime_config(cfg, path=cfg_path)
    loaded = load_runtime_config(path=cfg_path)
    assert loaded.strategy_overrides["cta_profile"] == "conservative"
    assert loaded.strategy_overrides["cta_lookback_days"] == 40
    assert loaded.strategy_overrides["cta_target_vol_pct"] == 10.0
    assert loaded.strategy_overrides["cta_rebalance_bars"] == 12
    assert loaded.strategy_overrides["cta_turnover_buffer"] == 0.4
    assert loaded.strategy_overrides["cta_corr_cluster_damping"] == 0.85


def test_enrolled_vault_required_before_login_session(tmp_path):
    from quant_system.dashboard.auth import DashboardAuthManager
    from secrets import token_urlsafe

    class Vault:
        attempts = 0
        def is_enrolled(self):
            return True

        def verify_totp_for_login(self, value):
            self.attempts += 1
            return self.attempts == 1

    auth = DashboardAuthManager(tmp_path / "auth.json")
    vault = Vault()
    user, password = "offline", token_urlsafe(16)
    _, _, session = auth.setup_account(enabled=True, username=user, password=password)
    auth.logout(session)
    def login(pwd, factor):
        return auth.login(username=user, password=pwd, vault=vault, totp_code=factor)
    assert login(password, "")[1]["code"] == "MFA_REQUIRED"
    assert login(password + "x", "000000")[2] is None and not vault.attempts
    status, _, cookie = login(password, "000000")
    assert status == 200 and auth.is_authenticated(cookie)
    assert login(password, "000000")[2] is None
    from quant_system.dashboard.auth import MAX_FAILED_ATTEMPTS
    for _ in range(MAX_FAILED_ATTEMPTS - 1):
        status, _, cookie = login(password, "000000")
    assert status == 429 and cookie is None


def test_login_factor_does_not_change_vault_failure_state(tmp_path):
    from secrets import token_urlsafe
    from quant_system.security.sovereign_vault import SovereignVault
    from quant_system.security import sovereign_vault as module
    from quant_system.security.totp_qr import compute_totp, generate_totp_secret

    vault = SovereignVault(vault_path=tmp_path / "isolated.json")
    now = 1800000000.
    seed = generate_totp_secret()
    vault.enroll(master_password=token_urlsafe(24) + "Aa1!", security_qa=[("a1", "sample"), ("b2", "other")],
                 totp_secret_b32=seed, totp_code=compute_totp(seed, timestamp=now),
                 recovery_key=module.generate_recovery_key(), now=now)
    state = vault._read_vault_unlocked()
    state["failed_attempts"] = 2
    vault._write_vault_unlocked(state)
    code = compute_totp(seed, timestamp=now + 90)
    assert vault.verify_totp_for_login(code, now=now + 90)
    for _ in range(6):
        assert not vault.verify_totp_for_login(code, now=now + 90)
    assert vault._read_vault_unlocked()["failed_attempts"] == 2
