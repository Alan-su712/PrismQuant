"""手动诊断、待证与正式盲测的审稿对照。全部使用内存样例。"""

import pytest

from quant_system.research_os import llm_analyst as analyst


def _snapshot(blind):
    return {
        "data_richness": {"level": "L2", "is_naked_k": False, "bar_count": 900},
        "scientific_validation_gates": {"all_passed": True},
        "cta_summary": {
            "stage_b_hifi_full": {"dsr_prob": .9},
            "stage_b_oos_20": {"sharpe": 1.2, "max_drawdown_pct": 0.0},
            "oos_audit": {"passed_oos_gate": True},
        },
        "cross_market_blind": blind,
    }


@pytest.mark.parametrize("blind", [
    None,
    {"ok": True, "is_hard_gate": True, "cross_market_passed": None},
    {"ok": True, "is_hard_gate": True},
    {"ok": False, "cross_market_passed": True},
    {"ok": True, "status": "error", "cross_market_passed": True},
    {"ok": True, "is_hard_gate": False, "cross_market_passed": True},
    {"ok": True, "is_hard_gate": False, "cross_market_passed": False},
    {"ok": True, "cross_market_passed": "false"},
    {"ok": True, "cross_market_passed": 0},
    {"ok": True, "validation_scope": "manual_diagnostic", "is_hard_gate": False, "cross_market_passed": None},
])
def test_unverified_blind_is_neither_a_pass_nor_a_kill(blind):
    snapshot = _snapshot(blind)
    report = analyst.diagnose_research_snapshot(snapshot, use_llm=False)["report"]
    assert report["grade"] == "CAUTION"
    assert [item["status"] for item in report["red_team_interrogation"][1:3]] == ["WARN", "WARN"]
    brief = analyst._compact_snapshot_for_llm(snapshot)["cross_market_blind"]
    assert (brief or {}).get("cross_market_passed") is None


@pytest.mark.parametrize("passed", [True, False])
def test_legacy_explicit_verdict_and_nested_input(passed):
    snapshot = _snapshot({"ok": True, "cross_market_passed": passed})
    snapshot["cta_summary"]["cross_market_blind"] = snapshot.pop("cross_market_blind")
    report = analyst.diagnose_research_snapshot(snapshot, use_llm=False)["report"]
    assert report["grade"] == ("PASS" if passed else "REJECT")
    assert report["red_team_interrogation"][2]["status"] == ("PASS" if passed else "KILL")
    snapshot["cross_market_blind"] = None
    assert analyst.diagnose_research_snapshot(snapshot, use_llm=False)["report"]["grade"] == "CAUTION"


@pytest.mark.parametrize("value", [True, False, None])
def test_optional_reference_does_not_vote(value):
    snapshot = _snapshot({
        "ok": True, "status": "evaluated", "validation_scope": "cross_asset_reference",
        "is_hard_gate": False, "cross_market_passed": value,
    })
    report = analyst.diagnose_research_snapshot(snapshot, use_llm=False)["report"]
    assert report["grade"] == "PASS"
    assert [item["status"] for item in report["red_team_interrogation"][1:3]] == ["WARN", "WARN"]
    brief = analyst._compact_snapshot_for_llm(snapshot)["cross_market_blind"]
    assert brief["is_hard_gate"] is False and brief.get("cross_market_passed") is None
    snapshot["scientific_validation_gates"]["all_passed"] = False
    assert analyst.diagnose_research_snapshot(snapshot, use_llm=False)["report"]["grade"] == "REJECT"


def test_unverified_metrics_never_borrow_cross_sectional_score():
    snapshot = _snapshot({"ok": True, "is_hard_gate": True, "cross_market_passed": True})
    snapshot["cross_sectional_summary"] = {"ls_sharpe_oos": 2.0}
    tail = snapshot["cta_summary"]["stage_b_oos_20"]
    tail["sharpe"] = None
    assert analyst._deterministic_rule_audit(snapshot)["grade"] != "PASS"
    tail["sharpe"] = 0.0
    assert analyst._deterministic_rule_audit(snapshot)["grade"] == "REJECT"
    brief = analyst._compact_snapshot_for_llm(snapshot)["cta"]["oos_20"]
    assert brief["sharpe"] == brief["max_drawdown_pct"] == 0.0


def test_missing_verification_cannot_be_upgraded_by_model(monkeypatch):
    snapshot = _snapshot({"ok": True, "is_hard_gate": True, "cross_market_passed": True})
    snapshot["scientific_validation_gates"] = {"all_passed": None}
    monkeypatch.setattr(analyst, "load_runtime_config", lambda: object())
    monkeypatch.setattr(analyst, "call_chat_completion", lambda **kw: {
        "parsed": {"grade": "PASS", "headline": "误报通过"},
    })
    result = analyst.diagnose_research_snapshot(snapshot, use_llm=True)
    assert result["mode"] == "llm"
    assert result["audit_governance"]["downgraded_by_rule"] is True
    assert result["report"]["grade"] == "CAUTION"
    assert result["report"]["headline"] != "误报通过"
    assert analyst._compact_snapshot_for_llm(snapshot)["scientific_validation_gates"]["all_passed"] is None


def test_dispatcher_rejects_missing_hour_before_blind_scoring(tmp_path, monkeypatch):
    from quant_system.research_os import ai_central_dispatcher as dispatcher
    from quant_system.research_os.data_warehouse import (
        generate_correlated_universe_benchmark, upsert_rich_bars, warehouse_connection,
    )

    main = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "AVAXUSDT"]
    blind = ["NEARUSDT", "APTUSDT", "INJUSDT", "OPUSDT", "FILUSDT"]
    db = tmp_path / "synthetic.duckdb"
    bars = generate_correlated_universe_benchmark(main + blind, interval="1h", count=201)
    for symbol in main + blind:
        rows = [dict(bar, source="binance_fapi_rich", t=1704067200 + i * 3600)
                for i, bar in enumerate(bars[symbol]) if symbol in main or i != 100]
        upsert_rich_bars("crypto", symbol, "1h", rows, source="binance_fapi_rich", db_path=db)
    with warehouse_connection(db) as con:
        con.execute("UPDATE rich_bar_versions SET available_ts=ts+3601, received_ns=(ts+3601)*1000000000")

    scored = []

    def optimistic(*args, **kwargs):
        scored.append(True)
        return {"ok": True, "is_hard_gate": True, "cross_market_passed": True}

    monkeypatch.setattr(dispatcher, "run_cross_market_blind_validation", optimistic)
    app = dispatcher.ResearchCentralDispatcher(base_dir=tmp_path / "review", warehouse_path=db)
    app.update_config({"market_mode": "crypto", "interval": "1h", "auto_sync_if_stale": False,
                       "use_llm": False, "auto_propose_if_pass": False})
    result = app.run_cycle_sync(market="crypto", interval="1h", use_llm=False, force_sync=False)
    assert result["ok"] and not scored
    gate = result["evolution"]["cross_market_blind"]
    assert gate["status"] == "error" and gate["error"] == "BLIND_TIMELINE_MISMATCH"
    assert gate["cross_market_passed"] is None
    assert not result["evolution"]["promoted"] and not result["cta_optimization"]["passed_oos_gate"]
    assert result["ai_audit"]["grade"] != "PASS"


def test_missing_confidence_is_not_an_observed_zero():
    snapshot = _snapshot({"ok": True, "is_hard_gate": True, "cross_market_passed": True})
    snapshot["cumulative_trials"] = 40
    full = snapshot["cta_summary"]["stage_b_hifi_full"]
    full.clear()
    assert analyst._deterministic_rule_audit(snapshot)["grade"] == "CAUTION"
    full["dsr_prob"] = 0.0
    assert analyst._deterministic_rule_audit(snapshot)["grade"] == "REJECT"
