"""独立核查两侧声明的渠道、产品及生成时点。"""
import json
from types import SimpleNamespace

import pytest

from quant_system.dashboard.routes_institutional import handle_institutional_get


@pytest.fixture
def snapshot(tmp_path):
    srv = SimpleNamespace(
        status_path=tmp_path / "status.json", paper_ledger_path=tmp_path / "ledger.json",
        risk_radar_path=tmp_path / "radar.json", alpha_state_path=tmp_path / "alpha.json",
        prediction_paper_ledger_path=tmp_path / "prediction.json",
    )
    paper = dict(cash=10., equity=10., positions={}, mode="paper", paper_scope=dict(
        paper_id="a" * 32, venue="schwab", market="us_equity", strategy_mode="demo",
    ))
    live = dict(market_track="us_equity", venue="schwab", account={"liquidation_value_usd": 20.})

    def run(field, **updates):
        for name, sample in [("status_path", paper), ("paper_ledger_path", paper), ("risk_radar_path", live)]:
            doc = {**sample, **updates} if name == field else sample
            getattr(srv, name).write_text(json.dumps(doc), encoding="utf-8")
        seen = []
        handler = SimpleNamespace(_send_json=lambda data, code: seen.append((code, data)))
        assert handle_institutional_get(handler, srv, "/api/reconcile/status", {})
        assert len(seen) == 1 and seen[0][0] == 200
        return seen[0][1]["rows"]
    return run


@pytest.mark.parametrize("name", ["status_path", "paper_ledger_path", "risk_radar_path"])
@pytest.mark.parametrize("bad", [
    {"broker": "binance"}, {"venue_id": "okx"}, {"product_type": "perpetual"},
    {"updated_at": "2099-01-01T00:00:00Z"}, {"generated_utc": False}, {"updated_at": "wrong"},
    {"updated_utc": "2024-01-01T01:00:00"}, {"updated_at": "2024-01-01T00:00:00Z", "generated_utc": None},
    {"updated_at": "2024-01-01T00:00:00+00:60"}, {"generated_utc": "2024-01-01T08:00:00+08:99"},
])
def test_disputed_source_or_clock_has_no_match(snapshot, name, bad):
    paper, live, *_ = snapshot(name, **bad)
    if name == "risk_radar_path":
        assert live["venue_nav_usd"] is None
    else:
        assert paper["status"] in ("UNVERIFIED", "UNAVAILABLE")
        assert paper["venue_nav_usd"] is None


@pytest.mark.parametrize("name", ["status_path", "paper_ledger_path", "risk_radar_path"])
def test_matching_explicit_aliases_and_clock(snapshot, name):
    paper, live, *_ = snapshot(name, updated_at="2024-01-01T08:00:00+08:00",
                               product_type="equity", broker="schwab", venue_id="schwab")
    assert paper["status"] == "MATCHED"
    assert live["venue_nav_usd"] == 20 and live["status"] == "UNVERIFIED"


@pytest.mark.parametrize("bad", [{"mode": "paper"}, {"execution_mode": "paper"}, {"venue": ["schwab"]}])
def test_live_label_needs_unambiguous_source(snapshot, bad):
    row = snapshot("risk_radar_path", **bad)[1]
    assert row["venue_nav_usd"] is None


@pytest.mark.parametrize("change", [
    {"side": "SHORT"}, {"quantity": 0}, {"avg_price": -2}, {"avg_price": 0},
    {"market_value": -100}, {"notional_usd": 102}, {"avg_price": None}, {"mode": "live"},
    {"broker": "ibkr"}, {"venue": "binance"}, {"venue_id": "okx"}, {"product_type": "perpetual"},
    {"paper_id": "b" * 32}, {"market_track": "crypto_spot"}, {"symbol": "OTHER"}, {"qty": 2},
])
def test_unreliable_holding_cannot_prove_match(tmp_path, change):
    from quant_system.dashboard.routes_institutional import build_reconcile_payload

    scope = dict(paper_id="a" * 32, venue="schwab", market="us_equity", strategy_mode="demo")
    srv = SimpleNamespace(
        status_path=tmp_path / "status.json", paper_ledger_path=tmp_path / "ledger.json",
        risk_radar_path=tmp_path / "radar.json", alpha_state_path=tmp_path / "alpha.json",
        prediction_paper_ledger_path=tmp_path / "prediction.json",
    )
    row = dict(quantity=1, avg_price=50, market_value=100, side="LONG")
    for updates, expected in [({}, True), (change, False)]:
        pos = {**row, **updates}
        if pos["avg_price"] is None:
            del pos["avg_price"]
        doc = dict(cash=10., equity=110., positions={"DEMO": pos}, mode="paper", paper_scope=scope)
        for path in (srv.status_path, srv.paper_ledger_path):
            path.write_text(json.dumps(doc), encoding="utf-8")
        assert (build_reconcile_payload(srv)["rows"][0]["status"] == "MATCHED") is expected
