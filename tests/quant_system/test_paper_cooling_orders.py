"""用离线模拟仓的真实止损记录检查下一轮的委托。"""
import json

import pytest

from tests.quant_system.test_meta_carry_paper_orders import SYM, T, market as market


def stopped(market, offset=-600):
    market.interval = 28800
    market.run(-14400)
    market.price = market.mark = 90.
    market.order += 1
    first = market.run(offset)
    assert first["state"]["closed_trades"][-1]["reason"] == "SERVER_STOP_MARKET"
    assert not first["state"]["positions"]
    market.price = market.mark = 100.
    market.order += 1
    return first["state"]["symbol_stop_cooldowns"][SYM] - T.timestamp()


def test_no_resting_order_while_stopped(market):
    assert stopped(market) == 10200
    out = market.run(0)
    assert not out["state"]["meta_carry_pending"]


def test_no_old_order_filled_when_clock_recovers(market):
    expiry = stopped(market)
    market.run(0)
    market.price = market.mark = 99.96
    market.order += 1
    out = market.run(expiry + 1)
    assert not out["opened"]
    assert not out["state"]["positions"]


def test_exact_expiry_accepts_new_limit(market):
    assert stopped(market, -10800) == 0
    assert market.run(0)["state"]["meta_carry_pending"]
    market.price = market.mark = 99.96
    market.order += 1
    assert len(market.run(60)["opened"]) == 1


@pytest.mark.parametrize("target", [.1, -.1])
def test_protection_does_not_carry_into_a_later_decision(market, target):
    stopped(market)
    market.target = target
    first = market.run(0)
    assert first["meta_carry_summary"]["pending_count"] == 0
    assert any("止损" in reason for reason in first["state"]["meta_carry_meta"]["guard_rejects"])
    assert market.run(14400)["meta_carry_summary"]["pending_count"] == 1


@pytest.mark.parametrize("end,open_ok", [
    (T.timestamp() - 1, True), (T.timestamp(), True), (T.timestamp() + 1, False),
    (None, False), ("未知", False), (False, False), (-1, False),
])
def test_reload_checks_original_placement_before_later_prices(market, end, open_ok):
    market.run(0)
    market.order += 1
    market.run(20)
    book = json.loads(market.state.read_text(encoding="utf-8"))
    book["symbol_stop_cooldowns"] = {SYM: end}
    market.state.write_text(json.dumps(book), encoding="utf-8")
    market.price = market.mark = 99.96
    market.order += 1
    result = market.run(60)
    assert bool(result["opened"]) is open_ok
    assert not result["state"]["meta_carry_pending"]


@pytest.mark.parametrize("date", ["", "2024-08-01T04:00:01", "2024-08-01T04:02:01+00:00"])
def test_unverifiable_decision_cannot_revive_cooled_order(market, date):
    market.run(0)
    book = json.loads(market.state.read_text(encoding="utf-8"))
    book["symbol_stop_cooldowns"] = {SYM: T.timestamp()+1}
    book["meta_carry_meta"]["last_rebalance_utc"] = date
    market.state.write_text(json.dumps(book), encoding="utf-8")
    market.price = market.mark = 99.96
    market.order += 1
    out = market.run(60)
    assert not out["opened"]
    assert not out["state"]["meta_carry_pending"]


@pytest.mark.parametrize("cause", ["SERVER_STOP_MARKET", "ISOLATED_LIQUIDATION", "TRAILING_STOP_PROFIT"])
def test_reloaded_expired_protection_uses_original_decision_not_quote(market, cause):
    market.run(0)
    market.order += 1
    market.run(30)
    book = json.loads(market.state.read_text(encoding="utf-8"))
    # 旧版中，另一枚币先成交会把当前已到期的等待记录一起移除。
    book["meta_carry_pending"][SYM].pop("stop_until", None)
    book["symbol_stop_cooldowns"] = {}
    book["closed_trades"] = [dict(symbol=SYM, regime="META_CARRY_4H", reason=cause, pnl_usd=0,
                                  closed_utc="2024-08-01T01:00:10+00:00")]
    market.state.write_text(json.dumps(book), encoding="utf-8")
    market.price = market.mark = 99.96
    market.order += 1
    result = market.run(60)
    assert bool(result["opened"]) is (cause == "TRAILING_STOP_PROFIT")
    assert not result["state"]["meta_carry_pending"]


def test_bad_unrelated_deadline_cannot_break_other_symbols(market):
    market.run(0)
    book = json.loads(market.state.read_text(encoding="utf-8"))
    book["symbol_stop_cooldowns"] = {"ETHUSDT": "未知"}
    market.state.write_text(json.dumps(book), encoding="utf-8")
    market.price = market.mark = 99.96
    market.order += 1
    result = market.run(60)
    assert len(result["opened"]) == 1
    assert result["state"]["symbol_stop_cooldowns"] == {"ETHUSDT": "未知"}


def test_new_rule_cannot_rewrite_eligibility_after_valid_placement(market, monkeypatch):
    from quant_system.prism_core.alpha_x import crypto_runner

    assert stopped(market, -10800) == 0
    assert market.run(0)["state"]["meta_carry_pending"][SYM]["stop_until"] == T.timestamp()
    book = json.loads(market.state.read_text(encoding="utf-8"))
    book["symbol_stop_cooldowns"] = {}
    market.state.write_text(json.dumps(book), encoding="utf-8")
    original = crypto_runner.resolve_param_group

    def later_settings(config, group):
        values = original(config, group)
        return dict(values, stop_cooldown_seconds=21600) if group == "alpha_x" else values

    monkeypatch.setattr(crypto_runner, "resolve_param_group", later_settings)
    market.price = market.mark = 99.96
    market.order += 1
    assert len(market.run(60)["opened"]) == 1


@pytest.mark.parametrize("value", [None, "未知", False, -1, T.timestamp() + 1])
def test_reload_cannot_use_invalid_saved_deadline(market, value):
    market.run(0)
    book = json.loads(market.state.read_text(encoding="utf-8"))
    book["meta_carry_pending"][SYM]["stop_until"] = value
    market.state.write_text(json.dumps(book), encoding="utf-8")
    market.order += 1
    market.price = market.mark = 99.96
    assert not market.run(60)["opened"]


def test_another_period_cannot_authorize_a_pending_order(market):
    market.run(0)
    book = json.loads(market.state.read_text(encoding="utf-8"))
    book["meta_carry_meta"]["last_rebalance_utc"] = "2024-08-01T03:59:59+00:00"
    market.state.write_text(json.dumps(book), encoding="utf-8")
    market.order += 1
    market.price = market.mark = 99.96
    assert not market.run(60)["opened"]
