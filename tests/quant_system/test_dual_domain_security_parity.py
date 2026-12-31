"""双域零信任安全架构对等加固回归测试（CLI/REPL 防绕过、TradFi Runner 金库+速率熔断、TLSv1.2+ 硬化）。"""

from __future__ import annotations

import json
import ssl
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from quant_system.__main__ import cmd_health, main as cli_main
from quant_system.broker.base import Quote
from quant_system.calendar import ET
from quant_system.cli.console import QuantDeveloperConsole
from quant_system.config import Settings
from quant_system.venues.perps.binance_perp import (
    BinanceFuturesClient,
    BinanceOptionsAndAlphaClient,
)
from quant_system.engine.journal import Journal
from quant_system.engine.runner import (
    TradingRunner,
    disable_kill_switch,
    enable_kill_switch,
    is_kill_switch_active,
)
from quant_system.venues.perps.bybit_perp import BybitOmniAdapter
from quant_system.venues.perps.okx_perp import OKXOmniAdapter
from quant_system.prism_core.realtime.ws_stream import CryptoRealtimeFeed
from quant_system.risk.gate import OrderIntent, RiskState
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config, save_runtime_config
from quant_system.secrets_store import (
    default_vault_path,
    get_secret,
    get_vault_for_secrets_path,
    set_secret,
)
from quant_system.security.api_scope_auditor import OrderVelocityBreaker
from quant_system.security.audit_chain import TamperEvidentAuditChain
from quant_system.security.sovereign_vault import generate_recovery_key
from quant_system.security.totp_qr import compute_totp, generate_totp_secret


def _enroll_test_vault(
    sec_path: Path,
    *,
    virtual_ts: float,
    password: str = "NeonGuard2026!Ok",
) -> tuple[str, str]:
    totp_secret = generate_totp_secret()
    rk = generate_recovery_key()
    vault = get_vault_for_secrets_path(sec_path)
    vault.enroll(
        master_password=password,
        security_qa=[("城市", "上海"), ("密语", "棱镜")],
        totp_secret_b32=totp_secret,
        totp_code=compute_totp(totp_secret, timestamp=virtual_ts),
        recovery_key=rk,
        initial_live_secrets={
            "binance_api_key": "bnc-live-key-0001",
            "binance_api_secret": "bnc-live-sec-0002",
            "schwab_client_id": "schwab-cid-0003",
        },
        now=virtual_ts,
    )
    return totp_secret, rk


def _isolate_global_security_paths(monkeypatch, tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    sec_path = tmp_path / "app-secrets.dpapi"
    ks_path = tmp_path / "KILL_SWITCH"
    cfg_path = tmp_path / "user_config.json"
    audit_path = tmp_path / "security_audit_chain.jsonl"
    monkeypatch.setattr("quant_system.secrets_store.default_secrets_path", lambda: sec_path)
    monkeypatch.setattr("quant_system.engine.runner.KILL_SWITCH_PATH", ks_path)
    monkeypatch.setattr("quant_system.security.audit_chain.DEFAULT_AUDIT_CHAIN_PATH", audit_path)
    monkeypatch.setattr("quant_system.runtime_config.DEFAULT_RUNTIME_CONFIG_PATH", cfg_path)
    return sec_path, ks_path, cfg_path, audit_path


def test_cli_kill_resume_mfa_and_auto_shred_on_brute_force(tmp_path: Path, monkeypatch, capsys) -> None:
    sec_path, ks_path, cfg_path, audit_path = _isolate_global_security_paths(monkeypatch, tmp_path)
    base_ts = float(int(time.time() // 30) * 30 + 5)
    virtual_now = [base_ts]
    monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: virtual_now[0])
    monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: virtual_now[0])
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)

    set_secret("binance_api_key", "legacy-bnc-key-1234", path=sec_path)
    set_secret("schwab_client_id", "legacy-schwab-5678", path=sec_path)
    save_runtime_config(
        UserRuntimeConfig(venue="binance", execution_mode="live", live_auto_trade_enabled=True),
        cfg_path,
    )

    totp_secret, rk = _enroll_test_vault(sec_path, virtual_ts=virtual_now[0])
    vault = get_vault_for_secrets_path(sec_path)
    vault_path = default_vault_path(sec_path)
    assert vault.is_enrolled()
    assert not vault.status(now=virtual_now[0])["sealed"]

    # 1. pquant kill 必须激活急停、紧急封存清零金库、切回 paper 并写入 CRITICAL 审计事件
    rc_kill = cli_main([
        "kill",
        "--secrets-path", str(sec_path),
        "--kill-path", str(ks_path),
        "--config-path", str(cfg_path),
    ])
    assert rc_kill == 0
    assert is_kill_switch_active(ks_path)
    st_after_kill = vault.status(now=virtual_now[0])
    assert st_after_kill["sealed"] is True
    assert st_after_kill["emergency_locked"] is True
    cfg_after_kill = load_runtime_config(cfg_path)
    assert cfg_after_kill.execution_mode == "paper"
    assert cfg_after_kill.live_auto_trade_enabled is False

    chain = TamperEvidentAuditChain(audit_path)
    assert chain.verify_chain()["valid"] is True
    assert any(e["event"] == "KILL_SWITCH_ACTIVATED" and e["severity"] == "CRITICAL" for e in chain.recent_entries())

    # 2. 非交互无凭证调用 pquant resume 必须拒绝（返回 2），绝不能解除急停
    rc_no_mfa = cli_main([
        "resume",
        "--secrets-path", str(sec_path),
        "--kill-path", str(ks_path),
    ])
    assert rc_no_mfa == 2
    assert is_kill_switch_active(ks_path)
    assert any(e["event"] == "KILL_SWITCH_RESUME_DENIED" and e["severity"] == "WARNING" for e in chain.recent_entries())

    # 3. 连续 5 次错误凭证计数；第 6 次触发非破坏性 3600s VAULT_BRUTE_FORCE_LOCKED（金库与 API 密钥完好保留）
    for idx in range(1, 6):
        virtual_now[0] += 35.0
        bad_totp = "000000" if idx % 2 == 1 else compute_totp(totp_secret, timestamp=virtual_now[0])
        bad_pw = "NeonGuard2026!Ok" if idx % 2 == 1 else f"WrongPass_{idx}"
        rc_bad = cli_main([
            "resume",
            "--totp", bad_totp,
            "--password", bad_pw,
            "--secrets-path", str(sec_path),
            "--kill-path", str(ks_path),
        ])
        assert rc_bad == 2
        assert is_kill_switch_active(ks_path)
        assert vault.is_enrolled()
        assert vault.status(now=virtual_now[0])["emergency_failed_attempts"] == idx

    virtual_now[0] += 35.0
    rc_locked = cli_main([
        "resume",
        "--totp", "999999",
        "--password", "WrongPass_6",
        "--secrets-path", str(sec_path),
        "--kill-path", str(ks_path),
    ])
    assert rc_locked == 2
    assert vault.is_enrolled() is True
    assert vault_path.exists()
    st_bf = vault.status(now=virtual_now[0])
    assert st_bf["emergency_locked"] is True
    assert st_bf["lockout_until"] >= virtual_now[0] + 3599.0
    assert is_kill_switch_active(ks_path)
    assert get_secret("binance_api_key", path=sec_path) == ""
    assert get_secret("schwab_client_id", path=sec_path) == ""
    assert chain.verify_chain()["valid"] is True
    assert any(
        e["event"] == "VAULT_BRUTE_FORCE_LOCKED" and e["severity"] == "CRITICAL"
        for e in chain.recent_entries()
    )

    # 冷却结束后使用离线恢复密钥 + 新 TOTP 可恢复，且原实盘 API 密钥未被本地爆破删除
    virtual_now[0] += 3605.0
    rc_recover = cli_main([
        "resume",
        "--totp", compute_totp(totp_secret, timestamp=virtual_now[0]),
        "--pqkey", rk,
        "--secrets-path", str(sec_path),
        "--kill-path", str(ks_path),
    ])
    assert rc_recover == 0
    assert not is_kill_switch_active(ks_path)
    assert get_secret("binance_api_key", path=sec_path) == "bnc-live-key-0001"
    capsys.readouterr()


def test_cli_resume_and_live_with_valid_mfa_and_health_check(tmp_path: Path, monkeypatch, capsys) -> None:
    sec_path, ks_path, cfg_path, audit_path = _isolate_global_security_paths(monkeypatch, tmp_path)
    base_ts = float(int(time.time() // 30) * 30 + 5)
    virtual_now = [base_ts]
    monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: virtual_now[0])
    monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: virtual_now[0])
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)

    # A. 未注册金库：cmd_health 安全项应通过（不破坏纯净环境）；resume 保持向后兼容
    enable_kill_switch("legacy_test", path=ks_path)
    assert cli_main(["resume", "--secrets-path", str(sec_path), "--kill-path", str(ks_path)]) == 0
    assert not is_kill_switch_active(ks_path)

    # B. 注册新金库并用 CLI kill -> resume（正确 TOTP + 密码）恢复
    totp_secret, rk = _enroll_test_vault(sec_path, virtual_ts=virtual_now[0])
    assert cli_main([
        "kill",
        "--secrets-path", str(sec_path),
        "--kill-path", str(ks_path),
        "--config-path", str(cfg_path),
    ]) == 0
    virtual_now[0] += 35.0
    rc_ok = cli_main([
        "resume",
        "--totp", compute_totp(totp_secret, timestamp=virtual_now[0]),
        "--password", "NeonGuard2026!Ok",
        "--secrets-path", str(sec_path),
        "--kill-path", str(ks_path),
    ])
    assert rc_ok == 0
    assert not is_kill_switch_active(ks_path)
    vault = get_vault_for_secrets_path(sec_path)
    assert vault.status(now=virtual_now[0])["sealed"] is False
    assert vault.status(now=virtual_now[0])["emergency_locked"] is False

    # 也支持 --pqkey 恢复
    assert cli_main([
        "kill",
        "--secrets-path", str(sec_path),
        "--kill-path", str(ks_path),
        "--config-path", str(cfg_path),
    ]) == 0
    virtual_now[0] += 35.0
    assert cli_main([
        "resume",
        "--totp", compute_totp(totp_secret, timestamp=virtual_now[0]),
        "--pqkey", rk,
        "--secrets-path", str(sec_path),
        "--kill-path", str(ks_path),
    ]) == 0
    assert not is_kill_switch_active(ks_path)

    # C. pquant live 门禁测试：mock check_live_gate 与 run
    save_runtime_config(UserRuntimeConfig(execution_mode="live", live_auto_trade_enabled=True), cfg_path)
    run_calls: list[tuple] = []
    monkeypatch.setattr("quant_system.__main__.check_live_gate", lambda **_kw: (True, "实盘闸门校验通过"))
    monkeypatch.setattr("quant_system.__main__.run", lambda *a, **kw: run_calls.append((a, kw)) or 0)

    # 封存金库后，无凭证启动 live 必须返回 2
    vault.seal_and_zeroize(emergency=False, reason="test_seal")
    assert cli_main(["live", "--secrets-path", str(sec_path)]) == 2
    assert len(run_calls) == 0

    # 传入有效 TOTP + 密码解封后成功进入 run("live", ...)
    virtual_now[0] += 35.0
    assert cli_main([
        "live",
        "--secrets-path", str(sec_path),
        "--totp", compute_totp(totp_secret, timestamp=virtual_now[0]),
        "--password", "NeonGuard2026!Ok",
    ]) == 0
    assert len(run_calls) == 1
    assert run_calls[0][0][0] == "live"

    # D. 未注册金库调用 live 必须拒绝并返回 2
    empty_sec = tmp_path / "empty_sub" / "app-secrets.dpapi"
    assert cli_main(["live", "--secrets-path", str(empty_sec)]) == 2
    assert len(run_calls) == 1

    # E. cmd_health 只读安全中心核验（含通过与篡改失败）
    monkeypatch.setattr("quant_system.runtime_config.load_runtime_config", lambda *_a, **_kw: UserRuntimeConfig(venue="binance", market_track="crypto_spot", llm_enabled=False))
    monkeypatch.setattr("quant_system.venues.factory.test_venue_connection", lambda *_a, **_kw: {"ok": True, "message": "mock ok"})
    monkeypatch.setattr("quant_system.llm.news.fetch_recent_headlines", lambda _s: ([{"title": "ok"}], None))
    monkeypatch.setattr("quant_system.engine.paper_validation.paper_progress", lambda: {"calendar_days": 90, "min_calendar_days": 90, "trading_days": 60, "min_trading_days": 60})
    capsys.readouterr()
    assert cmd_health() == 0
    out_ok = capsys.readouterr().out
    assert "【通过】零信任安全中心：" in out_ok
    assert "SHA-256 哈希链校验通过" in out_ok

    # 篡改审计链一行，cmd_health 必须返回 1 并报【失败】
    lines = audit_path.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[0])
    tampered["event"] = "TAMPERED_EVENT"
    lines[0] = json.dumps(tampered, ensure_ascii=False)
    audit_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert cmd_health() == 1
    out_bad = capsys.readouterr().out
    assert "【失败】零信任安全中心：" in out_bad


def test_console_repl_resume_protection(tmp_path: Path, monkeypatch) -> None:
    sec_path, ks_path, cfg_path, audit_path = _isolate_global_security_paths(monkeypatch, tmp_path)
    base_ts = float(int(time.time() // 30) * 30 + 5)
    virtual_now = [base_ts]
    monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: virtual_now[0])
    monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: virtual_now[0])

    totp_secret, _rk = _enroll_test_vault(sec_path, virtual_ts=virtual_now[0])
    outputs: list[str] = []
    console = QuantDeveloperConsole(
        config_path=cfg_path,
        secrets_path=sec_path,
        kill_switch_path=ks_path,
        input_fn=lambda _p: "exit",
        print_fn=outputs.append,
        use_rich=False,
    )
    assert console.execute_line("kill") == 0
    assert is_kill_switch_active(ks_path)
    vault = get_vault_for_secrets_path(sec_path)
    assert vault.status(now=virtual_now[0])["emergency_locked"] is True

    # 无参数 resume 必须拒绝
    assert console.execute_line("resume") == 2
    assert is_kill_switch_active(ks_path)

    # 正确双因子参数 resume <totp> <password> 成功解除
    virtual_now[0] += 35.0
    code = compute_totp(totp_secret, timestamp=virtual_now[0])
    assert console.execute_line(f"resume {code} NeonGuard2026!Ok") == 0
    assert not is_kill_switch_active(ks_path)
    assert vault.status(now=virtual_now[0])["emergency_locked"] is False

    # 再次 kill，连续 6 次错误参数触发非破坏性 3600s 防爆破严格锁定（金库完好保留）
    assert console.execute_line("kill") == 0
    for idx in range(1, 7):
        virtual_now[0] += 35.0
        assert console.execute_line(f"resume 000000 BadPass{idx}") == 2
    assert vault.is_enrolled() is True
    assert vault.status(now=virtual_now[0])["emergency_locked"] is True
    assert vault.status(now=virtual_now[0])["lockout_until"] >= virtual_now[0] + 3599.0
    assert is_kill_switch_active(ks_path)
    chain = TamperEvidentAuditChain(audit_path)
    assert chain.verify_chain()["valid"] is True
    assert any(e["event"] == "VAULT_BRUTE_FORCE_LOCKED" for e in chain.recent_entries())


def test_tradfi_runner_live_vault_seal_and_velocity_breaker(tmp_path: Path, monkeypatch, automatic_history) -> None:
    sec_path, ks_path, _cfg_path, audit_path = _isolate_global_security_paths(monkeypatch, tmp_path)
    market_open_dt = datetime(2026, 11, 19, 10, 30, tzinfo=ET)
    base_ts = float(int(market_open_dt.timestamp() // 30) * 30 + 5)
    virtual_now = [base_ts]
    now_dt = datetime.fromtimestamp(base_ts, tz=ET)
    monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: virtual_now[0])
    monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: virtual_now[0])

    totp_secret, _rk = _enroll_test_vault(sec_path, virtual_ts=virtual_now[0])
    vault = get_vault_for_secrets_path(sec_path)

    class _MockLiveBroker:
        def __init__(self) -> None:
            self.submitted: list[tuple] = []

        def submit_limit(self, symbol, side, qty, limit_price):
            self.submitted.append((symbol, side, qty, limit_price))
            return f"ord-{len(self.submitted)}"

    class _MockMarket:
        venue_id = "schwab"

        pass

    broker = _MockLiveBroker()
    cfg = Settings(mode="live", universe=("SPY",), strategy_mode="core_index", capital_usd=100.0, max_order_notional_usd=50.0)
    breaker = OrderVelocityBreaker(
        venue="tradfi",
        max_orders_per_minute=3,
        window_seconds=60.0,
        max_deviation_pct=3.0,
        kill_switch_path=ks_path,
        audit_chain=TamperEvidentAuditChain(audit_path),
    )
    runner = TradingRunner(
        mode="live",
        broker=broker,
        market_client=_MockMarket(),
        settings=cfg,
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=ks_path,
        secrets_path=sec_path,
        velocity_breaker=breaker,
        clock=lambda: now_dt,
    )
    q_spy = Quote("SPY", 100.0, 100.02, 100.01, now_dt)
    runner._cache_quotes({"SPY": q_spy})  # noqa: SLF001

    state = RiskState(
        now=now_dt,
        kill_switch_active=False,
        cash=100.0,
        positions={},
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"SPY": "green"},
        max_gross_leverage=1.0,
        gross_position_notional=0.0,
        account_equity=100.0,
    )
    intent = OrderIntent(symbol="SPY", side="BUY", quote=q_spy, desired_quantity=0.1, reason="test_entry")

    # 1. 金库封存时：TradFi live 委托必须被拦截，绝不调用 submit_limit
    vault.seal_and_zeroize(emergency=False, reason="test_sealed")
    runner._execute_intent(intent, state, now_dt, stopped_out=False)  # noqa: SLF001
    assert len(broker.submitted) == 0

    # 2. 解封金库后，连续下单超过 max_orders_per_minute=3 -> 第 4 笔触发熔断、激活 KILL_SWITCH 并紧急封存清零金库
    virtual_now[0] += 35.0
    vault.unseal(
        totp_code=compute_totp(totp_secret, timestamp=virtual_now[0]),
        auth_method="password",
        master_password="NeonGuard2026!Ok",
        now=virtual_now[0],
    )
    for _ in range(3):
        runner._execute_intent(intent, state, now_dt, stopped_out=False)  # noqa: SLF001
    assert len(broker.submitted) == 3

    runner._execute_intent(intent, state, now_dt, stopped_out=False)  # noqa: SLF001
    assert len(broker.submitted) == 3
    assert is_kill_switch_active(ks_path)
    v_st = vault.status(now=virtual_now[0])
    assert v_st["sealed"] is True
    assert v_st["emergency_locked"] is True
    chain = TamperEvidentAuditChain(audit_path)
    assert chain.verify_chain()["valid"] is True
    assert any(e["event"] == "RUNAWAY_ORDER_LOOP" and e["severity"] == "CRITICAL" for e in chain.recent_entries())

    # 3. 验证 KILL_SWITCH 激活时即使传入过期 state 仍拦截 BUY；解除急停后，paper 模式在金库封存下不受影响
    paper_broker = _MockLiveBroker()
    paper_runner = TradingRunner(
        mode="paper",
        broker=paper_broker,
        market_client=_MockMarket(),
        settings=Settings(mode="paper", universe=("SPY",), capital_usd=100.0),
        journal=Journal(tmp_path / "paper_logs"),
        status_path=tmp_path / "paper_status.json",
        kill_switch_path=ks_path,
        secrets_path=sec_path,
        clock=lambda: now_dt,
    )
    paper_runner._execute_intent(intent, state, now_dt, stopped_out=False)  # noqa: SLF001
    assert len(paper_broker.submitted) == 0
    disable_kill_switch(ks_path)
    assert vault.status(now=virtual_now[0])["sealed"] is True
    paper_runner._execute_intent(intent, state, now_dt, stopped_out=False)  # noqa: SLF001
    assert len(paper_broker.submitted) == 1


def test_transport_layer_hardened_tlsv12_parity(monkeypatch, tmp_path) -> None:
    # 1. 三所适配器默认构造均绑定 TLSv1.2+ 且启用证书与主机名校验
    bnc_f = BinanceFuturesClient()
    bnc_o = BinanceOptionsAndAlphaClient()
    bybit = BybitOmniAdapter()
    okx = OKXOmniAdapter()
    for client in (bnc_f, bnc_o, bybit, okx):
        ctx = client._ssl_context  # noqa: SLF001
        assert isinstance(ctx, ssl.SSLContext)
        assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2
        assert ctx.verify_mode == ssl.CERT_REQUIRED
        assert ctx.check_hostname is True

    # 2. 验证 make_json_transport urllib opener 路径正确挂载 ProxyHandler 与 HTTPSHandler(TLSv1.2+)
    built_handlers: list[list[object]] = []

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self, _n=-1):
            return b'{"serverTime": 1700000000000}'

    class _FakeOpener:
        def open(self, _req, timeout=10.0):
            return _FakeResp()

    def _fake_build_opener(*handlers):
        built_handlers.append(list(handlers))
        return _FakeOpener()

    pin = tmp_path / "market.pin"
    pin.write_text("http://127.0.0.1:7890")
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(pin))
    # 验证代理隧道和证书检查。
    monkeypatch.setattr("urllib.request.build_opener", _fake_build_opener)
    from quant_system.venues.base import open_url_live

    monkeypatch.setattr(
        "quant_system.venues.base.open_url_live",
        lambda req, **kw: open_url_live(req, **kw),
    )

    bnc_f_urllib = BinanceFuturesClient()
    res = bnc_f_urllib._public_request("/fapi/v1/time")  # noqa: SLF001
    assert res["serverTime"] == 1700000000000
    assert built_handlers
    last_h = built_handlers[-1]
    assert any(isinstance(h, urllib.request.ProxyHandler) for h in last_h)
    https_handlers = [h for h in last_h if isinstance(h, urllib.request.HTTPSHandler)]
    assert len(https_handlers) == 1
    assert https_handlers[0]._context.minimum_version >= ssl.TLSVersion.TLSv1_2  # noqa: SLF001

    # 3. 验证 ws_stream._open_tls_socket 使用 TLSv1.2+ SSLContext
    wrapped_ctxs: list[ssl.SSLContext] = []

    class _DummyRawSock:
        def sendall(self, data):
            assert data.startswith(b"CONNECT fstream.binance.com:443 HTTP/")

        def recv(self, size):
            return b"HTTP/1.1 200 OK\r\n\r\n"

        def close(self):
            pass

    class _DummySSLSock:
        def settimeout(self, _t):
            pass

    def _fake_wrap_socket(self, _sock, server_hostname=None):
        wrapped_ctxs.append(self)
        return _DummySSLSock()

    monkeypatch.setattr("quant_system.runtime_config.load_runtime_config", lambda: SimpleNamespace(http_proxy_url=""))
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    def connect(address, **kwargs):
        assert address == ("127.0.0.1", 7890)
        return _DummyRawSock()

    monkeypatch.setattr("socket.create_connection", connect)
    monkeypatch.setattr("ssl.SSLContext.wrap_socket", _fake_wrap_socket)

    feed = CryptoRealtimeFeed("binance", ["BTCUSDT"])
    feed._open_tls_socket("fstream.binance.com", 443)  # noqa: SLF001
    assert len(wrapped_ctxs) == 1
    assert wrapped_ctxs[0].minimum_version >= ssl.TLSVersion.TLSv1_2
    assert wrapped_ctxs[0].verify_mode == ssl.CERT_REQUIRED
    assert wrapped_ctxs[0].check_hostname is True
