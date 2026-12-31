"""机构组合的持仓量门槛、冻结估值与复牌结算，全部使用合成行情。"""

import numpy as np
import pytest

from quant_system.research_os import institutional_portfolio_engine as engine
from tests.quant_system.test_inst_portfolio_engine import _make_synthetic_panel


def _backtest(panel, preset="lopez_meta_crypto_carry_trend", **kwargs):
    result = engine.run_institutional_portfolio_backtest(
        panel, strategy_preset=preset, market="crypto", interval="1h", rebalance_bars=4,
        run_pbo_audit=False, run_stress_2x=False, **kwargs,
    )
    assert result["ok"]
    return result


@pytest.mark.parametrize("late", [True, False])
def test_oi_threshold_never_rewrites_prior_fits(late):
    panel = _make_synthetic_panel(n_bars=320, interval_sec=3600, with_crypto_fields=True)
    for j, bars in enumerate(panel.values()):
        for t, bar in enumerate(bars):
            if (late and j >= 2 and t < 256) or (not late and t >= 90):
                del bar["oi_usd"]

    options = dict(use_oi_crowding=True, execution_fee_mode="maker_mixed", vol_target_ann=0.15, gp_alpha=0.35)
    full = _backtest(panel, **options)
    assert full["summary"]["meta_n_refits"] > 1
    assert full["oi_coverage_pct"] == (40.0 if late else 28.12)
    assert full["oi_crowding_enabled"] is late
    live = engine.compute_live_crypto_meta_carry_weights(panel, interval="1h", use_oi_crowding=True)
    assert live["ok"] and live["oi_crowding_enabled"] is late
    np.testing.assert_array_equal(
        [live["target_weights"].get(s, 0.0) for s in full["symbols"]], full["target_weights_history"][-1],
    )
    for cut in (144, 256, 274, 275, 300, 301):
        prefix = {s: bars[:cut] for s, bars in panel.items()}
        short = _backtest(prefix, **options)
        assert short["oi_crowding_enabled"] is (cut >= 275 if late else cut <= 300)
        for key in ("target_weights_history", "net_returns"):
            np.testing.assert_array_equal(short[key], full[key][:cut])


def test_oi_feature_needs_real_endpoints_and_eligible_history():
    panel = _make_synthetic_panel(n_bars=320, interval_sec=3600, with_crypto_fields=True)
    for j, bars in enumerate(panel.values()):
        for t, bar in enumerate(bars):
            if (j >= 2 and t < 256) or t == 265:
                del bar["oi_usd"]
    signals = engine._prepare_preset_signals(
        engine._align_institutional_panel(panel), strategy_preset="lopez_meta_crypto_carry_trend",
        db_market="crypto", interval="1h", use_oi_crowding=True,
    )
    crowding = signals["meta_features"][:, 3]
    assert not np.any(crowding[:275])
    assert np.any(crowding[275:])
    assert crowding[265 + 48] == 0.0


def test_market_wide_halt_keeps_clock_and_legacy_bars_without_volume():
    panel = _make_synthetic_panel(n_bars=100, interval_sec=3600)
    for rows in panel.values():
        del rows[79]["v"]
        rows[80].update(suspended=True, c=1.0)
    aligned = engine._align_institutional_panel(engine._normalize_live_bars_map(panel))
    assert aligned["T"] == 100
    assert aligned["observed_mask"][79].all()
    assert not aligned["observed_mask"][80].any()
    np.testing.assert_array_equal(aligned["close_ff"][80], aligned["close_ff"][79])
    result = _backtest(panel, "aqr_man_hrp_vol_trend")
    weights = result["target_weights_history"]
    assert weights[79].sum() > 0
    np.testing.assert_array_equal(weights[80], weights[79])
    assert result["net_returns"][80] == 0


@pytest.mark.parametrize("flag", [
    {"halted": True}, {"suspended": True}, {"tradable": False}, {"v": 0}, {"volume": 0}, {"v": None},
])
def test_frozen_position_matches_missing_bar_and_bears_reopening_loss(flag):
    panel = _make_synthetic_panel(n_bars=160, interval_sec=3600, with_crypto_fields=True)
    preset = "aqr_man_hrp_vol_trend"
    t = 124
    before = _backtest(panel, preset)
    j = int(before["target_weights_history"][t - 1].argmax())
    symbol = before["symbols"][j]
    rows = panel[symbol]
    rows[t].update(flag, c=1.0, funding_rate=0.2)
    frozen = _backtest(panel, preset)
    aligned = engine._align_institutional_panel(engine._normalize_live_bars_map(panel))
    assert not aligned["observed_mask"][t, j]
    assert aligned["close_ff"][t, j] == rows[t - 1]["c"]
    del rows[t]
    missing = _backtest(panel, preset)
    for key in ("target_weights_history", "net_returns"):
        np.testing.assert_array_equal(frozen[key], missing[key])

    weight = frozen["target_weights_history"][t, j]
    assert weight > 0.01
    price_ratio = rows[t]["c"] / rows[t - 1]["c"]
    for bar in rows[t:]:
        bar["c"] *= 0.6
    shocked = _backtest(panel, preset)
    loss = shocked["net_returns"][t + 1] - frozen["net_returns"][t + 1]
    assert loss == pytest.approx(-weight * 0.4 * price_ratio, abs=1e-12)


@pytest.mark.parametrize("fees", [0.0, None])
def test_gross_cap_cannot_sell_a_frozen_holding_between_rebalances(fees):
    panel = _make_synthetic_panel(n_bars=150, interval_sec=3600)
    preset = "aqr_man_hrp_vol_trend"
    options = dict(gp_alpha=1.0, max_gross=0.1, vol_target_ann=1.0, fee_bps_one_way=fees)
    t = 125
    before = _backtest(panel, preset, **options)
    old = before["target_weights_history"][t - 1]
    assert old.sum() == pytest.approx(0.1)
    assert np.count_nonzero(old) >= 2
    frozen = int(old.argmax())
    for j, symbol in enumerate(before["symbols"]):
        rows = panel[symbol]
        if j == frozen:
            del rows[t]
        else:
            rows[t]["c"] = rows[t - 1]["c"] * 1.2
    result = _backtest(panel, preset, **options)
    # 冻结仓市值不变。可交易仓涨价后减仓，手续费从总资产中扣除。
    gain = 0.2 * (old.sum() - old[frozen])
    rate = result["fee_bps_one_way"] / 10000
    assert (rate > 0) == (fees is None)
    sold = gain * (1 - old.sum()) / (1 - rate * old.sum())
    expected = old[frozen] / (1 + gain - sold * rate)
    assert result["net_returns"][t] == pytest.approx(gain - sold * rate, abs=1e-12)
    assert result["target_weights_history"][t].sum() == pytest.approx(0.1, abs=1e-12)
    assert result["target_weights_history"][t, frozen] == pytest.approx(expected, abs=1e-12)
    equity = result["equity_curve"]
    weights = result["target_weights_history"][t]
    assert equity[t] * weights[frozen] == pytest.approx(equity[t - 1] * old[frozen], abs=1e-12)
    assert weights.sum() <= 0.1 + 1e-12


@pytest.mark.parametrize("halted", [True, False])
def test_selling_the_other_asset_only_charges_traded_shares(halted):
    aligned = dict(
        ret_1=np.array([[0., 0.], [0., 0.], [1., 0.]]),
        listed_mask=np.ones((3, 2), dtype=bool), funding_rate=np.zeros((3, 2)),
        observed_mask=np.array([[True, True], [not halted, True], [True, True]]),
    )
    result = engine._simulate_portfolio_ledger(
        aligned, mode="long_only_trend", long_only=True, primary_score=np.array([[1., 1.], [1., 0.], [0., 0.]]),
        hrp_sched=np.ones((3, 2)), db_market="tradfi", interval="1d", ppy=252, rebalance_bars=1,
        vol_target_ann=0.2, gp_alpha=1., exec_fee_rate=.01,
    )
    nav = result["equity_curve"]
    np.testing.assert_allclose(nav[:2], [.99, .98505], rtol=0, atol=1e-12)
    expected = .495 if halted else .492525
    assert nav[1] * result["weights_hist"][1, 0] == pytest.approx(expected, abs=1e-12)
    assert nav[1] * result["gross_returns"][2] == pytest.approx(expected, abs=1e-12)


@pytest.mark.parametrize("cap,sign", [(1., 1.), (.4, 1.), (1., -1.)])
def test_several_halts_keep_shares_without_spending_reserved_cash(cap, sign):
    observed = np.ones((5, 3), dtype=bool)
    observed[1:4, 0] = False
    returns = np.zeros((5, 3))
    returns[4, 0] = -.4
    schedule = np.array([[1, 1, 0], [0, 0, 1], [0, 1, 0], [0, 0, 1], [1, 1, 1]], dtype=float)
    result = engine._simulate_portfolio_ledger(
        dict(ret_1=returns, listed_mask=np.ones_like(observed), funding_rate=np.zeros_like(returns), observed_mask=observed),
        mode="long_only_trend" if sign > 0 else "meta_carry_trend", long_only=sign > 0,
        primary_score=np.tile([sign, 1., 1.], (5, 1)), hrp_sched=schedule, db_market="tradfi",
        interval="1d", ppy=252, rebalance_bars=1, vol_target_ann=.2, gp_alpha=1., exec_fee_rate=.01, max_gross=cap,
    )
    nav = result["equity_curve"]
    values = nav[:, None] * result["weights_hist"]
    assert values[0, 0] * sign > 0
    np.testing.assert_allclose(values[1:4, 0], values[0, 0], rtol=0, atol=1e-12)
    for t in range(1, 4):
        traded = np.abs(values[t, 1:] - values[t - 1, 1:]).sum()
        assert traded > 0
        assert nav[t - 1] - nav[t] == pytest.approx(.01 * traded, abs=1e-12)
        assert np.abs(values[t]).sum() == pytest.approx(cap * nav[t], abs=1e-12)
        assert nav[t] - values[t].sum() >= -1e-12
    assert nav[3] * result["gross_returns"][4] == pytest.approx(-.4 * values[0, 0], abs=1e-12)


@pytest.mark.parametrize("count", [1, 8])
def test_live_weights_suspend_rebalance_without_flattening_frozen_positions(count):
    panel = _make_synthetic_panel(n_bars=160, interval_sec=3600, with_crypto_fields=True)
    previous = engine.compute_live_crypto_meta_carry_weights({s: rows[:-1] for s, rows in panel.items()}, interval="1h")
    frozen = sorted(previous["target_weights"], key=lambda s: -abs(previous["target_weights"][s]))[:count]
    assert len(frozen) == count
    for symbol in frozen:
        panel[symbol][-1]["halted"] = True
    result = engine.compute_live_crypto_meta_carry_weights(panel, interval="1h")
    assert not result["ok"] and not result["target_weights"] and not result["long_weights"] and not result["short_weights"]
    assert set(result["blocked_symbols"]) == set(frozen)
    assert set(result["frozen_weights"]) == set(frozen)
    assert all(result["frozen_weights"][s] * previous["target_weights"][s] > 0 for s in frozen)


@pytest.mark.parametrize("missing", ["absent", "halted", "no_price"])
def test_equity_weight_needs_a_current_price_for_each_symbol(missing):
    panel = _make_synthetic_panel(n_bars=200, interval_sec=86400, with_crypto_fields=False)
    assert engine.compute_live_allweather_hrp_target_weights(panel)
    sample = next(iter(panel.values()))
    if missing == "absent":
        sample.pop()
    elif missing == "no_price":
        sample[-1].pop("c")
    else:
        sample[-1]["halted"] = True
    assert not engine.compute_live_allweather_hrp_target_weights(panel)


@pytest.mark.parametrize("price", [None, 0, float("nan")])
def test_no_prices_on_last_day_never_reuse_yesterdays_targets(price):
    panel = _make_synthetic_panel(n_bars=160, interval_sec=3600, with_crypto_fields=True)
    for rows in panel.values():
        last = rows[-1]
        last.pop("c")
        if price is not None:
            last["c"] = price
    result = engine.compute_live_crypto_meta_carry_weights(panel, interval="1h")
    assert not result["ok"] and not result["target_weights"]
    assert result["as_of_ts"] == last["t"]
    assert set(result["blocked_symbols"]) == set(panel)
    aligned = engine._align_institutional_panel(panel)
    assert aligned["T"] == 160 and not aligned["observed_mask"][-1].any()
    np.testing.assert_array_equal(aligned["close_ff"][-1], aligned["close_ff"][-2])
