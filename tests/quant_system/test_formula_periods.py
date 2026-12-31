"""时间参数必须按原意执行，不能把无效回看改成另一条因子。"""
import numpy as np
import pytest

from quant_system.research_os.factor_lab import compile_and_eval_factor, compile_and_eval_panel_factor


@pytest.mark.parametrize("formula", [
    "ts_mean(close, -3)", "delay(close, -1)", "ref(close, -0.1)", "ts_delta(close, -1)",
    "ts_ret(close, 1.9)", "ts_ema(close, 0)", "ts_corr(close, close, 2)",
    "ts_rank(close, 1)", "ts_slope(close, 2)", "ts_skew(close, 3)",
    "ts_zscore(close, 1)", "ts_recency(close, 121)", "hhi(close, 121)",
    "delta(close, 1 / 0)", "ret(close, close)", "rsi(close, 1)", "kaufman_er(close, 0)",
])
def test_invalid_period_is_never_rewritten(formula):
    values = np.arange(1.0, 15.0)
    for evaluate, data in ((compile_and_eval_factor, values), (compile_and_eval_panel_factor, values[:, None])):
        with pytest.raises(ValueError, match="周期"):
            evaluate(formula, {"close": data})


def test_exact_period_and_non_period_arguments_keep_their_meaning():
    x = np.arange(1.0, 17.0)
    fields = {"close": x}
    for formula in ("delay(close, 0)", "ref(close, 0)", "ts_mean(close, 1)"):
        np.testing.assert_array_equal(compile_and_eval_factor(formula, fields), x)
    np.testing.assert_allclose(compile_and_eval_factor("mean(close, 6 / 2)", fields)[2:], x[1:-1])
    np.testing.assert_allclose(compile_and_eval_factor("clip(close, -1.5, 4.5)", fields), np.minimum(x, 4.5))
    for fn, default in (("recency", 5), ("hhi", 5), ("rsi", 14), ("kaufman_er", 10)):
        np.testing.assert_allclose(compile_and_eval_factor(f"{fn}(close)", fields),
                                   compile_and_eval_factor(f"{fn}(close, {default})", fields))
