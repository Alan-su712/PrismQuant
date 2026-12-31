"""研究调度的结算证据与只读旧配置迁移。"""
import json

import pytest

from quant_system.research_os import ai_central_dispatcher as dispatch
from tests.quant_system.test_research_evidence_revocation import _factor_sample


@pytest.mark.parametrize("round_no, evidence", [
    (1, {"ok": True, "settlement_complete": False}),
    (1, {"ok": True}),
    (2, {"ok": False}),
    (2, {"ok": True, "settlement_complete": False}),
    (2, {"ok": True, "settlement_complete": True, "unsettled_positions": [{}]}),
])
def test_unsettled_selection_cannot_promote(tmp_path, monkeypatch, round_no, evidence):
    app = dispatch.ResearchCentralDispatcher(**_factor_sample(tmp_path, verified=True))
    app.update_config({"auto_sync_if_stale": False, "use_llm": False})
    calls = []

    def selection(panel, **params):
        calls.append(params["factor_id"])
        return dict(
            evidence if len(calls) == round_no else {"ok": True, "settlement_complete": True},
            leaderboard=[{"id": "orderflow_momentum"}],
            latest_ranking=[{"symbol": "BTCUSDT"}],
        )

    monkeypatch.setattr(dispatch, "run_cross_sectional_momentum_analysis", selection)
    report = app.run_cycle_sync(market="crypto", interval="1h")
    assert len(calls) == round_no
    assert report["cross_sectional"]["settlement_complete"] is False
    assert not report["cross_sectional"]["top_longs"]
    assert not report["cross_sectional"]["board"]
    assert "CROSS_SECTIONAL_UNVERIFIED" in report["evolution"]["scientific_gate_reasons"]
    assert not report["evolution"]["promoted"] and not report["ai_audit"]["proposal"]


@pytest.mark.parametrize("patch,valid", [
    ({"auto_enabled": False, "cycle_minutes": 45}, True),
    ({"use_llm": False, "auto_sync_if_stale": False, "limit": 500}, True),
    ({"auto_enabled": True}, False),
    ({"use_llm": True}, False),
    ({"auto_enabled": 0}, False),
    ({"auto_enabled": False, "_write_id": "invalid"}, False),
    ({"auto_enabled": False, "market_mode": "unknown"}, False),
    ({"auto_enabled": False, "market_mode": []}, False),
    ({"auto_enabled": False, "interval": "bad"}, False),
    ({"auto_enabled": False, "limit": "bad"}, False),
    ({"auto_enabled": False, "limit": -1}, False),
    ({"auto_enabled": False, "limit": True}, False),
    ({"auto_enabled": False, "cycle_minutes": 0}, False),
    ({"auto_enabled": False, "cycle_minutes": "45"}, False),
    ({}, False),
])
def test_partial_config_never_confers_permissions(tmp_path, patch, valid):
    app = dispatch.ResearchCentralDispatcher(base_dir=tmp_path, warehouse_path=tmp_path / "test.duckdb")
    original = json.dumps({"market_mode": "both", "interval": "1h", **patch})
    app.config_path.write_text(original, encoding="utf-8")
    status = app.get_status()
    assert status["config_valid"] is valid
    cfg = status["config"]
    assert not cfg["auto_enabled"] and not cfg["use_llm"]
    if valid:
        assert cfg["market_mode"] == "both" and cfg["cross_asset_hard_gate"]
        assert not any(cfg[k] for k in ("auto_shadow_sync", "auto_propose_if_pass", "auto_sync_if_stale",
                                       "allow_factor_incubation"))
    assert app.config_path.read_text(encoding="utf-8") == original


def test_delayed_benchmark_alone_blocks_promotion(tmp_path, monkeypatch):
    from tests.quant_system.test_cross_sectional_timing import _panel, _run

    panel = _panel()
    panel["S2USDT"][192]["halted"] = True
    result = _run(panel)
    assert {item["leg"] for item in result["deferred_settlements"]} == {"benchmark", "q_mid"}
    assert result["settlement_complete"] and result["irregular_periods"] == ["oos"]
    app = dispatch.ResearchCentralDispatcher(**_factor_sample(tmp_path, verified=True))
    app.update_config({"auto_sync_if_stale": False, "use_llm": False})
    monkeypatch.setattr(dispatch, "run_cross_sectional_momentum_analysis", lambda panel, **params: result)
    report = app.run_cycle_sync(market="crypto", interval="1h", force_sync=False, use_llm=False)
    assert report["cross_sectional"]["settlement_complete"] is True
    assert not report["cross_sectional"]["top_longs"] and not report["cross_sectional"]["board"]
    assert "CROSS_SECTIONAL_UNVERIFIED" in report["evolution"]["scientific_gate_reasons"]
    assert not report["evolution"]["promoted"] and not report["ai_audit"]["proposal"]
