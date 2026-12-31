"""验证时只能使用下单时已知的权重和方向。"""
import numpy as np
import pytest

from quant_system.research_os.autopsy_synthesizer import diagnose_factor_autopsy


def test_signed_formula_is_not_flipped_by_realized_ic():
    rng = np.random.default_rng(23)
    factors = rng.normal(size=(100, 8))
    returns = -factors * .003 + rng.normal(scale=.0004, size=factors.shape)
    report = diagnose_factor_autopsy("close", factors, returns, fee_bps=0)
    assert report["gross_ic_mean"] < 0
    assert report["net_sharpe_is"] < 0
    assert report["cause"] != "FRICTION_KILLED"


@pytest.mark.parametrize("supplied", [True, False])
def test_missing_mark_does_not_reallocate_or_repair(monkeypatch, supplied):
    from quant_system.research_os import autopsy_synthesizer as aut

    arrays = []
    original = aut._compute_cvar5_std_ratio

    def capture(values):
        arrays.append(values.copy())
        return original(values)

    monkeypatch.setattr(aut, "_compute_cvar5_std_ratio", capture)
    signal = np.tile(np.arange(5, dtype=float), (20, 1))
    returns = np.zeros_like(signal)
    returns[:, 1] = .10
    mask = np.ones_like(signal, dtype=bool) if supplied else None
    diagnose_factor_autopsy("close", signal, returns, tradable_mask_is=mask)
    returns[5, 0] = np.nan
    report = diagnose_factor_autopsy("close", signal, returns, tradable_mask_is=mask)
    assert arrays[0][5] == pytest.approx(-.1 / 6)
    np.testing.assert_allclose(arrays[0], arrays[1])
    assert report["unpriced_positions"] == 1
    assert report["net_sharpe_is"] is None
    assert report["cause"] == "INCOMPLETE_MARKS"
    assert not report["bury_in_graveyard"] and report["repair_formula"] is None
    assert report["additional_trials_cost"] == 0
