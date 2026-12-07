"""PrismCore v2 双顶级域隔离、多交易所统一适配层（Bybit / OKX / Binance）与 Alpha-X 引擎回归测试。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.crypto_derivs.omni_scanner import scan_crypto_omni_matrix
from quant_system.dashboard.server import build_status_payload
from quant_system.data.bars import Bar
from quant_system.prism_core.alpha_x.execution_fsm import (
    MAKER_FEE_RATE,
    ConvexityExecutionFSM,
    build_attribution_report,
)
from quant_system.prism_core.alpha_x.feature_bus import MultiTimeframeFeatures, extract_features_from_bars
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal, route_regime_signal
from quant_system.prism_core.exchanges.bybit_adapter import BybitOmniAdapter
from quant_system.prism_core.exchanges.okx_adapter import OKXOmniAdapter, from_okx_swap_id, to_okx_swap_id
from quant_system.prism_core.exchanges.registry import get_exchange_profile, list_exchange_profiles
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def _make_trend_bars(symbol: str, *, n: int = 80, start: float = 100.0, step: float = 0.6, minutes: int = 15) -> list[Bar]:
    t0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
    bars: list[Bar] = []
    px = start
    for i in range(n):
        o = px
        c = px + step
        hi = max(o, c) + abs(step) * 0.4 + 0.15
        lo = min(o, c) - abs(step) * 0.3 - 0.10
        bars.append(
            Bar(
                symbol=symbol,
                timestamp=t0 + timedelta(minutes=minutes * i),
                open=round(o, 4),
                high=round(hi, 4),
                low=round(lo, 4),
                close=round(c, 4),
                volume=1000.0 + i * 10.0,
            )
        )
        px = c
    return bars


def test_dual_domain_isolation_filters_crypto_from_tradfi_and_clears_us_alerts_in_crypto(tmp_path: Path) -> None:
    """传统金融域严禁混入 USDT 加密标的；加密综合平台域清空美股休市提醒。"""
    cfg_path = tmp_path / "user_config.json"
    status_path = tmp_path / "status.json"
    paper_path = tmp_path / "paper_ledger.json"

    # 模拟遗留串台脏数据：同时包含 NVDA 与 LINKUSDT / BTCUSDT
    status_path.write_text(
        json.dumps(
            {
                "mode": "paper",
                "equity": 10000.0,
                "cash": 10000.0,
                "positions": {
                    "NVDA": {"quantity": 10, "avg_price": 140.0, "market_value": 1450.0},
                    "BTCUSDT": {"quantity": 0.1, "avg_price": 90000.0, "market_value": 9100.0},
                },
                "signals": {
                    "NVDA": {"action": "BUY", "score": 78.5, "reason": "Trend"},
                    "LINKUSDT": {"action": "HOLD", "score": 43.0, "reason": "Crypto"},
                    "BTCUSDT": {"action": "HOLD", "score": 40.0, "reason": "Crypto"},
                },
                "llm": {
                    "lights": {
                        "NVDA": {"light": "GREEN"},
                        "LINKUSDT": {"light": "YELLOW"},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    paper_path.write_text(json.dumps({"initial_capital": 10000.0, "cash": 10000.0, "positions": {}}), encoding="utf-8")

    # 1) 切至传统金融 (Schwab)：必须过滤所有加密 USDT 标的，仅保留 NVDA
    cfg_tradfi = UserRuntimeConfig(venue="schwab")
    assert cfg_tradfi.active_domain == "tradfi"
    save_runtime_config(cfg_tradfi, cfg_path)

    payload_tradfi = build_status_payload(
        status_path=status_path,
        paper_ledger_path=paper_path,
        runtime_config_path=cfg_path,
        secrets_path=tmp_path / "secrets.json",
    )
    assert payload_tradfi["system"]["active_domain"] == "tradfi"
    assert payload_tradfi["system"]["exchange_profile"]["venue_id"] == "schwab"
    st_tradfi = payload_tradfi["status"]
    assert "NVDA" in st_tradfi["signals"]
    assert "LINKUSDT" not in st_tradfi["signals"]
    assert "BTCUSDT" not in st_tradfi["signals"]
    assert "BTCUSDT" not in st_tradfi["positions"]
    assert "LINKUSDT" not in st_tradfi["llm"]["lights"]

    # 2) 切至加密平台 (Bybit)：必须处于 crypto 域且美股休市提醒清空，返回 Bybit 档案
    cfg_crypto = UserRuntimeConfig(venue="bybit")
    assert cfg_crypto.active_domain == "crypto"
    save_runtime_config(cfg_crypto, cfg_path)

    payload_crypto = build_status_payload(
        status_path=status_path,
        paper_ledger_path=paper_path,
        runtime_config_path=cfg_path,
        secrets_path=tmp_path / "secrets.json",
    )
    assert payload_crypto["system"]["active_domain"] == "crypto"
    assert payload_crypto["system"]["exchange_profile"]["venue_id"] == "bybit"
    assert payload_crypto["system"]["exchange_profile"]["display_name"] == "Bybit"
    assert payload_crypto["system"]["exchange_profile"]["supports_alpha_pool"] is False
    assert payload_crypto["system"]["session_info"]["upcoming_alerts"] == []


def test_bybit_omni_adapter_and_scanner_zero_binance_leakage(tmp_path: Path) -> None:
    """切至 Bybit 时扫描器 100% 走 Bybit V5 Linear 协议，且对不支持的子池明确返回 supported=False。"""

    def mock_bybit_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        if "/v5/market/instruments-info" in url:
            return {
                "retCode": 0,
                "result": {
                    "list": [
                        {
                            "symbol": "BTCUSDT",
                            "status": "Trading",
                            "contractType": "LinearPerpetual",
                            "lotSizeFilter": {"minNotionalValue": "5", "qtyStep": "0.001"},
                        },
                        {
                            "symbol": "SOLUSDT",
                            "status": "Trading",
                            "contractType": "LinearPerpetual",
                            "lotSizeFilter": {"minNotionalValue": "5", "qtyStep": "0.1"},
                        },
                    ]
                },
            }
        if "/v5/market/tickers" in url:
            return {
                "retCode": 0,
                "result": {
                    "list": [
                        {
                            "symbol": "BTCUSDT",
                            "markPrice": "92000.0",
                            "indexPrice": "91980.0",
                            "lastPrice": "92010.0",
                            "fundingRate": "0.0001",
                            "price24hPcnt": "0.035",
                            "turnover24h": "2500000000",
                            "openInterest": "45000",
                        },
                        {
                            "symbol": "SOLUSDT",
                            "markPrice": "185.0",
                            "indexPrice": "184.9",
                            "lastPrice": "185.1",
                            "fundingRate": "-0.0002",
                            "price24hPcnt": "0.062",
                            "turnover24h": "980000000",
                            "openInterest": "820000",
                        },
                    ]
                },
            }
        if "/v5/market/open-interest" in url:
            return {
                "retCode": 0,
                "result": {
                    "list": [
                        {"openInterest": "1200", "timestamp": "1764201600000"},
                        {"openInterest": "1100", "timestamp": "1764198000000"},
                    ]
                },
            }
        if "/v5/market/kline" in url:
            # Bybit kline 为倒序，第 0 根最新（将被剔除防未来函数）
            base_ms = 1764100000000
            rows = []
            for i in range(45, -1, -1):
                px = 180.0 + i * 0.2
                rows.append([str(base_ms + i * 900_000), str(px), str(px + 0.5), str(px - 0.3), str(px + 0.15), "5000", "900000"])
            return {"retCode": 0, "result": {"list": rows}}
        if "/v5/market/orderbook" in url:
            return {
                "retCode": 0,
                "result": {
                    "b": [["185.0", "200"], ["184.9", "180"]],
                    "a": [["185.05", "100"], ["185.1", "90"]],
                },
            }
        if "/v5/account/wallet-balance" in url:
            return {
                "retCode": 0,
                "result": {
                    "list": [
                        {
                            "totalEquity": "55.0",
                            "totalWalletBalance": "55.0",
                            "totalAvailableBalance": "55.0",
                            "totalPerpUPL": "0.0",
                            "totalMaintenanceMargin": "0.0",
                        }
                    ]
                },
            }
        if "/v5/position/list" in url:
            return {"retCode": 0, "result": {"list": []}}
        raise AssertionError(f"Unexpected Bybit URL: {url}")

    adapter = BybitOmniAdapter(api_key="test_k", api_secret="test_s", transport=mock_bybit_transport)
    obi = adapter.orderbook_imbalance("SOLUSDT")
    assert obi.imbalance_ratio > 0.25  # 买盘明显厚于卖盘
    acct = adapter.account_summary()
    assert acct["margin_balance_usd"] == 55.0

    # 执行扫描并验证物理落盘在 bybit 路径且不含币安字样
    out_major = scan_crypto_omni_matrix(
        venue="bybit",
        pool_mode="crypto_major",
        limit=4,
        adapter=adapter,
        save_path=tmp_path / "bybit_major.json",
    )
    assert out_major["venue"] == "bybit"
    assert out_major["venue_display_name"] == "Bybit"
    assert out_major["supported"] is True
    assert len(out_major["rows"]) >= 2
    assert {r["symbol"] for r in out_major["rows"]} >= {"BTCUSDT", "SOLUSDT"}

    # Bybit 不支持 binance_alpha 和 tradfi_perps：应干净返回 supported=False
    out_alpha = scan_crypto_omni_matrix(
        venue="bybit",
        pool_mode="binance_alpha",
        adapter=adapter,
        save_path=tmp_path / "bybit_alpha.json",
    )
    assert out_alpha["venue"] == "bybit"
    assert out_alpha["supported"] is False
    assert out_alpha["rows"] == []


def test_okx_omni_adapter_swap_mapping_and_profiles() -> None:
    """OKX V5 SWAP 适配器正确完成 BTCUSDT <-> BTC-USDT-SWAP 映射并暴露能力档案。"""
    assert to_okx_swap_id("BTCUSDT") == "BTC-USDT-SWAP"
    assert from_okx_swap_id("ETH-USDT-SWAP") == "ETHUSDT"

    def mock_okx_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        if "/api/v5/public/instruments" in url:
            return {
                "code": "0",
                "data": [
                    {"instId": "BTC-USDT-SWAP", "state": "live", "settleCcy": "USDT", "ctVal": "0.01", "minSz": "1"},
                    {"instId": "SOL-USDT-SWAP", "state": "live", "settleCcy": "USDT", "ctVal": "1", "minSz": "1"},
                ],
            }
        if "/api/v5/market/ticker" in url:
            return {
                "code": "0",
                "data": [
                    {"instId": "BTC-USDT-SWAP", "last": "91500.0", "open24h": "90000.0", "volCcy24h": "150000000"},
                    {"instId": "SOL-USDT-SWAP", "last": "182.0", "open24h": "175.0", "volCcy24h": "80000000"},
                ],
            }
        if "/api/v5/public/funding-rate" in url:
            return {"code": "0", "data": [{"fundingRate": "0.00015", "fundingTime": "1764201600000"}]}
        if "/api/v5/market/books" in url:
            return {"code": "0", "data": [{"bids": [["182.0", "50", "0", "1"]], "asks": [["182.05", "50", "0", "1"]]}]}
        return {"code": "0", "data": []}

    okx = OKXOmniAdapter(transport=mock_okx_transport)
    info = okx.exchange_info()
    assert "BTCUSDT" in info["symbols"]
    assert "SOLUSDT" in info["symbols"]
    prem = okx.premium_index("SOLUSDT")
    assert prem["SOLUSDT"]["mark_price"] == 182.0
    assert prem["SOLUSDT"]["last_funding_rate"] == 0.00015
    obi = okx.orderbook_imbalance("SOLUSDT")
    assert abs(obi.imbalance_ratio) < 0.01

    profiles = list_exchange_profiles()
    assert set(profiles.keys()) == {
        "schwab",
        "ibkr",
        "binance",
        "bybit",
        "okx",
        "bitget",
        "gateio",
        "kucoin",
        "hyperliquid",
        "alpaca",
        "tradier",
    }
    assert get_exchange_profile("binance").supports_tradfi_perps is True
    assert get_exchange_profile("bybit").supports_tradfi_perps is False
    assert get_exchange_profile("schwab").domain == "tradfi"


def test_alpha_x_feature_bus_and_four_regime_router() -> None:
    """验证 Alpha-X 特征总线与四体制路由器（清算回归 / 挤压突破 / 费率逆向 / 震荡市强制空仓）。"""
    b15 = _make_trend_bars("SOLUSDT", n=60, start=150.0, step=0.4, minutes=15)
    # 最后一根 15m 已收盘 K 线向上强势突破前 20 根通道上沿
    prev_last = b15[-1]
    b15.append(
        Bar(
            symbol="SOLUSDT",
            timestamp=prev_last.timestamp + timedelta(minutes=15),
            open=prev_last.close,
            high=round(prev_last.close + 2.2, 4),
            low=round(prev_last.close - 0.1, 4),
            close=round(prev_last.close + 2.0, 4),
            volume=3500.0,
        )
    )
    b1h = _make_trend_bars("SOLUSDT", n=40, start=140.0, step=0.9, minutes=60)
    b4h = _make_trend_bars("SOLUSDT", n=30, start=130.0, step=1.5, minutes=240)
    feat = extract_features_from_bars(
        symbol="SOLUSDT",
        venue_id="binance",
        bars_15m=b15,
        bars_1h=b1h,
        bars_4h=b4h,
        mark_price=b15[-1].close,
        taker_cvd_ratio=1.18,
        l2_imbalance=0.18,
        l2_spread_bps=3.0,
    )
    assert feat.ker_15m >= 0.5
    assert feat.trend_4h_bias > 0.1
    sig_breakout = route_regime_signal(feat, risk_profile="micro_challenge")
    assert sig_breakout.regime == "SQUEEZE_BREAKOUT"
    assert sig_breakout.action == "LONG"
    assert sig_breakout.expected_rr >= 3.0

    # 清算插针回归 LONG
    feat_liq = MultiTimeframeFeatures(
        symbol="SOLUSDT",
        venue_id="binance",
        mark_price=180.0,
        min_notional_usd=5.0,
        trend_4h_bias=-0.1,
        trend_1h_bias=-0.1,
        ker_15m=0.30,
        atr_15m_pct=1.2,
        atr_1h_pct=2.0,
        squeeze_ratio=1.0,
        breakout_z_15m=-0.2,
        rsi6_15m=16.0,
        wick_lower_atr=1.6,
        wick_upper_atr=0.1,
        funding_rate_pct=0.01,
        annualized_funding_pct=10.0,
        oi_change_pct=-1.2,
        taker_cvd_ratio=1.02,
        l2_imbalance=0.22,
        l2_spread_bps=4.0,
        volume_24h_usd=5e8,
    )
    sig_liq = route_regime_signal(feat_liq, risk_profile="micro_challenge")
    assert sig_liq.regime == "LIQUIDATION_REVERSION"
    assert sig_liq.action == "LONG"

    # 震荡低 KER 强过滤
    feat_chop = MultiTimeframeFeatures(
        symbol="SOLUSDT",
        venue_id="binance",
        mark_price=180.0,
        min_notional_usd=5.0,
        trend_4h_bias=0.02,
        trend_1h_bias=0.01,
        ker_15m=0.08,
        atr_15m_pct=0.9,
        atr_1h_pct=1.5,
        squeeze_ratio=1.1,
        breakout_z_15m=0.05,
        rsi6_15m=50.0,
        wick_lower_atr=0.2,
        wick_upper_atr=0.2,
        funding_rate_pct=0.01,
        annualized_funding_pct=10.0,
        oi_change_pct=0.1,
        taker_cvd_ratio=1.0,
        l2_imbalance=0.0,
        l2_spread_bps=4.0,
        volume_24h_usd=5e8,
    )
    sig_chop = route_regime_signal(feat_chop, risk_profile="micro_challenge")
    assert sig_chop.regime == "CHOP_NO_TRADE"
    assert sig_chop.action == "HOLD"

    # LLM 否决权必须强制空仓
    sig_veto = route_regime_signal(feat, risk_profile="micro_challenge", llm_veto=True)
    assert sig_veto.action == "HOLD"


def test_alpha_x_micro_account_55_usd_convexity_lifecycle(tmp_path: Path) -> None:
    """验证 400 元 (≈55 USDT) 微账户全生命周期：Maker 0.02% 降费 -> 1.2R 提保本 -> 2.2R 分批锁利 -> 追踪平仓与归因。"""
    fsm = ConvexityExecutionFSM(
        "binance",
        state_path=tmp_path / "alpha_x.json",
        attribution_path=tmp_path / "attr.json",
        initial_capital_usd=55.0,
        risk_profile="micro_challenge",
        breakeven_r=1.2,
        trailing_atr_mult=1.8,
        maker_only_entry=True,
    )
    sig = AlphaXSignal(
        symbol="SOLUSDT",
        venue_id="binance",
        regime="SQUEEZE_BREAKOUT",
        action="LONG",
        conviction=82.0,
        expected_rr=3.2,
        entry_price=100.0,
        maker_limit_price=100.0,
        stop_price=98.0,  # R = $2.0 (2%)
        take_profit_price=106.4,  # 3.2R
        stop_dist_pct=2.0,
        recommended_leverage=6,
        rationale="Test breakout",
    )
    res_open = fsm.try_open_from_signal(sig, leverage_override=6, max_risk_pct=4.5, min_notional_usd=5.0)
    assert res_open["ok"] is True
    pos = res_open["position"]
    assert pos["entry_fee_mode"] == "MAKER"
    assert pos["notional_usd"] >= 5.0
    # 验证 Maker 手续费近似 notional * 0.0002
    assert abs(fsm.state["fees_paid_usd"] - pos["notional_usd"] * MAKER_FEE_RATE) < 0.002

    # 1) 上涨至 102.6 (+1.3R) -> 自动触发 1.2R 提保本
    ev1 = fsm.update_positions({"SOLUSDT": 102.6}, {"SOLUSDT": 1.0})
    assert any(e.get("event") == "BREAKEVEN_ARMED" for e in ev1)
    assert fsm.state["positions"]["SOLUSDT"]["breakeven_armed"] is True
    assert fsm.state["positions"]["SOLUSDT"]["server_stop_price"] > 100.0

    # 2) 上涨至 104.6 (+2.3R) -> 自动触发 2.2R 分批 40% 锁利 + 开启追踪止盈
    ev2 = fsm.update_positions({"SOLUSDT": 104.6}, {"SOLUSDT": 1.0})
    assert any(e.get("event") == "PARTIAL_TP_40PCT" for e in ev2)
    assert fsm.state["positions"]["SOLUSDT"]["partial_tp_taken"] is True
    assert fsm.state["realized_pnl_usd"] > 0.0

    # 3) 冲高至 106.5 触发最终大目标止盈，验证完整闭环归因
    ev3 = fsm.update_positions({"SOLUSDT": 106.5}, {"SOLUSDT": 1.0})
    assert len(ev3) == 1
    assert "SOLUSDT" not in fsm.state["positions"]
    assert fsm.state["equity_usd"] > 55.0

    rep = build_attribution_report(fsm.state)
    assert rep["closed_trades_count"] == 1
    assert rep["win_rate_pct"] == 100.0
    assert rep["avg_mfe_r"] >= 2.2
    assert rep["total_return_pct"] > 0.0


def test_dashboard_html_prism_core_v2_institutional_guards() -> None:
    """确认前端已清除 100x 冗余按钮与口语化表达，并完整挂载双域隔离与加密风控设置页。"""
    from quant_system.dashboard import read_dashboard_bundle_text

    html = read_dashboard_bundle_text()
    assert "alertBlocked100x" not in html
    assert "100x 禁" not in html
    assert "七道逐仓保命锁" not in html
    assert "破产黑洞" not in html
    assert 'id="tradfiDomainPill"' in html
    assert 'id="pane-crypto-ops"' in html
    assert "function applyDomainAndSubTabDom" in html
    assert "function switchCryptoSubTab" in html
    assert "function saveCryptoOpsSettings" in html
    assert "'crypto-ops'" in html
    # 确认 I18N.en 段落里没有意外引入 CJK 汉字
    en_match = re.search(r"\n  en:\s*\{(.*?)\n  \},\n\};", html, re.S)
    assert en_match is not None
    assert not re.search(r"[\u4e00-\u9fff]", en_match.group(1))


def test_paper_runner_hot_reload_on_venue_change_never_in_live() -> None:
    """模拟盘在未锁参状态下检测网页切渠道应触发热切换；实盘永久禁止热切换。"""
    from quant_system.engine.runner import should_hot_reload_paper

    # 网页从 binance 切回 schwab -> 触发热切换
    assert (
        should_hot_reload_paper(
            mode="paper",
            fake_data=False,
            once=False,
            pinned_venue=None,
            pinned_strategy=None,
            custom_settings=None,
            current_venue="binance",
            current_strategy="alpha_stock_swing",
            latest_venue="schwab",
            latest_strategy="alpha_stock_swing",
        )
        is True
    )
    # 同渠道同策略 -> 不热切换
    assert (
        should_hot_reload_paper(
            mode="paper",
            fake_data=False,
            once=False,
            pinned_venue=None,
            pinned_strategy=None,
            custom_settings=None,
            current_venue="schwab",
            current_strategy="alpha_stock_swing",
            latest_venue="schwab",
            latest_strategy="alpha_stock_swing",
        )
        is False
    )
    # 命令行显式 --venue 锁参 -> 尊重锁参不热切换
    assert (
        should_hot_reload_paper(
            mode="paper",
            fake_data=False,
            once=False,
            pinned_venue="binance",
            pinned_strategy=None,
            custom_settings=None,
            current_venue="binance",
            current_strategy="alpha_stock_swing",
            latest_venue="schwab",
            latest_strategy="alpha_stock_swing",
        )
        is False
    )
    # 实盘模式 -> 永远禁止热切换
    assert (
        should_hot_reload_paper(
            mode="live",
            fake_data=False,
            once=False,
            pinned_venue=None,
            pinned_strategy=None,
            custom_settings=None,
            current_venue="binance",
            current_strategy="alpha_stock_swing",
            latest_venue="schwab",
            latest_strategy="alpha_stock_swing",
        )
        is False
    )


def test_binance_spot_auto_failover_to_backup_host_on_timeout() -> None:
    """主节点 api.binance.com 网络超时时，BinanceSpotClient 自动无缝切换至官方备用节点并记住健康节点。"""
    from quant_system.broker.base import BrokerError
    from quant_system.venues.binance_client import BinanceSpotClient

    visited: list[str] = []

    def flaky_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        visited.append(url)
        if url.startswith("https://api.binance.com"):
            raise BrokerError("network", "Binance Spot 网络连接失败：timed out")
        return {"symbol": "BTCUSDT", "bidPrice": "60000.0", "askPrice": "60001.0"}

    client = BinanceSpotClient(transport=flaky_transport)
    quotes = client.quotes(["BTCUSDT"])
    assert "BTCUSDT" in quotes
    assert quotes["BTCUSDT"].bid == 60000.0
    assert client.base_url == "https://api3.binance.com"
    assert len(visited) == 2


def test_bybit_spot_and_linear_auto_failover_and_no_post_replay() -> None:
    """Bybit 现货与 V5 Linear 合约主节点超时自动切至 api.bytick.com，且 POST 下单绝不重放。"""
    from quant_system.broker.base import BrokerError
    from quant_system.venues.bybit_client import BybitSpotClient

    spot_urls: list[str] = []

    def flaky_spot(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        spot_urls.append((method, url))
        if method == "POST":
            raise BrokerError("network", "Bybit Spot 请求超时或网络中断：TimeoutError")
        if url.startswith("https://api.bybit.com"):
            raise BrokerError("network", "Bybit Spot 网络连接失败：timed out")
        return {
            "retCode": 0,
            "retMsg": "OK",
            "result": {
                "list": [
                    {
                        "symbol": "BTCUSDT",
                        "bid1Price": "61000.0",
                        "ask1Price": "61001.0",
                        "lastPrice": "61000.5",
                    }
                ]
            },
        }

    spot = BybitSpotClient(api_key="k", api_secret="s", transport=flaky_spot)
    q = spot.quotes(["BTCUSDT"])
    assert q["BTCUSDT"].bid == 61000.0
    assert spot.base_url == "https://api.bytick.com"
    assert len(spot_urls) == 2

    # POST 下单超时只尝试 1 次，绝不切换节点重放
    post_calls_before = len(spot_urls)
    with pytest.raises(BrokerError):
        spot.place_limit("BTCUSDT", "BUY", 0.01, 60000.0)
    assert len(spot_urls) - post_calls_before == 1

    # Bybit V5 Linear 衍生品适配器同样具备多节点容灾
    linear_urls: list[str] = []

    def flaky_linear(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        linear_urls.append(url)
        if url.startswith("https://api.bybit.com"):
            raise BrokerError("network", "Bybit V5 Linear 网络连接失败：timed out")
        return {
            "retCode": 0,
            "retMsg": "OK",
            "result": {"b": [["180.0", "20"]], "a": [["180.1", "10"]]},
        }

    adapter = BybitOmniAdapter(transport=flaky_linear)
    obi = adapter.orderbook_imbalance("SOLUSDT")
    assert obi.imbalance_ratio > 0.2
    assert adapter.base_url == "https://api.bytick.com"
    assert len(linear_urls) == 2


def test_okx_spot_and_swap_auto_failover_and_no_post_replay() -> None:
    """OKX 现货与 V5 SWAP 永续主节点超时自动切至 app.okx.com，且 POST 下单绝不重放。"""
    from quant_system.broker.base import BrokerError
    from quant_system.venues.okx_client import OKXSpotClient

    spot_urls: list[tuple[str, str]] = []

    def flaky_okx_spot(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        spot_urls.append((method, url))
        if method == "POST":
            raise BrokerError("network", "OKX Spot 请求超时或网络中断：TimeoutError")
        if url.startswith("https://www.okx.com"):
            raise BrokerError("network", "OKX Spot 网络连接失败：timed out")
        return {
            "code": "0",
            "msg": "",
            "data": [{"instId": "BTC-USDT", "bidPx": "62000.0", "askPx": "62002.0", "last": "62001.0"}],
        }

    spot = OKXSpotClient(api_key="k", api_secret="s", passphrase="p", transport=flaky_okx_spot)
    q = spot.quotes(["BTCUSDT"])
    assert q["BTCUSDT"].bid == 62000.0
    assert spot.base_url == "https://app.okx.com"
    assert len(spot_urls) == 2

    # POST 下单超时只尝试 1 次，绝不重放
    before = len(spot_urls)
    with pytest.raises(BrokerError):
        spot.place_limit("BTCUSDT", "BUY", 0.01, 61000.0)
    assert len(spot_urls) - before == 1

    # OKX V5 SWAP 适配器同样自动容灾
    swap_urls: list[str] = []

    def flaky_okx_swap(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        swap_urls.append(url)
        if url.startswith("https://www.okx.com"):
            raise BrokerError("network", "OKX V5 SWAP 网络连接失败：timed out")
        return {"code": "0", "data": [{"bids": [["182.0", "30", "0", "1"]], "asks": [["182.1", "10", "0", "1"]]}]}

    swap = OKXOmniAdapter(transport=flaky_okx_swap)
    obi = swap.orderbook_imbalance("SOLUSDT")
    assert obi.imbalance_ratio > 0.4
    assert swap.base_url == "https://app.okx.com"
    assert len(swap_urls) == 2


def test_make_json_transport_idempotent_retry_and_localhost_bypass(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证底层传输层：POST 绝不自动重试、GET 允许重试、localhost/127.0.0.1（如 IBKR）强制绕过外部代理直连。"""
    import urllib.error
    from quant_system.broker.base import BrokerError
    from quant_system.venues import base as vbase

    # 1. localhost / 127.0.0.1 必须强制绕过外部代理
    monkeypatch.setattr(vbase.urllib.request, "getproxies", lambda: {"http": "http://127.0.0.1:7892", "https": "http://127.0.0.1:7892"})
    assert vbase._resolve_live_proxies("https://localhost:5000/v1/api/iserver/auth/status") == {}
    assert vbase._resolve_live_proxies("http://127.0.0.1:8770/api/status") == {}
    assert vbase._resolve_live_proxies("https://api.bybit.com/v5/market/time").get("https") == "http://127.0.0.1:7892"

    # 2. POST 超时不重试（1 次），GET 超时自动重试（3 次）
    import threading

    main_thread = threading.main_thread().name
    calls: list[tuple[str, str]] = []

    def fake_open_live(req, *, timeout=15.0, ssl_context=None, proxies=None):
        # 只统计本测试线程：更早用例可能遗留后台线程，它们也会复用被 monkeypatch 的模块级 open_url_live，
        # 若不按线程过滤会导致重试次数断言随机器负载偶发失败（测试隔离问题，非传输层缺陷）。
        calls.append((req.get_method(), threading.current_thread().name))
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(vbase, "open_url_live", fake_open_live)
    transport = vbase.make_json_transport(venue_label="TestVenue", retries=2)

    with pytest.raises(BrokerError):
        transport("POST", "https://api.bybit.com/v5/order/create", {}, b"{}", 1.0)
    assert [m for m, th in calls if th == main_thread] == ["POST"]

    calls.clear()
    with pytest.raises(BrokerError):
        transport("GET", "https://api.bybit.com/v5/market/time", {}, None, 1.0)
    assert [m for m, th in calls if th == main_thread] == ["GET", "GET", "GET"]


def test_ws_stream_rotates_backup_endpoints_and_schwab_proxy_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 Bybit/OKX WebSocket 备用域名轮换与 Schwab OAuth 代理变更自动重建客户端。"""
    from quant_system.prism_core.realtime.ws_stream import CryptoRealtimeFeed
    from quant_system.broker import schwab_oauth

    f_bybit = CryptoRealtimeFeed("bybit", ["BTCUSDT"])
    u0, _ = f_bybit._endpoint_and_sub()
    f_bybit._endpoint_idx += 1
    u1, _ = f_bybit._endpoint_and_sub()
    assert u0 == "wss://stream.bybit.com/v5/public/linear"
    assert u1 == "wss://stream.bytick.com/v5/public/linear"

    f_okx = CryptoRealtimeFeed("okx", ["BTCUSDT"])
    o0, _ = f_okx._endpoint_and_sub()
    f_okx._endpoint_idx += 1
    o1, _ = f_okx._endpoint_and_sub()
    assert o0 == "wss://ws.okx.com:8443/ws/v5/public"
    assert o1 == "wss://wsmy.okx.com:8443/ws/v5/public"

    # Schwab proxy-watch：代理指纹变动后强制重建客户端并关闭旧 session
    closed_sessions: list[int] = []
    created_count = 0

    class FakeSession:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.token = {"access_token": "tok"}

        def close(self) -> None:
            closed_sessions.append(self.idx)

    class FakeClient:
        def __init__(self, idx: int) -> None:
            self.session = FakeSession(idx)

    def fake_factory(*args, **kwargs):
        nonlocal created_count
        created_count += 1
        return FakeClient(created_count)

    proxy_state = {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}
    import os

    _saved_proxy_env = {k: os.environ.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")}
    monkeypatch.setattr(schwab_oauth, "_current_proxy_map", lambda: dict(proxy_state))
    monkeypatch.setattr(schwab_oauth, "_store_mtime_ns", lambda: 12345)
    monkeypatch.setattr(schwab_oauth, "_read_store", lambda: {"client_id": "cid", "client_secret": "csec"})
    monkeypatch.setattr(schwab_oauth, "_read_token", lambda: {"token": {"access_token": "tok"}})
    import schwab.auth as schwab_auth_mod
    monkeypatch.setattr(schwab_auth_mod, "client_from_access_functions", fake_factory)

    schwab_oauth.reset_client()
    try:
        c1 = schwab_oauth.client()
        c2 = schwab_oauth.client()
        assert c1 is c2
        assert created_count == 1
        # 切换系统代理端口 -> 自动重建客户端并关闭旧 session
        proxy_state["http"] = "http://127.0.0.1:7892"
        proxy_state["https"] = "http://127.0.0.1:7892"
        c3 = schwab_oauth.client()
        assert c3 is not c1
        assert created_count == 2
        assert closed_sessions == [1]
    finally:
        schwab_oauth.reset_client()
        for _k, _v in _saved_proxy_env.items():
            if _v is None:
                os.environ.pop(_k, None)
            else:
                os.environ[_k] = _v


def test_all_crypto_clients_auto_recover_from_clock_drift_errors() -> None:
    """模拟本机时钟比交易所快 2.5 秒：验证 Binance(-1021)、Bybit(10002)、OKX(50102) 自动对时重签自愈。"""
    import urllib.parse
    from quant_system.broker.base import BrokerError
    from quant_system.venues.binance_client import BinanceSpotClient
    from quant_system.venues.bybit_client import BybitSpotClient
    from quant_system.venues.okx_client import OKXSpotClient

    server_dt = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    local_ahead_dt = server_dt + timedelta(milliseconds=2500)
    server_ms = int(server_dt.timestamp() * 1000)

    # 1. Binance Spot: 首次发请求报 HTTP 400 -1021 -> 自动调 /api/v3/time 校准 -2500ms -> 重签成功
    def bn_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        if "/api/v3/time" in url:
            return {"serverTime": server_ms}
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        req_ts = int(qs["timestamp"][0])
        if req_ts - server_ms > 1000:
            raise BrokerError("rejected", 'Binance Spot HTTP 400 ({"code":-1021,"msg":"Timestamp for this request was 1000ms ahead of the server\'s time."})')
        return {"balances": [{"asset": "USDT", "free": "55.0", "locked": "0"}]}

    bn = BinanceSpotClient(api_key="k", api_secret="s", transport=bn_transport, clock=lambda: local_ahead_dt)
    _, cash_bn, _ = bn.account_snapshot()
    assert cash_bn == 55.0
    assert bn._time_offset_ms == -2500

    # 2. Bybit Spot: 首次报 retCode 10002 -> 自动调 /v5/market/time 校准 -2500ms -> 重签成功
    def bb_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        if "/v5/market/time" in url:
            return {"retCode": 0, "retMsg": "OK", "time": server_ms, "result": {"timeNano": str(server_ms * 1_000_000)}}
        req_ts = int(headers["X-BAPI-TIMESTAMP"])
        if req_ts - server_ms > 1000:
            return {"retCode": 10002, "retMsg": "invalid request, please check your server timestamp or recv_window"}
        return {"retCode": 0, "retMsg": "OK", "result": {"list": [{"coin": [{"coin": "USDT", "walletBalance": "88.0", "usdValue": "88.0"}]}]}}

    bb = BybitSpotClient(api_key="k", api_secret="s", transport=bb_transport, clock=lambda: local_ahead_dt)
    _, cash_bb, _ = bb.account_snapshot()
    assert cash_bb == 88.0
    assert bb._time_offset_ms == -2500

    # 3. OKX Spot: 首次报 code 50102 -> 自动调 /api/v5/public/time 校准 -2500ms -> 重签成功
    def okx_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        if "/api/v5/public/time" in url:
            return {"code": "0", "data": [{"ts": str(server_ms)}]}
        ts_str = headers["OK-ACCESS-TIMESTAMP"]
        if ts_str.startswith("2026-11-28T12:00:02"):
            return {"code": "50102", "msg": "Timestamp request expired"}
        return {"code": "0", "data": [{"totalEq": "120.0", "details": [{"ccy": "USDT", "availBal": "120.0", "cashBal": "120.0"}]}]}

    okx = OKXSpotClient(api_key="k", api_secret="s", passphrase="p", transport=okx_transport, clock=lambda: local_ahead_dt)
    _, cash_okx, _ = okx.account_snapshot()
    assert cash_okx == 120.0
    assert okx._time_offset_ms == -2500


def test_httpx_keepalive_pool_reuse_proxy_switch_and_time_offset_cache() -> None:
    """验证进程级 httpx 长连接池跨实例复用、代理切换自动销毁旧池，以及时钟偏移共享缓存生效。"""
    from quant_system.venues import base as vbase

    vbase.close_all_http_pools()
    try:
        p1 = vbase._get_httpx_pool("http://127.0.0.1:7890", None)
        p2 = vbase._get_httpx_pool("http://127.0.0.1:7890", None)
        assert p1 is not None and p1 is p2
        # 直连池与代理池互相独立
        direct = vbase._get_httpx_pool("", None)
        assert direct is not None and direct is not p1
        # 切换代理端口 -> 新建池并自动关闭旧代理池，但保留直连池
        p3 = vbase._get_httpx_pool("http://127.0.0.1:7892", None)
        assert p3 is not None and p3 is not p1
        assert p1.is_closed is True
        assert direct.is_closed is False
    finally:
        vbase.close_all_http_pools()

    vbase.clear_cached_time_offset_ms()
    assert vbase.get_cached_time_offset_ms("binance_spot") is None
    vbase.set_cached_time_offset_ms("binance_spot", -2070)
    assert vbase.get_cached_time_offset_ms("binance_spot") == -2070
    vbase.clear_cached_time_offset_ms("binance_spot")
    assert vbase.get_cached_time_offset_ms("binance_spot") is None


def test_schwab_token_bucket_burst_account_hash_cache_and_ibkr_conid_cache() -> None:
    """验证嘉信令牌桶短突发无 500ms 硬睡、账户哈希进程级缓存，以及 IBKR conid 跨实例共享缓存。"""
    import time
    from quant_system.broker import schwab_oauth
    from quant_system.broker.schwab_client import RateLimiter
    from quant_system.venues import ibkr_client

    # 1. Schwab RateLimiter：2 req/s (burst=4) 连发 3 次应当 0ms 硬睡（< 80ms）
    limiter = RateLimiter(max_per_second=2.0)
    t0 = time.perf_counter()
    limiter.acquire()
    limiter.acquire()
    limiter.acquire()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 80.0

    # 2. Schwab 进程级 account_hash 缓存 + reset_client 自动清空
    schwab_oauth.reset_client()
    assert schwab_oauth.get_cached_account_hash() is None
    schwab_oauth.set_cached_account_hash("HASH_ABC_123")
    assert schwab_oauth.get_cached_account_hash() == "HASH_ABC_123"
    schwab_oauth.reset_client()
    assert schwab_oauth.get_cached_account_hash() is None

    # 3. IBKR 进程级 conid 缓存跨实例共享（第 2 个实例查询同标的 0 次网络往返）
    ibkr_client.clear_ibkr_process_caches()
    calls: list[str] = []

    def mock_ibkr(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        calls.append(url)
        if "/trsrv/stocks" in url:
            return {"NVDA": [{"contracts": [{"conid": 4815747, "isUS": True}]}]}
        return {}

    c1 = ibkr_client.IBKRClient(gateway_url="https://127.0.0.1:5000/v1/api", transport=mock_ibkr)
    c1._use_shared_cache = True
    assert c1.resolve_conid("NVDA") == 4815747
    assert len(calls) == 1

    c2 = ibkr_client.IBKRClient(gateway_url="https://127.0.0.1:5000/v1/api", transport=mock_ibkr)
    c2._use_shared_cache = True
    with ibkr_client._IBKR_CACHE_LOCK:
        c2._conid_cache.update(ibkr_client._SHARED_CONID_CACHE.get(c2.gateway_url, {}))
    assert c2.resolve_conid("NVDA") == 4815747
    assert len(calls) == 1
    ibkr_client.clear_ibkr_process_caches()


def test_schwab_edge_transport_keepalive_and_failover(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证嘉信专用 Transport 具备 90s Keep-Alive、SNI 边缘直连与异常无缝回退能力。"""
    import httpx
    from quant_system.broker import schwab_oauth

    tr = schwab_oauth._build_schwab_low_latency_transport("http://127.0.0.1:7892", allow_edge_direct=True)
    try:
        assert tr.keepalive_expiry == 90.0
        assert tr._edge_transport._pool._keepalive_expiry == 90.0
        assert tr._fallback_transport._pool._keepalive_expiry == 90.0

        # 模拟发现最快官方边缘 IP，验证发往 api.schwabapi.com 的请求走边缘 IP + 严格 SNI
        seen_edge: list[tuple[str, str, str]] = []
        seen_fallback: list[str] = []

        def fake_edge(req: httpx.Request) -> httpx.Response:
            seen_edge.append((req.url.host, req.headers.get("host", ""), str((req.extensions or {}).get("sni_hostname", ""))))
            if len(seen_edge) == 2:
                raise httpx.ConnectError("edge ip unreachable")
            return httpx.Response(200, json={"ok": True})

        def fake_fb(req: httpx.Request) -> httpx.Response:
            seen_fallback.append(req.url.host)
            return httpx.Response(200, json={"fallback": True})

        monkeypatch.setattr(tr._edge_transport, "handle_request", fake_edge)
        monkeypatch.setattr(tr._fallback_transport, "handle_request", fake_fb)
        monkeypatch.setattr(schwab_oauth, "_FASTEST_EDGE_IP", "23.61.202.75")

        r1 = tr.handle_request(httpx.Request("GET", "https://api.schwabapi.com/marketdata/v1/quotes?symbols=SPY"))
        assert r1.status_code == 200
        assert seen_edge[0] == ("23.61.202.75", "api.schwabapi.com", "api.schwabapi.com")

        # 第 2 次边缘 IP 断连 -> 自动清空坏边缘 IP 并无缝回退默认域名链路
        r2 = tr.handle_request(httpx.Request("GET", "https://api.schwabapi.com/marketdata/v1/quotes?symbols=SPY"))
        assert r2.status_code == 200
        assert seen_fallback == ["api.schwabapi.com"]
        assert schwab_oauth._FASTEST_EDGE_IP is None
    finally:
        tr.close()






def test_three_exchanges_protected_post_only_step_quantize_and_funding_settlement(tmp_path: Path) -> None:
    """验证三所 stepSize/tickSize 规整、Post-Only (GTX/PostOnly/post_only) 保护单、8h 资金费结算与热切换。"""
    import json as _json
    from datetime import datetime, timedelta, timezone
    from quant_system.crypto_derivs.binance_omni_client import BinanceFuturesClient
    from quant_system.engine.runner import should_hot_reload_paper
    from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM
    from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal
    from quant_system.prism_core.exchanges.base import format_step_value

    assert format_step_value(0.1299, 0.01, rounding="down") == "0.12"
    assert format_step_value(71.9284, 0.01, rounding="down") == "71.92"
    assert format_step_value(71.9214, 0.01, rounding="up") == "71.93"

    # 1) Binance Post-Only GTX 遇 -5022 自动退让 2 ticks 重挂 + 挂载 STOP_MARKET
    bn_calls: list[tuple[str, str]] = []
    gtx_attempts = 0

    def bn_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        nonlocal gtx_attempts
        bn_calls.append((method, url))
        if "/fapi/v1/exchangeInfo" in url:
            return {
                "symbols": [{
                    "symbol": "SOLUSDT",
                    "status": "TRADING",
                    "underlyingType": "COIN",
                    "filters": [
                        {"filterType": "PRICE_FILTER", "tickSize": "0.01"},
                        {"filterType": "LOT_SIZE", "stepSize": "0.1"},
                        {"filterType": "MIN_NOTIONAL", "notional": "5"},
                    ],
                }]
            }
        if "/fapi/v1/marginType" in url or "/fapi/v1/leverage" in url:
            return {"code": 200, "msg": "OK"}
        if "/fapi/v1/order" in url and "type=LIMIT" in url:
            gtx_attempts += 1
            assert "timeInForce=GTX" in url
            if gtx_attempts == 1:
                return {"code": -5022, "msg": "Due to the order could not be executed as maker"}
            assert "quantity=1.2" in url
            assert "price=100.01" in url
            return {"orderId": 1001, "status": "NEW"}
        if "/fapi/v1/order" in url and "type=STOP_MARKET" in url:
            return {"orderId": 1002, "status": "NEW"}
        return {}

    bn = BinanceFuturesClient(api_key="k", api_secret="s", transport=bn_transport)
    bn.exchange_info()
    bn_ack = bn.place_protected_entry(
        symbol="SOLUSDT",
        side="LONG",
        quantity=1.29,
        leverage=5,
        limit_price=100.034,
        stop_price=98.0,
        order_type="LIMIT",
        post_only=True,
    )
    assert gtx_attempts == 2
    assert bn_ack["entry_order"]["orderId"] == 1001

    # 2) Bybit V5 Linear PostOnly + 原子附带 MarkPrice stopLoss
    by_bodies: list[dict[str, Any]] = []

    def by_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        if body:
            by_bodies.append(_json.loads(body.decode("utf-8")))
        if "instruments-info" in url:
            return {
                "retCode": 0,
                "result": {
                    "list": [{
                        "symbol": "SOLUSDT",
                        "status": "Trading",
                        "lotSizeFilter": {"qtyStep": "0.1", "minNotionalValue": "5"},
                        "priceFilter": {"tickSize": "0.01"},
                    }]
                },
            }
        return {"retCode": 0, "retMsg": "OK", "result": {"orderId": "by-1"}}

    by = BybitOmniAdapter(api_key="k", api_secret="s", transport=by_transport)
    by.exchange_info()
    by_ack = by.place_maker_protected_entry(
        symbol="SOLUSDT",
        side="SHORT",
        quantity=2.38,
        leverage=6,
        limit_price=150.002,
        stop_price=153.5,
    )
    assert by_ack["side"] == "SELL"
    ord_req = by_bodies[-1]
    assert ord_req["timeInForce"] == "PostOnly"
    assert ord_req["qty"] == "2.3"
    assert ord_req["price"] == "150.01"
    assert ord_req["stopLoss"] == "153.5"
    assert ord_req["slTriggerBy"] == "MarkPrice"

    # 3) OKX V5 SWAP ctVal 张数换算 + post_only + attachAlgoOrds 止损
    ok_bodies: list[dict[str, Any]] = []

    def ok_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> Any:
        if body:
            ok_bodies.append(_json.loads(body.decode("utf-8")))
        if "/api/v5/public/instruments" in url:
            return {
                "code": "0",
                "data": [{
                    "instId": "BTC-USDT-SWAP",
                    "state": "live",
                    "tickSz": "0.1",
                    "lotSz": "1",
                    "ctVal": "0.01",
                    "minSz": "1",
                }],
            }
        return {"code": "0", "msg": "", "data": [{"ordId": "ok-1", "sCode": "0", "sMsg": ""}]}

    ok = OKXOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=ok_transport)
    ok.exchange_info()
    ok_ack = ok.place_maker_protected_entry(
        symbol="BTCUSDT",
        side="LONG",
        quantity=0.038,  # 0.038 BTC / 0.01 ctVal = 3.8 张 -> floor 为 3 张
        leverage=5,
        limit_price=60000.18,
        stop_price=58800.0,
    )
    assert ok_ack["contracts"] == "3"
    ok_ord = ok_bodies[-1]
    assert ok_ord["ordType"] == "post_only"
    assert ok_ord["sz"] == "3"
    assert ok_ord["attachAlgoOrds"][0]["slTriggerPx"] == "58800"
    assert ok_ord["attachAlgoOrds"][0]["slOrdPx"] == "-1"

    # 4) Alpha-X 8h 永续资金费率幂等结算（多头在负费率下净赚资金费）
    t0 = datetime(2026, 11, 28, 7, 50, tzinfo=timezone.utc)
    fsm = ConvexityExecutionFSM("binance", state_path=tmp_path / "ax.json", attribution_path=tmp_path / "att.json", initial_capital_usd=55.0)
    sig = AlphaXSignal(
        symbol="SOLUSDT",
        venue_id="binance",
        regime="FUNDING_REVERSAL",
        action="LONG",
        conviction=85.0,
        expected_rr=2.8,
        entry_price=100.0,
        maker_limit_price=100.0,
        stop_price=97.0,
        take_profit_price=108.4,
        stop_dist_pct=3.0,
        recommended_leverage=5,
        rationale="test negative funding",
    )
    opened = fsm.try_open_from_signal(sig, now=t0)
    assert opened["ok"] is True
    # 跨越 08:00 UTC 结算边界，资金费率 -0.10% -> 多头获得正资金费收入
    evs = fsm.update_positions({"SOLUSDT": 100.2}, {"SOLUSDT": 1.2}, funding_rates_pct={"SOLUSDT": -0.10}, now=t0 + timedelta(minutes=20))
    assert any(e.get("event") == "FUNDING_SETTLED" and e.get("funding_usd", 0) > 0 for e in evs)
    assert fsm.state["funding_net_usd"] > 0
    # 同一 8h 窗口内再次刷新不重复结算
    evs_dup = fsm.update_positions({"SOLUSDT": 100.3}, {"SOLUSDT": 1.2}, funding_rates_pct={"SOLUSDT": -0.10}, now=t0 + timedelta(minutes=30))
    assert not any(e.get("event") == "FUNDING_SETTLED" for e in evs_dup)

    # 5) spot <-> usdm_futures 轨道切换触发模拟盘热重载
    assert should_hot_reload_paper(
        mode="paper",
        fake_data=False,
        once=False,
        pinned_venue=None,
        pinned_strategy=None,
        custom_settings=None,
        current_venue="binance",
        current_strategy="alpha_stock_swing",
        latest_venue="binance",
        latest_strategy="alpha_stock_swing",
        current_crypto_exec_mode="spot",
        latest_crypto_exec_mode="usdm_futures",
    ) is True




