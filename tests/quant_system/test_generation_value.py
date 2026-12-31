"""训练期增量和跨代时间边界回归。"""
import numpy as np
import pytest

from quant_system.research_os import nested_validation as nv
from quant_system.research_os.asymmetric_scheduler import AsymmetricFactorScheduler


def _bars(n):
    return [dict(t=1600000000 + i*86400, c=100.0+i, v=1e6, o=99+i, l=98+i, h=101+i)
            for i in range(n)]


def test_budget_and_reverse_clock(tmp_path):
    scheduler = AsymmetricFactorScheduler(tmp_path / "test.json")
    opts = dict(training_only=True, trial_budget=2, interval="1d")
    r = scheduler.run_asymmetric_cycle(_bars(180), **opts)
    assert r["round_trials_evaluated"] == r["cumulative_trials"] == 2
    with pytest.raises(ValueError, match="时间"):
        scheduler.run_asymmetric_cycle(_bars(170), **opts)
    assert scheduler.get_snapshot()["generation"] == 1


def _path(mean, w, n=140):
    x = np.arange(n)
    return dict(returns=0.003*np.sin(x) + mean*(1 + 0.1*np.cos(1.5*x)),
                weights=np.full((n, 1), w), slippage=np.zeros(n), turnover=np.zeros(n),
                timestamps=x)


def test_negative_removed_and_remaining_weight_not_inflated():
    factors = [dict(id="a", weight=0.6), dict(id="b", weight=0.4)]

    def play(fs, blend):
        ids = tuple(x["id"] for x in fs)
        return _path({(): 0, ("a",): 0.002, ("b",): -0.001, ("a","b"): 0.001}[ids], blend)

    audit = nv.audit_incremental_value(factors, 0.3, play, 252)
    assert [x["id"] for x in audit["kept"]] == ["a"]
    assert audit["blend"] == pytest.approx(0.18)
    assert audit["decisions"]["b"]["marginal"]["net_delta_pct"] < 0
    assert audit["trials"] == 4
    assert factors[0]["weight"] == 0.6


def test_collinear_or_harmful_factors_restore_baseline():
    factors = [dict(id="a", weight=1), dict(id="b", weight=1)]
    for effect in (-0.002, 0.002):
        def play(fs, blend, effect=effect):
            return _path(effect if fs else 0, float(bool(fs)))
        result = nv.audit_incremental_value(factors, 0.3, play, 252)
        assert result["kept"] == [] and result["blend"] == 0
        assert result["status"] == "baseline"


def test_slippage_short_history_and_clock_mismatch():
    def play(fs, blend):
        r = _path(0.002 if fs else 0, blend)
        if fs:
            r["slippage"][:] = 0.003
        return r
    fs = [dict(id="a", weight=1)]
    assert not nv.audit_incremental_value(fs, 0.3, play, 252)["kept"]
    out = nv.audit_incremental_value(fs, 0.3, lambda x,w: _path(w, w, 59), 252)
    assert not out["kept"]
    def shifted(xs, w):
        r = play(xs, w)
        if xs:
            r["timestamps"] += 1
        return r
    with pytest.raises(ValueError, match="时间"):
        nv.audit_incremental_value(fs, 0.3, shifted, 252)


def test_training_gate_never_reads_future_or_persistent_state(monkeypatch):
    from quant_system.research_os.ai_central_dispatcher import _CTA_RECIPES

    ts = np.array([b["t"] for b in _bars(500)])
    panel = {}
    rng = np.random.default_rng(44)
    for symbol in ("SPY", "QQQ", "XLE", "GLD", "XLB", "XLF"):
        c = 100*np.exp(rng.normal(0.001, 0.015, len(ts)).cumsum())
        panel[symbol] = [dict(t=int(t), c=p, o=p, h=1.02*p, l=0.98*p, v=1e6+i, qv=p*(1e6+i))
                         for i, (t,p) in enumerate(zip(ts,c))]
    original = nv.AsymmetricFactorScheduler.run_asymmetric_cycle
    seen = []

    def watch(self, bars, **kwargs):
        assert not self.ledger_path.exists()
        assert max(b["t"] for rows in kwargs["panel"].values() for b in rows) == ts[319]
        assert kwargs["trial_budget"] == 15
        seen.append(bars[-1]["t"])
        return original(self, bars, **kwargs)

    monkeypatch.setattr(nv.AsymmetricFactorScheduler, "run_asymmetric_cycle", watch)
    recipes = _CTA_RECIPES[-2:]
    first = nv.prepare_incremental_audits(panel, ts[:400], recipes, "tradfi", "1d")
    assert first["status"] == "evaluated" and first["audit_first"] == ts[332]
    assert first["train_last"] == ts[399] and first["trials"] >= first["factor_trials"] > 0
    for bars in panel.values():
        for b in bars[400:]:
            b.update(o=900, c=901, h=902, l=899, v=1e9)
    record, runs = nv.run_fold(panel, ts, 400, recipes, "tradfi", "1d")
    assert seen == [ts[319], ts[319]]
    assert record["incremental_audits"] == first
    winner = first["by_recipe"][record["selections"]["grid_on"]]
    assert runs["grid_on"]["injected"] == [f["id"] for f in winner["kept"]]
    assert record["inner_trials"] == len(recipes) + first["trials"] - first["factor_trials"]


def test_insufficient_training_tail_never_approves():
    result = nv.prepare_incremental_audits({}, np.arange(260), [], "tradfi", "1d")
    assert result["status"] == "insufficient" and not result["by_recipe"]


def test_recheck_after_pruning_rejects_redundant_survivors():
    # 去掉第三个因子后，前两个因子的组合与单独加入任一因子的收益相同。
    factors = [dict(id=k, weight=1.0) for k in "abc"]
    means = {"": 0, "a": 0.002, "b": 0.002, "c": -0.001,
             "ab": 0.002, "ac": 0, "bc": 0, "abc": 0.001}

    def play(fs, blend):
        return _path(means["".join(f["id"] for f in fs)], blend)

    result = nv.audit_incremental_value(factors, 0.3, play, 252, recipe_count=2)
    assert result["alpha"] == pytest.approx(0.05 / (2 * 11))
    assert result["portfolio"]["passed"]
    for k in "ab":
        d = result["decisions"][k]
        assert d["alone"]["passed"] and d["marginal"]["passed"]
        assert not d["final"]["passed"]
    assert result["trials"] == 8
    assert not result["kept"] and result["blend"] == 0.0

