"""量价、成交和选择的时钟必须分离。"""
import numpy as np
import pytest

from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline


def _history(n=200):
    rng = np.random.default_rng(93)
    panel = {}
    for j in range(6):
        bars = []
        price = 100.
        for t in range(n):
            prev = price
            price *= np.exp(.002 * (2.5 - j) + rng.normal(0, .002))
            bars.append(dict(t=1680000000 + 3600*t, c=price, o=prev, h=max(price, prev),
                             l=min(price, prev), v=1000., qv=1000*price, tbv=500., tbqv=500*price,
                             n=100, funding_rate=(j - 2.5) * .0001))
        panel[f"S{j}USDT"] = bars
    return panel


def _play(panel, **kw):
    return run_pure_math_cta_pipeline(panel, market="crypto", interval="1h", allow_short=True,
                                      validation_window=(148, 160), **kw)


@pytest.mark.parametrize("mode", ["zero", "missing", "expired"])
def test_unfilled_entry_cannot_change_other_orders(mode):
    panel = _history()
    expected = _play(panel)
    weights = expected["weights"][0].copy()
    i = int(abs(weights).argmax())
    assert abs(weights[i]) > .1
    key = f"S{i}USDT"
    kw = {}
    if mode == "zero":
        panel[key][160].update(v=0., qv=0., tbv=0., tbqv=0., n=0)
    if mode == "missing":
        del panel[key][160]
    if mode == "expired":
        kw["pit_active_windows"] = {key: (0, panel[key][159]["t"])}
    actual = _play(panel, **kw)
    weights[i] = 0
    np.testing.assert_allclose(actual["weights"][0], weights, atol=1e-12)
    assert actual["turnover"][0] == pytest.approx(abs(weights).sum())


def test_hold_on_gap_and_mark_jump_once():
    panel = _history()
    opts = dict(rebalance_bars=48, enable_alphax_tactical=False)
    expected = _play(panel, **opts)
    weights = expected["weights"][0]
    i = int(abs(weights).argmax())
    leg = panel[f"S{i}USDT"]
    assert abs(weights[i]) > .1
    del leg[161]
    before = _play(panel, **opts)
    prior = leg[160]["c"]
    for k in ("o", "h", "l", "c"):
        leg[161][k] += .05 * prior
    after = _play(panel, **opts)
    np.testing.assert_allclose(after["weights"][:2], expected["weights"][:2])
    assert after["returns"][2] - before["returns"][2] == pytest.approx(.05 * weights[i])
    assert after["unpriced_positions"] > 0


@pytest.mark.parametrize("tactical", [False, True])
def test_end_halt_does_not_invent_a_fill(tactical):
    panel = _history()
    opts = dict(enable_alphax_tactical=tactical, rebalance_bars=1)
    before = _play(panel, **opts)
    i = int(abs(before["weights"][-2]).argmax())
    assert abs(before["weights"][-2, i]) > .01
    panel[f"S{i}USDT"][-1].update(v=0., qv=0., tbv=0., tbqv=0., n=0)
    after = _play(panel, **opts)
    np.testing.assert_allclose(after["weights"][:-1], before["weights"][:-1])
    assert after["weights"][-1, i] == pytest.approx(before["weights"][-2, i])
    assert after["unpriced_positions"] > 0
    full = run_pure_math_cta_pipeline(panel, market="crypto", interval="1h", allow_short=True, **opts)
    assert full["oos_audit"]["unpriced_positions"] > 0 and not full["oos_audit"]["passed_oos_gate"]


@pytest.mark.parametrize("unit", [1, 1000])
def test_future_listing_cannot_choose_anchor_or_influence_existing_symbols(unit):
    panel = _history()
    panel["SPY"] = panel.pop("S2USDT")
    before = run_pure_math_cta_pipeline(panel, market="crypto", interval="1h")
    fold = _play(panel)
    panel["BTCUSDT"] = _history()["S1USDT"]
    start = panel["SPY"][180]["t"] * unit
    opts = dict(pit_active_windows={"BTCUSDT": (start, None)})
    after = run_pure_math_cta_pipeline(panel, market="crypto", interval="1h", **opts)
    assert after["anchor_symbol"] == before["anchor_symbol"] == "SPY"
    np.testing.assert_allclose(before["oos_bar_returns"][:20], after["oos_bar_returns"][:20], atol=1e-12)
    np.testing.assert_allclose(fold["weights"][:20], _play(panel, **opts)["weights"][:20, :-1], atol=1e-12)


def test_fitted_training_parameters_never_reprice_earlier_trades():
    def run(panel):
        res = run_pure_math_cta_pipeline(panel, market="crypto", interval="1h",
                                        rebalance_mode="gp_dynamic", rebalance_bars=2)
        return [[r["hifi_ret"], r["hifi_turn"]] for r in res["curves"] if r["t"] < panel["S0USDT"][121]["t"]]
    panel = _history()
    before = run(panel)
    for bars in panel.values():
        for i, bar in enumerate(bars[121:]):
            for key in ("o", "h", "l", "c"):
                bar[key] *= 1.14 if i % 2 else .87
    assert np.count_nonzero(before) > 10
    np.testing.assert_allclose(before, run(panel), atol=1e-12)


def test_incomplete_path_stays_diagnostic(monkeypatch):
    from quant_system.research_os import nested_validation as nv

    monkeypatch.setattr(nv, "_play", lambda *args: {"ok": True, "unpriced_positions": 1})
    with pytest.raises(ValueError, match="缺估值"):
        nv._verified_play()


def test_horizon_extension_only_changes_the_mandatory_exit():
    panel = _history(220)
    short = _play({s: bars[:200] for s, bars in panel.items()})
    long = _play(panel)
    for key in ("weights", "returns", "slippage", "turnover"):
        np.testing.assert_allclose(short[key][:-1], long[key][:39], atol=1e-12)
    exit_volume = abs(long["weights"][39]).sum()
    assert exit_volume > 0
    np.testing.assert_array_equal(short["weights"][-1], 0.)
    assert short["turnover"][-1] - long["turnover"][39] == pytest.approx(exit_volume)
    exit_cost = .0005 * exit_volume + short["slippage"][-1] - long["slippage"][39]
    assert short["returns"][-1] == pytest.approx(long["returns"][39] - exit_cost)


def _stocks():
    panel = _history()
    for rows in panel.values():
        for i, bar in enumerate(rows):
            bar["t"] = 1680000000 + 86400*i
    return {f"S{i}": bars for i, bars in enumerate(panel.values())}


def _equity_replay(panel, fold=True):
    return run_pure_math_cta_pipeline(
        panel, market="tradfi", interval="1d", allow_short=False, rebalance_bars=10,
        enable_alphax_tactical=True, enable_pyramiding=True, fast_mode=True,
        validation_window=(148, 160) if fold else None,
    )


@pytest.mark.parametrize("gap", [False, True])
def test_equity_close_exit_waits_for_the_next_possible_fill(gap):
    panel = _stocks()
    ref = _equity_replay(panel)
    i = int(ref["weights"][0].argmax())
    w = ref["weights"][0, i]
    assert w > .01
    rows = panel[f"S{i}"]
    ratio = rows[161]["c"] / rows[160]["c"]
    for bar in rows[161:]:
        for key in ("o", "h", "l", "c", "qv", "tbqv"):
            bar[key] *= .60
    if gap:
        rows[162].update(v=0., qv=0., tbv=0., tbqv=0., n=0)
        original = _stocks()
        original[f"S{i}"][162].update(v=0., qv=0., tbv=0., tbqv=0., n=0)
        ref = _equity_replay(original)
        w = ref["weights"][0, i]
    r = _equity_replay(panel)
    for field in ("weights", "turnover", "slippage"):
        np.testing.assert_array_equal(ref[field][:2], r[field][:2])
    assert r["returns"][1] - ref["returns"][1] == pytest.approx(-.40 * w * ratio)
    fill = 3 if gap else 2
    assert r["weights"][fill-1, i] == pytest.approx(w)
    assert r["weights"][fill, i] == 0
    assert r["turnover"][fill] >= w


def test_equity_full_run_does_not_sell_at_the_close_that_triggers_the_exit():
    panel = _stocks()
    ref = _equity_replay(panel, fold=False)["curves"]
    t = 137
    ref = {c["t"]: c for c in ref}
    for rows in panel.values():
        for bar in rows[t:]:
            for key in ("o", "h", "l", "c", "qv", "tbqv"):
                bar[key] *= .60
    after = {c["t"]: c for c in _equity_replay(panel, fold=False)["curves"]}
    now, later = (panel["S0"][i]["t"] for i in (t, t + 1))
    assert after[now]["hifi_ret"] < -.01
    assert after[now]["hifi_turn"] == ref[now]["hifi_turn"]
    assert after[later]["hifi_turn"] > 0



def test_equity_surprise_gain_cannot_increase_same_day_holdings():
    panel = _stocks()
    ref = _equity_replay(panel)
    i = int(ref["weights"][0].argmax())
    rows = panel[f"S{i}"]
    for bar in rows[161:]:
        for key in ("o", "h", "l", "c", "qv", "tbqv"):
            bar[key] *= 1.40
    result = _equity_replay(panel)
    assert result["returns"][1] > ref["returns"][1] + .01
    np.testing.assert_array_equal(result["weights"][:2], ref["weights"][:2])
    assert result["weights"][2, i] == pytest.approx(ref["weights"][1, i] * 1.25)


def test_equity_filled_stop_cannot_be_reopened_by_same_rebalance():
    panel = _stocks()
    ref = _equity_replay(panel)
    i = int(ref["weights"][0].argmax())
    assert ref["weights"][6, i] > 0
    rows = panel[f"S{i}"]
    for bar in rows[165:]:
        for key in ("o", "h", "l", "c", "qv", "tbqv"):
            bar[key] *= .60
    r = _equity_replay(panel)
    np.testing.assert_array_equal(r["weights"][:6], ref["weights"][:6])
    assert r["weights"][5, i] > 0
    assert r["weights"][6, i] == 0
