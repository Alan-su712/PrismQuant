"""三分区全景回归测试：币安综合衍生品(含209美股永续/eapi/Alpha)、7道逐仓保命锁、多空合约模拟盘、Polymarket预测凯利与杠杆破产审计。"""

from __future__ import annotations

import json
import threading
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from quant_system.cli.console import apply_settings_update, QuantDeveloperConsole
from quant_system.venues.perps.binance_perp import (
    BinanceFuturesClient,
    BinanceOptionsAndAlphaClient,
)
from quant_system.crypto_derivs.futures_paper_broker import FuturesPaperBroker
from quant_system.crypto_derivs.futures_risk_guard import (
    CryptoLiveGate,
    FuturesRiskGuard,
    run_leverage_ruin_audit,
)
from quant_system.crypto_derivs.omni_scanner import scan_crypto_omni_matrix
from quant_system.dashboard.server import create_server
from quant_system.prediction.polymarket_client import PolymarketClient
from quant_system.prediction.prediction_ledger import PredictionPaperLedger
from quant_system.prediction.superforecaster import (
    binary_fractional_kelly,
    scan_prediction_opportunities,
)
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config


def test_runtime_config_three_partitions_and_hard_leverage_clamps(tmp_path: Path) -> None:
    """验证三大分区默认值、杠杆硬封顶 <= 20x 禁 100x、强制逐仓 ISOLATED 及持久化。"""
    cfg_p = tmp_path / "user_config.json"

    # 切到 binance 时若未指定 workspace_partition，自动推断为 crypto_omni
    c1 = UserRuntimeConfig.from_dict({"venue": "binance", "futures_leverage": 100, "futures_margin_mode": "CROSS"})
    assert c1.workspace_partition == "crypto_omni"
    assert c1.futures_margin_mode == "ISOLATED"
    assert c1.futures_leverage == 20  # 未开高倍沙盒默认保护上限 20x

    # 开启高倍沙盒后硬上限已收紧至 30x（永久移除 40x+ 物理来不及风控的极危倍率）
    c2 = UserRuntimeConfig.from_dict({
        "venue": "binance",
        "workspace_partition": "prediction",
        "futures_allow_high_leverage_sandbox": True,
        "futures_leverage": 150,
        "futures_live_capital_cap_usd": 5,
        "prediction_kelly_fraction": 1.0,
    })
    assert c2.workspace_partition == "prediction"
    assert c2.futures_leverage == 30
    assert c2.futures_live_capital_cap_usd == 5.0
    assert c2.prediction_kelly_fraction == 1.0

    snap = apply_settings_update(
        {"config": {"workspace_partition": "crypto_omni", "crypto_scan_pool": "tradfi_perps", "futures_leverage": 5}},
        config_path=cfg_p,
        secrets_path=tmp_path / "sec.bin",
    )
    loaded = load_runtime_config(cfg_p)
    assert loaded.workspace_partition == "crypto_omni"
    assert loaded.crypto_scan_pool == "tradfi_perps"
    assert loaded.futures_leverage == 5
    assert snap["config"]["futures_margin_mode"] == "ISOLATED"


def test_binance_futures_client_tradfi_parsing_and_atomic_stop_rollback() -> None:
    """验证币安 U 本位合约（含美股永续）解析、逐仓设置 -4046 兼容，以及服务端止损失败时自动市价平仓回滚。"""
    calls: list[tuple[str, str]] = []

    def mock_transport(method: str, url: str, _hdrs: dict, _body: bytes | None, _to: float):
        calls.append((method, url))
        if "/fapi/v1/exchangeInfo" in url:
            return {
                "symbols": [
                    {"symbol": "BTCUSDT", "status": "TRADING", "underlyingType": "COIN", "baseAsset": "BTC", "quoteAsset": "USDT", "filters": []},
                    {"symbol": "NVDAUSDT", "status": "TRADING", "underlyingType": "EQUITY", "baseAsset": "NVDA", "quoteAsset": "USDT", "filters": []},
                ]
            }
        if "/fapi/v1/marginType" in url:
            return {"code": -4046, "msg": "No need to change margin type."}
        if "/fapi/v1/leverage" in url:
            return {"leverage": 3, "symbol": "BTCUSDT"}
        if "/fapi/v1/order" in url and "STOP_MARKET" in url:
            return {"code": -2021, "msg": "Order would immediately trigger."}
        if "/fapi/v1/order" in url:
            return {"orderId": 9991, "status": "FILLED"}
        return {}

    cli = BinanceFuturesClient(api_key="k", api_secret="s", transport=mock_transport)
    info = cli.exchange_info()
    assert info["counts_by_type"]["COIN"] == 1
    assert info["counts_by_type"]["EQUITY"] == 1

    # 超过交易所法定最大档位 125x 在客户端前置即遭阻断
    try:
        cli.ensure_isolated_and_leverage("BTCUSDT", 150)
        assert False, "should reject >125x"
    except Exception as err:
        assert "125x" in str(err)

    # 服务端 STOP_MARKET 失败时自动市价回滚平仓，绝不留裸奔仓位
    try:
        cli.place_protected_entry(symbol="BTCUSDT", side="BUY", quantity=0.01, leverage=3, stop_price=58000.0)
        assert False, "should rollback on stop failure"
    except Exception as err:
        assert "回滚平仓" in str(err)
    order_urls = [u for m, u in calls if m == "POST" and "/fapi/v1/order" in u]
    assert len(order_urls) == 3  # entry + failed STOP_MARKET + emergency MARKET reduceOnly rollback
    assert "reduceOnly=true" in order_urls[-1] and "type=MARKET" in order_urls[-1]


def test_futures_risk_guard_seven_locks_and_bidirectional_paper_broker(tmp_path: Path) -> None:
    """验证 7 道逐仓杠杆保命锁（禁100x、禁全仓、禁无止损、强平缓冲、周末美股3x）与双向模拟盘强平/止损。"""
    guard = FuturesRiskGuard()
    ks_p = tmp_path / "KILL"
    weekend_t = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)  # Saturday UTC

    # 1. 超过 30x 硬红线（含 100x/150x）无论是否开高倍沙盒必拦；未开高倍沙盒的 30x 自动平滑降至安全档位 10x
    r150 = guard.evaluate_entry(
        symbol="BTCUSDT", side="LONG", entry_price=60000.0, stop_price=58500.0,
        requested_leverage=150, equity_usd=10000.0, available_balance_usd=10000.0,
        kill_switch_path=ks_p, now=weekend_t,
    )
    assert r150.approved is False and "EXCHANGE_LEVERAGE_CEILING" in r150.triggered_locks

    r100 = guard.evaluate_entry(
        symbol="BTCUSDT", side="LONG", entry_price=60000.0, stop_price=58500.0,
        requested_leverage=100, equity_usd=10000.0, available_balance_usd=10000.0,
        kill_switch_path=ks_p, now=weekend_t,
    )
    assert r100.approved is False and "HARD_MAX_LEVERAGE_30X" in r100.triggered_locks

    r30_non_sandbox = guard.evaluate_entry(
        symbol="BTCUSDT", side="LONG", entry_price=60000.0, stop_price=58500.0,
        requested_leverage=30, equity_usd=10000.0, available_balance_usd=10000.0,
        kill_switch_path=ks_p, now=weekend_t,
    )
    assert r30_non_sandbox.approved is True and r30_non_sandbox.effective_leverage == 10

    # 2. 严禁全仓 CROSS
    rcross = guard.evaluate_entry(
        symbol="BTCUSDT", side="LONG", entry_price=60000.0, stop_price=58500.0,
        requested_leverage=3, margin_mode="CROSS", equity_usd=10000.0, available_balance_usd=10000.0,
        kill_switch_path=ks_p, now=weekend_t,
    )
    assert rcross.approved is False and "ISOLATED_MARGIN_LOCK" in rcross.triggered_locks

    # 3. 周末交易美股永续 NVDAUSDT 自动将杠杆从 10x 压至 <= 3x，且凯利单笔风险 <= 1.5%
    rnvda = guard.evaluate_entry(
        symbol="NVDAUSDT", side="SHORT", entry_price=180.0, stop_price=184.5,
        requested_leverage=10, margin_mode="ISOLATED", equity_usd=10000.0, available_balance_usd=10000.0,
        kill_switch_path=ks_p, now=weekend_t,
    )
    assert rnvda.approved is True
    assert rnvda.effective_leverage <= 3
    assert rnvda.buffer_ratio >= 2.2
    max_stop_loss = abs(184.5 - 180.0) * rnvda.quantity
    assert max_stop_loss <= 165.0  # <= 1.65% of $10,000 equity

    # 4. 双向模拟盘开空 + 获利平仓 + 触及硬止损平仓
    broker = FuturesPaperBroker(tmp_path / "fut_paper.json", initial_capital=10_000.0)
    op = broker.open_position(
        symbol="ETHUSDT", side="SHORT", entry_price=2000.0, stop_price=2060.0,
        take_profit_price=1860.0, requested_leverage=3, now=weekend_t,
    )
    assert op["ok"] is True
    # 下跌至 1900 应产生正向未实现浮盈
    broker.step_market_marks({"ETHUSDT": 1900.0}, now=weekend_t)
    assert broker.state["unrealized_pnl_usd"] > 0.0
    # 触及服务端止损价 2060 自动强平减仓
    evs = broker.step_market_marks({"ETHUSDT": 2065.0}, now=weekend_t)
    assert any(e.get("close_reason") == "SERVER_STOP_MARKET" for e in evs)
    assert broker.state["positions"] == {}

    # 5. CryptoLiveGate 检查独立实盘上限锁
    gate = CryptoLiveGate.check(
        futures_paper_ledger_path=tmp_path / "fut_paper.json",
        kill_switch_path=ks_p,
        requested_capital_usd=250.0,
        live_capital_cap_usd=100.0,
    )
    assert gate["passed"] is False


def test_omni_scanner_polymarket_and_leverage_ruin_audit(tmp_path: Path) -> None:
    """验证 6 维衍生品扫描(含美股永续+Alpha)、Polymarket 二元凯利与 Brier 结算、1x-100x 杠杆审计。"""
    now_t = datetime(2026, 11, 27, 2, 0, tzinfo=timezone.utc)

    # 1. Mock Futures + Options/Alpha
    def mock_fapi(_m: str, url: str, _h: dict, _b: bytes | None, _t: float):
        if "exchangeInfo" in url:
            return {
                "symbols": [
                    {"symbol": "BTCUSDT", "status": "TRADING", "underlyingType": "COIN", "filters": []},
                    {"symbol": "NVDAUSDT", "status": "TRADING", "underlyingType": "EQUITY", "filters": []},
                ]
            }
        if "premiumIndex" in url:
            return [
                {"symbol": "BTCUSDT", "markPrice": "61000", "indexPrice": "60950", "lastFundingRate": "-0.0002", "nextFundingTime": 1795737600000},
                {"symbol": "NVDAUSDT", "markPrice": "185", "indexPrice": "184.9", "lastFundingRate": "0.0001", "nextFundingTime": 1795737600000},
            ]
        if "ticker/24hr" in url:
            return [
                {"symbol": "BTCUSDT", "lastPrice": "61000", "priceChangePercent": "3.2", "quoteVolume": "9000000000"},
                {"symbol": "NVDAUSDT", "lastPrice": "185", "priceChangePercent": "2.4", "quoteVolume": "250000000"},
            ]
        if "openInterestHist" in url:
            return [
                {"sumOpenInterest": "1000", "sumOpenInterestValue": "60000000"},
                {"sumOpenInterest": "1060", "sumOpenInterestValue": "64660000"},
            ]
        if "takerlongshortRatio" in url:
            return [{"buySellRatio": "1.35", "buyVol": "135", "sellVol": "100"}]
        if "klines" in url:
            base_ms = int(now_t.timestamp() * 1000) - 80 * 3600_000
            bars = [
                [base_ms + i * 3600_000, str(58000 + i * 40), str(58200 + i * 40), str(57900 + i * 40), str(58050 + i * 40), "100", base_ms + (i + 1) * 3600_000 - 1]
                for i in range(60)
            ]
            bars.append([int(now_t.timestamp() * 1000), "999999", "999999", "999999", "999999", "1", int(now_t.timestamp() * 1000) + 3600_000])
            return bars
        return {}

    def mock_opt_alpha(_m: str, url: str, _h: dict, _b: bytes | None, _t: float):
        if "eapi/v1/index" in url:
            return {"indexPrice": "60950"}
        if "eapi/v1/mark" in url:
            return [
                {"symbol": "BTC-261225-60000-C", "markIV": "0.52", "delta": "0.51", "gamma": "0.0001"},
                {"symbol": "BTC-261225-55000-P", "markIV": "0.61", "delta": "-0.26", "gamma": "0.0001"},
                {"symbol": "BTC-261225-68000-C", "markIV": "0.49", "delta": "0.24", "gamma": "0.0001"},
            ]
        if "alpha/all/token/list" in url:
            return {
                "data": [{"symbol": "ALPHAX", "name": "Alpha X", "chainName": "BSC", "price": "1.2", "percentChange24h": "25.5", "volume24h": "5000000", "liquidity": "1000000"}]
            }
        return {}

    fcli = BinanceFuturesClient(transport=mock_fapi, clock=lambda: now_t)
    ocli = BinanceOptionsAndAlphaClient(transport=mock_opt_alpha)
    scan_t = scan_crypto_omni_matrix(
        pool_mode="tradfi_perps",
        save_path=tmp_path / "scan_tradfi.json",
        futures_client=fcli,
        options_client=ocli,
        now=now_t,
    )
    assert any(r["symbol"] == "NVDAUSDT" and r["asset_class"] == "TRADFI_PERP" for r in scan_t["rows"])
    # Ensure future bar price 999999 was never leaked into klines
    assert all(r["mark_price"] < 100_000 for r in scan_t["rows"])

    scan_a = scan_crypto_omni_matrix(pool_mode="binance_alpha", save_path=tmp_path / "scan_alpha.json", futures_client=fcli, options_client=ocli, now=now_t)
    assert scan_a["rows"][0]["leverage_allowed"] is False

    # 2. Polymarket + Superforecaster + Brier Ledger
    def mock_poly(_m: str, url: str, _h: dict, _b: bytes | None, _t: float):
        return [{
            "title": "Fed rate cut in Dec?",
            "slug": "fed-cut-dec",
            "category": "Macro",
            "markets": [{
                "id": "pm-101",
                "question": "Will Fed cut rates in December?",
                "outcomes": json.dumps(["Yes", "No"]),
                "outcomePrices": json.dumps(["0.72", "0.28"]),
                "volumeNum": 500000,
                "liquidityNum": 80000,
                "bestBid": 0.71,
                "bestAsk": 0.73,
                "endDate": "2026-12-20T00:00:00Z",
            }],
        }]

    pcli = PolymarketClient(transport=mock_poly)
    pscan = scan_prediction_opportunities(save_path=tmp_path / "pscan.json", client=pcli, now=now_t)
    assert pscan["total_scanned"] == 1
    assert binary_fractional_kelly(calibrated_prob=0.65, market_price=0.50, kelly_fraction=0.25) > 0.0

    pledger = PredictionPaperLedger(tmp_path / "pred_ledger.json", initial_capital=1000.0)
    bet = pledger.place_paper_bet(market_id="pm-101", question="Fed cut?", side="BET_NO", entry_prob=0.28, calibrated_prob_side=0.42, stake_usd=40.0, now=now_t)
    assert bet["ok"] is True
    settled = pledger.settle_market(market_id="pm-101", outcome_yes_won=False, now=now_t)
    assert settled["ok"] is True and settled["pnl_usd"] > 0.0
    assert pledger.state["brier_score"] < pledger.state["market_baseline_brier"]

    # 3. 1x-100x Leverage Ruin Audit
    audit = run_leverage_ruin_audit(symbol="BTCUSDT", save_path=tmp_path / "lev_audit.json", now=now_t)
    by_lev = {t["leverage"]: t for t in audit["tiers"]}
    assert by_lev[3]["allowed_in_prismquant"] is True
    assert by_lev[100]["allowed_in_prismquant"] is False
    assert by_lev[100]["full_margin_roundtrip_fee_pct"] == 10.0
    assert audit["naked_100x_benchmark"]["ruin_probability_pct"] > by_lev[3]["ruin_probability_pct"]


def test_dashboard_http_routes_and_cli_partition_commands(tmp_path: Path) -> None:
    """端到端测试 HTTP 新增三分区 API 路由与开发者 CLI `partition` 指令。"""
    cfg_p = tmp_path / "user_config.json"
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "st.json",
        paper_ledger_path=tmp_path / "p.json",
        live_ledger_path=tmp_path / "l.json",
        logs_dir=tmp_path / "logs",
        runtime_config_path=cfg_p,
    )
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        with urllib.request.urlopen(f"{base}/api/crypto/omni", timeout=5) as resp:
            c_data = json.loads(resp.read().decode("utf-8"))
        assert c_data["ok"] is True and c_data["config"]["futures_margin_mode"] == "ISOLATED"

        with urllib.request.urlopen(f"{base}/api/prediction/overview", timeout=5) as resp:
            p_data = json.loads(resp.read().decode("utf-8"))
        assert p_data["ok"] is True and "ledger" in p_data

        req = urllib.request.Request(
            f"{base}/api/crypto/leverage-audit",
            data=json.dumps({"symbol": "BTCUSDT"}).encode(),
            method="POST",
            headers={"Content-Type": "application/json", "Origin": base, "X-AIQ-Token": srv.csrf_token},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            aud = json.loads(resp.read().decode("utf-8"))
        assert aud["ok"] is True and aud["audit"]["hard_max_leverage"] == 30
        tiers_map = {t["leverage"]: t for t in aud["audit"]["tiers"]}
        assert tiers_map[30]["allowed_in_prismquant"] is True
        assert tiers_map[40]["allowed_in_prismquant"] is False
        assert tiers_map[50]["allowed_in_prismquant"] is False
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=3)

    # CLI `partition` switch check
    out: list[str] = []
    cli = QuantDeveloperConsole(config_path=cfg_p, print_fn=out.append, use_rich=False, initial_lang="en")
    assert cli.execute_line("partition prediction") == 0
    assert load_runtime_config(cfg_p).workspace_partition == "prediction"
