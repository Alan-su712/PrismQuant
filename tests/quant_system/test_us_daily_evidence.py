"""只使用已收盘日线和当时已经发布的资料。"""
import json
from datetime import datetime, timedelta, timezone

import pytest

from quant_system import paths
from quant_system.data.bars import Bar
from quant_system.research_os import cta_engine, tradfi_alt_factors
from quant_system.strategy import lab_risk_overlay as overlay
from quant_system.strategy.registry import _pure_math_cta_target

DAY = datetime(2024, 5, 24, 20, tzinfo=timezone.utc)


@pytest.fixture
def bars():
    return {s: [Bar(s, DAY - timedelta(days=i), 100., 101., 99., 100., 1000.) for i in reversed(range(80))]
            for s in ("AAPL", "MSFT", "SHY")}


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "RUNTIME", tmp_path)
    monkeypatch.setattr(overlay, "RUNTIME", tmp_path)
    monkeypatch.setattr(tradfi_alt_factors, "compute_tradfi_alt_overlay", lambda *_a, **_k: {})
    sub = tmp_path / "research_os"
    sub.mkdir()
    return sub / "shadow_paper_state.json"


@pytest.mark.parametrize("error", ["empty", "no_live", "failure", "other", "exception", "invalid"])
def test_no_fabricated_defense_or_use_of_backtest_weights(isolated, monkeypatch, bars, error):
    def solve(*_a, **_kw):
        if error == "exception":
            raise ValueError("计算失败")
        past = [{"symbol": "AAPL", "side": "LONG", "weight_pct": 30.}]
        current = {"other": [{"symbol": "OUTSIDE", "side": "LONG", "weight_pct": 20.}],
                   "failure": past, "invalid": past + [{"symbol": "MSFT", "side": "LONG", "weight_pct": float("nan")}]}
        return {"ok": error != "failure", "latest_live_allocation": current.get(error, []),
                "latest_sim_allocation": past if error == "no_live" else []}
    monkeypatch.setattr(cta_engine, "run_pure_math_cta_pipeline", solve)
    assert _pure_math_cta_target(bars, []) == {}


@pytest.mark.parametrize("when,active,top", [
    ("2024-05-23T12:00:00Z", True, 3), ("2024-05-25T00:00:00Z", True, 4),
    ("2024-05-23T12:00:00Z", False, 4), ("", True, 4), ("2024-05-24bad", True, 4),
])
def test_deployment_must_be_active_and_already_known(isolated, monkeypatch, bars, when, active, top):
    calls = []
    def solve(*_a, **kw):
        calls.append(kw["top_k"])
        return {"ok": True, "latest_live_allocation": [{"symbol": "AAPL", "side": "LONG", "weight_pct": 30.}]}
    monkeypatch.setattr(cta_engine, "run_pure_math_cta_pipeline", solve)
    isolated.write_text(json.dumps({"active": active, "deployed_utc": when,
                                   "recipe": {"market": "tradfi", "interval": "1d", "top_k": 3}}), encoding="utf-8")
    assert _pure_math_cta_target(bars, []) == {"AAPL": .3}
    assert calls == [top]


@pytest.mark.parametrize("asof,other,used", [
    ("2024-05-24", {}, True), ("2024-05-25", {}, False), (None, {}, False),
    ("2024-05-23bad", {}, False), ("2024-05-23", {"received_ts": "2024-05-25T01:00:00Z"}, False),
    ("2024-05-23", {"available_ts": "2024-05-25T00:00:00Z"}, False),
])
def test_alternative_sources_stop_at_last_daily_bar(isolated, tmp_path, monkeypatch, asof, other, used):
    seen = []
    def news(_symbols, **kwargs):
        seen.append(kwargs.get("as_of_date"))
        return {}
    monkeypatch.setattr(tradfi_alt_factors, "compute_tradfi_alt_overlay", news)
    sample = {"as_of_date": asof, "hawkes_eta": .98, **other}
    (tmp_path / "evolved_genome.json").write_text(json.dumps({"telemetry": sample}), encoding="utf-8")
    panel = {"AAPL": [{"t": int(DAY.timestamp()), "c": 100.}]}
    weights, diag = overlay.apply_tradfi_lab_risk_overlay({"AAPL": .4}, panel)
    assert seen == ["2024-05-24"]
    assert diag["manifold"]["active"] is used
    assert (weights["AAPL"] < .4) is used


@pytest.mark.parametrize("raw,expected", [
    ({}, {}), ({"AAPL": 0.}, {}), ({"AAPL": .0001}, {}), ({"SHY": 1.}, {"SHY": 1.}),
])
def test_risk_overlay_never_invents_a_bond_target(isolated, raw, expected):
    panel = {"AAPL": [{"t": int(DAY.timestamp()), "c": 100.}]}
    weights, _ = overlay.apply_tradfi_lab_risk_overlay(raw, panel)
    assert weights == expected
