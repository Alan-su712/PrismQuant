"""机构级桌面端配套后端接口测试：
- Ledoit-Wolf 协方差欧拉风险分解 (Euler MRC / VaR / CVaR / 压力测试 / PnL Explain)
- 全市场实时对账中心 (/api/reconcile/status & /run)
- 美股期权链与 Black-Scholes Greeks / IV Skew / VRP (/api/options/chain)
- 加密 Delta-Neutral Carry & Funding Rate 雷达 (/api/crypto/carry-overview)
- EMS 高级下单票据预检 (/api/terminal/order-preview) 与高级订单类型/定仓模式
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from quant_system.dashboard.routes_institutional import (
    build_crypto_carry_payload,
    build_options_chain_payload,
    build_portfolio_analytics_payload,
    build_reconcile_payload,
)
from quant_system.trading_terminal.service import TradingTerminalService


def _make_fake_srv(tmp_path: Path) -> SimpleNamespace:
    scope = {"paper_id": "a" * 32, "venue": "schwab", "market": "us_equity", "strategy_mode": "demo"}
    status_path = tmp_path / "status.json"
    paper_path = tmp_path / "paper_ledger.json"
    radar_path = tmp_path / "risk_radar.json"
    alpha_path = tmp_path / "alpha_state.json"

    status_path.write_text(
        json.dumps(
            {
                "mode": "paper",
                "paper_scope": scope,
                "equity": 50000.0,
                "cash": 20000.0,
                "positions": {
                    "NVDA": {"symbol": "NVDA", "quantity": 100, "avg_price": 128.5, "mark_price": 135.0, "notional_usd": 13500.0, "unrealized_pnl_usd": 650.0},
                    "TLT": {"symbol": "TLT", "quantity": 150, "avg_price": 95.8, "mark_price": 95.0, "notional_usd": 14250.0, "unrealized_pnl_usd": -120.0},
                },
            }
        ),
        encoding="utf-8",
    )
    paper_path.write_text(
        json.dumps({"paper_scope": scope, "equity": 50000.0, "cash": 20000.0, "positions": {
            "NVDA": {"quantity": 100, "avg_price": 128.5}, "TLT": {"quantity": 150, "avg_price": 95.8}}}),
        encoding="utf-8",
    )
    radar_path.write_text(json.dumps({"account": {"liquidation_value_usd": 0.0}, "positions": []}), encoding="utf-8")
    alpha_path.write_text(
        json.dumps(
            {
                "venue": "bybit",
                "execution_mode": "paper",
                "equity_usd": 20000.0,
                "cash_usd": 12000.0,
                "total_fees_usd": 18.5,
                "total_funding_usd": 42.0,
                "positions": {
                    "BTCUSDT": {"symbol": "BTCUSDT", "side": "LONG", "quantity": 0.12, "mark_price": 95000.0, "notional_usd": 11400.0, "unrealized_pnl_usd": 310.0},
                },
            }
        ),
        encoding="utf-8",
    )
    return SimpleNamespace(
        status_path=status_path,
        paper_ledger_path=paper_path,
        risk_radar_path=radar_path,
        alpha_state_path=alpha_path,
        prediction_paper_ledger_path=tmp_path / "prediction.json",
    )


def test_portfolio_analytics_euler_decomposition_var_cvar_and_stress(tmp_path: Path) -> None:
    srv = _make_fake_srv(tmp_path)
    out = build_portfolio_analytics_payload(srv)
    assert out["ok"] is True

    rm = out["risk_metrics"]
    # P0-2 红队硬红线：无对齐历史日收益矩阵时，严禁返回合成协方差/VaR先验，仅返回真实账本敞口与盈亏拆解
    assert out["source"] == "actual_ledger_only"
    assert out["risk_model_available"] is False
    assert rm["available"] is False
    assert rm["annualized_vol_pct"] is None

    euler = out["euler_risk_contributions"]
    assert len(euler) >= 3
    assert out["exposure"]["gross_usd"] > 0
    assert "price_delta_usd" in out["pnl_explain"]
    assert "funding_carry_usd" in out["pnl_explain"]


def test_reconcile_detects_matched_and_drift(tmp_path: Path) -> None:
    srv = _make_fake_srv(tmp_path)
    clean = build_reconcile_payload(srv, record_audit=False)
    assert clean["ok"] is True
    assert clean["drift_count"] == 0
    assert clean["rows"][0]["status"] == "MATCHED"
    assert clean["domains_checked"] == 1
    assert clean["overall_status"] == "UNVERIFIED"
    assert len(clean["rows"]) == 4

    _change_doc(srv.status_path, equity=50500.0)
    drifted = build_reconcile_payload(srv, record_audit=False)
    assert drifted["drift_count"] == 1
    assert drifted["overall_status"] == "DRIFT_DETECTED"
    assert drifted["rows"][0]["diff_usd"] == 500.0


def _change_doc(path: Path, **updates) -> None:
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc.update(updates)
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_reconcile_no_snapshots(tmp_path: Path) -> None:
    srv = _make_fake_srv(tmp_path)
    for path in vars(srv).values():
        path.write_text("{}", encoding="utf-8")
    out = build_reconcile_payload(srv)
    assert out["overall_status"] == "UNAVAILABLE"
    assert out["domains_checked"] == 0
    for row in out["rows"]:
        assert row["status"] == "UNAVAILABLE"
        assert row["local_nav_usd"] is row["venue_nav_usd"] is row["diff_usd"] is None


def test_reconcile_single_source_is_not_a_match(tmp_path: Path) -> None:
    srv = _make_fake_srv(tmp_path)
    _change_doc(srv.risk_radar_path, venue="ibkr", market_track="us_equity",
                account={"liquidation_value_usd": 789.0}, positions=[{"symbol": "ABC"}])
    srv.prediction_paper_ledger_path.write_text(
        json.dumps({"venue": "polymarket_paper", "equity_usd": 321.0, "positions": [{"id": "one"}, {"id": "two"}]}),
        encoding="utf-8"
    )
    out = build_reconcile_payload(srv)
    _, live, crypto, pred = out["rows"]
    for row in (live, crypto, pred):
        assert row["status"] == "UNVERIFIED"
        assert row["drift_bps"] is row["diff_usd"] is None
    assert live["venue"] == "IBKR" and live["venue_nav_usd"] == 789
    assert live["local_nav_usd"] is live["local_positions"] is None
    assert crypto["venue_nav_usd"] is crypto["venue_positions"] is None
    assert crypto["local_nav_usd"] == 20000 and crypto["local_positions"] == 1
    assert pred["venue_nav_usd"] is pred["venue_positions"] is None
    assert pred["local_nav_usd"] == 321 and pred["local_positions"] == 2
    assert out["unverified_count"] == 3


@pytest.mark.parametrize("updates", [
    {"mode": "live"}, {"mode": None}, {"equity": None}, {"equity": True},
    {"equity": float("inf")}, {"equity": float("nan")}, {"positions": {"NVDA": {}}},
    {"paper_scope": {}}, {"cash": None}, {"paper_scope": {"paper_id": "b" * 32}},
    {"venue": "binance"}, {"strategy_mode": "other"},
])
def test_reconcile_incompatible_or_partial_status(tmp_path: Path, updates) -> None:
    srv = _make_fake_srv(tmp_path)
    _change_doc(srv.status_path, **updates)
    out = build_reconcile_payload(srv)
    assert out["rows"][0]["status"] == "UNVERIFIED"
    assert out["domains_checked"] == 0
    json.dumps(out, allow_nan=False)


@pytest.mark.parametrize("updates", [
    {"cash": 19999}, {"positions": {"NVDA": {"quantity": 101}, "TLT": {"quantity": 150}}},
    {"positions": {"TEST": {"quantity": 100}, "TLT": {"quantity": 150}}}, {"equity": 0},
])
def test_reconcile_risk_not_just_net_value(tmp_path: Path, updates) -> None:
    srv = _make_fake_srv(tmp_path)
    _change_doc(srv.paper_ledger_path, **updates)
    out = build_reconcile_payload(srv)
    assert out["rows"][0]["status"] == "DRIFT"
    assert out["overall_status"] == "DRIFT_DETECTED"


def test_reconcile_same_file_or_other_market(tmp_path: Path) -> None:
    srv = _make_fake_srv(tmp_path)
    srv.paper_ledger_path = srv.status_path
    _change_doc(srv.risk_radar_path, venue="binance", market_track="crypto_spot",
                account={"liquidation_value_usd": 123.0})
    rows = build_reconcile_payload(srv)["rows"]
    assert rows[0]["status"] == "UNVERIFIED"
    assert rows[1]["status"] == "UNAVAILABLE"
    assert rows[1]["venue_nav_usd"] is None


def test_reconcile_ledger_without_own_nav(tmp_path: Path) -> None:
    srv = _make_fake_srv(tmp_path)
    _change_doc(srv.paper_ledger_path, equity=None)
    row = build_reconcile_payload(srv)["rows"][0]
    assert row["local_nav_usd"] is row["diff_usd"] is None
    assert row["status"] == "UNVERIFIED"
    _change_doc(srv.paper_ledger_path, cash=18500)
    assert build_reconcile_payload(srv)["rows"][0]["status"] == "DRIFT"


@pytest.mark.parametrize("case", ["cost", "qty", "product", "mode", "strategy", "id", "market"])
def test_reconcile_does_not_ignore_conflicting_evidence(tmp_path: Path, case: str) -> None:
    srv = _make_fake_srv(tmp_path)
    for i, path in enumerate((srv.paper_ledger_path, srv.status_path)):
        doc = json.loads(path.read_text(encoding="utf-8"))
        if case == "cost":
            doc["positions"]["NVDA"]["avg_price"] = 10 + 70 * i
        elif case == "qty":
            doc["positions"]["NVDA"]["qty"] = 100 - 90 * i
        elif case == "strategy":
            doc["paper_scope"]["strategy_mode"] = True
        elif case == "id":
            doc["paper_scope"]["paper_id"] = int("1" * 32)
        elif case == "product":
            doc["product_type"] = "perpetual"
        elif case == "mode":
            doc["execution_mode"] = "live"
        else:
            doc["market_track"] = "crypto_spot"
        _change_doc(path, **doc)
    row = build_reconcile_payload(srv)["rows"][0]
    assert row["status"] == ("DRIFT" if case == "cost" else "UNVERIFIED")


def test_options_chain_greeks_and_skew_surface(tmp_path: Path) -> None:
    srv = _make_fake_srv(tmp_path)
    out = build_options_chain_payload(srv, symbol="SPY", dte_days=30)
    assert out["ok"] is True
    assert out["symbol"] == "SPY"
    if out.get("available"):
        assert out["spot"] > 0
        assert len(out["chain"]) >= 1
        assert len(out["term_structure"]) >= 1
        for row in out["chain"]:
            assert 0.0 <= row["call_delta"] <= 1.0
            assert -1.0 <= row["put_delta"] <= 0.0
            assert row["gamma"] >= 0.0
            assert row["vega"] >= 0.0
    else:
        assert out["source"] == "unavailable"
        assert out["chain"] == []


def test_crypto_carry_overview(tmp_path: Path, monkeypatch) -> None:
    import quant_system.paths as paths_mod

    # 1) 无扫描缓存时严格零伪造数据返回 unavailable
    missing_scan = tmp_path / "missing_omni_scan.json"
    monkeypatch.setattr(paths_mod, "CRYPTO_OMNI_SCAN_PATH", missing_scan)
    empty_out = build_crypto_carry_payload(SimpleNamespace())
    assert empty_out["ok"] is True
    assert empty_out["available"] is False
    assert empty_out["rows"] == []

    # 2) 旧版全局缓存中的混合渠道不能作为单一渠道的扫描结果。
    scan_path = tmp_path / "omni_scan_snapshot.json"
    scan_path.write_text(
        json.dumps(
            {
                "rows": [
                    {"symbol": "BTCUSDT", "venue": "binance", "mark_price": 95000.0, "funding_rate_8h_pct": 0.015, "basis_bps": 12.0, "open_interest_usd": 5_000_000_000.0},
                    {"symbol": "ETHUSDT", "venue": "binance", "mark_price": 3400.0, "funding_rate_8h_pct": 0.012, "basis_bps": 9.5, "open_interest_usd": 2_200_000_000.0},
                    {"symbol": "SOLUSDT", "venue": "bybit", "mark_price": 190.0, "funding_rate_8h_pct": 0.020, "basis_bps": 18.0, "open_interest_usd": 900_000_000.0},
                    {"symbol": "BNBUSDT", "venue": "binance", "mark_price": 680.0, "funding_rate_8h_pct": 0.008, "basis_bps": 5.0, "open_interest_usd": 650_000_000.0},
                    {"symbol": "XRPUSDT", "venue": "okx", "mark_price": 2.4, "funding_rate_8h_pct": 0.011, "basis_bps": 7.0, "open_interest_usd": 800_000_000.0},
                    {"symbol": "DOGEUSDT", "venue": "binance", "mark_price": 0.35, "funding_rate_8h_pct": -0.012, "basis_bps": -8.0, "open_interest_usd": 700_000_000.0},
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(paths_mod, "CRYPTO_OMNI_SCAN_PATH", scan_path)
    monkeypatch.setattr(paths_mod, "CRYPTO_ROOT_DIR", tmp_path / "crypto")
    assert not build_crypto_carry_payload(SimpleNamespace(), venue="bybit", pool="crypto_major")["available"]

    # 3) 旧版单渠道缓存能明确识别八小时费率时仍可计算年化和排名。
    local = paths_mod.crypto_scan_path("bybit", "crypto_major")
    local.parent.mkdir(parents=True)
    rows = json.loads(scan_path.read_text(encoding="utf-8"))["rows"]
    local.write_text(json.dumps({"venue": "bybit", "rows": [dict(row, venue="bybit") for row in rows]}))
    out = build_crypto_carry_payload(SimpleNamespace(), venue="bybit", pool="crypto_major")
    assert out["ok"] is True
    assert out["available"] is True
    assert len(out["rows"]) == 6
    assert out["top_symbol"] == "SOLUSDT"
    assert "avg_funding_apr_pct" in out


def test_ems_order_preview_and_advanced_order_types(tmp_path: Path) -> None:
    svc = TradingTerminalService(runtime_dir=tmp_path / "terminal")
    st, prev = svc.preview_order(
        market="crypto",
        symbol="BTCUSDT",
        side="BUY",
        order_type="POST_ONLY",
        size_mode="nav_pct",
        amount=15.0,
        tif="GTC",
        post_only=True,
    )
    assert st == 200
    assert prev["ok"] is True
    assert prev["post_only"] is True
    assert prev["est_impact_bps"] >= 0.0
    assert prev["qty"] > 0

    # P0-1 红队门禁：未实装执行的 TWAP 订单类型必须 Fail-Closed 拒绝，防止虚假回执
    st_sub, res = svc.submit_order(
        market="crypto",
        symbol="BTCUSDT",
        side="BUY",
        order_type="TWAP",
        size_mode="risk_r",
        amount=1.0,
        tif="IOC",
        reduce_only=False,
        mode="paper",
    )
    assert st_sub == 400
    assert res["ok"] is False


def test_reconcile_account_source_requires_verified_originals(tmp_path):
    srv = _make_fake_srv(tmp_path)
    rows = build_reconcile_payload(srv)["rows"]
    assert (rows[0]["account_venue"], rows[0]["mode"]) == ("schwab", "paper")
    assert (rows[2]["account_venue"], rows[2]["mode"]) == ("bybit", "paper")
    assert rows[2]["status"] == "UNVERIFIED"
    assert rows[3]["account_venue"] is rows[3]["mode"] is None
    _change_doc(srv.status_path, venue="ibkr")
    _change_doc(srv.alpha_state_path, mode="live")
    rows = build_reconcile_payload(srv)["rows"]
    for i in (0, 2):
        assert rows[i]["account_venue"] is rows[i]["mode"] is None
        assert rows[i]["status"] != "MATCHED"
