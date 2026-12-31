"""在固定压力参数下核对模拟份额、单份费用、最小计费精度与总预算。"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from quant_system.prediction.prediction_ledger import PredictionPaperLedger


_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _order(ledger, price, budget, include_fees=True):
    return ledger.place_paper_bet(
        market_id="fixture", question="合成测试", side="YES", entry_prob=price,
        calibrated_prob_side=.6, stake_usd=budget, now=_NOW, include_fees=include_fees, gas_usd=0,
    )


@pytest.mark.parametrize("price,budget,fee", [(.2, 33.6, 1.6), (.5, 82.5, 2.5), (.8, 129.6, 1.6)])
def test_total_budget_and_cash_flow(tmp_path, price, budget, fee):
    ledger = PredictionPaperLedger(ledger_path=tmp_path / "paper.json", initial_capital=10000)
    pos = _order(ledger, price, budget)["position"]
    assert pos["shares"] == 160 and pos["fee_usd"] == fee
    assert pos["fee_rate"] == pytest.approx(fee / (160 * price))
    assert pos["fee_per_share_usd"] == pytest.approx(fee / 160)
    assert not pos["fee_verified"] and pos["fee_source"] == "SIMULATED_STRESS"
    assert ledger.state["cash_usd"] == 10000 - budget
    closed = ledger.close_position_early(
        market_id="fixture", exit_prob=price, gas_usd=0, now=_NOW + timedelta(minutes=1),
    )
    assert closed["exit_fee_usd"] == fee
    assert closed["pnl_usd"] == -2 * fee and ledger.state["cash_usd"] == 10000 - 2 * fee


@pytest.mark.parametrize("price,fees,profit", [(.49, True, None), (.49, False, 2), (.45, True, 6.91)])
def test_each_leg_charged_once_or_loss_rejected(tmp_path, price, fees, profit):
    ledger = PredictionPaperLedger(ledger_path=tmp_path / "paper.json", initial_capital=10000)
    result = ledger.place_paper_arb_basket(
        arb_id="basket", arb_type="COMPLETE_SET_YES", title="合成组合", now=_NOW,
        legs=[{"market_id": k, "ask_price": price} for k in ("a", "b")],
        bundle_units=100, guaranteed_payout_per_unit=1, gas_per_leg_usd=0, include_fees=fees,
    )
    if profit is None:
        assert not result["ok"] and ledger.state["cash_usd"] == 10000
        assert not ledger.state.get("arb_baskets")
        return
    basket = result["basket"]
    assert basket["locked_profit_usd"] == profit
    assert basket["fee_usd"] == pytest.approx(sum(leg["fee_usd"] for leg in basket["legs"]))
    assert not basket["fee_verified"]


@pytest.mark.parametrize("units", [2.0018, 2.00189999])
def test_basket_rounds_down_once_at_four_decimal_places(tmp_path, units):
    ledger = PredictionPaperLedger(ledger_path=tmp_path / "paper.json", initial_capital=50)
    result = ledger.place_paper_arb_basket(
        arb_id="precision", arb_type="COMPLETE_SET_YES", title="合成组合", now=_NOW,
        legs=[{"market_id": k, "ask_price": .40} for k in ("a", "b")],
        bundle_units=units, guaranteed_payout_per_unit=1, gas_per_leg_usd=0,
    )
    assert result["basket"]["bundle_units"] == 2.0018
    assert all(leg["shares"] == 2.0018 for leg in result["basket"]["legs"])


def test_scaled_basket_reprices_each_leg(tmp_path):
    ledger = PredictionPaperLedger(ledger_path=tmp_path / "paper.json", initial_capital=50)
    result = ledger.place_paper_arb_basket(
        arb_id="limited", arb_type="COMPLETE_SET_YES", title="限额组合", now=_NOW,
        legs=[{"market_id": k, "ask_price": p} for k, p in (("a", .2), ("b", .5))],
        bundle_units=1000, guaranteed_payout_per_unit=1, gas_per_leg_usd=.02,
    )
    basket = result["basket"]
    assert 0 < basket["bundle_units"] < 1000
    assert 0 <= ledger.state["cash_usd"] == pytest.approx(50 - basket["cost_usd"])
    for leg in basket["legs"]:
        p = leg["ask_price"]
        assert leg["shares"] == basket["bundle_units"]
        assert leg["fee_usd"] == pytest.approx(round(leg["shares"] * .0625 * p * (1-p), 5))
        assert leg["leg_cost_usd"] == pytest.approx(leg["shares"] * p + leg["fee_usd"], abs=.005)


def test_fixed_coefficients_and_quote_currencies():
    from quant_system.prediction.fee_model import per_share_fee, trade_fee_usd

    assert trade_fee_usd(100, .50, .05) == 1.25
    assert trade_fee_usd(100, .50, .01) == .25
    assert trade_fee_usd(100, .20) == trade_fee_usd(100, .80) == 1
    assert per_share_fee(.20) == per_share_fee(.80) == .01
    assert trade_fee_usd(.0001, .50) == 0


def test_exact_depth_and_cost_per_level():
    from quant_system.prediction.fee_model import buy_from_asks

    asks = [{"price": .20, "size": 100}, {"price": .80, "size": 100}]
    fill = buy_from_asks(102.02, asks, gas_usd=.02)
    assert fill["shares"] == 200 and fill["net_stake_usd"] == 100
    assert fill["fee_usd"] == 2 and fill["vwap_price"] == .5 and fill["slippage_bps"] == 15000
    assert not buy_from_asks(102.03, asks, gas_usd=.02)
    assert not buy_from_asks(102.02, list(reversed(asks)), gas_usd=.02)
    assert buy_from_asks(100, asks, include_fees=False)["fee_usd"] == 0


@pytest.mark.parametrize("buy", [True, False])
@pytest.mark.parametrize("bad_level", ["duplicate", "reversed", "missing"])
def test_reject_invalid_tail_even_when_first_level_is_sufficient(buy, bad_level):
    from quant_system.prediction.fee_model import buy_from_asks, sell_to_bids

    prices = {"duplicate": .5, "reversed": .4 if buy else .6, "missing": None}
    levels = [{"price": .5, "size": 100}, {"price": prices[bad_level], "size": 10}]
    assert (buy_from_asks if buy else sell_to_bids)(10, levels) is None


@pytest.mark.parametrize("price", [.005, .01, .2, .33, .5, .80, .995])
@pytest.mark.parametrize("budget", [.81, 1, 10, 50.23])
def test_inclusive_budget_never_overspent(price, budget):
    from quant_system.prediction.fee_model import buy_with_budget

    shares, fee, notional = buy_with_budget(budget, price, gas_usd=.02)
    total = Decimal(str(notional)) + Decimal(str(fee)) + Decimal(".02")
    assert total <= Decimal(str(budget))
    assert Decimal(str(shares)) * Decimal(str(price)) == Decimal(str(notional))
    assert Decimal(str(budget)) - total < Decimal(".00012")


@pytest.mark.parametrize("changed", ["fee_usd", "shares", "vwap_price", "slippage_bps", "_levels", None])
def test_selling_uses_each_visible_price_once_and_requires_consistent_fill(tmp_path, changed):
    from quant_system.prediction.fee_model import sell_to_bids

    ledger = PredictionPaperLedger(ledger_path=tmp_path / "paper.json", initial_capital=10000)
    pos = _order(ledger, .20, 20, include_fees=False)["position"]
    bids = [{"price": .8, "size": 50}, {"price": .2, "size": 50}]
    assert sell_to_bids(100.0001, bids) is None
    assert sell_to_bids(100, list(reversed(bids))) is None
    fill = sell_to_bids(100, bids)
    assert fill["fee_usd"] == 1 and fill["net_stake_usd"] == 50 and fill["slippage_bps"] == 3750
    if changed is not None:
        fill[changed] = [] if changed == "_levels" else 0
    result = ledger.close_position_early(
        market_id="fixture", exit_prob=.80, exit_slippage_bps=3750, gas_usd=0,
        execution_fill=fill, expected_position=pos, now=_NOW + timedelta(minutes=1),
    )
    if changed is not None:
        assert not result["ok"] and ledger.state["positions"] == [pos]
        return
    assert result["exit_fee_usd"] == 1 and result["proceeds_usd"] == 49
    assert "_levels" not in str(result) and "_levels" not in ledger.path.read_text(encoding="utf-8")


@pytest.mark.parametrize("depth", [False, True])
def test_exit_fixed_cost_can_exceed_tiny_sale(tmp_path, depth):
    from quant_system.prediction.fee_model import sell_to_bids

    ledger = PredictionPaperLedger(ledger_path=tmp_path / "paper.json", initial_capital=10000)
    pos = _order(ledger, .8, .51)["position"]
    qty = pos["shares"]
    fill = sell_to_bids(qty, [{"price": .01, "size": qty}]) if depth else None
    result = ledger.close_position_early(
        market_id="fixture", exit_prob=.01, now=_NOW + timedelta(minutes=1),
        expected_position=pos, execution_fill=fill, gas_usd=.02,
    )
    net = qty * .01 - round(qty * .0625 * .01 * .99, 5) - .02
    assert result["ok"] and result["proceeds_usd"] == round(net, 2) == -.01
    assert result["pnl_usd"] == -.52 and ledger.state["cash_usd"] == 9999.48
    assert ledger.state["settled"][-1]["payout_usd"] == -.01


@pytest.mark.parametrize("gap", [.0000001, .0001, 1.0])
def test_buy_depth_is_never_rounded_up(gap):
    from quant_system.prediction.fee_model import buy_from_asks

    assert not buy_from_asks(10.5, [{"price": .2, "size": 50 - gap}])
