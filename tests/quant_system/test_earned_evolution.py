"""可兑现因子研究的时点、等预算和执行约束。"""
import numpy as np
import pytest

from quant_system.research_os import earned_evolution as ev


def test_receipts_must_be_new_complete_and_chronological():
    book = ev.Memory("earned")
    batch = book.batch()
    scores = dict.fromkeys(batch, 1.0)
    assert len(set(batch)) == 13
    for bad in (dict(list(scores.items())[:-1]), dict(scores, bad=2), dict(scores, **{batch[0]: np.nan})):
        with pytest.raises(ValueError):
            book.settle(1, 90, bad)
    book.settle(1, 90, scores)
    assert book.batch()[:4] == list(ev.LIBRARY)[7:11]
    for start in (1, 90, 89):
        with pytest.raises(ValueError):
            book.settle(start, 110, dict.fromkeys(book.batch(), 1.0))
    assert book.generation == 1


def test_only_completed_contributions_survive_and_suspension_expires():
    books = [ev.Memory(k) for k in ("single", "veto", "earned")]
    for g in range(4):
        for b in books:
            ids = b.batch()
            assert len(set(ids)) == 13
            scores = {f: (-1.0 if g == 0 else 0.5) for f in ids}
            b.settle(100*g, 100*g+90, scores)
        if g == 0:
            assert books[0].batch() != books[1].batch()
        if g == 1:
            assert books[0].batch() == books[1].batch()
    assert books[0].generation == books[2].generation == 4


def test_previous_session_only_no_fill():
    days = [1, 2, 4, 5]
    points = [(1, 30, 25), (4, 5, 20), (5, 200, 1)]
    np.testing.assert_allclose(ev.lag_curve(days, points), [0, 1, 0, -1], atol=1e-12)
    with pytest.raises(ValueError):
        ev.lag_curve(days, points + points)


def test_allocation_bound_and_unchanged_risk():
    w = np.array([0.4, 0.3, 0.2, 0.1])
    s = np.array([-1., 0., 0., 1.])
    cov = np.eye(4)
    new = w + ev.adjust(w, s, cov)
    np.testing.assert_allclose(new, [0.3, 0.3, 0.2, 0.2])
    assert new @ cov @ new <= w @ cov @ w
    assert new.sum() == pytest.approx(w.sum())
    assert not ev.adjust(w, -s, cov).any()
    assert not ev.adjust(w, np.ones(4), cov).any()
    assert not ev.adjust(w, s, np.diag([1, 1, 1, 10])).any()


def test_direction_disagreement_cannot_be_selected_as_the_weakest_holding():
    weights = np.array([0.6, 0.4, 0., 0.])
    signal = np.ma.masked_array([0., 1., 0., 0.], mask=[True, False, False, False])
    assert not ev.adjust(weights, signal, np.eye(4)).any()
    assert ev.adjust(weights, signal.data, np.eye(4))[0] == pytest.approx(-0.1)


def test_inherited_conflicts_stay_at_baseline_when_other_assets_can_trade():
    weights = np.array([0.4, 0.3, 0.2, 0.1])
    parent = np.array([-1., -1., 0.5, 1.])
    child = np.array([1., -1., 0., 1.])
    combined = ev.directional_consensus(parent, child)
    next_round = ev.directional_consensus(combined, np.ones(4) * [-1., -1., 1., 1.])
    for signal in (combined, next_round):
        np.testing.assert_array_equal(signal.mask, [True, False, True, False])
        np.testing.assert_allclose(ev.adjust(weights, signal, np.eye(4)), [0., -0.1, 0., 0.1])


def test_only_new_observations_affect_memory():
    b = ev.Memory("earned")
    ids = b.batch()
    scores = dict.fromkeys(ids, -0.5)
    scores[ids[2]] = 0.4
    b.settle(100, 190, scores)
    assert b.batch()[4] == ids[2]
    second = dict.fromkeys(b.batch(), -0.1)
    key, value = b.settle(203, 293, second)
    assert key == ids[2] and value == pytest.approx(0.15)
    assert b.estimate(ids[1]) == -0.5
    assert ev.Memory("earned").estimate(key) == 0.0


def test_fill_uses_lagged_signal_and_never_earns_same_day_return():
    w = object.__new__(ev.Window)
    w.start = 100
    w.close = np.full((116, 4), 100.)
    w.ret = np.zeros_like(w.close)
    w.ret[100:102, -1] = [0.5, 0.1]
    w.cov = [np.eye(4)]*16
    holdings = np.tile([0.4, 0.3, 0.2, 0.1], (16, 1))
    holdings[-1] = 0
    w.base = dict(weights=holdings, turnover=np.zeros(16), slippage=np.zeros(16),
                  returns=np.zeros(16), taker_slippage=np.full(16, 0.0003))
    x = np.zeros_like(w.ret)
    x[98] = [-1, 0, 0, 1]
    path = w.replay(x)
    assert path["net"][0] == pytest.approx(-0.2 * 0.0008)
    assert path["net"][1] == pytest.approx(0.01)
    assert path["turnover"].sum() == pytest.approx(0.4)
    assert path["net"].sum() == pytest.approx(0.01 - 0.4 * 0.0008)
    assert path["stress"].sum() == pytest.approx(0.01 - 0.4 * 0.0011)
    x[99:] = 1e6
    np.testing.assert_array_equal(w.replay(x)["net"][:5], path["net"][:5])


def test_buy_duration_keeps_point_in_time_mask():
    from quant_system.research_os.orderflow_features import extract_microstructure_features

    panel = {s: [dict(t=1600000000+i*86400, c=100+i, o=99+i, h=102+i, l=97+i,
                      v=1e6+i if i != 50 else 0) for i in range(160)] for s in "ABCD"}
    key = "buy_notional_duration"
    assert key not in ev.build_aligned_feature_panel(panel).fields
    bundle = ev.build_aligned_feature_panel(panel, include_buy_duration=True)
    expected = extract_microstructure_features(panel["A"])["fields"][key]
    np.testing.assert_allclose(bundle.fields[key][:50, 0], expected[:50])
    assert np.isnan(bundle.fields[key][50]).all()


def test_future_prices_and_volatility_cannot_reselect():
    from scripts.run_generation_value import RECIPE

    ts = np.arange(370) * 86400 + 1600000000
    rng = np.random.default_rng(2113)
    panel = {}
    for sym in ("SPY", "QQQ", "XLE", "GLD", "XLB", "XLF"):
        prices = 100*np.exp(rng.normal(0.001, 0.015, len(ts)).cumsum())
        panel[sym] = [dict(t=int(t), c=p, o=p, h=1.02*p, l=0.98*p, v=1e6+i, qv=p*(1e6+i))
                      for i, (t, p) in enumerate(zip(ts, prices))]
    curve = np.sin(np.arange(len(ts)))

    def select():
        w = ev.Window(panel, ts[:295], 192, curve[:295], RECIPE)
        book = ev.Memory("curve")
        decision = ev.discover(w, book)
        with pytest.raises(ValueError):
            ev.discover(w, book)
        with pytest.raises(ValueError):
            ev.audit(w, decision, "curve")
        return decision

    decision = select()
    for rows in panel.values():
        for b in rows[295:]:
            b.update(o=950, c=900, h=960, l=890, v=1e10)
    curve[295:] = 1e6
    assert decision == select()


def _synthetic_evidence(tmp_path):
    """公开副本没有私人记录。用固定人工行情实际执行两阶段，沿用全部核账断言。"""
    import json
    from scripts.run_earned_evolution import fold, sha, summarize

    days = np.arange("2011-01-01", "2025-01-01", dtype="datetime64[D]")
    years = days.astype("datetime64[Y]").astype(int) + 1970
    years_out = range(2015, 2025, 2)
    ts = np.concatenate([days[(years == y) & np.is_busday(days)][:252 if y < 2021 else 251]
                         for y in range(2011, 2025)]).astype("datetime64[s]").astype(int)
    rng = np.random.default_rng(2113)
    panel = {}
    for symbol in ("SPY", "QQQ", "XLE", "GLD", "XLB", "XLF"):
        prices = 100 * np.exp(rng.normal(0.001, 0.015, len(ts)).cumsum())
        panel[symbol] = [dict(t=int(t), c=p, o=p, h=1.02*p, l=0.98*p, v=1e6+i, qv=p*(1e6+i))
                         for i, (t, p) in enumerate(zip(ts, prices))]
    curve = np.sin(np.arange(len(ts)))
    first, second = tmp_path / "single.json", tmp_path / "memory.json"
    frozen = {}
    for stage, dest in (("single", first), ("memory", second)):
        folds, paths = zip(*(fold(y, panel, ts, curve, stage, frozen.get(y), True) for y in years_out))
        record = summarize(stage, folds, paths)
        record["inputs"] = {"synthetic": True, "formulas": ev.LIBRARY}
        if stage == "memory":
            record["first_sha256"] = sha(first.read_bytes())
        dest.write_bytes(json.dumps(record, default=lambda x: x.item(), allow_nan=False).encode())
        frozen = {f["year"]: f for f in json.loads(dest.read_bytes())["folds"]}
    return first, second


def test_frozen_evidence_and_budget_reconcile(tmp_path):
    import json
    from scripts.run_earned_evolution import FIRST, GROUPS, PLAN, SECOND, sha

    # 任一研究文件存在时必须完整核对本地原件，缺一件也不得回退到人工行情。
    a, b = ((FIRST, SECOND) if any(p.exists() for p in (FIRST, SECOND, PLAN))
            else _synthetic_evidence(tmp_path))
    first = json.loads(a.read_text("utf8"))
    second = json.loads(b.read_text("utf8"))
    assert second["first_sha256"] == sha(a.read_text("utf8").encode())
    assert first["inputs"] == second["inputs"] and first["inputs"]["formulas"] == ev.LIBRARY
    for stage, result in (("single", first), ("memory", second)):
        assert result["trials"] == 260 * len(GROUPS[stage])
        assert result["audits"] == 5 * len(GROUPS[stage])
        assert sum(f["n"] for f in result["folds"]) == 2516
        last = -1
        for old, fold in zip(first["folds"], result["folds"], strict=True):
            assert last < fold["first"] < fold["last"]
            last = fold["last"]
            for k in ("base", "single", "gated_single"):
                assert fold["hashes"][k] == old["hashes"][k]
            for mode in GROUPS[stage]:
                book = ev.Memory(mode)
                for step in fold["rounds"]:
                    r = step[mode]
                    assert len(r["scores"]) == 13
                    assert book.settle(r["start"], r["end"], r["scores"]) == (r["choice"], r["score"])
                assert book.generation == 4
                assert book.last < fold["audit_start"] < fold["audit_end"] < fold["first"]
                approved = fold["audits"][mode]["passed"]
                assert fold["hashes"]["gated_"+mode] == fold["hashes"][mode if approved else "base"]


def test_paired_gate_does_not_round_across_the_trial_limit():
    from statistics import NormalDist

    from quant_system.research_os.purged_validation import diebold_mariano_paired_test

    # 交替正负一使总体方差为一，关闭滞后修正后均值标准误为十分之一。
    threshold = .05 / 26000
    baseline = np.tile([1., -1.], 50)
    for expected in (1.924e-6, 1.921e-6):
        spread = -NormalDist().inv_cdf(expected) / 10
        result = diebold_mariano_paired_test(baseline + spread, np.zeros(100), max_lag=0)
        assert (result["p_value"] < threshold) == (expected < threshold)
        assert result["p_value"] == pytest.approx(expected, rel=1e-10, abs=1e-15)


def test_equal_parent_child_ranks_do_not_move_money():
    ranks = ev.cs_rank_masked(np.arange(15.0)[None, :])[0]
    # 两代恰好反向。只拿两只可调的基金，均值在数学上同为零。
    neutral = ((ranks + ranks[::-1]) * 0.5)[[2, 5]]
    w = np.array([0.6, 0.4])
    assert not ev.adjust(w, neutral, np.eye(2)).any()
    assert ev.directional_consensus(neutral, np.array([-1.0, 1.0])).mask.all()
    np.testing.assert_allclose(ev.adjust(w, np.array([0.0, 1e-10]), np.eye(2)), [-0.1, 0.1])


def test_rank_ties_keep_order_and_mask():
    weights = np.array([0.5, 0.3, 0.1, 0.1])
    close = np.nextafter(0.5, 1.0)
    score = np.array([-0.5, 0.5, close, 0.0])
    np.testing.assert_allclose(ev.adjust(weights, score, np.eye(4)), [-0.1, 0.1, 0.0, 0.0])
    masked = np.ma.masked_array(score, mask=[0, 1, 0, 0])
    np.testing.assert_allclose(ev.adjust(weights, masked, np.eye(4)), [-0.1, 0.0, 0.1, 0.0])
