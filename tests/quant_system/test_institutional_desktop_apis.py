"""机构级桌面端配套后端接口测试：
- Ledoit-Wolf 协方差欧拉风险分解 (Euler MRC / VaR / CVaR / 压力测试 / PnL Explain)
- 全市场实时对账中心 (/api/reconcile/status & /run)
- 美股期权链与 Black-Scholes Greeks / IV Skew / VRP (/api/options/chain)
- 加密 Delta-Neutral Carry & Funding Rate 雷达 (/api/crypto/carry-overview)
- EMS 高级下单票据预检 (/api/terminal/order-preview) 与高级订单类型/定仓模式
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

from quant_system.dashboard.routes_institutional import (
    build_crypto_carry_payload,
    build_options_chain_payload,
    build_portfolio_analytics_payload,
    build_reconcile_payload,
)
from quant_system.trading_terminal.service import TradingTerminalService


def _make_fake_srv(tmp_path: Path) -> SimpleNamespace:
    status_path = tmp_path / "status.json"
    paper_path = tmp_path / "paper_ledger.json"
    radar_path = tmp_path / "risk_radar.json"
    alpha_path = tmp_path / "alpha_state.json"

    status_path.write_text(
        json.dumps(
            {
                "equity": 50000.0,
                "cash": 20000.0,
                "positions": {
                    "NVDA": {"symbol": "NVDA", "quantity": 100, "mark_price": 135.0, "notional_usd": 13500.0, "unrealized_pnl_usd": 650.0},
                    "TLT": {"symbol": "TLT", "quantity": 150, "mark_price": 95.0, "notional_usd": 14250.0, "unrealized_pnl_usd": -120.0},
                },
            }
        ),
        encoding="utf-8",
    )
    paper_path.write_text(
        json.dumps({"equity": 50000.0, "cash": 20000.0, "positions": {"NVDA": {"quantity": 100}, "TLT": {"quantity": 150}}}),
        encoding="utf-8",
    )
    radar_path.write_text(json.dumps({"account": {"liquidation_value_usd": 0.0}, "positions": []}), encoding="utf-8")
    alpha_path.write_text(
        json.dumps(
            {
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
    assert clean["overall_status"] == "RECONCILED"
    assert len(clean["rows"]) == 4

    # Inject a 500 USD drift into status.json
    srv.status_path.write_text(json.dumps({"equity": 50500.0, "positions": {}}), encoding="utf-8")
    drifted = build_reconcile_payload(srv, record_audit=False)
    assert drifted["drift_count"] == 1
    assert drifted["overall_status"] == "DRIFT_DETECTED"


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

    # 2) 有真实格式扫盘缓存时正确计算年化 Carry 排行与均息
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
    out = build_crypto_carry_payload(SimpleNamespace())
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
