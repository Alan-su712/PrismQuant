"""合成价格验证科研门禁的前置持仓、样本资格和逐期对齐。"""

import math

import numpy as np
import pytest

from quant_system.research_os import ai_central_dispatcher as dispatcher
from tests.quant_system.test_research_evidence_revocation import _factor_sample


def _panel(count=60):
    return {
        f"S{i}": [
            {"t": 1680000000 + 3600 * t, "c": 98 + t / 10 if t < 20 else 100 + 10 * (i == 1 and t >= 31), "v": 100.}
            for t in range(count)
        ] for i in range(5)
    }


def _paths(panel):
    return dispatcher._build_panel_benchmark_returns(panel, target_len=59)


@pytest.mark.parametrize("mode", ["missing", "zero", "halted"])
def test_missing_flat_exit_cannot_enlarge_other_weights(mode):
    panel = _panel()
    before = _paths(panel)
    if mode == "missing":
        del panel["S0"][31]
    else:
        panel["S0"][31].update({"v": 0} if mode == "zero" else {"halted": True})
    after = _paths(panel)
    for a, b in zip(before, after, strict=True):
        assert a[30] == pytest.approx(0.02)
        assert b[:31] == pytest.approx(a[:31])


def test_future_row_must_not_qualify_an_earlier_short_lived_asset():
    panel = _panel()
    rows = panel["S0"]
    panel["S0"] = rows[:6] + rows[29:32]
    before = _paths(panel)
    panel["S0"].append(rows[59])
    after = _paths(panel)
    assert len(after) == len(before) == 2
    for a, b in zip(before, after, strict=True):
        assert b[:31] == pytest.approx(a[:31])


def test_missing_entry_cannot_book_the_return_from_a_stale_mark():
    panel = _panel()
    del panel["S0"][30]
    panel["S0"][31]["c"] = 200
    ew, trend = _paths(panel)
    assert ew[30] == pytest.approx(0.025)
    assert trend[30] == pytest.approx(0.025 - 0.4 * 0.0005)


def test_a_missing_prefix_must_not_be_padded_with_fabricated_returns():
    assert not dispatcher._build_panel_benchmark_returns(_panel(), target_len=60)


@pytest.mark.parametrize("count", [200, 420, 600, 881])
def test_curve_intervals_include_the_actual_terminal_partial_stride(count):
    panel = _panel(count)
    for rows in panel.values():
        for i, row in enumerate(rows):
            row["c"] = 50 + 0.0001 * i ** 2
    stride = math.ceil((count - 26) / 280)
    indices = list(range(26, count, stride))
    if indices[-1] != count - 1:
        indices.append(count - 1)
    if stride == 1:
        indices.insert(0, 25)
    closes = np.asarray([panel["S0"][i]["c"] for i in indices])
    benchmark = dispatcher._build_panel_benchmark_returns(
        panel, target_len=len(indices) - 1, stride=stride, fee_bps=0,
    )
    assert len(benchmark) == 2
    for returns in benchmark:
        assert returns == pytest.approx(closes[1:] / closes[:-1] - 1)


@pytest.mark.parametrize("mode", ["normal", "missing", "shift_peer", "flat", "gap", "unpriced", "nonfinite", "late", "delisted"])
def test_main_gate_requires_valid_benchmarks_even_with_enough_peers(tmp_path, monkeypatch, mode):
    cls = dispatcher.ResearchCentralDispatcher
    params = _factor_sample(tmp_path, verified=True)
    monkeypatch.setattr(cls, "audit_legacy_champions", lambda *a, **kw: {})
    monkeypatch.setattr(dispatcher, "load_pit_contract_snapshots", lambda: [])
    windows = {}
    monkeypatch.setattr(dispatcher, "build_pit_active_windows", lambda *a, **kw: windows)
    original = cls._run_stage1_warehouse
    execute = dispatcher.run_pure_math_cta_pipeline
    seen = []
    checked = []

    def load(*args, **kwargs):
        dataset = original(*args, **kwargs)
        rows = list(dataset["panel"].values())
        if mode == "missing":
            del rows[0][50]
        if mode == "gap":
            for bars in rows[-2:]:
                del bars[50]
        if mode == "unpriced":
            rows[0][50]["v"] = 0.0
        if mode in ("late", "delisted"):
            ts = rows[0][50]["t"]
            windows[next(iter(dataset["panel"]))] = (ts, None) if mode == "late" else (0, ts)
        if mode == "flat":
            for bars in rows:
                for row in bars:
                    row.update(c=100., o=100., l=100., h=100.)
        return dataset

    def candidate(*args, **kwargs):
        result = execute(*args, **kwargs)
        seen.append(result.get("ok"))
        if mode == "shift_peer" and len(seen) == 2:
            result["curves"][20]["t"] += 1
        if mode == "nonfinite" and len(seen) == 2:
            result["curves"][20]["hifi_ret"] = float("nan")
        return result

    def estimate(*args, **kwargs):
        checked.append((len(kwargs["peer_returns_list"]), len(kwargs["benchmark_returns_list"]), kwargs["max_pbo"]))
        return {"ok": True, "passed": True, "pbo": 0.0}

    monkeypatch.setattr(cls, "_run_stage1_warehouse", load)
    monkeypatch.setattr(dispatcher, "run_pure_math_cta_pipeline", candidate)
    monkeypatch.setattr(dispatcher, "evaluate_cpcv_pbo_with_benchmarks", estimate)
    result = cls(**params).run_cycle_sync(market="crypto", interval="1h", force_sync=False, use_llm=False)
    assert len(seen) >= 4 and all(seen)
    gate = result["cta_optimization"]["scientific_validation_gates"]["cpcv_pbo"]
    if mode in ("normal", "late"):
        assert checked == [(len(seen) - 1, 2, 0.25)]
        assert gate["ok"] and gate["passed"]
    else:
        reason = {
            "missing": "BENCHMARK_MISSING_HELD_RETURN",
            "shift_peer": "BENCHMARK_TIMELINE_MISMATCH",
            "flat": "BENCHMARK_NO_VARIATION",
            "gap": "BENCHMARK_TIMELINE_MISMATCH",
            "unpriced": "BENCHMARK_MISSING_HELD_RETURN",
            "nonfinite": "BENCHMARK_CANDIDATE_RETURN_UNAVAILABLE",
            "delisted": "BENCHMARK_MISSING_HELD_RETURN",
        }[mode]
        assert not checked
        assert not gate["passed"] and reason in gate["reason_codes"]
        assert not result["evolution"]["promoted"]
        assert reason in result["evolution"]["scientific_gate_reasons"]
