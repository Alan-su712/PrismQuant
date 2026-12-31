"""合成行情验证两阶段仿真的成交时钟和逐根资金成本。"""

import math

import pytest

from quant_system.research_os.service import run_two_stage_simulation_service
from quant_system.research_os.two_stage_sim import run_two_stage_simulation


def _bars():
    rows = []
    price = 100.0
    for i in range(240):
        opening = price
        price *= 1 + 0.004 * math.sin(i * 0.52)
        rows.append({
            "t": 1_700_000_000 + 3600 * i, "o": opening, "c": price,
            "h": max(price, opening), "l": min(price, opening), "v": 1000.0,
        })
    return rows


def _run(rows, **kwargs):
    return run_two_stage_simulation_service(
        candles_override=rows, symbol="SYNTHUSDT", market="crypto", interval="1h",
        formula="ts_zscore(ret_1,20)", queue_fill_prob=1.0, **kwargs,
    )


def test_late_funding_cannot_reprice_prior_bars_or_folds():
    rows = _bars()
    original = _run(rows)
    for row in rows[-3:]:
        row["funding_rate"] = 0.002
    changed = _run(rows)
    assert original["ok"] and changed["ok"]
    assert len(original["walk_forward"]["folds"]) == 4
    assert original["walk_forward"]["folds"][:-1] == changed["walk_forward"]["folds"][:-1]
    assert original["curves"][:-2] == changed["curves"][:-2]
    assert original["curves"][-2:] != changed["curves"][-2:]


def test_single_zero_funding_is_observed_only_on_the_next_bar():
    rows = _bars()
    baseline = _run(rows)
    i = next(p["idx"] for p in baseline["curves"] if abs(p["sim_pos"]) > 0.1)
    rows[i - 1]["funding_rate"] = 0.0
    changed = _run(rows)
    assert baseline["curves"][:i] == changed["curves"][:i]
    assert baseline["curves"][i]["sim_ret"] != changed["curves"][i]["sim_ret"]
    assert baseline["curves"][i + 1]["sim_ret"] == changed["curves"][i + 1]["sim_ret"]


@pytest.mark.parametrize("flag", [
    {"halted": True}, {"suspended": True}, {"tradable": False}, {"v": 0}, {"o": None}, {"o": 0},
])
def test_non_executable_bars_block_fast_sim_and_nested_fills(flag):
    rows = _bars()
    reference = _run(rows)
    first = next(p["idx"] for p in reference["curves"] if p["sim_pos"])
    fold = reference["walk_forward"]["folds"][0]
    assert reference["curves"][first]["fast_pos"] and fold["return_pct"] != 0
    rows[first].update(flag)
    for row in rows[fold["start_idx"]:fold["end_idx"]]:
        row.update(flag)
    result = _run(rows)
    assert result["ok"]
    assert result["curves"][first]["fast_pos"] == result["curves"][first]["sim_pos"] == 0
    assert result["walk_forward"]["folds"][0]["return_pct"] == 0


@pytest.mark.parametrize("halted", [True, False])
def test_halted_tail_keeps_marked_position_and_prevents_fake_liquidation(halted):
    rows = _bars()
    sample = _run(rows)
    i = next(p["idx"] for p in sample["curves"] if p["idx"] > 210 and p["sim_pos"])
    for row in rows[i + 1:]:
        if halted:
            row["halted"] = True
        else:
            row.pop("o")
    frozen = _run(rows, funding_annual_bps=0)
    before, after = frozen["curves"][i], frozen["curves"][i + 1]
    for stage in ("fast", "sim"):
        # 停牌期间保留最后可信价格。只缺开盘价时，仍能按有效收盘价估值。
        change = 0. if halted else (rows[i + 1]["c"] / rows[i]["c"] - 1)
        assert after[stage + "_ret"] == pytest.approx(before[stage + "_pos"] * change, abs=1e-8)
        assert frozen["curves"][-1][stage + "_pos"] != 0
    sim = frozen["stage_b_simulation"]
    assert sim["execution_diagnostics"]["terminal_liquidation_delta"] == 0
    assert not sim["passed_gate"]


def test_fold_cannot_pass_with_an_unliquidated_position_even_if_all_folds_gain():
    rows = _bars()
    baseline = _run(rows)["walk_forward"]
    assert baseline["wf_passed"]
    rows[baseline["folds"][0]["end_idx"] - 1]["halted"] = True
    result = _run(rows)
    walk = result["walk_forward"]
    assert all(fold["return_pct"] > 0 for fold in walk["folds"])
    assert walk["folds"][0]["terminal_position"] != 0
    assert not walk["wf_passed"] and not result["stage_b_simulation"]["passed_gate"]


@pytest.mark.parametrize("offset", [0, -3600])
def test_duplicate_or_backwards_timestamp_is_rejected(offset):
    rows = _bars()
    rows[80]["t"] = rows[79]["t"] + offset
    assert not _run(rows)["ok"]


def _flat():
    return [dict(t=1_600_000_000 + i * 86400, o=100., h=100., l=100., c=100., v=1000.) for i in range(120)]


def _short(rows, fill=1.0):
    return run_two_stage_simulation(
        rows, formula="clip(close, 1, 3)", signal_direction=-1, interval="1d", queue_fill_prob=fill,
        taker_fee_bps=0., maker_fee_bps=0., base_spread_bps=0., impact_coeff=0., funding_annual_bps=0.,
    )


@pytest.mark.parametrize("flag", [{"halted": True}, {"suspended": True}, {"tradable": False}, {"v": 0}])
def test_frozen_values_cannot_change_marks_features_or_nested_folds(flag):
    rows = _bars()
    for i in (50, 51, 201, 202):
        rows[i].update(flag)
    reference = _run(rows)
    for i in (50, 51, 201, 202):
        rows[i].update(o=500., c=500., h=500., l=1., oi=5000, funding_rate=0.5, tbv=3.)
    changed = _run(rows)
    assert changed["ok"] and reference["ok"]
    assert changed["curves"] == reference["curves"]
    assert changed["walk_forward"] == reference["walk_forward"]


def test_stale_spike_cannot_ruin_until_actual_reopen_or_revive_after_ruin():
    rows = _flat()
    rows[-3].update(halted=True, v=0., c=500., h=500.)
    rows[-2].update(o=500., h=500., l=500., c=500.)
    result = _short(rows)
    before, frozen, reopen, later = result["curves"][-4:]
    for stage in ("fast", "sim"):
        assert before[stage + "_pos"] == frozen[stage + "_pos"] < 0
        assert before[stage + "_eq"] == frozen[stage + "_eq"] == 1
        assert reopen[stage + "_ret"] == -1
        assert reopen[stage + "_eq"] == later[stage + "_eq"] == 0


@pytest.mark.parametrize("close", [{}, {"c": 102., "close": 500.}, {"c": None}, {"c": float("nan")}])
def test_unusable_close_keeps_visible_open_mark_without_final_liquidation(close):
    rows = _flat()
    rows[-1] = dict(t=rows[-1]["t"], o=102., v=1000., **close)
    result = _short(rows)
    prior, last = result["curves"][-2:]
    for stage in ("fast", "sim"):
        assert last[stage + "_eq"] == pytest.approx(1 + prior[stage + "_pos"] * 0.02)
        assert last[stage + "_pos"] < 0
    assert result["stage_b_simulation"]["execution_diagnostics"]["terminal_liquidation_delta"] == 0
    assert not result["walk_forward"]["wf_passed"]


def test_missing_close_does_not_cancel_open_fills_or_create_close_chase():
    rows = _flat()
    for row in rows[1:-1]:
        row["halted"] = True
    rows[-1].pop("c")
    assert _short(rows)["curves"][-1]["sim_pos"] < 0
    result = _short(rows, fill=0.)
    assert result["curves"][-1]["fast_pos"] < 0
    assert result["stage_b_simulation"]["execution_diagnostics"]["queue_misses"] == 1
    assert result["curves"][-1]["sim_pos"] == 0


def test_absent_volume_preserves_legacy_execution_but_no_initial_mark_is_rejected():
    rows = _flat()
    for row in rows:
        row.pop("v")
    result = _short(rows)
    for stage in ("fast", "sim"):
        assert result["curves"][-2][stage + "_pos"] < 0
    rows[0]["halted"] = True
    assert not _short(rows)["ok"]


def _long_curve(rows):
    return run_two_stage_simulation(
        rows, formula="clip(close, 1, 3)", interval="1d", queue_fill_prob=1.,
        taker_fee_bps=0., maker_fee_bps=0., base_spread_bps=0., impact_coeff=0., funding_annual_bps=900.,
    )["curves"]


@pytest.mark.parametrize("missing_open", [False, True])
def test_missing_close_does_not_replace_observed_funding_with_estimate(missing_open):
    rows = _flat()
    for bar in rows:
        bar["funding_rate"] = 0.
    del rows[111]["c"]
    if missing_open:
        del rows[111]["o"]
    zero = _long_curve(rows)
    rows[111]["funding_rate"] = 0.002
    paid = _long_curve(rows)
    del rows[111]["funding_rate"]
    estimated = _long_curve(rows)
    assert zero[:112] == paid[:112] == estimated[:112]
    assert paid[112]["sim_ret"] < estimated[112]["sim_ret"] < zero[112]["sim_ret"] == 0.


@pytest.mark.parametrize("leg", ["fast", "sim"])
def test_reopening_gain_matches_reported_return_without_ceiling(leg):
    rows = _flat()
    for bar in rows:
        bar["funding_rate"] = 0.
    rows[116]["halted"] = True
    for bar in rows[117:]:
        bar.update(o=2000., h=2000., l=2000., c=2000.)
    before, after = _long_curve(rows)[116:118]
    assert before[leg + "_eq"] == 1 and after[leg + "_ret"] > 5
    assert after[leg + "_eq"] == pytest.approx(before[leg + "_eq"] * (1 + after[leg + "_ret"]), abs=1e-5)
