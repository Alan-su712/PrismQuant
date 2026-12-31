"""实盘持仓风控雷达单元测试（纯离线 mock，验证脱敏、风控警报与去集中度计算）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from quant_system.risk_radar import build_risk_radar_report, format_risk_radar_summary


def _mock_chain(sym: str, spot: float, iv30: float, iv90: float) -> dict:
    return {
        "symbol": sym,
        "underlyingPrice": spot,
        "callExpDateMap": {
            "2026-12-22:30": {
                str(spot): [{"symbol": f"{sym}_C30", "daysToExpiration": 30, "strikePrice": spot, "bid": 5.0, "ask": 5.2, "volatility": iv30 * 100, "delta": 0.50, "totalVolume": 1000, "openInterest": 5000}],
                str(spot * 1.05): [{"symbol": f"{sym}_C25", "daysToExpiration": 30, "strikePrice": spot * 1.05, "bid": 2.0, "ask": 2.2, "volatility": (iv30 - 0.02) * 100, "delta": 0.25, "totalVolume": 400, "openInterest": 2000}],
            },
            "2027-02-20:90": {
                str(spot): [{"symbol": f"{sym}_C90", "daysToExpiration": 90, "strikePrice": spot, "bid": 9.0, "ask": 9.3, "volatility": iv90 * 100, "delta": 0.50, "totalVolume": 300, "openInterest": 1500}],
            },
        },
        "putExpDateMap": {
            "2026-12-22:30": {
                str(spot): [{"symbol": f"{sym}_P30", "daysToExpiration": 30, "strikePrice": spot, "bid": 4.9, "ask": 5.1, "volatility": iv30 * 100, "delta": -0.50, "totalVolume": 1200, "openInterest": 6000}],
                str(spot * 0.95): [{"symbol": f"{sym}_P25", "daysToExpiration": 30, "strikePrice": spot * 0.95, "bid": 2.2, "ask": 2.4, "volatility": (iv30 + 0.04) * 100, "delta": -0.25, "totalVolume": 600, "openInterest": 3000}],
            },
            "2027-02-20:90": {
                str(spot): [{"symbol": f"{sym}_P90", "daysToExpiration": 90, "strikePrice": spot, "bid": 8.8, "ask": 9.1, "volatility": iv90 * 100, "delta": -0.50, "totalVolume": 200, "openInterest": 1000}],
            },
        },
    }


def test_risk_radar_sanitizes_secrets_and_flags_all_core_risks(tmp_path: Path):
    fake_raw_account = {
        "securitiesAccount": {
            "type": "MARGIN",
            "accountNumber": "SECRET_99999999",
            "hashValue": "SECRET_HASH_ABCDEF",
            "roundTrips": 8,
            "isDayTrader": False,
            "currentBalances": {
                "liquidationValue": 10000.0,
                "cashBalance": 0.02,
                "marginBalance": 0.0,
                "availableFunds": 6975.0,
                "buyingPower": 13950.0,
                "dayTradingBuyingPower": 0.0,
            },
            "positions": [
                {
                    "instrument": {"symbol": "MU", "assetType": "EQUITY"},
                    "longQuantity": 10.0,
                    "averagePrice": 900.0,
                    "marketValue": 6400.0,
                    "longOpenProfitLoss": -2600.0,
                },
                {
                    "instrument": {"symbol": "GOOGL", "assetType": "EQUITY"},
                    "longQuantity": 5.0,
                    "averagePrice": 200.0,
                    "marketValue": 1200.0,
                    "longOpenProfitLoss": 200.0,
                },
                {
                    "instrument": {"symbol": "SPCX", "assetType": "COLLECTIVE_INVESTMENT"},
                    "longQuantity": 4.0,
                    "averagePrice": 30.0,
                    "marketValue": 120.0,
                },
            ],
        }
    }

    chains = {
        "MU": _mock_chain("MU", 640.0, iv30=0.92, iv90=0.75),
        "GOOGL": _mock_chain("GOOGL", 240.0, iv30=0.38, iv90=0.35),
        "SPY": _mock_chain("SPY", 650.0, iv30=0.30, iv90=0.26),
        "QQQ": _mock_chain("QQQ", 590.0, iv30=0.40, iv90=0.34),
    }

    def fake_8k(syms, use_ds):
        assert use_ds is False
        return [{
            "symbol": "MU",
            "filing": {"filing_date": "2026-11-10", "items": ["2.02", "9.01"], "url": "https://sec.gov/x", "excerpt": "ignored"},
            "assessment": None,
        }]

    out_path = tmp_path / "risk_radar.json"
    build_risk_radar_report(
        include_8k=True,
        use_deepseek=False,
        save_path=out_path,
        account_fetcher=lambda: fake_raw_account,
        chain_fetcher=lambda sym: chains.get(sym),
        eight_k_scanner=fake_8k,
        now=datetime(2026, 11, 22, 10, 0, tzinfo=timezone.utc),
    )

    raw_text = out_path.read_text(encoding="utf-8")
    assert "SECRET_99999999" not in raw_text
    assert "SECRET_HASH_ABCDEF" not in raw_text
    assert "accountNumber" not in raw_text
    assert "hashValue" not in raw_text

    saved = json.loads(raw_text)
    assert saved["account"]["total_open_pnl_usd"] == -2400.0
    assert abs(saved["account"]["total_open_pnl_pct"] - (-23.72)) < 0.05
    codes = {a["code"] for a in saved["alerts"]}
    assert "SINGLE_STOCK_EXTREME" in codes
    assert "MARGIN_TRAP_WARNING" in codes
    assert "PDT_RESTRICTED" not in codes
    assert saved["account"]["pdt_restricted"] is False
    assert "VOL_BACKWARDATION_STORM" in codes
    assert "EXTREME_HOLDING_IV" in codes
    assert "NO_COVERED_CALL_ELIGIBLE" in codes

    # MU trim to 30% of $10,000 = $3,000 -> frees $3,400 pure own cash
    sc = saved["deconcentration_scenarios"]
    assert len(sc) == 1 and sc[0]["symbol"] == "MU"
    t30 = sc[0]["targets"][0]
    assert t30["target_weight_pct"] == 30.0
    assert abs(t30["freed_own_cash_usd"] - 3400.0) < 1e-6

    # SPCX had no options chain -> graceful NO_OPTIONS
    spcx = next(p for p in saved["positions"] if p["symbol"] == "SPCX")
    assert spcx["surface"]["regime"] == "NO_OPTIONS"

    # MU received 8-K metadata without bloating JSON with raw excerpt
    mu = next(p for p in saved["positions"] if p["symbol"] == "MU")
    assert mu["latest_8k"]["filing_date"] == "2026-11-10"
    assert "excerpt" not in mu["latest_8k"]

    summary = format_risk_radar_summary(saved)
    assert "MU" in summary and "3,400.00" in summary
    assert "SECRET_99999999" not in summary


def test_crypto_spot_risk_radar_filters_ld_dust_and_isolates_venues(tmp_path: Path):
    """验证币安/Bybit 现货风控雷达正确过滤 LD* 活期灰尘、计算估值，且与嘉信按渠道严格隔离不串台。"""
    from quant_system.broker.base import Position, Quote
    from quant_system.dashboard.server import build_status_payload
    from quant_system.risk_radar import radar_path_for_venue
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    assert radar_path_for_venue("schwab").name == "risk_radar.json"
    assert radar_path_for_venue("binance").name == "risk_radar_binance.json"
    assert radar_path_for_venue("bybit").name == "risk_radar_bybit.json"

    now_t = datetime(2026, 11, 27, 1, 45, tzinfo=timezone.utc)

    class _FakeBinanceSpot:
        def has_credentials(self) -> bool:
            return True

        def account_snapshot(self):
            return (
                "binance-spot",
                120.5,
                {
                    "BTCUSDT": Position("BTCUSDT", 0.01, 0.0, 0.0),
                    "USDCUSDT": Position("USDCUSDT", 50.0, 1.0, 50.0),
                    "LDUSDCUSDT": Position("LDUSDCUSDT", 8e-8, 0.0, 0.0),
                },
            )

        def quotes(self, syms):
            return {
                "BTCUSDT": Quote("BTCUSDT", 60000.0, 60002.0, 60000.0, now_t),
            }

        def open_orders(self):
            return []

    out_bin = tmp_path / "risk_radar_binance.json"
    rep = build_risk_radar_report(
        venue="binance",
        venue_client=_FakeBinanceSpot(),
        save_path=out_bin,
        now=now_t,
    )
    assert rep["venue"] == "binance"
    assert rep["market_track"] == "crypto_spot"
    assert rep["account"]["cash_balance_usd"] == 170.5  # 120.5 USDT + 50.0 USDC
    assert rep["account"]["total_market_value_usd"] == 600.0
    assert rep["account"]["liquidation_value_usd"] == 770.5
    assert [p["symbol"] for p in rep["positions"]] == ["BTCUSDT"]
    position = rep["positions"][0]
    assert position["last_price"] == 60000
    assert position["avg_price"] is position["cost_basis_usd"] is None
    assert position["open_pnl_usd"] is position["open_pnl_pct"] is None
    assert rep["account"]["total_cost_basis_usd"] is None
    assert rep["account"]["total_open_pnl_usd"] is rep["account"]["total_open_pnl_pct"] is None
    assert "总浮动盈亏：未知" in format_risk_radar_summary(rep)
    assert any("LDUSDC" in d for d in rep["dust_filtered"])
    codes = {a["code"] for a in rep["alerts"]}
    assert "SINGLE_STOCK_EXTREME" in codes
    assert "SPOT_CASH_ONLY_LOCK" in codes

    # 切到 binance 且没有 binance 雷达文件时，绝不把 schwab 旧快照串台返回
    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue="binance"), cfg_p)
    payload = build_status_payload(
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        logs_dir=tmp_path / "logs",
        runtime_config_path=cfg_p,
    )
    # 若存在真实本机 binance 雷达则只可能是 binance 渠道，绝不可能是 schwab
    if payload["risk_radar"] is not None:
        assert payload["risk_radar"].get("venue") == "binance"


def test_dashboard_server_default_risk_radar_path_isolates_venues(tmp_path: Path) -> None:
    """回归：DashboardServer 默认不传 risk_radar_path 时，必须按当前激活渠道路由，绝不串台返回嘉信旧快照。"""
    import json
    import os
    import threading
    import urllib.request

    from quant_system.dashboard.server import create_server
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue="binance"), cfg_p)

    # 刻意不传 risk_radar_path，100% 复现生产启动方式
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        logs_dir=tmp_path / "logs",
        runtime_config_path=cfg_p,
    )
    assert srv.risk_radar_path is None
    assert srv.resolved_risk_radar_path().name == "risk_radar_binance.json"
    if os.name == "nt":
        assert srv.allow_reuse_address is False

    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        port = srv.server_port
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        assert data["system"]["venue"] == "binance"
        rr = data.get("risk_radar")
        if rr is not None:
            assert rr.get("venue") == "binance"
            syms = [p.get("symbol") for p in rr.get("positions", [])]
            assert "MU" not in syms
            assert "GOOGL" not in syms
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=3)
