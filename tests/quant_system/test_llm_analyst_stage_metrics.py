"""研究简报保留实际回测输出，零值与横截面统计不能混淆。"""

import numpy as np
import pytest

from quant_system.research_os.cta_engine import _segment_metrics
from quant_system.research_os.llm_analyst import _compact_snapshot_for_llm, _deterministic_rule_audit


@pytest.mark.parametrize("label,stage", [
    ("in_sample_80", "stage_b_in_sample_80"), ("oos_20", "stage_b_oos_20"), ("full", "stage_b_hifi_full"),
])
@pytest.mark.parametrize("kind", ["actual", "zero", "old"])
def test_stage_uses_engine_metrics(label, stage, kind):
    metrics = _segment_metrics(np.array([.01, -.02]), np.array([.1, .2]), "1h")
    if kind == "zero":
        metrics.update(total_return_pct=0, turnover=0, cum_return_pct=9, turnover_x=8)
    elif kind == "old":
        metrics["cum_return_pct"] = metrics.pop("total_return_pct")
        metrics["turnover_x"] = metrics.pop("turnover")
    metrics["unrelated"] = 123
    out = _compact_snapshot_for_llm({"cta_summary": {stage: metrics}})["cta"][label]
    assert out["cum_return_pct"] == (0 if kind == "zero" else -1.02)
    assert out["turnover_x"] == (0 if kind == "zero" else .3)
    assert "unrelated" not in out


@pytest.mark.parametrize("value", [0., -.25, None])
def test_zero_sharpe_is_not_cross_sectional(value):
    snap = {
        "cta_summary": {"stage_b_in_sample_80": {"sharpe": value}, "stage_b_oos_20": {"sharpe": value}},
        "cross_sectional_summary": {"ls_sharpe_is": 2.75, "ls_sharpe_oos": 1.75},
    }
    result = _deterministic_rule_audit(snap)["overfit_and_cost"]
    assert f"样本内夏普 {2.75 if value is None else value:.2f}" in result
    assert f"样本外夏普 {1.75 if value is None else value:.2f}" in result
