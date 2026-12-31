"""四小时模拟自动档的开仓、降档与隔离。所有输入均为虚构行情。"""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.prism_core.alpha_x import crypto_runner as runner
from quant_system.research_os import institutional_portfolio_engine as engine
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config
from tests.quant_system.test_p5_crypto_meta_carry_and_drift import _FakeMetaCarry4hAdapter


@pytest.fixture
def cycle(tmp_path, monkeypatch):
    ex = _FakeMetaCarry4hAdapter()
    cfg = tmp_path / "config.json"

    def run(weight=.10, atr=2., *, seconds=0, maker=False, price=100., rate=.01, fault=None,
            venue="binance", override=None, mode=None, **options):
        weights = weight if isinstance(weight, dict) else {"BTCUSDT": weight}
        now = datetime(2024, 8, 1, 4, 0, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
        ex.observed_at = now
        t = (int(now.timestamp()) // 14400 - 1) * 14400
        bars = [dict(t=t - i * 14400, o=100., h=100 + atr / 2, l=100 - atr / 2, c=100., v=12.)
                for i in reversed(range(15))]
        if fault == "gap":
            del bars[4]
        if fault == "missing":
            del bars[5]["h"]
        if fault == "halt":
            bars[3]["halted"] = True
        # 尚未收盘的极端行情不得进入波幅或求权。
        bars.append(dict(t=t + 14400, o=100., h=10000., l=1., c=5000., v=1.))
        monkeypatch.setattr(ex, "klines", lambda *a, **kw: bars)
        monkeypatch.setattr(ex, "premium_index", lambda: {
            s: dict(mark_price=price, last_funding_pct=rate, funding_interval_sec=None if fault == "period" else 3600)
            for s in weights
        })
        monkeypatch.setattr(ex, "ticker_24hr", lambda: {
            s: dict(last_price=price, last_trade_id=10 + seconds, observed_at_ms=int(now.timestamp() * 1000))
            for s in weights
        })

        def solve(panel, **kwargs):
            assert all(rows[-1]["t"] == t for rows in panel.values())
            return {"ok": True, "target_weights": weights, "as_of_ts": t}

        monkeypatch.setattr(engine, "compute_live_crypto_meta_carry_weights", solve)
        save_runtime_config(UserRuntimeConfig(
            venue=venue, execution_mode=options.pop("execution_mode", "paper"), crypto_strategy_mode="meta_carry_4h",
            crypto_maker_only_entry=maker, **options,
        ), cfg)
        out = runner.run_alpha_x_cycle(
            venue_id=venue, symbols=list(weights), capital_usd=10_000, allow_live_execution=False, adapter=ex,
            leverage_mode=mode, leverage_override=override, now=now, runtime_config_path=cfg,
            state_path=tmp_path / "state.json", attribution_path=tmp_path / "audit.json",
            kill_switch_path=tmp_path / "stop", secrets_path=tmp_path / "empty",
        )
        assert out["ok"] and out["venue"] == venue and out["execution_mode"] == "paper" and not out["live_executions"]
        return out

    return run


@pytest.mark.parametrize("weight,atr,lev", [
    (.02, 2, 2), (.05, 2, 3), (.1, 2, 4), (-.1, 2, 4), (.1, 1.2, 5), (.1, 4, 3), (.1, 8, 2),
])
def test_standard_auto_separates_size(cycle, weight, atr, lev):
    out = cycle(weight, atr)
    p, = out["opened"]
    assert p["leverage"] == lev and p["leverage_mode"] == "auto"
    assert p["notional_usd"] == pytest.approx(10000 * abs(weight), abs=.01)
    assert p["isolated_margin_usd"] == pytest.approx(10000 * abs(weight) / lev, abs=.01)
    assert out["meta_carry_summary"]["sizing_mode"] == "target_weight"
    assert out["meta_carry_summary"]["auto_leverage_cap"] == 5


def test_challenge_paper_uses_budget_and_rechecks_profile(cycle):
    first = cycle(.05, crypto_risk_profile="micro_challenge", crypto_trade_scope="both", maker=True)
    report = first["state"]["meta_carry_summary"]
    assert (report["paper_policy"], report["sizing_mode"], report["auto_leverage_cap"]) == (
        "meta_carry_4h_v4", "risk_budget", 10,
    )
    ticket = first["state"]["meta_carry_pending"]["BTCUSDT"]
    assert ticket["approved_leverage"] == 3 and ticket["budget"] == pytest.approx(1500., abs=.01)
    fill, = cycle(.05, maker=True, seconds=2, price=99.95)["opened"]
    assert fill["quantity"] * fill["entry_price"] == pytest.approx(500., abs=.001)


def test_saved_fixed_setting_for_daemon(cycle):
    out = cycle(.05, crypto_leverage_mode="fixed", futures_leverage=6)
    p, = out["opened"]
    assert (p["leverage"], p["notional_usd"]) == (6, 500)
    assert out["meta_carry_summary"]["auto_leverage_cap"] is None


@pytest.fixture
def expanded(cycle):
    def run(*args, **kwargs):
        return cycle(*args, futures_allow_high_leverage_sandbox=True, **kwargs)
    return run


@pytest.mark.parametrize("weight,atr,leverage,amount", [
    (.02, 2, 2, 400), (.05, 2, 3, 1500), (.1, 2, 4, 3109.76), (-.1, 2, 4, 3109.76),
    # 单笔预算 150 乘置信系数 68/80，再除以 2.4% 止损加 0.1% 双边费用。
    (.1, 1.2, 6, 5100), (.1, 4, 3, 2500), (.1, 8, 2, 2000),
])
def test_adapted_open(expanded, weight, atr, leverage, amount):
    pos, = expanded(weight, atr)["opened"]
    assert pos["leverage_mode"] == "auto" and pos["guard_approved"]
    assert pos["leverage"] == leverage <= pos["guard_effective_leverage"]
    assert pos["notional_usd"] == pytest.approx(amount, abs=.01)
    assert pos["isolated_margin_usd"] == pytest.approx(amount / leverage, abs=.01)
    assert pos["side"] == ("LONG" if weight > 0 else "SHORT")
    assert pos["quantity"] * (abs(pos["entry_price"] - pos["server_stop_price"]) + .10) <= 150.01


@pytest.mark.parametrize("profile,high,requested", [
    ("standard", False, 5), ("standard", True, 10), ("micro_challenge", False, 10), ("micro_challenge", True, 18),
])
def test_preference_and_liquidation_buffer(cycle, profile, high, requested):
    out = cycle(.4, 1.2, crypto_risk_profile=profile, futures_allow_high_leverage_sandbox=high)
    pos, = out["opened"]
    assert out["state"]["last_signals"][0]["recommended_leverage"] == requested
    assert 3 < pos["leverage"] == pos["guard_effective_leverage"] <= requested
    assert abs(100 - pos["liquidation_price"]) >= 2.2 * abs(100 - pos["server_stop_price"])


@pytest.mark.parametrize("options", [
    {"fault": "gap"}, {"fault": "missing"}, {"fault": "halt"}, {"fault": "period"}, {"rate": None},
    {"mode": "fixed"}, {"execution_mode": "live"}, {"crypto_exec_mode": "spot"}, {"dry_run_orders": True},
    {"tradfi_perp_universe": ("BTCUSDT",)}, {"venue": "okx"},
])
def test_auto_scope_is_not_inferred_from_a_low_volatility_default(cycle, options):
    pos, = cycle(**options)["opened"]
    assert (pos["leverage"], pos["notional_usd"]) == (2, 1000)


def test_explicit_leverage_does_not_multiply_the_target(cycle):
    pos, = cycle(override=6)["opened"]
    assert (pos["leverage_mode"], pos["leverage"], pos["notional_usd"]) == ("fixed", 6, 1000)


@pytest.mark.parametrize("weight,rate", [(.019, 0.), (.10, .2), (-.10, -.2)])
def test_adaptive_sizing_cannot_bypass_entry_filters(cycle, weight, rate):
    assert not cycle(weight, rate=rate)["opened"]


@pytest.mark.parametrize("initial,current,leverage", [(.05, .30, 3), (.30, .05, 3)])
def test_paper_fill_respects_both_decisions(expanded, initial, current, leverage):
    first = expanded(initial, maker=True)
    order = first["state"]["meta_carry_pending"]["BTCUSDT"]
    assert not first["opened"] and order["budget"] >= 1499.99
    assert not expanded(current, maker=True, seconds=1)["opened"]
    pos, = expanded(current, maker=True, seconds=2, price=99.95)["opened"]
    assert pos["leverage"] == leverage
    assert pos["quantity"] * pos["entry_price"] <= min(order["budget"], 1500) + 1e-7
    assert pos["entry_price"] == 99.98 and pos["mark_price"] == 99.95
    assert pos["quantity"] * pos["entry_price"] == pytest.approx(1500, abs=.0001)
    assert pos["notional_usd"] == pytest.approx(1499.55, abs=.005)


def test_long_and_short_orders_share_gross_budget(expanded):
    weights = dict(BTCUSDT=.1, ETHUSDT=-.1, SOLUSDT=.1, BNBUSDT=-.1, XRPUSDT=.1, DOGEUSDT=-.1)
    orders = expanded(weights, maker=True)["state"]["meta_carry_pending"]
    assert len(orders) == 6
    assert 9999.99 <= sum(o["budget"] for o in orders.values()) <= 10000
    assert all(1666.66 <= o["budget"] < 1666.67 for o in orders.values())


def stop_cost(positions):
    return sum(
        p["entry_fee_usd"] + p["quantity"] * (
            abs(p["entry_price"] - p["server_stop_price"]) + p["server_stop_price"] * .0005
        ) for p in positions
    )


@pytest.mark.parametrize("maker", [True, False])
def test_open_and_pending_orders_cannot_each_spend_the_daily_budget(expanded, maker):
    weights = dict(BTCUSDT=.1, ETHUSDT=.1, SOLUSDT=.1, BNBUSDT=.1, XRPUSDT=.1, DOGEUSDT=.1)
    out = expanded(weights, 4., maker=maker)
    if maker:
        tickets = out["state"]["meta_carry_pending"]
        assert len(tickets) == 6
        risk = 0.
        for order in tickets.values():
            price = order["signal"]["maker_limit_price"]
            stop = order["signal"]["stop_price"]
            risk += order["budget"] * (.0002 + (price - stop + stop * .0005) / price)
        assert 499.99 <= risk <= 500.001
        out = expanded(weights, 4., maker=True, seconds=1, price=99.95)
    assert len(out["opened"]) == 6
    assert sum(p["quantity"] * p["entry_price"] for p in out["opened"]) <= 10000
    assert stop_cost(out["opened"]) <= 500.002
    assert stop_cost(out["opened"]) >= 499.99


@pytest.mark.parametrize("balance,seconds,expected", [(9550., 14400, 50.), (8050., 72000, 25.)])
def test_risk_left_to_the_nearest_drawdown_limit(cycle, tmp_path, balance, seconds, expected):
    import json

    cycle(0.)
    path = tmp_path / "state.json"
    book = json.loads(path.read_text(encoding="utf-8"))
    book.update(wallet_balance_usd=balance, realized_pnl_usd=balance - 10000.)
    path.write_text(json.dumps(book), encoding="utf-8")
    if seconds > 14400:
        assert not cycle(.2, seconds=14400)["opened"]
    positions = cycle(.2, seconds=seconds)["opened"]
    assert stop_cost(positions) == pytest.approx(expected, abs=.001)


def test_existing_order_and_position_never_grow_on_a_stronger_signal(cycle):
    old = cycle(.1, fault="period", maker=True)["state"]["meta_carry_pending"]["BTCUSDT"]
    pos, = cycle(.30, maker=True, price=99.95, seconds=1)["opened"]
    assert pos["leverage"] == old["signal"]["recommended_leverage"] == 2
    assert pos["quantity"] * pos["entry_price"] <= old["budget"] <= 1000
    later = cycle(.40, maker=True, seconds=2)
    assert not later["opened"] and later["state"]["positions"]["BTCUSDT"]["quantity"] == pos["quantity"]


@pytest.mark.parametrize("high,amount", [(False, 1000), (True, 5100)])
def test_gap_must_book_the_actual_observed_loss(cycle, high, amount):
    cycle(.1, 1.2, futures_allow_high_leverage_sandbox=high)
    out = cycle(.1, 1.2, seconds=1, price=90., futures_allow_high_leverage_sandbox=high)
    close, = out["state"]["closed_trades"]
    assert close["reason"] == "SERVER_STOP_MARKET" and close["exit_price"] == 90.
    assert out["state"]["equity_usd"] == pytest.approx(10000 - amount * .10095, abs=.01)


def test_challenge_respects_lower_user_risk(cycle):
    p, = cycle(.2, 2, crypto_risk_profile="micro_challenge", futures_max_risk_per_trade_pct=.5)["opened"]
    assert 0 < stop_cost([p]) <= 50.001


@pytest.mark.parametrize("config,expected", [
    ({}, None), ({"crypto_leverage_mode": "fixed"}, 6),
    ({"venue": "okx"}, 6), ({"crypto_strategy_mode": "alpha_x"}, 6), ({"execution_mode": "live"}, 6),
])
def test_paper_command_respects_auto_setting(tmp_path, monkeypatch, config, expected):
    from quant_system.cli.telemetry_cmds import TelemetryCommandsMixin

    path = tmp_path / "cfg.json"
    settings = dict(venue="binance", execution_mode="paper", crypto_strategy_mode="meta_carry_4h",
                    crypto_leverage_mode="auto", futures_leverage=6)
    save_runtime_config(UserRuntimeConfig(**(settings | config)), path)
    command = SimpleNamespace(config_path=path, secrets_path=tmp_path / "empty", out=lambda *a: None)
    calls = []
    monkeypatch.setattr(runner, "run_alpha_x_cycle", lambda **kw: calls.append(kw) or {})
    assert TelemetryCommandsMixin._cmd_perp(command, ["alpha-x"], True) == 0
    call, = calls
    assert call["leverage_override"] == expected and not call.get("allow_live_execution")


@pytest.mark.parametrize("price", [99.95, 90.])
@pytest.mark.parametrize("reverse", [False, True])
def test_simultaneous_prints_do_not_cancel_each_other(cycle, price, reverse):
    names = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT")
    weights = dict.fromkeys(reversed(names) if reverse else names, .10)
    tickets = cycle(weights, 4., maker=True)["state"]["meta_carry_pending"]
    assert len(tickets) == 6
    posted = sum(o["budget"] for o in tickets.values())
    out = cycle(weights, 4., maker=True, seconds=1, price=price)
    assert len(out["opened"]) == 6
    for p in out["opened"]:
        value = p["entry_price"] * p["quantity"]
        assert value == pytest.approx(tickets[p["symbol"]]["budget"], abs=.00021)
    if price == 90.:
        assert len(out["state"]["closed_trades"]) == 6
        assert not out["state"]["positions"]
        loss = posted * (.0002 + (99.98 - price + price * .0005) / 99.98)
        assert out["state"]["equity_usd"] == pytest.approx(10000. - loss, abs=.002)


def test_mixed_universe_still_has_one_risk_budget(expanded, tmp_path):
    import json

    expanded(0.)
    path = tmp_path / "state.json"
    book = json.loads(path.read_text(encoding="utf-8"))
    book.update(wallet_balance_usd=9550., realized_pnl_usd=-450.)
    path.write_text(json.dumps(book), encoding="utf-8")
    out = expanded({"BTCUSDT": .10, "ETHUSDT": .05}, seconds=14400, tradfi_perp_universe=("ETHUSDT",))
    assert [p["symbol"] for p in out["opened"]] == ["BTCUSDT"]
    assert stop_cost(out["opened"]) <= 50.001


@pytest.mark.parametrize("fixed", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_fixed_one_times_ticket_cannot_upgrade_after_switch(cycle, tmp_path, legacy, fixed):
    import json

    cycle(.1, maker=True, override=1, mode="fixed", crypto_leverage_mode="fixed")
    if legacy:
        path = tmp_path / "state.json"
        book = json.loads(path.read_text(encoding="utf-8"))
        order = book["meta_carry_pending"]["BTCUSDT"]
        order.pop("approved_leverage", None)
        order["signal"]["recommended_leverage"] = 2
        path.write_text(json.dumps(book), encoding="utf-8")
    options = dict(crypto_leverage_mode="fixed", futures_leverage=6) if fixed else {}
    pos, = cycle(.1, maker=True, seconds=1, price=99.95, **options)["opened"]
    assert pos["leverage"] == 1 and pos["quantity"] * pos["entry_price"] <= 1000


def test_no_unfillable_small_order_when_remaining_loss_budget_is_tiny(cycle, tmp_path):
    import json

    cycle(0.)
    path = tmp_path / "state.json"
    book = json.loads(path.read_text(encoding="utf-8"))
    book.update(wallet_balance_usd=9500.1, realized_pnl_usd=-499.9)
    path.write_text(json.dumps(book), encoding="utf-8")
    out = cycle(.1, 2., seconds=14400, maker=True)
    assert not out["state"]["meta_carry_pending"]


@pytest.mark.parametrize("client", ["desktop", "web", "cli", "daemon"])
def test_clients_reach_same_paper_policy(cycle, tmp_path, monkeypatch, client):
    from quant_system import paths
    from quant_system.cli.telemetry_cmds import TelemetryCommandsMixin, _perp_paper
    from quant_system.dashboard.routes_trading_settings import handle_trading_post
    from quant_system.runtime_config import load_runtime_config

    actual = runner.run_alpha_x_cycle
    calls = []

    def route(**kw):
        assert not kw.get("allow_live_execution") and kw.get("leverage_override") is None
        assert kw["venue_id"] == "binance" and kw["risk_profile"] == "micro_challenge"
        with monkeypatch.context() as patch:
            patch.setattr(runner, "run_alpha_x_cycle", actual)
            result = cycle(.05, crypto_risk_profile=kw["risk_profile"], mode=kw.get("leverage_mode"),
                           crypto_trade_scope=kw.get("trade_scope", "both"))
        calls.append(result)
        return result

    cfg = tmp_path / "config.json"
    save_runtime_config(UserRuntimeConfig(venue="binance", execution_mode="paper", crypto_strategy_mode="meta_carry_4h",
                                         crypto_risk_profile="micro_challenge", crypto_trade_scope="both",
                                         crypto_ws_fast_mode=False, futures_leverage=6), cfg)
    monkeypatch.setattr(paths, "crypto_alpha_state_path", lambda venue: tmp_path / "state.json")
    if client == "daemon":
        monkeypatch.setattr(runner, "run_alpha_x_cycle", route)
        assert runner.run_crypto_paper_daemon(venue_id="binance", runtime_config_path=cfg, once=True) == 0
    elif client == "cli":
        lines = []
        command = SimpleNamespace(config_path=cfg, secrets_path=tmp_path / "empty", out=lines.append)
        monkeypatch.setattr(runner, "run_alpha_x_cycle", route)
        assert TelemetryCommandsMixin._cmd_perp(command, ["alpha-x"], True) == 0
        assert json.loads(lines[0])["execution_mode"] == "paper"
    else:
        replies = []
        handler = SimpleNamespace(_send_json=lambda data, code: replies.append((code, data)))
        server = SimpleNamespace(runtime_config_path=cfg, secrets_path=tmp_path / "empty", kill_switch_path=tmp_path / "stop")
        body = dict(venue="binance", trade_scope="both", action="step")
        if client == "web":
            body.update(leverage="auto", leverage_mode="auto")
        monkeypatch.setattr(runner, "run_alpha_x_cycle", route)
        assert handle_trading_post(handler, server, "/api/crypto/alpha-x/step", body)
        assert replies == [(200, calls[0])]
    out, = calls
    position, = out["opened"]
    assert (position["leverage"], position["notional_usd"]) == (3, 1500.)
    snap = _perp_paper(load_runtime_config(cfg), False)
    assert snap["positions"] == 1 and snap["auto_leverage_cap"] == 10 and snap["sizing_mode"] == "risk_budget"
