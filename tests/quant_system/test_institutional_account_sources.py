"""仅用临时文件和进程内模型替身核对账户来源、资产汇总和外发边界。"""
import json
from types import SimpleNamespace

import pytest

from quant_system import paths
from quant_system.dashboard import routes_institutional as routes
from quant_system.prediction import prediction_ledger


def _write(path, **fields):
    path.write_text(json.dumps(fields), encoding="utf-8")


@pytest.fixture
def srv(tmp_path, monkeypatch):
    other = tmp_path / "other_prediction.json"
    monkeypatch.setattr(prediction_ledger, "PREDICTION_PAPER_LEDGER_PATH", other)
    monkeypatch.setattr(paths, "PREDICTION_PAPER_LEDGER_PATH", other)
    return SimpleNamespace(**{name + "_path": tmp_path / (name + ".json") for name in
                              ("runtime_config", "status", "paper_ledger", "risk_radar", "alpha_state",
                               "prediction_paper_ledger")})


def _stock(srv, venue="ibkr", **extra):
    row = dict(venue=venue, market_track="us_equity", account={"liquidation_value_usd": 5102.33},
               positions=[{"symbol": "DEMO", "quantity": -2, "market_value_usd": -200}])
    _write(srv.risk_radar_path, **{**row, **extra})


def _paper(srv, **extra):
    scope = dict(paper_id="a" * 32, market="us_equity", venue="schwab", strategy_mode="demo")
    snapshot = dict(mode="paper", paper_scope=scope, equity=100, cash=0,
                    positions={"DEMO": {"quantity": 1, "market_value": 100}})
    _write(srv.status_path, **{**snapshot, **extra})
    _write(srv.paper_ledger_path, **{**snapshot, "equity": 500, "cash": 500, "positions": {}})


def test_no_snapshot_means_unknown_not_initial_capital(srv):
    data = routes.build_portfolio_analytics_payload(srv)
    assert data["nav"]["total_nav_usd"] is data["exposure"]["gross_usd"] is None
    assert not data["accounts"] and data["pnl_explain"]["net_total_usd"] is None
    text, meta = routes._build_copilot_live_context(srv, "home", "schwab")
    assert meta["schwab_live_nav"] is None and "1,000" not in text
    assert not list(srv.status_path.parent.iterdir())


def test_paper_and_live_same_asset_must_remain_distinct(srv):
    _stock(srv)
    _paper(srv)
    data = routes.build_portfolio_analytics_payload(srv)
    assert data["nav"]["total_nav_usd"] is data["exposure"]["net_usd"] is None
    assert data["exposure"]["gross_leverage"] is None
    accounts = {item["venue"]: item for item in data["accounts"]}
    assert accounts["ibkr"]["net_usd"] == -200 and accounts["ibkr"]["cash_usd"] is None
    assert accounts["schwab"]["cash_usd"] == 0 and accounts["schwab"]["nav_usd"] == 100
    rows = data["euler_risk_contributions"]
    assert {(r["venue"], r["mode"], r["side"]) for r in rows} == {
        ("ibkr", "live", "SHORT"), ("schwab", "paper", "LONG")}
    assert next(r["weight_pct"] for r in rows if r["mode"] == "paper") == 100


def test_zero_is_not_missing_and_unpriced_is_not_zero(srv):
    _paper(srv, equity=0, positions={"DEMO": {"quantity": 2, "avg_price": 20}})
    data = routes.build_portfolio_analytics_payload(srv)
    assert data["nav"]["total_nav_usd"] == data["nav"]["tradfi_cash_usd"] == 0
    assert data["exposure"]["gross_usd"] is data["exposure"]["gross_leverage"] is None
    assert data["euler_risk_contributions"][0]["weight_pct"] is None


@pytest.mark.parametrize("change", [
    {"market_track": "crypto_spot"}, {"venue": "bybit"}, {"mode": "paper"},
    {"execution_mode": "paper"}, {"generated_utc": "2099-01-01T00:00:00Z"},
])
def test_unrelated_or_invalid_source_is_not_a_live_account(srv, change):
    _stock(srv, **change)
    data = routes.build_portfolio_analytics_payload(srv)
    assert data["nav"]["tradfi_nav_usd"] is None
    assert not data["euler_risk_contributions"]


def test_prediction_uses_selected_ledger_and_actual_position_schema(srv):
    _write(paths.PREDICTION_PAPER_LEDGER_PATH, cash_usd=728, equity_usd=733, positions=[])
    _write(srv.prediction_paper_ledger_path, venue="polymarket_paper", cash_usd=20, equity_usd=25,
           positions=[{"market_id": "M1", "side": "YES", "stake_usd": 4, "shares": 10, "current_prob": 0.5}])
    data = routes.build_portfolio_analytics_payload(srv)
    assert data["nav"]["prediction_nav_usd"] == 25 and data["exposure"]["gross_usd"] == 5
    assert len(data["euler_risk_contributions"]) == 1
    assert not paths.PREDICTION_PAPER_LEDGER_PATH.with_suffix(".lock").exists()


@pytest.mark.parametrize("position_venue", ["polymarket", "other"])
def test_prediction_ledger_name_and_position_market_are_distinct(srv, position_venue):
    ledger = prediction_ledger.PredictionPaperLedger(srv.prediction_paper_ledger_path)
    result = ledger.place_paper_bet(market_id="M1", question="合成样例", side="YES", entry_prob=0.5,
                                    calibrated_prob_side=0.6, stake_usd=10, extra_meta={"venue": position_venue})
    assert result["ok"] and result["position"]["venue"] == position_venue
    assert ledger.state["venue"] == "polymarket_paper"
    expected = ledger.state["equity_usd"] if position_venue == "polymarket" else None
    analytics = routes.build_portfolio_analytics_payload(srv)
    assert analytics["nav"]["prediction_nav_usd"] == expected
    assert routes.build_reconcile_payload(srv)["rows"][3]["local_nav_usd"] == expected
    text, _ = routes._build_copilot_live_context(srv, "home", "polymarket")
    assert (f"{ledger.state['equity_usd']:,.2f}" in text) == (expected is not None)


def test_unknown_crypto_ledger_cannot_be_pooled(srv):
    _write(srv.alpha_state_path, equity_usd=1000, positions={})
    assert routes.build_portfolio_analytics_payload(srv)["nav"]["crypto_nav_usd"] is None


@pytest.mark.parametrize("where,change", [
    ("account", {"venue": "schwab"}), ("account", {"mode": "paper"}),
    ("account", {"generated_utc": "2099-01-01T00:00:00Z"}),
    ("position", {"venue": "schwab"}), ("position", {"market_track": "crypto_spot"}),
    ("position", {"product_type": "spot"}), ("position", {"execution_mode": "paper"}),
])
def test_account_and_position_must_belong_to_one_snapshot(srv, where, change):
    _stock(srv)
    doc = json.loads(srv.risk_radar_path.read_text(encoding="utf-8"))
    (doc["account"] if where == "account" else doc["positions"][0]).update(change)
    _write(srv.risk_radar_path, **doc)
    analytics = routes.build_portfolio_analytics_payload(srv)
    assert analytics["nav"]["tradfi_nav_usd"] is None and not analytics["euler_risk_contributions"]
    assert "5,102.33" not in routes._build_copilot_live_context(srv, "home", "ibkr")[0]


@pytest.mark.parametrize("change", [
    {"quantity": 0}, {"market_value_usd": -200}, {"qty": 3}, {"market_value": 100},
    {"notional_usd": 300}, {"side": "SHORT"}, {"mark_price": -10},
])
def test_inconsistent_quantities_and_values_cannot_form_a_portfolio(srv, change):
    row = {"symbol": "DEMO", "quantity": 2, "market_value_usd": 200, **change}
    _stock(srv, positions=[row])
    data = routes.build_portfolio_analytics_payload(srv)
    assert data["exposure"]["gross_usd"] is None and not data["euler_risk_contributions"]


def test_duplicate_stock_must_not_double_exposure(srv):
    row = {"symbol": "DEMO", "quantity": 2, "qty": 2, "market_value_usd": 200, "market_value": 200}
    _stock(srv, positions=[row])
    assert routes.build_portfolio_analytics_payload(srv)["exposure"]["gross_usd"] == 200
    _stock(srv, positions=[row, dict(row, symbol="demo")])
    data = routes.build_portfolio_analytics_payload(srv)
    assert data["exposure"]["gross_usd"] is None and not data["euler_risk_contributions"]


@pytest.mark.parametrize("change", [
    {"market_track": "us_equity"}, {"product_type": "spot"}, {"broker": "binance"},
    {"mode": "live"}, {"venue": "other"}, {"account": {"venue": "other"}},
])
def test_crypto_and_prediction_require_their_own_identity(srv, change):
    alpha = dict(venue="bybit", execution_mode="paper", equity_usd=222, positions={})
    pred = dict(venue="polymarket_paper", mode="paper", equity_usd=333, positions=[])
    _write(srv.alpha_state_path, **{**alpha, **change})
    _write(srv.prediction_paper_ledger_path, **{**pred, **change})
    data = routes.build_portfolio_analytics_payload(srv)
    assert data["nav"]["crypto_nav_usd"] is data["nav"]["prediction_nav_usd"] is None
    assert "222.00" not in routes._build_copilot_live_context(srv, "home", "bybit")[0]
    assert "333.00" not in routes._build_copilot_live_context(srv, "home", "polymarket")[0]


def test_positive_contract_size_and_short_side_preserve_negative_exposure(srv):
    _write(srv.alpha_state_path, venue="bybit", execution_mode="paper", equity_usd=222,
           positions={"DEMO": {"side": "SHORT", "quantity": 2, "notional_usd": 200, "mark_price": 100}})
    data = routes.build_portfolio_analytics_payload(srv)
    assert data["exposure"]["gross_usd"] == 200 and data["exposure"]["net_usd"] == -200


def test_separate_short_quantity_without_a_valuation_is_not_a_flat_position(srv):
    _stock(srv, venue="schwab", positions=[{"symbol": "DEMO", "quantity": 0, "short_quantity": 2}])
    data = routes.build_portfolio_analytics_payload(srv)
    assert data["exposure"]["net_usd"] is None
    assert data["euler_risk_contributions"][0]["side"] == "SHORT"


def test_copilot_scope_is_explicit_and_channel_specific(srv):
    _stock(srv)
    _paper(srv)
    text, meta = routes._build_copilot_live_context(srv, "home", "schwab")
    assert not meta["has_live_schwab"] and "5,102.33" not in text
    ibkr, meta = routes._build_copilot_live_context(srv, "home", "ibkr")
    assert not meta["has_live_schwab"] and "5,102.33" in ibkr and "100.00" not in ibkr
    _stock(srv, venue="schwab")
    text, meta = routes._build_copilot_live_context(srv, "home", "schwab")
    assert meta["has_live_schwab"] and meta["schwab_live_nav"] == 5102.33
    assert "5,102.33" in text
    text, _ = routes._build_copilot_live_context(srv, "home", "")
    assert "5,102.33" not in text


@pytest.mark.parametrize("provider,url,model", [
    ("deepseek", "https://example.invalid/v1/chat/completions", "test"),
    ("ollama", "http://localhost.example.invalid/api/chat", "test"),
    ("ollama", "http://127.0.0.1@example.invalid/api/chat", "test"),
    ("ollama", "http://127.0.0.1:11434/api/chat", "test:cloud"),
    ("ollama", "http://localhost:11434/api/chat", "test"),
])
def test_model_receives_user_prompt_without_automatic_account_snapshot(srv, monkeypatch, provider, url, model):
    from quant_system import runtime_config
    from quant_system.llm import provider_gateway

    _stock(srv, venue="schwab")
    _paper(srv)
    cfg = SimpleNamespace(llm_provider=provider, resolved_llm_base_url=lambda: url,
                          resolved_llm_model=lambda: model)
    monkeypatch.setattr(runtime_config, "load_runtime_config", lambda *_: cfg)
    monkeypatch.setattr(provider_gateway, "_resolve_provider_key", lambda *a, **k: "YOUR_API_KEY_HERE")
    sent = []
    def capture(_url, _headers, request, _timeout):
        sent.append(json.dumps(request, ensure_ascii=False))
        return {"message": {"content": "收到"}, "choices": [{"message": {"content": "收到"}}]}
    monkeypatch.setattr(routes, "_post_json_smart_proxy", capture)
    out = routes.build_copilot_chat_payload(srv, {"active_venue": "schwab", "prompt": "你好"})
    assert out["ok"] and len(sent) == 1 and "你好" in sent[0]
    assert "5,102.33" not in sent[0] and "DEMO" not in sent[0] and "100.00" not in sent[0]
