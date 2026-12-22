"""分折发现、选参、执行的时点隔离回归。"""
import numpy as np
import pytest

from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline


def _panel(n=310):
    rng = np.random.default_rng(82)
    panel = {}
    for sym in ("SPY", "QQQ", "XLE", "XLF", "GLD", "XLB"):
        prices = 100 * np.exp(np.cumsum(rng.normal(0.001, 0.012, n)))
        panel[sym] = [
            dict(t=1514808000 + t * 86400, c=p, o=p, h=p * 1.02, l=p * 0.98,
                 v=1e6 + t, qv=p * (1e6 + t))
            for t, p in enumerate(prices)
        ]
    return panel


def _shock(panel, start):
    for bars in panel.values():
        for k, b in enumerate(bars[start:]):
            for field in ("o", "h", "l", "c"):
                b[field] *= 1.4 if k % 2 else 0.55
            b["v"] *= 5


def test_prefix_invariant_execution_and_panel_semantics(monkeypatch):
    from quant_system.research_os import factor_lab
    shapes = []
    original = factor_lab.compile_and_eval_panel_factor

    def evaluate(*args, **kwargs):
        values = original(*args, **kwargs)
        shapes.append(values.shape)
        return values

    monkeypatch.setattr(factor_lab, "compile_and_eval_panel_factor", evaluate)
    panel = _panel()
    options = dict(market="tradfi", interval="1d", allow_short=False,
                   elite_factor_formulas=[dict(id="rank", formula="cs_rank(ret_5)", weight=1.0)],
                   rebalance_mode="gp_dynamic", trend_response_mode="man_ahl_bell")
    run_pure_math_cta_pipeline(panel, **options)
    assert shapes == [(310, 6)]
    before = run_pure_math_cta_pipeline(panel, validation_window=(180, 192), **options)
    _shock(panel, 258)
    after = run_pure_math_cta_pipeline(panel, validation_window=(180, 192), **options)
    assert before["injected"] == ["rank"]
    assert np.any(before["turnover"][:66] > 0)
    for k in ("returns", "turnover", "weights", "slippage"):
        np.testing.assert_array_equal(before[k][:66], after[k][:66])
    assert not np.array_equal(before["returns"][66:], after["returns"][66:])


def test_missing_gap_rejected():
    with pytest.raises(ValueError, match="隔离"):
        run_pure_math_cta_pipeline(_panel(), validation_window=(180, 181))



def test_outer_future_cannot_reselect_or_change_path(tmp_path, monkeypatch):
    from quant_system.research_os.ai_central_dispatcher import _CTA_RECIPES
    from quant_system.research_os.nested_validation import run_fold

    monkeypatch.chdir(tmp_path)
    panel = _panel()
    ts = np.array([b["t"] for b in panel["SPY"]])
    recipes = _CTA_RECIPES[-2:]
    record, a = run_fold(panel, ts, 220, recipes, "tradfi", "1d", paired=True)
    assert record["train_last"] == ts[219] and record["test_first"] == ts[232]
    assert record["discovery_last"] == ts[175]
    assert record["selections"]["off"] == record["selections"]["on"]
    assert not a["off"]["injected"]
    assert a["probe"]["injected"] and np.any(a["probe"]["weights"] != a["off"]["weights"])
    _shock(panel, 270)
    replay, b = run_fold(panel, ts, 220, recipes, "tradfi", "1d", paired=True)
    assert replay == record
    for name in a:
        for field in ("returns", "turnover", "slippage", "weights"):
            np.testing.assert_array_equal(a[name][field][:38], b[name][field][:38])
        assert np.all(a[name]["weights"][-1] == 0)
    _shock(panel, 220)
    rerun, _ = run_fold(panel, ts, 220, recipes, "tradfi", "1d", paired=True)
    assert rerun == record


def test_five_folds_never_see_final_holdout(monkeypatch):
    from quant_system.research_os import nested_validation as nv
    from quant_system.research_os.ai_central_dispatcher import _CTA_RECIPES
    panel = _panel(510)
    seen = []
    original = nv.AsymmetricFactorScheduler.run_asymmetric_cycle

    def watch(self, bars, **kwargs):
        assert not self.ledger_path.exists()
        seen.append(bars[-1]["t"])
        return original(self, bars, **kwargs)

    monkeypatch.setattr(nv.AsymmetricFactorScheduler, "run_asymmetric_cycle", watch)
    result = nv.evaluate_nested_walk_forward(panel, _CTA_RECIPES[-2:], "tradfi", "1d")
    folds = result["folds"]
    assert len(folds) == 5 and seen == [f["discovery_last"] for f in folds]
    assert len(set(seen)) == 5
    assert all(f["train_last"] < f["test_first"] for f in folds)
    assert all(a["test_last"] < b["test_first"] for a, b in zip(folds, folds[1:]))
    assert folds[-1]["test_last"] == panel["SPY"][407]["t"]
    with pytest.raises(ValueError, match="不足"):
        nv.evaluate_nested_walk_forward(_panel(), _CTA_RECIPES[-2:], "tradfi", "1d")


def test_zero_paired_delta_is_not_evidence():
    from scripts.run_factor_ablation import paired_ci
    assert paired_ci([np.zeros(55), np.zeros(75)]) == [0, 0]


def test_short_listing_does_not_rewrite_overlay_history():
    from quant_system.research_os.cta_engine import _precompute_alphax_tactical_overlays

    close = np.r_[np.full(20, np.nan), np.full(22, 100.0), 160., 160., 160.][:, None]
    rv = np.full_like(close, 0.004)
    short = _precompute_alphax_tactical_overlays(close[:43], rv[:43])
    long = _precompute_alphax_tactical_overlays(close, rv)
    for a, b in zip(short, long):
        np.testing.assert_array_equal(a, b[:43])


def test_crypto_funding_and_open_interest_never_rewrite_history():
    panel = {s + "USDT": rows for s, rows in _panel().items()}
    for j, bars in enumerate(panel.values()):
        for i, bar in enumerate(bars):
            bar.update(oi=1e5 + 5*i, funding_rate=0.0001*(j-1), funding_interval_sec=28800)
    options = dict(market="crypto", interval="1d", validation_window=(180, 192),
                   elite_factor_formulas=[dict(id="funding", formula="cs_rank(funding_pressure)", weight=1.0)])
    before = run_pure_math_cta_pipeline(panel, **options)
    for bars in panel.values():
        for b in bars[260:]:
            b.update(oi=2e7, funding_rate=-0.05, funding_interval_sec=3600)
    after = run_pure_math_cta_pipeline(panel, **options)
    assert before["injected"] == ["funding"] and before["turnover"][:68].sum() > 0
    for k in ("returns", "weights", "slippage", "turnover"):
        np.testing.assert_array_equal(before[k][:68], after[k][:68])
    assert not np.array_equal(before["returns"][68:], after["returns"][68:])


def test_disordered_history_and_nonfinite_returns_rejected():
    from quant_system.research_os.nested_validation import metrics, run_fold

    panel = _panel()
    ts = np.array([b["t"] for b in panel["SPY"]])
    panel["QQQ"][15]["t"] = panel["QQQ"][14]["t"]
    with pytest.raises(ValueError, match="重复"):
        run_fold(panel, ts, 220, [], "tradfi", "1d")
    with pytest.raises(ValueError, match="无效"):
        metrics(np.array([0.001, np.nan, 0.0001]), 252)
