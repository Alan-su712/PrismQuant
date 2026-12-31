"""仅用合成行情检验截面定向、成交资格和训练边界。"""

import numpy as np
import pytest

from quant_system.research_os.cross_sectional import (
    _align_universe_panel,
    run_cross_sectional_momentum_analysis,
)


def _panel(reverse_after=200):
    rng = np.random.default_rng(93)
    panel = {}
    for j in range(6):
        rows = []
        p = 100.0
        for t in range(200):
            prev = p
            drift = (1 if t < reverse_after else -1) * (0.002 * (2.5 - j))
            p *= np.exp(drift + rng.normal(0, 0.002))
            rows.append(dict(t=1680000000 + 3600 * t, c=p, o=prev, h=max(p, prev), l=min(p, prev),
                             v=1000.0, funding_rate=(j - 2.5) * 0.0001))
        panel[f"S{j}USDT"] = rows
    return panel


def _run(panel, **kwargs):
    result = run_cross_sectional_momentum_analysis(
        panel, factor_id="funding_carry_slow", forward_horizon=8, interval="1h", **kwargs,
    )
    assert result["ok"] and result["oos_split_idx"] == 160
    return result


def _first_test(result):
    return next(s for s in result["rebal_audit"] if s["t"] == result["oos_split_idx"])


@pytest.mark.parametrize("offset", [0, .8])
def test_late_revision_cannot_replace_an_earlier_quote(offset):
    panel = _panel()
    rows = panel["S0USDT"]
    prior = rows[33]
    rows.append(dict(prior, t=prior["t"] + offset, c=prior["c"] * 1.8))
    result = run_cross_sectional_momentum_analysis(panel, factor_id="funding_carry_slow", interval="1h")
    assert not result["ok"] and "时间" in result["error"]


def test_later_training_returns_cannot_reverse_earlier_positions():
    same, reverse = _run(_panel()), _run(_panel(48))
    assert (same["direction_sign"], reverse["direction_sign"]) == (1, -1)
    assert same["rebal_audit"][:2] == reverse["rebal_audit"][:2]
    for leg, returns in same["is_period_returns"].items():
        assert reverse["is_period_returns"][leg][:2] == pytest.approx(returns[:2])
    assert _first_test(same)["ls_weights"]["S0USDT"] > 0 > _first_test(reverse)["ls_weights"]["S0USDT"]


def test_later_factor_changes_cannot_refit_earlier_partial_rebalancing():
    panel = _panel()
    before = _run(panel)
    for rows in panel.values():
        for t in range(48, len(rows)):
            rows[t]["funding_rate"] *= (t - 48) * (1 if (t // 16) % 2 else -1)
    after = _run(panel)
    assert before["rebal_audit"][0]["gp_ls_weights"] == after["rebal_audit"][0]["gp_ls_weights"]
    assert before["is_period_returns"]["gp_ref"][0] == after["is_period_returns"]["gp_ref"][0]


def test_rolling_correlations_follow_applied_direction_and_report_label_end():
    panel = _panel(48)
    same, reverse = _run(_panel()), _run(panel)
    assert same["rolling_cs_ic"][:10] == reverse["rolling_cs_ic"][:10]
    timestamps = [r["t"] for r in panel["S0USDT"]]
    for row in reverse["rolling_cs_ic"]:
        assert row["label_end_t"] == timestamps[timestamps.index(row["t"]) + 8]
    assert reverse["rebal_audit"][0]["direction_sign"] == 1
    assert _first_test(reverse)["direction_sign"] == -1


def test_too_few_tradable_symbols_does_not_create_positions():
    panel = _panel(48)
    for rows in list(panel.values())[:4]:
        rows[160]["halted"] = True
    first = _first_test(_run(panel))
    assert len(first["universe"]) == 2
    assert first["direction_sign"] == -1
    assert first["ls_weights"] == first["gp_ls_weights"] == first["cta_weights"] == {}
    assert first["turnovers"]["ls"] == first["turnovers"]["gp_ls"] == 0


def test_test_period_uses_frozen_direction_and_starts_without_inventory():
    a, b = _run(_panel()), _run(_panel(160))
    assert a["direction_sign"] == b["direction_sign"] == 1
    assert a["is_period_returns"] == b["is_period_returns"]
    assert _first_test(a) == _first_test(b)
    for result in (a, b):
        entry = _first_test(result)
        assert entry["turnovers"]["ls"] == pytest.approx(1.0)
        params = result["summary"]["gp_comparison"]
        scale = params["gp_alpha"] * params["gp_aim_discount"]
        for symbol, weight in entry["ls_weights"].items():
            assert entry["gp_ls_weights"][symbol] == pytest.approx(weight * scale, abs=1e-6)
        assert entry["turnovers"]["gp_ls"] == pytest.approx(scale)
    assert a["oos_period_returns"]["ls"][0] > 0 > b["oos_period_returns"]["ls"][0]


@pytest.mark.parametrize("values", [
    {"v": 0}, {"v": None}, {"v": -1}, {"v": True}, {"v": np.nan}, {"v": np.inf},
    {"volume": 0}, {"volume": 500}, {"c": True}, {"close": 10.0},
    {"halted": True}, {"suspended": True}, {"tradable": False},
])
def test_bar_eligibility_rejects_bad_prices_volumes_and_halts(values):
    panel = _panel()
    panel["S0USDT"][160].update(values)
    aligned = _align_universe_panel(panel)
    assert not aligned["tradable_mask"][160, 0]
    assert aligned["close_ff"][160, 0] == panel["S0USDT"][159]["c"]


@pytest.mark.parametrize("price", [None, 0, np.nan])
def test_day_without_prices_keeps_the_clock(price):
    panel = _panel()
    for rows in panel.values():
        rows[-1].pop("c")
        if price is not None:
            rows[-1]["c"] = price
    aligned = _align_universe_panel(panel)
    assert len(aligned["ts"]) == 200
    assert not aligned["tradable_mask"][-1].any()
    np.testing.assert_array_equal(aligned["close_ff"][-1], aligned["close_ff"][-2])


@pytest.mark.parametrize("volume", [{}, {"volume": 1000}, {"v": 1000, "volume": 1000}])
def test_valid_and_legacy_bars(volume):
    panel = _panel()
    row = panel["S0USDT"][160]
    row.pop("v")
    row.update(volume)
    aligned = _align_universe_panel(panel)
    assert aligned["tradable_mask"][160, 0]
    assert aligned["close_ff"][160, 0] == row["c"]


@pytest.mark.parametrize("index", [159, 160, 161, 168, 199])
def test_future_halt_cannot_reweight_an_open_trade(index):
    panel = _panel()
    row = panel["S0USDT"][index]
    row.update(v=0, c=1.0)
    result = _run(panel)
    first = _first_test(result)
    if index in (159, 160):
        assert "S0USDT" not in first["universe"]
        assert "S0USDT" not in first["ls_weights"]
    else:
        assert first["ls_weights"]["S0USDT"] == 0.25
    if index == 199:
        assert "S0USDT" not in [r["symbol"] for r in result["latest_ranking"]]
    if index == 168:
        del panel["S0USDT"][index]
        missing = _run(panel)
        assert first == _first_test(missing)
        assert result["oos_period_returns"]["ls"][0] == missing["oos_period_returns"]["ls"][0]


@pytest.mark.parametrize("halt", ["halted", "missing", "zero", "all"])
def test_frozen_inventory_is_not_traded_and_reopening_loss_is_charged(halt):
    panel = _panel()
    rows = panel["S0USDT"]
    if halt == "missing":
        del rows[168]
    elif halt == "zero":
        rows[168]["v"] = 0
    else:
        for bars in panel.values() if halt == "all" else [rows]:
            bars[168]["halted"] = True
    before = _run(panel, fee_bps_one_way=0.0)
    offset = int(halt == "missing")
    price_change = -0.4 * rows[176 - offset]["c"] / rows[167]["c"]
    for bar in rows[169 - offset:]:
        for key in ("o", "h", "l", "c"):
            bar[key] *= 0.6
    after = _run(panel, fee_bps_one_way=0.0)
    assert before["rebal_audit"][:-2] == after["rebal_audit"][:-2]
    step = after["rebal_audit"][-3]
    assert step["t"] == 168 and "S0USDT" not in step["universe"]
    frozen = step["frozen_weights"]
    for leg in ("ls", "gp_ref", "gp_ls", "q_top", "cta", "benchmark"):
        assert frozen[leg]["S0USDT"] > 0
    for leg, rets in after["oos_period_returns"].items():
        change = rets[1] - before["oos_period_returns"][leg][1]
        assert change == pytest.approx(price_change * frozen[leg]["S0USDT"])
    if halt == "all":
        assert all(step["turnovers"][k] == 0 for k in ("ls", "gp_ls", "gp_ref", "cta"))
    else:
        assert sum(map(abs, step["ls_weights"].values())) + frozen["ls"]["S0USDT"] <= 1.000002
    assert after["settlement_complete"]


def test_multiple_frozen_steps_keep_exact_units_and_only_charge_tradable_exits():
    panel = _panel()
    for bars in panel.values():
        for bar in bars[168:177]:
            bar["halted"] = True
    result = _run(panel, fee_bps_one_way=10.0)
    for leg, rets in result["oos_period_returns"].items():
        start, frozen, still_frozen, _ = result["rebal_audit"][-4:]
        weights = frozen["frozen_weights"][leg]
        assert weights == still_frozen["frozen_weights"][leg]
        assert frozen["turnovers"][leg] == still_frozen["turnovers"][leg] == rets[1] == 0
        w = start[f"{leg}_weights"]["S0USDT"]
        rows = panel["S0USDT"]
        assert weights["S0USDT"] == pytest.approx(w * rows[167]["c"] / rows[160]["c"] / (1 + rets[0]), abs=1e-6)
        assert rets[2] == pytest.approx(sum(w * (panel[s][184]["c"] / panel[s][167]["c"] - 1) for s, w in weights.items()))


def test_margin_call_cannot_sell_frozen_inventory_or_add_to_excess_exposure():
    panel = _panel()
    for symbol, bars in panel.items():
        bars[168]["c"] = bars[160]["c"] * (4.6 if symbol == "S5USDT" else 1)
    panel["S0USDT"][167]["c"] = panel["S0USDT"][160]["c"]
    panel["S0USDT"][168]["halted"] = True
    result = _run(panel, fee_bps_one_way=0.0)
    entry, frozen = result["rebal_audit"][-4:-2]
    assert entry["turnovers"]["ls"] == pytest.approx(1 + 0.25 * (1 + 1 + 4.6))
    assert frozen["frozen_weights"]["ls"]["S0USDT"] == pytest.approx(2.5)
    assert frozen["ls_weights"] == {}
    assert frozen["turnovers"]["ls"] == 0


@pytest.mark.parametrize(("exit_t", "segment"), [(153, "is"), (192, "oos")])
def test_frozen_exit_is_settled_only_when_tradable_in_same_segment(exit_t, segment):
    panel = _panel()
    rows = panel["S0USDT"]
    for bar in rows[exit_t:exit_t + 2]:
        bar["halted"] = True
    before = _run(panel)
    for bar in rows[exit_t + 2:]:
        for key in ("o", "h", "l", "c"):
            bar[key] *= 0.6
    after = _run(panel)
    assert before["settlement_complete"] and after["settlement_complete"]
    end_ts = rows[exit_t]["t"]
    assert before["period_end_ts"] == after["period_end_ts"]
    times = after["period_end_ts"][segment]
    assert times == sorted(set(times))
    assert times[-1] == rows[exit_t + 2]["t"]
    for leg, values in before[f"{segment}_period_returns"].items():
        later = after[f"{segment}_period_returns"][leg]
        assert len(values) == len(later) == len(times)
        assert values[:-1] == later[:-1]
    assert after["summary"][f"ls_sharpe_{segment}"] is None
    assert [r for r in before["curves"] if r["t"] <= end_ts] == [r for r in after["curves"] if r["t"] <= end_ts]
    step = next(r for r in after["deferred_settlements"] if r["segment"] == segment and r["leg"] == "ls")
    assert step["t"] == rows[exit_t + 2]["t"]
    assert step["net_return"] < -0.08 and step["turnover"] > 0
    assert step["fee"] == pytest.approx(step["turnover"] * 0.0004)
    assert step["net_return"] == pytest.approx(step["turnover"] * (1 - rows[exit_t - 1]["c"] / rows[exit_t + 2]["c"]) - step["fee"])
    assert after[f"{segment}_period_returns"]["ls"][-1] == step["net_return"]
    total = np.prod(1 + np.array(after["is_period_returns"]["ls"] + after["oos_period_returns"]["ls"]))
    assert after["curves"][-1]["ls_eq"] == pytest.approx(total, abs=5.1e-6)
    if segment == "is":
        assert _first_test(after)["turnovers"]["ls"] == pytest.approx(1.0)


@pytest.mark.parametrize(("exit_t", "end_t", "segment"), [(153, 160, "is"), (192, 200, "oos")])
def test_unsettled_inventory_cannot_be_reported_as_a_completed_exit(exit_t, end_t, segment):
    panel = _panel()
    for bars in panel.values():
        for bar in bars[exit_t:end_t]:
            bar["halted"] = True
    result = _run(panel)
    assert not result["settlement_complete"]
    unresolved = result["unsettled_positions"]
    assert {r["segment"] for r in unresolved} == {segment}
    assert {r["leg"] for r in unresolved} >= {"ls", "gp_ref", "gp_ls", "q_top", "q1", "q_mid", "cta", "benchmark"}
    assert all(r["last_mark_t"] == panel[r["symbol"]][exit_t - 1]["t"] and r["weight"] for r in unresolved)
    if segment == "oos":
        terminal = result["summary"]["terminal_liquidation"]
        assert all(v == 0 for v in terminal["q_turnovers"])
        assert all(terminal[f"{leg}_turnover"] == 0 for leg in ("ls", "gp_ls", "gp_ref", "cta"))
    else:
        assert _first_test(result)["frozen_weights"] == {}


def test_deferred_gross_return_is_independent_of_fees_for_identical_positions():
    panel = _panel()
    weights = _run(panel)["rebal_audit"][-1]["ls_weights"]
    long, short = max(weights, key=weights.get), min(weights, key=weights.get)
    for rows in panel.values():
        price = rows[184]["c"]
        for bar in rows[185:193]:
            bar.update(o=price, h=price, l=price, c=price)
    base = _run(panel)["summary"]["ls_gross_total_ret_pct"]
    for symbol, lag, move in ((long, 2, 1.25), (short, 4, 1.10)):
        rows = panel[symbol]
        for bar in rows[192:192 + lag]:
            bar["halted"] = True
        price = rows[184]["c"] * move
        rows[192 + lag].update(o=price, h=price, l=price, c=price)
    free, paid = (_run(panel, fee_bps_one_way=fee) for fee in (0, 100))
    assert [r["ls_weights"] for r in free["rebal_audit"]] == [r["ls_weights"] for r in paid["rebal_audit"]]
    expected = (100 + base) * (1 + weights[long] * .25 + weights[short] * .10) - 100
    gross = free["summary"]["ls_gross_total_ret_pct"]
    assert gross == pytest.approx(expected, abs=.011)
    assert paid["summary"]["ls_gross_total_ret_pct"] == gross


def test_reopening_after_final_mark_cannot_hide_bankruptcy():
    panel = _panel()
    last = _run(panel)["rebal_audit"][-1]
    short = min(last["ls_weights"], key=last["ls_weights"].get)
    rows = panel[short]
    end = last["exit_t"]
    rows[end]["halted"] = True
    flat = _run(panel)
    for bar in rows[end + 1:]:
        for key in ("o", "h", "l", "c"):
            bar[key] *= 20
    crashed = _run(panel)
    assert crashed["summary"]["solvency_audit"]["ls_bankrupt"]
    assert crashed["curves"][-1]["ls_eq"] == 0
    assert np.prod(1 + np.array(crashed["oos_period_returns"]["ls"])) == 0
    assert crashed["period_end_ts"]["oos"][-1] == rows[end + 1]["t"]
    assert crashed["oos_period_returns"]["ls"][:-1] == flat["oos_period_returns"]["ls"][:-1]
    assert crashed["summary"]["ls_sharpe_oos"] is None
    assert crashed["summary"]["gp_comparison"]["sharpe_oos_delta"] is None
    assert crashed["summary"]["ls_sharpe_is"] == flat["summary"]["ls_sharpe_is"]


def test_registry_rejects_incomplete_settlement():
    from quant_system.research_os.hypothesis_registry import run_cross_sectional_study

    panel = _panel()
    for bars in panel.values():
        for bar in bars[192:]:
            bar["halted"] = True
    result = run_cross_sectional_study(
        market="crypto", interval="1h", factor_id="funding_carry_slow", panel_override=panel,
    )
    assert not result["ok"] and result["settlement_complete"] is False
