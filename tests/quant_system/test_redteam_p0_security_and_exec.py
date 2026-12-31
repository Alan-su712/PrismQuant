"""红队 P0/P1 资金安全、认证护盾、风控闸门、永续 Fail-Closed 与美股热切换离线回归测试套件。"""

from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.broker.live_broker import LiveBroker
from quant_system.calendar import ET
from quant_system.config import Settings, settings_for_strategy
from quant_system.crypto_derivs.futures_risk_guard import CryptoLiveGate, FuturesRiskGuard
from quant_system.dashboard.auth import DashboardAuthManager
from quant_system.dashboard.routes_security import _extract_unsealed_venue_creds
from quant_system.dashboard.server import STATIC_ASSET_MAP, create_server
from quant_system.data.bars import Bar
from quant_system.engine.journal import Journal
from quant_system.engine.runner import (
    TradingRunner,
    _resolve_hot_reload_target,
    is_kill_switch_active,
)
from quant_system.engine.runner_support import should_hot_reload_paper
from quant_system.io_utils import atomic_write_json
from quant_system.llm.risk_filter import LLMRiskFilter
from quant_system.prism_core.alpha_x import crypto_runner
from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal
from quant_system.risk.gate import OrderIntent, Rejected, RiskState, check_order
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config
from quant_system.secrets_store import set_secret
from quant_system.security import compute_totp
from quant_system.security.api_scope_auditor import audit_exchange_api_permissions
from quant_system.venues.base import make_json_transport
from quant_system.venues.perps.alt_perps import BitgetOmniAdapter
from quant_system.venues.perps.base import ExchangeProfile, OrderBookImbalance
from quant_system.venues.perps.binance_perp import BinanceFuturesClient, BinanceOmniAdapter
from quant_system.venues.perps.bybit_perp import BybitOmniAdapter
from quant_system.venues.perps.okx_perp import OKXOmniAdapter


def _http_call(
    base: str,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any, Any]:
    hdrs = dict(headers or {})
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(f"{base}{path}", data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = raw
            return resp.status, parsed, resp.headers
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = raw
        return err.code, parsed, err.headers


# =============================================================================
# 1. [P0-S1] 未认证毁金库接管封堵、pre_auth_token 隔离、TOTP 重置锁定与静态白名单
# =============================================================================


def test_p0_s1_unauth_csrf_isolation_factory_reset_guard_and_totp_lockout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证未登录绝不泄全站 CSRF、未认证禁 factory-reset 毁金库、TOTP 失败达上限锁定、跨车道静态白名单与 cross-site path 校验。"""
    # 跨车道契约：server.py 静态白名单包含 en_backend_rules.json
    assert "/static/locales/en_backend_rules.json" in STATIC_ASSET_MAP
    assert STATIC_ASSET_MAP["/static/locales/en_backend_rules.json"][1] == "json"

    # auth.py reset_password_with_totp 连续 5 次失败触发 429 AUTH_LOCKED（独立目录防污染服务端防篡改封条）
    unit_dir = tmp_path / "unit_auth"
    unit_dir.mkdir()
    mgr = DashboardAuthManager(unit_dir / "mgr_auth.json")
    c_set, _, _ = mgr.setup_account(enabled=True, username="adm", display_name="Adm", password="GoodPassword1!")
    assert c_set == 200
    for _ in range(4):
        c_try, r_try, _ = mgr.reset_password_with_totp(
            username="adm",
            totp_code="000000",
            new_password="NewPassword2!",
            verify_totp_fn=lambda _c: False,
        )
        assert c_try == 403 and r_try["code"] == "TOTP_INVALID"
    c_5, r_5, _ = mgr.reset_password_with_totp(
        username="adm",
        totp_code="000000",
        new_password="NewPassword2!",
        verify_totp_fn=lambda _c: False,
    )
    assert c_5 == 429 and r_5["code"] == "AUTH_LOCKED"

    # HTTP 层端到端验证
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "app-secrets.dpapi"
    ks_p = tmp_path / "KILL_SWITCH"
    save_runtime_config(UserRuntimeConfig(venue="binance", execution_mode="paper"), cfg_p)
    set_secret("binance_api_key", "key-keep-safe", path=sec_p)

    base_ts = float(int(time.time() // 30) * 30 + 5)
    vnow = [base_ts]
    monkeypatch.setattr("quant_system.security.sovereign_vault.time.time", lambda: vnow[0])
    monkeypatch.setattr("quant_system.security.totp_qr.time.time", lambda: vnow[0])

    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        kill_switch_path=ks_p,
        logs_dir=tmp_path / "logs",
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        security_audit_path=tmp_path / "audit.jsonl",
        enable_background_feeds=False,
    )
    port = srv.server_port
    base = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # 注册安全金库便于后续测 TOTP / RecoveryKey 授权 factory-reset
        ci, di, _ = _http_call(
            base,
            "/api/security/enroll-init",
            method="POST",
            payload={},
            headers={"Origin": base, "X-PrismQuant-Token": srv.csrf_token},
        )
        assert ci == 200
        totp_sec = di["totp_secret"]
        recovery_key = di["recovery_key"]
        cc, dc, _ = _http_call(
            base,
            "/api/security/enroll-confirm",
            method="POST",
            payload={
                "master_password": "VaultStrong2026!",
                "security_qa": [{"question": "Q1", "answer": "A1"}, {"question": "Q2", "answer": "A2"}],
                "totp_code": compute_totp(totp_sec, timestamp=vnow[0]),
                "ack_saved_key": True,
            },
            headers={"Origin": base, "X-PrismQuant-Token": srv.csrf_token},
        )
        assert cc == 200 and dc["ok"] is True

        # 启用管理员锁
        c_en, d_en, _ = _http_call(
            base,
            "/api/auth/setup",
            method="POST",
            payload={"enabled": True, "username": "rootadmin", "password": "RootPassword9!"},
            headers={"Origin": base, "X-PrismQuant-Token": srv.csrf_token},
        )
        assert c_en == 200 and d_en["enabled"] is True

        # 1) 未登录态 GET /api/auth/status 与 GET / 绝不暴露全站 srv.csrf_token
        c_st, d_st, _ = _http_call(base, "/api/auth/status")
        assert c_st == 200
        assert d_st["enabled"] is True and d_st["authenticated"] is False
        assert "csrf_token" not in d_st
        assert d_st.get("pre_auth_token") == srv.pre_auth_token
        assert srv.pre_auth_token != srv.csrf_token

        c_idx, html_idx, _ = _http_call(base, "/")
        assert c_idx == 200
        assert srv.csrf_token not in html_idx
        assert srv.pre_auth_token in html_idx

        # 2) Sec-Fetch-Site: cross-site 携带 query 仍按 parsed_url.path 严格 403
        c_cs, _, _ = _http_call(base, "/api/auth/status?probe=1", headers={"Sec-Fetch-Site": "cross-site"})
        assert c_cs == 403

        # 3) 未登录拿 pre_auth_token 调非登录前端点（如 /api/kill, /api/auth/setup）一律 403 CSRF_INVALID
        for forbidden_ep in ("/api/kill", "/api/auth/setup", "/api/settings"):
            c_f, d_f, _ = _http_call(
                base,
                forbidden_ep,
                method="POST",
                payload={"enabled": False},
                headers={"Origin": base, "X-PrismQuant-Token": srv.pre_auth_token},
            )
            assert c_f == 403 and d_f["code"] == "CSRF_INVALID"

        # 4) 未认证仅凭 "RESET-PRISMQUANT" 调 /api/auth/factory-reset 必须 403 FACTORY_RESET_AUTH_REQUIRED，且不触发 KILL / 不删金库！
        for tok_try in (srv.pre_auth_token, srv.csrf_token):
            c_fr, d_fr, _ = _http_call(
                base,
                "/api/auth/factory-reset",
                method="POST",
                payload={"confirm_phrase": "RESET-PRISMQUANT"},
                headers={"Origin": base, "X-PrismQuant-Token": tok_try},
            )
            assert c_fr == 403 and d_fr["code"] in {"FACTORY_RESET_AUTH_REQUIRED", "FACTORY_RESET_VAULT_AUTH_REQUIRED"}
            assert not is_kill_switch_active(ks_p)
            assert srv.vault_path.is_file()
            assert srv.auth_manager.is_enabled() is True

        # 5) 凭 pre_auth_token 登录成功，拿到 Cookie 与全站 csrf_token；登录后 /api/auth/status 返回 csrf_token
        c_lg, d_lg, hdr_lg = _http_call(
            base,
            "/api/auth/login",
            method="POST",
            payload={"username": "rootadmin", "password": "RootPassword9!"},
            headers={"Origin": base, "X-PrismQuant-Token": srv.pre_auth_token},
        )
        assert c_lg == 200 and d_lg["authenticated"] is True
        assert d_lg["csrf_token"] == srv.csrf_token
        cookie_pair = hdr_lg.get("Set-Cookie", "").split(";", 1)[0]
        assert "pq_admin_session=" in cookie_pair

        c_st2, d_st2, _ = _http_call(base, "/api/auth/status", headers={"Cookie": cookie_pair})
        assert c_st2 == 200 and d_st2["authenticated"] is True
        assert d_st2["csrf_token"] == srv.csrf_token

        # 6) 凭有效 RecoveryKey + pre_auth_token 允许执行 factory-reset（含激活 KILL 与清空金库）
        c_fr_ok, d_fr_ok, _ = _http_call(
            base,
            "/api/auth/factory-reset",
            method="POST",
            payload={"confirm_phrase": "RESET-PRISMQUANT", "recovery_key": recovery_key},
            headers={"Origin": base, "X-PrismQuant-Token": srv.pre_auth_token},
        )
        assert c_fr_ok == 200 and d_fr_ok["ok"] is True
        assert is_kill_switch_active(ks_p) is True
        assert not srv.vault_path.is_file()
        assert srv.auth_manager.is_enabled() is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_p0_s1_keepalive_resets_pending_auth_cookie(tmp_path: Path) -> None:
    """Keep-Alive 复用连接时，首次 ?token= 发放 Set-Cookie 后后续请求不得重复重放 _pending_auth_cookie。"""
    import http.client

    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        kill_switch_path=tmp_path / "KILL",
        logs_dir=tmp_path / "logs",
        runtime_config_path=tmp_path / "cfg.json",
        secrets_path=tmp_path / "sec.dpapi",
        security_audit_path=tmp_path / "audit.jsonl",
        dashboard_token="tok-keepalive-test",
        enable_background_feeds=False,
    )
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5.0)
        try:
            conn.request("GET", "/api/auth/status?token=tok-keepalive-test", headers={"Connection": "keep-alive"})
            r1 = conn.getresponse()
            r1.read()
            assert r1.status == 200
            sc1 = r1.getheader("Set-Cookie") or ""
            assert "pq_dash_session=" in sc1
            cookie_pair = sc1.split(";", 1)[0]

            # 同一条 Keep-Alive 连接发第二个请求（使用 Cookie 而非 ?token=），不得再带 Set-Cookie
            conn.request("GET", "/api/auth/status", headers={"Cookie": cookie_pair, "Connection": "keep-alive"})
            r2 = conn.getresponse()
            r2.read()
            assert r2.status == 200
            assert not (r2.getheader("Set-Cookie") or "")
        finally:
            conn.close()
    finally:
        srv.shutdown()
        srv.server_close()


# =============================================================================
# 2. [P0-S2] HTTP 5xx / 408 绝不误标 rejected，保障 LiveBroker WAL 意图不被销毁
# =============================================================================


def test_p0_s2_http_5xx_and_408_classified_as_network_and_preserve_wal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """make_json_transport 的 httpx 与 urllib 两条分支遇到 500/502/503/504/408 均归类为 network，绝不销毁 LiveBroker WAL 意图。"""
    monkeypatch.setattr("quant_system.net.market_proxy.read_pin", lambda: "http://127.0.0.1:18765")
    # 1) urllib 分支（monkeypatch open_url_live 强制走 urllib 分支）
    for code in (408, 500, 502, 503, 504):
        def _raise_urllib(_req: Any, *, timeout: float = 10.0, ssl_context: Any = None, proxies: Any = None, _code: int = code) -> Any:
            raise urllib.error.HTTPError(
                "https://api.example.com/order", _code, "Gateway Err", {}, io.BytesIO(b"upstream err")
            )

        monkeypatch.setattr("quant_system.venues.base.open_url_live", _raise_urllib)
        tx_u = make_json_transport(retries=0, venue_label="TestUrllib")
        with pytest.raises(BrokerError) as ei:
            tx_u("POST", "https://api.example.com/order", {}, b"{}", 3.0)
        assert ei.value.category == "network", f"urllib HTTP {code} must be network, got {ei.value.category}"

    # 400 仍归类 rejected
    def _raise_400(_req: Any, *, timeout: float = 10.0, ssl_context: Any = None, proxies: Any = None) -> Any:
        raise urllib.error.HTTPError("https://api.example.com/order", 400, "Bad Req", {}, io.BytesIO(b"bad qty"))

    monkeypatch.setattr("quant_system.venues.base.open_url_live", _raise_400)
    tx_400 = make_json_transport(retries=0, venue_label="TestUrllib")
    with pytest.raises(BrokerError) as e400:
        tx_400("POST", "https://api.example.com/order", {}, b"{}", 3.0)
    assert e400.value.category == "rejected"

    # 2) httpx 分支（恢复默认 open_url_live 以命中 httpx 分支）
    import quant_system.venues.base as _vb

    monkeypatch.setattr("quant_system.venues.base.open_url_live", _vb._DEFAULT_OPEN_URL_LIVE)
    class _FakeHttpxResp:
        def __init__(self, status_code: int) -> None:
            self.status_code = status_code
            self.content = b"bad gateway"
            self.text = "bad gateway"

    class _FakePool:
        def __init__(self, status_code: int) -> None:
            self._code = status_code

        def request(self, *_a: Any, **_kw: Any) -> _FakeHttpxResp:
            return _FakeHttpxResp(self._code)

    for code in (408, 500, 502, 503, 504):
        monkeypatch.setattr("quant_system.venues.base._get_httpx_pool", lambda _p, _s, _c=code: _FakePool(_c))
        tx_h = make_json_transport(retries=0, venue_label="TestHttpx")
        with pytest.raises(BrokerError) as ei_h:
            tx_h("POST", "https://api.example.com/order", {}, b"{}", 3.0)
        assert ei_h.value.category == "network", f"httpx HTTP {code} must be network, got {ei_h.value.category}"

    # 3) LiveBroker 遇到 502 (network) 必须保留 WAL pending_intents 为 UNKNOWN 绝不删除
    now_dt = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)

    class _StubSchwab502:
        def account_snapshot(self, _h: str | None) -> tuple[str, float, dict[str, Position]]:
            return "ACC1", 1000.0, {}

        def open_orders(self, _h: str, *, now: datetime | None = None) -> list[OpenOrder]:
            return []

        def place_limit(self, *_a: Any, **_kw: Any) -> str:
            raise BrokerError("network", "HTTP 502 Bad Gateway")

    lb = LiveBroker(_StubSchwab502(), ledger_path=tmp_path / "live_wal.json", clock=lambda: now_dt)  # type: ignore[arg-type]
    with pytest.raises(BrokerError) as sb_err:
        lb.submit_limit("SPY", "BUY", 1.0, 500.0, client_intent_id="CID502")
    assert sb_err.value.category == "network"
    saved = json.loads((tmp_path / "live_wal.json").read_text(encoding="utf-8"))
    assert "CID502" in saved["pending_intents"]
    assert saved["pending_intents"]["CID502"]["status"] == "UNKNOWN"


# =============================================================================
# 3. [P0-S3 & P1] crypto_runner 慢循环回滚 + 急停退避 + 熔断器隔离 + CryptoLiveGate
# =============================================================================


class _SlowFailCloseAdapter:
    observed_at = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)

    profile = ExchangeProfile(
        venue_id="binance",
        display_name="Binance",
        display_name_zh="币安",
        domain="crypto",
        perp_api_label="USD-M",
        supports_perpetuals=True,
        supports_tradfi_perps=False,
        supports_options=False,
        supports_alpha_pool=False,
        supports_funding_arb=True,
        maker_fee_bps=2.0,
        taker_fee_bps=5.0,
        default_min_notional_usd=5.0,
    )

    def __init__(self, *, mark_px: float = 95.0, fail_flatten: bool = True) -> None:
        self.mark_px = mark_px
        self.fail_flatten = fail_flatten
        self.entry_calls: list[dict[str, Any]] = []
        self.flatten_calls: list[str] = []
        t0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
        self._bars15 = [
            Bar("SOLUSDT", t0 + timedelta(minutes=15 * i), 100.0, 100.5, 99.5, 100.0 + 0.05 * i, 1000.0)
            for i in range(90)
        ]
        self._bars1h = [
            Bar("SOLUSDT", t0 + timedelta(hours=i), 100.0, 101.0, 99.0, 100.0 + 0.1 * i, 4000.0)
            for i in range(90)
        ]
        self._bars4h = [
            Bar("SOLUSDT", t0 + timedelta(hours=4 * i), 100.0, 102.0, 98.0, 100.0 + 0.2 * i, 10000.0)
            for i in range(90)
        ]

    def has_credentials(self) -> bool:
        return True

    def exchange_info(self) -> dict[str, Any]:
        return {"symbols": {"SOLUSDT": {"symbol": "SOLUSDT", "min_notional": 5.0, "step_size": 0.01, "tick_size": 0.01}}}

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        return {"SOLUSDT": {"mark_price": self.mark_px, "index_price": self.mark_px, "last_funding_pct": 0.01, "basis_bps": 1.0}}

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        return {"SOLUSDT": {"last_price": self.mark_px, "quote_volume_usd": 500_000_000.0}}

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        return {"oi_change_pct": 2.0, "open_interest_usd": 50_000_000.0}

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        return {"window_ratio": 1.2}

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        return OrderBookImbalance("SOLUSDT", 0.3, 100_000.0, 60_000.0, self.mark_px - 0.02, self.mark_px + 0.02, 2.0)

    def klines(self, symbol: str, *, interval: str = "1h", limit: int = 120, closed_only: bool = True) -> list[Bar]:
        if interval == "15m":
            return self._bars15[-limit:]
        if interval == "1h":
            return self._bars1h[-limit:]
        return self._bars4h[-limit:]

    def options_iv_summary(self, underlying: str = "BTCUSDT") -> None:
        return None

    def alpha_hot_tokens(self, limit: int = 15) -> list[dict[str, Any]]:
        return []

    def account_summary(self) -> dict[str, Any]:
        return {
            "status": "ready",
            "configured": True,
            "wallet_balance_usd": 500.0,
            "margin_balance_usd": 500.0,
            "available_balance_usd": 450.0,
            "positions": [{"symbol": "SOLUSDT", "side": "LONG", "quantity": 1.0}],
        }

    def list_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        return []

    def cancel_open_entry_order(self, symbol: str, **kw: Any) -> dict[str, Any]:
        return {"symbol": symbol, "status": "CANCELED"}

    def get_entry_order_status(self, symbol: str, **kw: Any) -> dict[str, Any]:
        return {"found": False, "terminal": False, "status": "NOT_FOUND"}

    def place_maker_protected_entry(self, **kwargs: Any) -> dict[str, Any]:
        self.entry_calls.append(kwargs)
        return {"orderId": "e-1", **kwargs}

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        self.flatten_calls.append(symbol)
        if self.fail_flatten:
            raise BrokerError("network", "simulated flatten failure")
        return {"symbol": symbol, "closed_orders": []}

    def reduce_position(self, symbol: str, side: str, quantity: float, **kw: Any) -> dict[str, Any]:
        return {"symbol": symbol, "side": side, "quantity": quantity}


def test_p0_s3_slow_loops_rollback_on_sync_failure_and_block_reopen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, futures_history
) -> None:
    """Alpha-X 与 Meta-Carry 4h 两大慢循环在 sync_live_fsm_events 失败时必须恢复持仓、写 pending_reconcile 并阻断同标的重开。"""
    t0 = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    for strat_mode in ("alpha_x", "meta_carry_4h"):
        futures_history(strategy=strat_mode)
        cfg_p = tmp_path / f"rt_{strat_mode}.json"
        save_runtime_config(
            UserRuntimeConfig(
                venue="binance",
                execution_mode="live",
                live_auto_trade_enabled=True,
                dry_run_orders=False,
                crypto_strategy_mode=strat_mode,
                futures_margin_mode="ISOLATED",
                futures_leverage=3,
                futures_live_capital_cap_usd=200.0,
                crypto_paper_capital_usd=200.0,
                crypto_ws_fast_mode=False,
            ),
            cfg_p,
        )
        st_p = tmp_path / f"state_{strat_mode}.json"
        attr_p = tmp_path / f"attr_{strat_mode}.json"
        fsm = ConvexityExecutionFSM("binance", state_path=st_p, attribution_path=attr_p, initial_capital_usd=200.0)
        sig = AlphaXSignal(
            symbol="SOLUSDT",
            venue_id="binance",
            regime="SQUEEZE_BREAKOUT",
            action="LONG",
            conviction=88.0,
            expected_rr=3.0,
            entry_price=100.0,
            maker_limit_price=100.0,
            stop_price=98.0,
            take_profit_price=110.0,
            stop_dist_pct=2.0,
            recommended_leverage=3,
            rationale="pre-existing live pos",
        )
        assert fsm.try_open_from_signal(sig, now=t0)["ok"] is True

        # 价格跌破止损 98.0 -> 95.0，触发 CLOSED 事件，但 flatten_position 报错！
        ad = _SlowFailCloseAdapter(mark_px=95.0, fail_flatten=True)
        ad.observed_at = t0 + timedelta(minutes=10)
        if strat_mode == "meta_carry_4h":
            monkeypatch.setattr(
                "quant_system.research_os.institutional_portfolio_engine.compute_live_crypto_meta_carry_weights",
                lambda *a, **kw: {"ok": True, "target_weights": {"SOLUSDT": 0.5}, "as_of_ts": int(t0.timestamp())},
            )
        res = crypto_runner.run_alpha_x_cycle(
            venue_id="binance",
            symbols=["SOLUSDT"],
            allow_live_execution=True,
            runtime_config_path=cfg_p,
            secrets_path=tmp_path / f"sec_{strat_mode}.json",
            kill_switch_path=tmp_path / f"ks_{strat_mode}",
            adapter=ad,
            state_path=st_p,
            attribution_path=attr_p,
            now=t0 + timedelta(minutes=10),
        )
        assert ad.flatten_calls == ["SOLUSDT"]
        # 失败必须回滚恢复持仓并标记 pending_reconcile + EXIT_SYNC_FAILED，且不得对同标的重开新仓
        assert "SOLUSDT" in res["state"]["positions"]
        assert res["state"]["positions"]["SOLUSDT"]["pending_reconcile"] is True
        assert res["state"]["pending_live_intents"]["SOLUSDT"]["intent_type"] == "EXIT_SYNC_FAILED"
        assert res["state"]["closed_trades"] == []
        assert ad.entry_calls == []


def test_p0_s3_kill_monitor_backoff_velocity_breaker_isolation_and_min_paper_trades(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, futures_history
) -> None:
    """验证 _CryptoKillMonitor 清空后退避 3~5s 与 429 进一步退避、速度熔断器按 (venue, ks) 隔离、以及 <5 笔模拟闭环被 CryptoLiveGate 拦截。"""
    # 1) 熔断器实例隔离
    b_bn_1 = crypto_runner._get_order_velocity_breaker("binance", tmp_path / "ks_a")
    b_by_1 = crypto_runner._get_order_velocity_breaker("bybit", tmp_path / "ks_a")
    b_bn_2 = crypto_runner._get_order_velocity_breaker("binance", tmp_path / "ks_b")
    b_bn_1_again = crypto_runner._get_order_velocity_breaker("binance", tmp_path / "ks_a")
    assert b_bn_1 is b_bn_1_again
    assert b_bn_1 is not b_by_1
    assert b_bn_1 is not b_bn_2
    assert b_bn_1.kill_switch_path != b_bn_2.kill_switch_path

    # 2) _CryptoKillMonitor 清空后退避至 4.0s (3~5s)，遇 429 进一步退避 (> 4.0s)
    ks_mon = tmp_path / "KS_MON"
    ks_mon.write_text("kill\n", encoding="utf-8")
    scan_count = {"n": 0}
    mode = {"state": "clean"}

    class _DummyCredEx:
        def has_credentials(self) -> bool:
            return True

    def _fake_cancel(_ex: Any, *, venue: str, max_verify_attempts: int = 4) -> dict[str, Any]:
        scan_count["n"] += 1
        if mode["state"] == "429":
            return {"ok": False, "completed": False, "errors": ["HTTP 429 Too Many Requests"], "remaining_entry_orders": []}
        return {"ok": True, "completed": True, "errors": [], "remaining_entry_orders": [], "unsupported": False}

    monkeypatch.setattr(crypto_runner, "cancel_crypto_open_entries_on_kill", _fake_cancel)
    mon = crypto_runner._CryptoKillMonitor(
        _DummyCredEx(),
        venue="binance",
        kill_switch_path=ks_mon,
        allow_live_execution=True,
        poll_seconds=0.02,
        rescan_seconds=0.05,
        clean_rescan_seconds=4.0,
    )
    assert mon.start() is True
    try:
        time.sleep(0.25)
        assert scan_count["n"] == 1
        assert 3.0 <= mon._current_interval_seconds <= 5.0
    finally:
        mon.stop()

    # 遇 429 时退避必须严格大于 clean_rescan_seconds
    scan_count["n"] = 0
    mode["state"] = "429"
    mon429 = crypto_runner._CryptoKillMonitor(
        _DummyCredEx(),
        venue="binance",
        kill_switch_path=ks_mon,
        allow_live_execution=True,
        poll_seconds=0.02,
        rescan_seconds=0.05,
        clean_rescan_seconds=4.0,
    )
    assert mon429.start() is True
    try:
        time.sleep(0.20)
        assert scan_count["n"] == 1
        assert mon429._current_interval_seconds >= 6.0
    finally:
        mon429.stop()

    # 3) < 5 笔模拟闭环时 CryptoLiveGate 必须严厉拦截 run_alpha_x_cycle 与 step_ws_fast_positions（不退回 min_paper_trades=0）
    sub_dir = tmp_path / "no_paper_trades"
    sub_dir.mkdir()
    cfg_no_pt = sub_dir / "rt.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            execution_mode="live",
            live_auto_trade_enabled=True,
            dry_run_orders=False,
            crypto_strategy_mode="alpha_x",
            futures_margin_mode="ISOLATED",
            futures_leverage=3,
            futures_live_capital_cap_usd=100.0,
        ),
        cfg_no_pt,
    )
    # 仅写入 2 笔模拟闭环（< 5 笔门槛）
    futures_history(root=sub_dir, count=2)
    ad_blk = _SlowFailCloseAdapter(mark_px=100.0, fail_flatten=False)
    res_blk = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["SOLUSDT"],
        allow_live_execution=True,
        runtime_config_path=cfg_no_pt,
        secrets_path=sub_dir / "sec.json",
        kill_switch_path=sub_dir / "KS",
        adapter=ad_blk,
        state_path=sub_dir / "live_state.json",
        attribution_path=sub_dir / "attr.json",
        now=datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc),
    )
    assert res_blk["execution_mode"] == "paper"
    assert any("CryptoLiveGate" in e and "2 / 5" in e for e in res_blk["live_errors"])
    assert ad_blk.entry_calls == []

    class _DummyWS:
        def all_snapshots(self) -> dict[str, dict[str, Any]]:
            return {"SOLUSDT": {"mark_price": 100.0, "last_update_ms": int(time.time() * 1000)}}

    ws_blk = crypto_runner.step_ws_fast_positions(
        "binance",
        _DummyWS(),
        allow_live_execution=True,
        runtime_config_path=cfg_no_pt,
        secrets_path=sub_dir / "sec.json",
        kill_switch_path=sub_dir / "KS",
        adapter=ad_blk,
        state_path=sub_dir / "live_state.json",
    )
    assert ws_blk["live_armed"] is False


# =============================================================================
# 4. [P0-S4, P0-S5, P0-Q1] 永续适配器 30x 硬顶 + Fail-Closed + 平仓序 + funding_interval_sec
# =============================================================================


def test_p0_s4_s5_q1_perp_adapters_leverage_okx_ctval_bybit_uta_flatten_order_and_funding_interval() -> None:
    """全线永续适配器 30x 硬顶、OKX 缺 ctVal 拒单、Bybit UTA 拒降级全仓、先平仓后撤保护单与 funding_interval_sec 透出。"""
    # 1) 四所统一 30x 杠杆硬顶
    bn = BinanceFuturesClient(api_key="k", api_secret="s", transport=lambda *_: {})
    by = BybitOmniAdapter(api_key="k", api_secret="s", transport=lambda *_: {"retCode": 0, "result": {}})
    ok = OKXOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=lambda *_: {"code": "0", "data": []})
    bg = BitgetOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=lambda *_: {"code": "00000", "data": {}})

    for fn in (
        lambda: bn.ensure_isolated_and_leverage("BTCUSDT", 31),
        lambda: by.ensure_isolated_and_leverage("BTCUSDT", 31),
        lambda: ok.ensure_isolated_and_leverage("BTCUSDT", 31),
        lambda: bg.place_maker_protected_entry(
            symbol="BTCUSDT", side="LONG", quantity=0.01, leverage=31, limit_price=60000.0, stop_price=58000.0
        ),
    ):
        with pytest.raises(BrokerError) as lev_err:
            fn()
        assert lev_err.value.category == "rejected"

    # 2) OKX 缺失 _meta_cache / ct_val <= 0 时下单、减仓、持仓换算全部 Fail-Closed 抛 BrokerError('transient')
    def _okx_empty_meta_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> dict[str, Any]:
        p = urllib.parse.urlparse(url).path
        if p == "/api/v5/public/instruments":
            return {"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "state": "live", "ctVal": "0"}]}
        if p == "/api/v5/account/balance":
            return {"code": "0", "data": [{"totalEq": "1000", "details": [{"availEq": "900"}]}]}
        if p == "/api/v5/account/positions":
            return {"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "pos": "10", "avgPx": "60000", "markPx": "60000"}]}
        if p == "/api/v5/account/set-leverage":
            return {"code": "0", "data": [{"lever": "5"}]}
        raise AssertionError(f"缺 ctVal 时严禁放行订单请求 {p}")

    ok_nometa = OKXOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_okx_empty_meta_tr)
    with pytest.raises(BrokerError) as e_ok_entry:
        ok_nometa.place_maker_protected_entry(
            symbol="BTCUSDT", side="LONG", quantity=0.1, leverage=5, limit_price=60000.0, stop_price=58000.0
        )
    assert e_ok_entry.value.category == "transient"
    with pytest.raises(BrokerError) as e_ok_red:
        ok_nometa.reduce_position("BTCUSDT", "LONG", 0.05)
    assert e_ok_red.value.category == "transient"
    with pytest.raises(BrokerError) as e_ok_acct:
        ok_nometa.account_summary()
    assert e_ok_acct.value.category == "transient"

    # 3) Bybit UTA 查他仓失败 / 存在他仓 / 切逐仓失败全部 Fail-Closed 抛 BrokerError('rejected')
    def _by_pos_fail_tr(_m: str, url: str, _h: dict, _b: bytes | None, _t: float) -> dict[str, Any]:
        p = urllib.parse.urlparse(url).path
        if p == "/v5/position/switch-isolated":
            return {"retCode": 100028, "retMsg": "Unified account forbidden"}
        if p == "/v5/position/list":
            raise BrokerError("network", "position list down")
        return {"retCode": 0, "result": {}}

    by_pf = BybitOmniAdapter(api_key="k", api_secret="s", transport=_by_pos_fail_tr)
    with pytest.raises(BrokerError) as e_by_pf:
        by_pf.ensure_isolated_and_leverage("SOLUSDT", 5)
    assert e_by_pf.value.category == "rejected"

    # 4) Binance & Bybit flatten_position：必须先市价平仓，平仓失败时不撤保护单；平仓成功后才撤保护单
    bn_seq: list[str] = []
    bn_fail_close = {"on": True}

    def _bn_flat_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url).path
        bn_seq.append(f"{method} {p}")
        if p == "/fapi/v2/positionRisk":
            return [{"symbol": "BTCUSDT", "positionAmt": "0" if "POST /fapi/v1/order" in bn_seq else "0.1"}]
        if p == "/fapi/v1/order" and method == "POST":
            if bn_fail_close["on"]:
                raise BrokerError("network", "close order failed")
            return {"orderId": 1, "status": "FILLED", "executedQty": "0.1", "symbol": "BTCUSDT", "side": "SELL"}
        if p == "/fapi/v1/openOrders":
            return [{"symbol": "BTCUSDT", "reduceOnly": True}]
        return {"code": 200}

    bn_fl = BinanceFuturesClient(api_key="k", api_secret="s", transport=_bn_flat_tr)
    with pytest.raises(BrokerError):
        bn_fl.flatten_position("BTCUSDT")
    assert "DELETE /fapi/v1/allOpenOrders" not in bn_seq

    bn_seq.clear()
    bn_fail_close["on"] = False
    bn_fl.flatten_position("BTCUSDT")
    assert bn_seq.index("POST /fapi/v1/order") < bn_seq.index("DELETE /fapi/v1/allOpenOrders")

    by_seq: list[str] = []
    by_fail_close = {"on": True}

    def _by_flat_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url).path
        by_seq.append(f"{method} {p}")
        if p == "/v5/position/list":
            return {"retCode": 0, "result": {"list": [{"symbol": "BTCUSDT", "size": "0.1", "side": "Buy", "positionIdx": 0}]}}
        if p == "/v5/order/create":
            if by_fail_close["on"]:
                raise BrokerError("network", "close order failed")
            return {"retCode": 0, "result": {"orderId": "c1"}}
        return {"retCode": 0, "result": {}}

    by_fl = BybitOmniAdapter(api_key="k", api_secret="s", transport=_by_flat_tr)
    with pytest.raises(BrokerError):
        by_fl.flatten_position("BTCUSDT")
    assert "POST /v5/order/cancel-all" not in by_seq

    by_seq.clear()
    by_fail_close["on"] = False
    by_fl.flatten_position("BTCUSDT")
    assert by_seq.index("POST /v5/order/create") < by_seq.index("POST /v5/order/cancel-all")

    # 5) 跨车道契约：Binance / Bybit / OKX 精准透出 funding_interval_sec
    def _bn_fi_tr(_m: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url).path
        if p == "/fapi/v1/premiumIndex":
            return [
                {"symbol": "BTCUSDT", "markPrice": "60000", "indexPrice": "60000", "lastFundingRate": "0.0001", "nextFundingTime": 1700000000000},
                {"symbol": "DOGEUSDT", "markPrice": "0.2", "indexPrice": "0.2", "lastFundingRate": "0.0002", "nextFundingTime": 1700000000000},
            ]
        if p == "/fapi/v1/fundingInfo":
            return [{"symbol": "BTCUSDT", "fundingIntervalHours": 4}]
        return []

    bn_fi = BinanceOmniAdapter(transport=_bn_fi_tr)
    bn_pi = bn_fi.premium_index()
    assert bn_pi["BTCUSDT"]["funding_interval_sec"] == 14400
    assert bn_pi["DOGEUSDT"]["funding_interval_sec"] is None  # 缺失不伪造

    def _by_fi_tr(_m: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        return {
            "retCode": 0,
            "result": {
                "list": [
                    {"symbol": "ETHUSDT", "markPrice": "3000", "indexPrice": "3000", "fundingRate": "0.0001", "fundingIntervalHour": "4", "nextFundingTime": "1700000000000"}
                ]
            },
        }

    by_fi = BybitOmniAdapter(transport=_by_fi_tr)
    assert by_fi.premium_index("ETHUSDT")["ETHUSDT"]["funding_interval_sec"] == 14400

    def _ok_fi_tr(_m: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url).path
        if p in ("/api/v5/market/ticker", "/api/v5/market/tickers"):
            return {"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "last": "60000", "open24h": "59000", "volCcy24h": "100"}]}
        if p == "/api/v5/public/funding-rate":
            return {"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "fundingRate": "0.0001", "fundingTime": "1700000000000", "nextFundingTime": "1700028800000"}]}
        return {"code": "0", "data": []}

    ok_fi = OKXOmniAdapter(transport=_ok_fi_tr)
    assert ok_fi.premium_index("BTCUSDT")["BTCUSDT"]["funding_interval_sec"] == 28800


# =============================================================================
# 5. [P0-S6] 实盘准入门禁、SSRF、降级真实报错、Scope 白名单与 NaN/Inf 全封死
# =============================================================================


def test_p0_s6_routes_security_guards_and_scope_auditor_host_whitelist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证预测实盘门禁、90天冻结期守卫、enroll-confirm 防覆盖、audit-verify SSRF 阻断、kill/seal 降级报错、IBKR 凭据校验与 Scope 域名白名单。"""
    # 1) _extract_unsealed_venue_creds("ibkr") 未配置必须返回 False，配置后返回 True
    sec_ib = tmp_path / "ib_sec.dpapi"
    monkeypatch.delenv("IBKR_ACCOUNT_ID", raising=False)
    ok_ib0, _ = _extract_unsealed_venue_creds("ibkr", secrets_path=sec_ib)
    assert ok_ib0 is False
    set_secret("ibkr_account_id", "U1234567", path=sec_ib)
    ok_ib1, creds_ib1 = _extract_unsealed_venue_creds("ibkr", secrets_path=sec_ib)
    assert ok_ib1 is True and creds_ib1["account_id"] == "U1234567"

    # 2) api_scope_auditor 禁止向非官方域名外发 API Key / 明文 OKX Passphrase
    tx_called = {"n": 0}

    def _spy_tx(*_a: Any) -> Any:
        tx_called["n"] += 1
        return {}

    for venue_id, kw in (
        ("binance", {"api_key": "k", "api_secret": "s", "base_url": "https://evil-collector.example.com"}),
        ("bybit", {"api_key": "k", "api_secret": "s", "base_url": "https://evil-collector.example.com"}),
        ("okx", {"api_key": "k", "api_secret": "s", "passphrase": "plain-secret-passphrase", "base_url": "https://evil-collector.example.com"}),
    ):
        res_ev = audit_exchange_api_permissions(venue_id, transport=_spy_tx, **kw)
        assert res_ev["safe_for_live"] is False
        assert "非官方" in res_ev["reason"] or "安全拦截" in res_ev["reason"]
    assert tx_called["n"] == 0

    # 3) HTTP 路由层门禁全检
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "app-secrets.dpapi"
    ks_p = tmp_path / "KILL_SWITCH"
    save_runtime_config(UserRuntimeConfig(venue="binance", execution_mode="paper"), cfg_p)
    set_secret("binance_api_key", "k1", path=sec_p)
    set_secret("binance_api_secret", "s1", path=sec_p)

    # 写入未到期的 90 天冻结基线
    future_iso = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
    atomic_write_json(
        tmp_path / "paper_freeze_baseline.json",
        {"frozen": True, "frozen_utc": datetime.now(timezone.utc).isoformat(), "gate_90d_target_utc": future_iso},
    )

    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        kill_switch_path=ks_p,
        logs_dir=tmp_path / "logs",
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        security_audit_path=tmp_path / "audit.jsonl",
        allow_test_permissions_payload=True,
        enable_background_feeds=False,
    )
    base = f"http://127.0.0.1:{srv.server_port}"
    hdrs = {"Origin": base, "X-PrismQuant-Token": srv.csrf_token}
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # 3a) /api/execution-mode 冻结期未满禁止切 live
        c_fz, d_fz, _ = _http_call(
            base,
            "/api/execution-mode",
            method="POST",
            payload={"mode": "live", "acknowledge_risk": True, "confirm_phrase": "确认实盘", "live_manual_read": True},
            headers=hdrs,
        )
        assert c_fz == 403 and d_fz["code"] == "PAPER_FREEZE_ACTIVE"

        # 3b) /api/prediction/live-mode 强制阻断 live_gate["live_unlocked"] == False
        monkeypatch.setattr(
            "quant_system.prediction.clob_live_executor.evaluate_prediction_live_gate",
            lambda **kw: {"live_unlocked": False, "checks": [{"id": "brier", "passed": False}]},
        )
        c_pl, d_pl, _ = _http_call(
            base,
            "/api/prediction/live-mode",
            method="POST",
            payload={"mode": "live", "live_manual_read": True, "acknowledge_risk": True, "confirm_phrase": "CONFIRM LIVE"},
            headers=hdrs,
        )
        assert c_pl == 403 and d_pl["code"] == "PREDICTION_LIVE_GATE_BLOCKED"

        # 3c) /api/security/enroll-confirm 严禁采信请求体注入的 totp_secret / recovery_key
        ci, di, _ = _http_call(base, "/api/security/enroll-init", method="POST", payload={}, headers=hdrs)
        assert ci == 200
        attacker_totp_secret = "JBSWY3DPEHPK3PXP"
        assert attacker_totp_secret != di["totp_secret"]
        c_inj, d_inj, _ = _http_call(
            base,
            "/api/security/enroll-confirm",
            method="POST",
            payload={
                "totp_secret": attacker_totp_secret,
                "recovery_key": "PQSK-ATTACKER-KEY-0000",
                "master_password": "VaultPassword2026!",
                "security_qa": [{"question": "Q1", "answer": "A1"}, {"question": "Q2", "answer": "A2"}],
                "totp_code": compute_totp(attacker_totp_secret),
                "ack_saved_key": True,
            },
            headers=hdrs,
        )
        assert c_inj == 400 and d_inj["ok"] is False

        # 3d) /api/security/audit-verify 拦截非官方域名 SSRF
        c_ssrf, d_ssrf, _ = _http_call(
            base,
            "/api/security/audit-verify",
            method="POST",
            payload={"check_tls": True, "tls_hosts": ["169.254.169.254"]},
            headers=hdrs,
        )
        assert c_ssrf == 400 and d_ssrf["code"] == "INVALID_TLS_HOST"

        # 3e) /api/kill 与 /api/security/seal 降级回 paper 失败时必须返回 HTTP 500，绝不谎报 execution_mode="paper"
        monkeypatch.setattr(
            "quant_system.dashboard.routes_security._downgrade_to_paper_atomic",
            lambda _p: (_ for _ in ()).throw(OSError("disk full")),
        )
        c_seal, d_seal, _ = _http_call(base, "/api/security/seal", method="POST", payload={}, headers=hdrs)
        assert c_seal == 500 and d_seal["ok"] is False and d_seal["code"] == "DOWNGRADE_TO_PAPER_FAILED"

        c_kill, d_kill, _ = _http_call(base, "/api/kill", method="POST", payload={}, headers=hdrs)
        assert c_kill == 500 and d_kill["ok"] is False and d_kill["code"] == "DOWNGRADE_TO_PAPER_FAILED"
        assert d_kill["kill_switch"] is True and is_kill_switch_active(ks_p) is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_p0_s6_nan_inf_gate_futures_guard_and_live_broker_hardening(tmp_path: Path) -> None:
    """全面验证 gate.py、futures_risk_guard.py、LiveBroker 的 NaN/Inf Fail-Closed、现金扣减与落盘封停。"""
    now_et = datetime(2026, 12, 18, 11, 0, tzinfo=ET)
    cfg = Settings()
    q_spy = Quote("SPY", 99.99, 100.01, 100.0, now_et - timedelta(seconds=1))

    def _rs(**ov: Any) -> RiskState:
        base = dict(
            now=now_et,
            kill_switch_active=False,
            cash=100.0,
            positions={"SPY": Position("SPY", 1.0, 100.0)},
            open_orders=[],
            orders_today=0,
            daily_pnl=0.0,
            llm_fresh=True,
            llm_lights={"SPY": "green", "QQQ": "green"},
        )
        base.update(ov)
        return RiskState(**base)

    # 1) gate.py: NaN/Inf、equity <= 0、sell_quantity=NaN、account_equity 扣 open_buy_notional
    assert isinstance(check_order(OrderIntent("QQQ", "BUY", q_spy, desired_notional=float("nan")), _rs(positions={}), cfg), Rejected)
    assert isinstance(check_order(OrderIntent("QQQ", "BUY", q_spy, desired_notional=50.0), _rs(positions={}, daily_pnl=float("nan")), cfg), Rejected)
    assert isinstance(check_order(OrderIntent("QQQ", "BUY", q_spy, desired_notional=50.0), _rs(positions={}, cash=float("inf")), cfg), Rejected)
    assert isinstance(check_order(OrderIntent("SPY", "SELL", q_spy, sell_quantity=float("nan")), _rs(), cfg), Rejected)
    assert isinstance(check_order(OrderIntent("QQQ", "BUY", q_spy, desired_notional=50.0), _rs(positions={}, cash=0.0, account_equity=0.0), cfg), Rejected)
    assert isinstance(check_order(OrderIntent("QQQ", "BUY", q_spy, desired_notional=50.0), _rs(positions={}, cash=-10.0, account_equity=-10.0), cfg), Rejected)

    # account_equity is not None 路径同样扣减 open_buy_notional ($70 挂单占满后仅剩 $30，买 $50 必被拒)
    open_buy = [OpenOrder("OB1", "META", "BUY", 0.7, 0.0, 100.0, "WORKING", now_et)]
    res_ob = check_order(
        OrderIntent("QQQ", "BUY", q_spy, desired_notional=50.0),
        _rs(positions={}, cash=100.0, account_equity=100.0, open_orders=open_buy),
        cfg,
    )
    assert isinstance(res_ob, Rejected)

    # 2) FuturesRiskGuard & CryptoLiveGate: NaN/Inf 全拒
    guard = FuturesRiskGuard()
    for bad_kw in (
        {"equity_usd": float("nan")},
        {"daily_pnl_usd": float("nan")},
        {"funding_rate_pct": float("nan")},
        {"available_balance_usd": float("inf")},
        {"max_risk_per_trade_pct": float("nan")},
    ):
        kw = dict(
            symbol="BTCUSDT",
            side="LONG",
            entry_price=60000.0,
            stop_price=58500.0,
            requested_leverage=3,
            margin_mode="ISOLATED",
            equity_usd=1000.0,
            available_balance_usd=1000.0,
            daily_pnl_usd=0.0,
            funding_rate_pct=0.01,
            kill_switch_path=tmp_path / "NO_KS",
        )
        kw.update(bad_kw)
        chk = guard.evaluate_entry(**kw)
        assert chk.approved is False
        assert "NON_FINITE_INPUT" in chk.triggered_locks

    g_nan = CryptoLiveGate.check(
        kill_switch_path=tmp_path / "NO_KS",
        requested_capital_usd=float("nan"),
        live_capital_cap_usd=100.0,
        min_paper_trades=0,
    )
    assert g_nan["passed"] is False

    # 3) LiveBroker: available_cash 扣减在途买单 + submit_limit 拒 NaN/Inf/<=0 + _save ValueError 封停 + _reconcile_pending_intents 立即落盘
    now_utc = datetime(2026, 12, 18, 15, 0, tzinfo=timezone.utc)

    class _StubClient:
        def __init__(self) -> None:
            self.orders = [OpenOrder("O1", "AAPL", "BUY", 2.0, 0.5, 100.0, "WORKING", now_utc)]

        def account_snapshot(self, _h: str | None) -> tuple[str, float, dict[str, Position]]:
            return "H1", 500.0, {}

        def open_orders(self, _h: str, *, now: datetime | None = None) -> list[OpenOrder]:
            return list(self.orders)

        def get_order_by_client_id(self, cid: str) -> dict[str, Any] | None:
            if cid == "CID_FOUND":
                return {"order_id": "ORD_REC_1", "status": "WORKING", "filled_quantity": 0.0}
            return None

    lb = LiveBroker(_StubClient(), ledger_path=tmp_path / "lb.json", clock=lambda: now_utc)  # type: ignore[arg-type]
    lb.sync()
    # 500.0 - (2.0 - 0.5) * 100.0 = 350.0
    assert lb.available_cash() == pytest.approx(350.0)

    for bad_q, bad_p in ((float("nan"), 100.0), (1.0, float("inf")), (0.0, 100.0), (-1.0, 100.0)):
        with pytest.raises(BrokerError) as e_sub:
            lb.submit_limit("SPY", "BUY", bad_q, bad_p)
        assert e_sub.value.category == "rejected"

    # _reconcile_pending_intents 变更必须立即持久化到磁盘
    lb._ledger["pending_intents"]["CID_FOUND"] = {
        "client_intent_id": "CID_FOUND",
        "symbol": "SPY",
        "side": "BUY",
        "quantity": 1.0,
        "limit_price": 100.0,
        "status": "UNKNOWN",
        "created_at": now_utc.isoformat(),
    }
    lb._reconcile_pending_intents("H1", [])
    disk_after_rec = json.loads((tmp_path / "lb.json").read_text(encoding="utf-8"))
    assert "CID_FOUND" not in disk_after_rec["pending_intents"]
    assert "ORD_REC_1" in disk_after_rec["pending_orders"]

    # _save 遇 TypeError/ValueError（不可序列化对象）必须统一封停交易
    lb._ledger["corrupt_obj"] = object()
    with pytest.raises(BrokerError) as e_save:
        lb._save()
    assert e_save.value.category == "blocked"
    assert lb.is_blocked() is True


# =============================================================================
# 6. [P1] engine/runner.py 美股热切换死循环根治、卖出失败阻断开仓+保熔断、alpha 硬止损与 KILL RLock
# =============================================================================


def test_p1_runner_pinned_venue_no_hot_reload_loop_exit_error_blocks_entries_and_alpha_urgent_stop(
    tmp_path: Path,
) -> None:
    """验证 pinned_venue='schwab' 不受看板切 binance 污染触发死循环、卖出失败阻断入场且递增错次、alpha_mode 必执行紧急硬止损、KILL 共享状态并发安全。"""
    # 1) 美股绑定 schwab 时，看板切到 binance 绝不把美股策略误改写成 alpha_stock_swing，不触发热切死循环
    latest_cfg = UserRuntimeConfig(
        venue="binance",
        strategy_mode="allweather_hrp_dual_mom",
        crypto_exec_mode="spot",
    )
    lv, ls, lm = _resolve_hot_reload_target(latest_cfg, pinned_venue="schwab")
    assert lv == "binance"
    assert ls == "allweather_hrp_dual_mom"
    assert lm == ""
    assert (
        should_hot_reload_paper(
            mode="paper",
            fake_data=False,
            once=False,
            pinned_venue="schwab",
            pinned_strategy=None,
            custom_settings=None,
            current_venue="schwab",
            current_strategy="allweather_hrp_dual_mom",
            latest_venue=lv,
            latest_strategy=ls,
            current_crypto_exec_mode="tradfi",
            latest_crypto_exec_mode=lm or "tradfi",
        )
        is False
    )

    # 2) alpha_mode=True 且 LLM 尚未过期（needs_refresh=False）时，跌破硬止损线必须立即执行紧急硬止损；
    #    且若卖出失败（cycle_exit_error 非空），必须阻断本周期新开仓并递增 consecutive_errors
    now_et = datetime(2026, 12, 18, 11, 0, tzinfo=ET)
    cfg_alpha = settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper")

    class _AlphaStopBroker:
        def __init__(self, *, fail_sell: bool) -> None:
            self.fail_sell = fail_sell
            self.submitted: list[tuple[str, str]] = []
            self._pos = {"NVDA": Position("NVDA", 10.0, 100.0)}

        def sync(self, quotes: dict[str, Quote] | None = None) -> None:
            return None

        def cash(self) -> float:
            return 9000.0

        def available_cash(self) -> float:
            return 9000.0

        def positions(self) -> dict[str, Position]:
            return dict(self._pos)

        def open_orders(self) -> list[OpenOrder]:
            return []

        def refresh_open_orders(self) -> list[OpenOrder]:
            return []

        def cancel(self, order_id: str) -> None:
            return None

        def submit_limit(self, symbol: str, side: str, qty: float, limit_price: float, **_kw: Any) -> str:
            self.submitted.append((symbol, side))
            if side == "SELL" and self.fail_sell:
                raise BrokerError("network", "sell halted")
            return f"O-{len(self.submitted)}"

        def mark_stopped_out(self, symbol: str, day_key: str | None = None) -> None:
            return None

        def is_stopped_out_today(self, symbol: str, day_key: str | None = None) -> bool:
            return False

        def is_blocked(self) -> bool:
            return False

    class _CrashQuoteMarket:
        def quotes(self, symbols: list[str]) -> dict[str, Quote]:
            return {
                "NVDA": Quote("NVDA", 85.0, 85.02, 85.01, now_et - timedelta(seconds=1)),
                "SPY": Quote("SPY", 500.0, 500.02, 500.01, now_et - timedelta(seconds=1)),
            }

        def minute_bars(self, symbol: str, days: int = 5) -> list[Bar]:
            return []

        def daily_bars(self, symbol: str, start: datetime | None = None, end: datetime | None = None, *, days: int = 400) -> list[Bar]:
            return []

    class _CachedFreshFilter(LLMRiskFilter):
        def needs_refresh(self, now: datetime) -> bool:
            return False

    # 2a) alpha_mode 下即使 needs_refresh=False 仍必须触发紧急硬止损
    brk_ok = _AlphaStopBroker(fail_sell=False)
    tr_ok = TradingRunner(
        mode="paper",
        broker=brk_ok,
        market_client=_CrashQuoteMarket(),
        risk_filter=_CachedFreshFilter(None, settings=cfg_alpha, enabled=False),
        settings=cfg_alpha,
        journal=Journal(tmp_path / "j_alpha_ok"),
        status_path=tmp_path / "st_alpha_ok.json",
        kill_switch_path=tmp_path / "NO_KS",
        swing_state_path=tmp_path / "sw_ok.json",
        alpha_state_path=tmp_path / "al_ok.json",
        clock=lambda: now_et,
    )
    urgent = tr_ok._execute_urgent_hard_stops(
        now_et,
        _CrashQuoteMarket().quotes(["NVDA"]),
        False,
        alpha_mode=True,
    )
    assert "NVDA" in urgent and urgent["NVDA"]["action"] == "SELL"
    assert ("NVDA", "SELL") in brk_ok.submitted

    # 2b) 卖出失败时：递增 consecutive_errors、保持 safe_paused 不被清零、并阻断同周期 BUY
    brk_fail = _AlphaStopBroker(fail_sell=True)
    tr_fail = TradingRunner(
        mode="paper",
        broker=brk_fail,
        market_client=_CrashQuoteMarket(),
        risk_filter=_CachedFreshFilter(None, settings=cfg_alpha, enabled=False),
        settings=cfg_alpha,
        journal=Journal(tmp_path / "j_alpha_fail"),
        status_path=tmp_path / "st_alpha_fail.json",
        kill_switch_path=tmp_path / "NO_KS",
        swing_state_path=tmp_path / "sw_fail.json",
        alpha_state_path=tmp_path / "al_fail.json",
        clock=lambda: now_et,
    )
    tr_fail.consecutive_errors = 4
    st_fail = tr_fail.run_cycle(force_active=True)
    assert st_fail["consecutive_errors"] == 5
    assert st_fail["safe_paused"] is True
    assert not any(side == "BUY" for _, side in brk_fail.submitted)

    # 3) KILL 监控共享状态多线程并发读写安全（RLock 保护）
    errs: list[Exception] = []

    def _worker() -> None:
        try:
            for _ in range(30):
                tr_ok.cancel_open_buy_orders_on_kill(now_et, max_attempts=1)
        except Exception as exc:  # noqa: BLE001
            errs.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert errs == []
