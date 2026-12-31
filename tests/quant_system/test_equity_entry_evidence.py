"""只用临时账本和进程内传输，走完嘉信自动和手动订单的最后一次检查。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.broker.base import BrokerError, Quote
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.schwab_client import SchwabClient
from quant_system.config import Settings
from quant_system.dashboard import routes_trading_terminal as routes
from quant_system.engine import runner
from quant_system.risk.gate import OrderIntent, RiskState
from quant_system.trading_terminal import service


NOW = datetime(2024, 5, 9, 15, tzinfo=timezone.utc)
STAMP = NOW - timedelta(seconds=Settings.max_quote_age_s, milliseconds=-1)


@pytest.fixture
def local(tmp_path, monkeypatch):
    from quant_system import runtime_config as config
    monkeypatch.setattr(config, "DEFAULT_RUNTIME_CONFIG_PATH", tmp_path / "authorized.json")
    config.save_runtime_config(config.UserRuntimeConfig(execution_mode="live", live_auto_trade_enabled=True))
    sec = {"type": "CASH", "accountNumber": "demo", "currentBalances": {"cashAvailableForTrading": 100}, "positions": []}
    raw = {"symbol": "SPY", "assetMainType": "EQUITY", "realtime": True,
           "quote": {"bidPrice": 49.99, "askPrice": 50.01, "lastPrice": 50, "quoteTime": int(STAMP.timestamp() * 1000)}}
    ctx = SimpleNamespace(account=sec, raw=raw, now=NOW, stop=tmp_path / "stop", sent=[], phase="", waiting=False)

    def reply(data):
        return SimpleNamespace(status_code=200, json=lambda: data)

    def wait(phase):
        if ctx.phase == phase:
            ctx.now += timedelta(milliseconds=2)
        if phase == "limit":
            if ctx.phase == "downgrade":
                config.update_runtime_config_atomic(lambda _: {"execution_mode": "paper"})
            if ctx.phase == "edge":
                ctx.now += timedelta(milliseconds=1)
            if ctx.phase == "kill":
                ctx.stop.touch()

    def read(*args, **kw):
        wait("account")
        return reply({"securitiesAccount": sec})

    def orders(*args, **kw):
        ctx.waiting = True
        return reply([])

    def submit(account, order):
        assert account == "synthetic"
        ctx.sent.append(order)
        ctx.waiting = False
        return SimpleNamespace(status_code=201, headers={"Location": "/orders/123"})

    def client():
        if ctx.waiting:
            wait("client")
        return SimpleNamespace(
            get_account_numbers=lambda: reply([{"hashValue": "synthetic", "accountNumber": "demo"}]),
            get_account=read, get_orders_for_account=orders, place_order=submit,
            get_quotes=lambda symbols: reply({"SPY": raw}),
        )

    def clock():
        return ctx.now

    limiter = SimpleNamespace(acquire=lambda: wait("limit") if ctx.waiting else None)
    venue = SchwabClient(client_factory=client, clock=clock, rate_limiter=limiter)
    ctx.venue = venue
    ctx.broker = LiveBroker(venue, tmp_path / "local.json", clock=clock)
    # 行情端使用同一内存传输，禁止初始化真实登录。
    monkeypatch.setattr(SchwabClient, "_client", lambda self: client())
    monkeypatch.setattr(service, "_utc_now", clock)
    config.save_runtime_config(config.UserRuntimeConfig(venue="schwab"), tmp_path / "settings.json")
    monkeypatch.setattr(service, "TamperEvidentAuditChain", lambda: SimpleNamespace(append=lambda *a: None))
    vault = SimpleNamespace(status=lambda: {"enrolled": True, "sealed": False}, is_enrolled=lambda: True)
    terminal = service.TradingTerminalService(
        runtime_dir=tmp_path / "terminal", runtime_config_path=tmp_path / "settings.json", security_vault=vault,
        kill_switch_path=ctx.stop, live_ledger_path=tmp_path / "local.json", http_get=lambda *_: b"{}",
    )
    terminal._live_broker_factory = lambda path: ctx.broker
    ctx.terminal = terminal
    monkeypatch.setattr(service, "verified_paper_report",
                        lambda *a, **kw: {"paper_id": terminal._tradfi_paper.paper_scope()["paper_id"]})
    # 临时终端与路由共用同一条合成会话，显式通过手工交易授权后才测后续风控。
    from quant_system.dashboard.auth import AUTH_COOKIE_NAME

    ctx.headers = {"Cookie": AUTH_COOKIE_NAME + "=initial"}
    ctx.session_key = routes._session_key(SimpleNamespace(headers=ctx.headers))
    status, grant = terminal.set_manual_live(
        market="tradfi", enabled=True, session_key=ctx.session_key,
        session_check=lambda: True, live_confirmed=True, confirm_venue="schwab",
    )
    assert status == 200 and grant["live_safety"]["manual_enabled"]
    monkeypatch.setattr(runner, "get_vault_for_secrets_path", lambda *_: vault)
    monkeypatch.setattr(runner, "verified_paper_report", lambda *a: {"pass": True})
    ctx.engine = runner.TradingRunner(
        mode="live", broker=ctx.broker, market_client=venue, clock=clock,
        settings=Settings(mode="live", strategy_mode="core_index", capital_usd=100, universe=("SPY",)),
        journal=SimpleNamespace(record=lambda *a, **kw: None), status_path=tmp_path / "status.json",
        kill_switch_path=ctx.stop, swing_state_path=tmp_path / "swing.json", alpha_state_path=tmp_path / "alpha.json",
        velocity_breaker=SimpleNamespace(check_and_record_order=lambda *a, **kw: (True, "")),
    )
    snapshot = runner.auto_execution_snapshot("schwab", "core_index")
    assert snapshot is not None
    handle = runner._live_admission.set(("schwab", "core_index", tmp_path / "unused", {"pass": True}, snapshot))
    try:
        yield ctx
    finally:
        runner._live_admission.reset(handle)


def manual(ctx, **patch):
    replies = []
    body = dict(market="tradfi", venue="schwab", product_type="equity", symbol="SPY", side="BUY",
                mode="live", order_type="LIMIT", amount=1, limit_price=50.5, live_confirmed=True,
                confirm_symbol="SPY", client_intent_id="demo")
    handler = SimpleNamespace(headers=ctx.headers, _send_json=lambda data, code: replies.append(code))
    assert routes.handle_trading_terminal_post(
        handler, SimpleNamespace(_trading_terminal_service=ctx.terminal), "/api/terminal/order", {**body, **patch},
        session_check=lambda: True)
    return replies[0]


def automatic(ctx, *, stamp=STAMP, symbol="SPY"):
    quote = Quote(symbol, 49.99, 50.01, 50, stamp)
    state = RiskState(now=NOW, kill_switch_active=False, cash=100, positions={}, open_orders=[], orders_today=0,
                      daily_pnl=0, llm_fresh=True, llm_lights={"SPY": "green"})
    intent = OrderIntent("SPY", "BUY", quote, desired_notional=50, reason="test")
    try:
        return ctx.engine._execute_intent(intent, state, NOW, stopped_out=False)
    except BrokerError:
        return False


@pytest.mark.parametrize("entry", [automatic, manual])
@pytest.mark.parametrize("phase", ["fresh", "edge", "account", "client", "limit", "kill"])
def test_last_check_follows_client_and_throttle(local, entry, phase):
    local.phase = phase
    result = entry(local)
    expected = phase in {"fresh", "edge"}
    assert bool(local.sent) == expected
    assert (result is True or result == 200) == expected
    assert not local.broker.has_unresolved_intents()


@pytest.mark.parametrize("case", ["normal", "empty", "short", "round", "initial", "cash_only",
                                   "missing", "bad_quantity", "duplicate", "wrong_number", "over_cap"])
def test_current_account_is_independent_of_approval(local, case):
    sec = local.account
    sec["currentBalances"]["cashAvailableForTrading"] = {
        "empty": 0, "short": 50.49, "round": "50.49999999999999999",
    }.get(case, 50.5)
    row = {"instrument": {"symbol": "QQQ", "assetType": "EQUITY"}, "longQuantity": 1,
           "marketValue": 70, "averagePrice": 70}
    if case == "initial":
        sec["initialBalances"] = sec.pop("currentBalances")
    if case == "cash_only":
        sec["currentBalances"] = {"cashBalance": 100}
    if case == "missing":
        sec.pop("currentBalances")
    if case == "wrong_number":
        sec["accountNumber"] = "other"
    if case == "over_cap":
        sec["positions"] = [row]
    if case == "bad_quantity":
        sec["positions"] = [dict(row, longQuantity="?")]
    if case == "duplicate":
        sec["positions"] = [row, dict(row, longQuantity=0.01, marketValue=0.7)]
    result = manual(local)
    assert bool(local.sent) == (case == "normal") == (result == 200)


@pytest.mark.parametrize("field", [{"assetMainType": "OPTION"}, {"venue": "ibkr"}, {"product_type": "perpetual"},
                                   {"feed_source": "ibkr_l1"}, {"assetMainType": "EQUITY"}])
def test_manual_and_automatic_require_stock_evidence(local, field):
    local.raw.update(field)
    expected = field == {"assetMainType": "EQUITY"}
    manual(local)
    assert bool(local.sent) == expected
    assert bool(local.engine._fetch_quotes(["SPY"])[1]) == expected


@pytest.mark.parametrize("case", [
    "foreign", "unnamed", "claimed", "future", "wrong_symbol",
    "no_realtime", "matched",
])
def test_automatic_source_and_decision_time(local, case):
    if case == "foreign":
        local.engine.market = SimpleNamespace(venue_id="ibkr")
    if case == "unnamed":
        local.engine.market = SimpleNamespace()
    if case == "claimed":
        local.engine.market = SimpleNamespace(venue_id="schwab")
    if case == "no_realtime":
        local.raw.pop("realtime")
        assert not local.engine._fetch_quotes(["SPY"])[1]
        return
    stamp = NOW + timedelta(milliseconds=1) if case == "future" else STAMP
    automatic(local, stamp=stamp, symbol="QQQ" if case == "wrong_symbol" else "SPY")
    assert bool(local.sent) == (case == "matched")


@pytest.mark.parametrize("entry", [automatic, manual])
@pytest.mark.parametrize("case", ["foreign", "unnamed", "incomplete", "cancel", "get_order_status", "quotes"])
def test_live_account_must_match_and_support_order_management(local, entry, case):
    if case == "incomplete":
        # 同一对象只自报名称并代理发送，未声明查撤及实时行情能力。
        local.engine.market = local.broker._client = SimpleNamespace(
            venue_id="schwab", quotes=local.venue.quotes, account_snapshot=local.venue.account_snapshot,
            open_orders=local.venue.open_orders, place_limit=local.venue.place_limit,
        )
    elif case in {"foreign", "unnamed"}:
        local.venue.venue_id = "ibkr" if case == "foreign" else ""
    else:
        setattr(local.venue, case, None)
    reply = entry(local)
    assert (reply is False if entry is automatic else reply >= 400) and not local.sent


@pytest.mark.parametrize("side,limit,expected", [
    ("BUY", 50.506, 50.50), ("SELL", 50.501, 50.51),
    ("BUY", 0.99996, 0.9999), ("SELL", 0.99991, 1),
])
def test_manual_limit_and_quantity_conserve_user_terms(local, side, limit, expected):
    if side == "SELL":
        local.account["positions"] = [{"instrument": {"symbol": "SPY"}, "longQuantity": 2,
                                       "averagePrice": 1, "marketValue": 2}]
    code, preview = local.terminal.preview_order(
        market="tradfi", symbol="SPY", mode="live", side=side,
        size_mode="asset", amount=1.00009, limit_price=limit,
    )
    assert manual(local, side=side, limit_price=limit, amount=1.00009) == 200
    order, = local.sent
    assert float(order["price"]) == expected
    assert order["orderLegCollection"][0]["quantity"] == 1
    assert code == 200 and (preview["ref_price"], preview["qty"]) == (expected, 1)


@pytest.mark.parametrize("timeout", [True, False])
@pytest.mark.parametrize("offset", [-1, 0, 1, "ambiguous"])
@pytest.mark.parametrize("stage", ["limiter", "authorization"])
def test_schwab_matching_requires_provably_later_order(local, monkeypatch, offset, timeout, stage):
    """限流结束前及无法证明先后的同秒委托，在重启后仍不能归给本地意图。"""
    raw = local.venue._client()
    rows = []
    visible = not timeout

    def orders(*args, **kwargs):
        local.waiting = not local.sent
        return SimpleNamespace(status_code=200, json=lambda: list(rows) if visible else [])

    def wait(phase):
        if local.waiting and phase == stage:
            local.now += timedelta(seconds=2)
            local.waiting = False
        return True

    def send(account, spec):
        local.sent.append(local.now)
        for delay in ([0, 1] if offset == "ambiguous" else [offset]):
            rows.append({
                "orderId": str(98 + delay), "status": "WORKING", "quantity": 1, "filledQuantity": 0, "price": 50,
                "enteredTime": (local.now + timedelta(seconds=delay)).isoformat(),
                "orderLegCollection": [{"instruction": "BUY", "instrument": {"symbol": "SPY"}}],
            })
        local.now += timedelta(seconds=1)
        if timeout:
            raise TimeoutError
        return SimpleNamespace(status_code=201, headers={})

    raw.get_orders_for_account = orders
    raw.place_order = send
    monkeypatch.setattr(local.venue, "_client", lambda: raw)
    monkeypatch.setattr(local.venue._limiter, "acquire", lambda: wait("limiter"))
    try:
        local.broker.submit_limit("SPY", "BUY", 1, 50, client_intent_id="guard",
                                  pre_submit_check=lambda: wait("authorization"))
    except BrokerError:
        assert timeout or offset != 1
    assert local.sent == [NOW + timedelta(seconds=2)]
    assert local.broker.has_unresolved_intents() == (timeout or offset != 1)
    visible = True
    restarted = LiveBroker(local.venue, local.broker.ledger_path, clock=lambda: local.now)
    if offset != 1:
        with pytest.raises(BrokerError):
            restarted.sync()
        assert restarted.has_unresolved_intents()
    else:
        restarted.sync()
        order = restarted._ledger["pending_orders"]["99"]
        assert datetime.fromisoformat(order["submitted_at"]) == local.sent[0]
    assert len(local.sent) == 1


def test_crash_before_send_cannot_claim_external_order(local, monkeypatch):
    """只有预写意图，崩溃后无可靠发送时刻，后来的同特征单也不能认领。"""
    class Interrupted(BaseException):
        pass

    def interrupt():
        raise Interrupted

    with pytest.raises(Interrupted):
        local.broker.submit_limit("SPY", "BUY", 1, 50, client_intent_id="guard", pre_submit_check=interrupt)
    raw = local.venue._client()
    local.now += timedelta(seconds=2)
    row = {"orderId": "99", "status": "WORKING", "quantity": 1, "filledQuantity": 0, "price": 50,
           "enteredTime": local.now.isoformat(),
           "orderLegCollection": [{"instruction": "BUY", "instrument": {"symbol": "SPY"}}]}
    raw.get_orders_for_account = lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: [row])
    monkeypatch.setattr(local.venue, "_client", lambda: raw)
    restarted = LiveBroker(local.venue, local.broker.ledger_path, clock=lambda: local.now)
    with pytest.raises(BrokerError):
        restarted.sync()
    assert restarted.has_unresolved_intents() and not local.sent


@pytest.mark.parametrize("change", [
    "downgrade", "switched", "missing", "damaged", "old", "wrong_venue", "wrong_strategy", "dry", "smaller",
])
def test_automatic_live_orders_need_current_runtime_consent(local, change):
    from quant_system import runtime_config as config

    path = config.DEFAULT_RUNTIME_CONFIG_PATH
    if change == "downgrade":
        local.phase = "downgrade"
    elif change == "switched":
        config.update_runtime_config_atomic(lambda _: {"execution_mode": "paper"})
        config.update_runtime_config_atomic(lambda _: {"execution_mode": "live", "live_auto_trade_enabled": True})
    elif change == "missing":
        path.unlink()
    elif change == "damaged":
        path.write_bytes(b"{")
    else:
        patch = {
            "old": {"live_auto_trade_enabled": False},
            "wrong_venue": {"venue": "ibkr"},
            "wrong_strategy": {"strategy_mode": "pure_math_cta"},
            "dry": {"dry_run_orders": True},
            "smaller": {"live_tradfi_capital_cap_usd": 15},
        }[change]
        config.update_runtime_config_atomic(lambda _: patch)
    assert not automatic(local)
    assert not local.sent
    assert not local.broker.has_unresolved_intents()
    if change == "damaged":
        assert path.read_bytes() == b"{"


@pytest.mark.parametrize("field,value", [
    ("updated_at", "2099-01-01T00:00:00+00:00"), ("updated_at", "2024-01-03T15:00:00-04:60"),
    ("updated_at", "2024-01-03T15:00:00"), ("live_unlock_all_strategies", "false"),
    ("crypto_strategy_mode", "unknown"), ("futures_live_capital_cap_usd", False),
])
def test_invalid_consent_fields_cannot_start(local, field, value):
    import json
    from quant_system import runtime_config as config

    path = config.DEFAULT_RUNTIME_CONFIG_PATH
    fields = config.read_strict_settings_json(path)
    fields[field] = value
    path.write_text(json.dumps(fields), encoding="utf-8")
    assert runner.auto_execution_snapshot("schwab", "core_index") is None
    assert not automatic(local) and not local.sent


@pytest.mark.parametrize("protection", ["stop", "seal"])
def test_protection_during_final_read_blocks_dispatch(local, monkeypatch, protection):
    from quant_system import runtime_config as config

    read = config.read_strict_settings_json
    vault = runner.get_vault_for_secrets_path(None)
    seen = []

    def delayed(path):
        if local.waiting and path == config.DEFAULT_RUNTIME_CONFIG_PATH:
            seen.append(True)
            if protection == "stop":
                local.stop.touch()
            else:
                vault.status = lambda: {"enrolled": True, "sealed": True}
        return read(path)

    monkeypatch.setattr(config, "read_strict_settings_json", delayed)
    assert not automatic(local) and seen and not local.sent
    assert not local.broker.has_unresolved_intents()


@pytest.mark.parametrize("change", ["none", "paper", "report"])
def test_stock_grant_cannot_survive_revocation_during_vault_wait(local, monkeypatch, change):
    from quant_system import runtime_config as config

    available = True

    def status():
        nonlocal available
        if local.waiting:
            if change == "paper":
                config.update_runtime_config_atomic(lambda _: {"execution_mode": "paper"})
            if change == "report":
                available = False
        return {"enrolled": True, "sealed": False}

    vault = SimpleNamespace(status=status, is_enrolled=lambda: True)
    monkeypatch.setattr(runner, "get_vault_for_secrets_path", lambda *a: vault)
    monkeypatch.setattr(runner, "verified_paper_report", lambda *a: {"pass": True} if available else None)
    automatic(local)
    assert bool(local.sent) is (change == "none")


@pytest.mark.parametrize("change", ["none", "sealed", "unenrolled", "expired", "stop", "paper"])
def test_consent_after_evidence_read_is_still_current(local, monkeypatch, change):
    import json
    from quant_system import runtime_config as config

    path = config.DEFAULT_RUNTIME_CONFIG_PATH
    read = config.read_strict_settings_json
    checks = []
    vault_state = {"enrolled": True, "sealed": False}
    available = True

    def delayed(source):
        nonlocal available
        if source == path and local.waiting and checks:
            checks.append("read")
            if change == "sealed":
                vault_state["sealed"] = True
            elif change == "unenrolled":
                vault_state["enrolled"] = False
            elif change == "expired":
                available = False
            elif change == "stop":
                local.stop.touch()
            elif change == "paper":
                source.write_text(json.dumps({**read(source), "execution_mode": "paper"}), encoding="utf-8")
        return read(source)

    def report(*a):
        if local.waiting:
            checks.append("report")
        return {"pass": True} if available else None

    vault = SimpleNamespace(status=lambda: vault_state, is_enrolled=lambda: vault_state["enrolled"])
    monkeypatch.setattr(runner, "get_vault_for_secrets_path", lambda *a: vault)
    monkeypatch.setattr(runner, "verified_paper_report", report)
    monkeypatch.setattr(config, "read_strict_settings_json", delayed)
    automatic(local)
    assert "read" in checks
    assert bool(local.sent) is (change == "none")
