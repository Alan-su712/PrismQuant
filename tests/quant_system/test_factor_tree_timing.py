"""树模型只能在训练前缀确定参评列；验证收益不得由缺失报价回填。"""

import numpy as np
import pytest
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from quant_system.research_os.factor_lab import evaluate_factor_library_with_tree


def _candles():
    prices = 100 * np.exp(np.cumsum(np.random.default_rng(119).normal(0, 0.002, 240)))
    return [
        dict(t=1680000000 + 3600 * t, c=p, o=p, h=p, l=p, v=1000., funding_rate=0.)
        for t, p in enumerate(prices)
    ]


def _run(rows, expressions=None, horizon=4):
    with threadpool_limits(limits=1):
        return evaluate_factor_library_with_tree(
            rows, expressions or ["close", "ret_1", "1 / funding_pressure"],
            forward_horizon=horizon, n_splits=4,
        )


@pytest.fixture
def fits(monkeypatch):
    records = []
    fit = HistGradientBoostingRegressor.fit
    predict = HistGradientBoostingRegressor.predict

    def train(self, x, y, **kw):
        records.append([x.copy(), y.copy()])
        return fit(self, x, y, **kw)

    def forecast(self, x, **kw):
        pred = predict(self, x, **kw)
        if len(records[-1]) == 2:
            records[-1].extend([x.copy(), pred.copy()])
        return pred

    monkeypatch.setattr(HistGradientBoostingRegressor, "fit", train)
    monkeypatch.setattr(HistGradientBoostingRegressor, "predict", forecast)
    return records


def test_first_fold_cannot_see_later_availability(fits):
    rows = _candles()
    for t in range(30, 65):
        rows[t]["funding_rate"] = 0.0001 * np.sign(np.sin(t))
    before = _run(rows)
    for bar in rows[180:]:
        bar["funding_rate"] = 0.0001
    after = _run(rows)
    assert before["ok"] and after["ok"] and len(fits) == 8
    for a, b in zip(fits[0], fits[4], strict=True):
        np.testing.assert_array_equal(a, b)
    assert before["factor_count"] == after["factor_count"] == 2
    assert before["ranking"] == after["ranking"]


@pytest.mark.parametrize("valid", [39, 40])
def test_column_count_excludes_warmup_embargo_and_validation(fits, valid):
    rows = _candles()
    # 240 根，第一折训练行为 [26, 106)，隔离带为 [106, 112)。
    for i, row in enumerate(rows):
        if i < 26 + valid or i >= 106:
            row["funding_rate"] = 0.0001
    result = _run(rows)
    assert result["ok"] and len(fits) == 4
    assert len(fits[0][0]) == 80
    assert result["factor_count"] == len(result["ranking"]) == (3 if valid == 40 else 2)
    assert all(x[0].shape[1] == result["factor_count"] for x in fits)


def test_no_substitution_of_late_folds_when_initial_training_is_insufficient(fits):
    rows = _candles()
    for bar in rows[106:]:
        bar["funding_rate"] = 0.0001
    result = _run(rows, ["close", "1 / funding_pressure"])
    assert not result["ok"] and not fits


def test_missing_feature_uses_fold_training_center_and_keeps_real_zero(fits):
    rows = _candles()
    for i, row in enumerate(rows):
        row["funding_rate"] = 0.0001 if i < 112 else 0.0002
    # 分母缺失造成的无效特征与零值特征应当可区分。
    for i in (40, 114):
        rows[i]["funding_rate"] = 0.0
    for i in (41, 115):
        rows[i]["funding_rate"] = -0.0001
    result = _run(rows, ["close", "1 + 1 / funding_pressure"])
    assert result["ok"] and len(fits) == 4
    x_train, _, x_eval, _ = fits[0]
    assert x_train[40 - 26, 1] == x_eval[114 - 112, 1] == 0
    assert x_train[41 - 26, 1] < 0 and x_eval[115 - 112, 1] < 0


@pytest.mark.parametrize("horizon", [1, 4, 9])
def test_no_training_label_can_reach_evaluation(fits, horizon):
    rows = _candles()
    a = _run(rows, horizon=horizon)
    assert a["ok"] and len(fits) == 4
    first_eval = 26 + len(fits[0][1]) + a["embargo_bars"]
    rows[first_eval]["c"] *= 2
    b = _run(rows, horizon=horizon)
    assert b["ok"] and len(fits) == 8
    np.testing.assert_array_equal(fits[0][1], fits[4][1])
    assert not np.array_equal(fits[0][2], fits[4][2])


@pytest.mark.parametrize("i", [54, 122, 239])
@pytest.mark.parametrize("field,value", [
    ("c", None), ("c", 0), ("c", np.nan), ("c", True), ("v", 0),
    ("halted", True), ("tradable", False), ("t", None), ("t", 0),
])
def test_bad_prices_unavailable_labels_or_invalid_clocks_fail_closed(i, field, value):
    rows = _candles()
    rows[i][field] = value
    assert not _run(rows)["ok"]


@pytest.mark.parametrize("offset", [-1, 0])
def test_duplicate_or_backwards_rows_do_not_form_a_label(offset):
    rows = _candles()
    rows[181]["t"] = rows[180]["t"] + offset
    assert not _run(rows)["ok"]
