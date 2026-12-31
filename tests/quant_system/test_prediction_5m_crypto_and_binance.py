"""5m/15m 加密超短涨跌预测盘、BSM 数字期权微结构定价、到期自动结算与币安官方预测 API 专项测试。"""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.prediction.binance_prediction_client import BinancePredictionClient
from quant_system.prediction.crypto_short_pricer import (
    auto_settle_expired_crypto_bets,
    compute_bsm_digital_up_probability,
)
from quant_system.prediction.polymarket_client import PolymarketClient
from quant_system.prediction.prediction_ledger import PredictionPaperLedger
from quant_system.prediction.superforecaster import scan_prediction_opportunities
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_bsm_digital_up_probability_monotonicity_and_bounds() -> None:
    """BSM 数字期权定价：现价高于开盘价越多、越临近结算，看涨概率单调上升；始终严格界于 [0.02, 0.98]。"""
    p_flat = compute_bsm_digital_up_probability(
        spot_price=96_000.0,
        window_open_price=96_000.0,
        seconds_remaining=180.0,
        sigma_1m=0.0012,
    )
    p_up = compute_bsm_digital_up_probability(
        spot_price=96_240.0,  # +0.25%
        window_open_price=96_000.0,
        seconds_remaining=90.0,
        sigma_1m=0.0012,
    )
    p_down = compute_bsm_digital_up_probability(
        spot_price=95_760.0,  # -0.25%
        window_open_price=96_000.0,
        seconds_remaining=90.0,
        sigma_1m=0.0012,
    )
    assert 0.45 <= p_flat["prob_up"] <= 0.55
    assert p_up["prob_up"] > 0.85
    assert p_down["prob_up"] < 0.15
    assert 0.02 <= p_up["prob_up"] <= 0.98
    assert 0.02 <= p_down["prob_up"] <= 0.98


def test_fetch_crypto_5m15m_updown_bsm_scan_and_auto_settle(tmp_path: Path) -> None:
    """五分钟市场从扫描、定价、下注到官方结算的完整路径。"""
    # 设定在 5 分钟窗口开盘后 180 秒（剩余 120 秒到期）
    win_ts = 1_796_058_300
    now_dt = datetime.fromtimestamp(win_ts + 180, tz=timezone.utc)
    start_iso = datetime.fromtimestamp(win_ts, tz=timezone.utc).isoformat(timespec="seconds")
    end_iso = datetime.fromtimestamp(win_ts + 300, tz=timezone.utc).isoformat(timespec="seconds")
    target_slug = f"btc-updown-5m-{win_ts}"

    seen_slugs: list[str] = []

    def _poly_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> bytes:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        slug = (qs.get("slug") or [""])[0]
        seen_slugs.append(slug)
        if slug == target_slug:
            return json.dumps([
                {
                    "id": "ev-btc-5m",
                    "slug": target_slug,
                    "title": "Bitcoin Up or Down - 5m",
                    "closed": False,
                    "endDate": end_iso,
                    "markets": [
                        {
                            "id": "mk-btc-5m-001",
                            "conditionId": "cond-001",
                            "question": "Bitcoin Up or Down - 5m",
                            "slug": target_slug,
                            "outcomes": '["Up", "Down"]',
                            # 盘口滞后仍停留在 50/50，而币安现价已涨 +0.30%！
                            "outcomePrices": '["0.50", "0.50"]',
                            "bestBid": 0.495,
                            "bestAsk": 0.505,
                            "liquidityNum": 25000.0,
                            "volumeNum": 18000.0,
                            "eventStartTime": start_iso,
                            "endDate": end_iso,
                            "clobTokenIds": '["tok-up", "tok-dn"]',
                        }
                    ],
                }
            ]).encode("utf-8")
        return b"[]"

    def _kline_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> bytes:
        # 构造 10 根 1m K 线，其中窗口起始分钟开盘 96000，当前最新价 96320 (+0.33%)
        bars = []
        for i in range(-6, 5):
            o_ms = (win_ts + i * 60) * 1000
            px_open = 96_000.0 if i <= 0 else 96_000.0 + i * 80.0
            px_close = 96_000.0 if i < 0 else 96_000.0 + (i + 1) * 80.0
            bars.append([o_ms, str(px_open), str(px_close + 20), str(px_open - 20), str(px_close), "120.0", o_ms + 59_999])
        return json.dumps(bars).encode("utf-8")

    cfg_path = tmp_path / "cfg.json"
    save_runtime_config(UserRuntimeConfig(prediction_horizon="crypto_5m15m", prediction_paper_capital_usd=1000.0), cfg_path)
    pclient = PolymarketClient(transport=_poly_tx)
    ledger_path = tmp_path / "pred_ledger.json"

    res = scan_prediction_opportunities(
        limit=16,
        horizon="crypto_5m15m",
        save_path=tmp_path / "scan.json",
        runtime_config_path=cfg_path,
        client=pclient,
        kline_transport=_kline_tx,
        ledger_path=ledger_path,
        now=now_dt,
    )
    assert target_slug in seen_slugs
    assert len(res["rows"]) == 1
    row = res["rows"][0]
    assert row["is_crypto_short"] is True
    assert row["model_source"] in {"STUDENT_T_JUMP_2.0", "BSM_MICROSTRUCTURE"}
    assert row["calibrated_prob_yes"] > 0.64
    assert row["action"] == "BET_YES"
    assert row["net_edge_pct"] >= 14.0
    assert "5分钟涨跌" in row["question_zh"]

    # 代理行情不能自动结算，收到官方裁决后才能更新盈亏和评分。
    ledger = PredictionPaperLedger(ledger_path=ledger_path, initial_capital=1000.0)
    bet = ledger.place_paper_bet(
        market_id=row["market_id"],
        question=row["question"],
        side=row["action"],
        entry_prob=row["market_prob_yes"],
        calibrated_prob_side=row["calibrated_prob_yes"],
        stake_usd=25.0,
        extra_meta={
            "is_crypto_short": True,
            **{k: row[k] for k in ("event_id", "condition_id", "venue", "outcome_yes", "outcome_no")},
            "event_start_utc": row["event_start_utc"],
            "end_date": row["end_date"],
            "underlying_symbol": row["underlying_symbol"],
        },
        now=now_dt,
    )
    assert bet["ok"] is True

    after_expiry = datetime.fromtimestamp(win_ts + 330, tz=timezone.utc)
    assert auto_settle_expired_crypto_bets(ledger, now=after_expiry, transport=_kline_tx) == []
    assert ledger.state["positions"] and ledger.state["brier_resolved_count"] == 0

    class _Official:
        def fetch_market_resolution(self, market_id, timeout):
            from quant_system.prediction.polymarket_client import _GammaReceipt
            return _GammaReceipt(dict(market_id=market_id, closed=True, resolved=True, outcome_yes_won=True,
                                      received_utc=after_expiry.isoformat(), payout_yes=1.0, event_id="ev-btc-5m",
                                      condition_id="cond-001", outcome_yes="Up", outcome_no="Down"))

    settled = auto_settle_expired_crypto_bets(ledger, now=after_expiry, transport=_kline_tx, client=_Official())
    assert len(settled) == 1
    assert settled[0]["outcome_up_won"] is True
    assert settled[0]["pnl_usd"] > 0.0
    assert ledger.state["resolved_count"] == 1
    assert ledger.state["brier_score"] < ledger.state["market_baseline_brier"]


def test_binance_prediction_client_signed_list_and_graceful_fallback() -> None:
    """币安官方预测客户端：验证 HMAC 签名、市场归一化，以及无凭据时优雅降级提示。"""
    no_key = BinancePredictionClient(api_key="", api_secret="")
    r_empty = no_key.fetch_markets()
    assert r_empty["ok"] is False
    assert r_empty["status"] == "NO_CREDENTIALS"

    captured_urls: list[str] = []

    def _bn_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> bytes:
        captured_urls.append(url)
        assert headers.get("X-MBX-APIKEY") == "bn_k_test"
        return json.dumps({
            "code": 0,
            "data": [
                {
                    "marketId": "90081",
                    "title": "BTC 5-min Up or Down",
                    "slug": "btc-price-5m-up-or-down",
                    "yesPrice": 0.52,
                    "noPrice": 0.48,
                    "volume24h": 88500.0,
                    "liquidity": 41200.0,
                    "endTime": 1_796_058_600_000,
                }
            ],
        }).encode("utf-8")

    cli = BinancePredictionClient(api_key="bn_k_test", api_secret="bn_s_test", transport=_bn_tx)
    res = cli.fetch_markets(query="BTC", limit=20)
    assert res["ok"] is True
    assert any("/sapi/v1/w3w/wallet/prediction/market/search" in u and "signature=" in u for u in captured_urls)
    assert len(res["markets"]) == 1
    mk = res["markets"][0]
    assert mk["venue"] == "binance_prediction"
    assert mk["is_crypto_short"] is True
    assert mk["underlying_symbol"] == "BTCUSDT"
    assert mk["outcome_yes"] == "Up"


def test_polymarket_active_markets_paginates_safely_and_handles_oversize_page() -> None:
    """海量市场扫描必须使用 <=20 条安全分页；单页体积超限时自动半降重试且不触发 HTTP 500。"""
    from quant_system.broker.base import BrokerError

    seen_reqs: list[tuple[int, int]] = []
    now_dt = datetime(2026, 12, 1, 1, 0, tzinfo=timezone.utc)
    end_iso = (now_dt + timedelta(days=5)).isoformat().replace("+00:00", "Z")

    def _make_ev(idx: int) -> dict[str, Any]:
        return {
            "id": f"ev-{idx}",
            "slug": f"macro-event-{idx}",
            "title": f"Macro Event {idx}",
            "closed": False,
            "markets": [
                {
                    "id": f"mk-{idx}",
                    "question": f"Will Event {idx} happen before Dec 10?",
                    "outcomes": '["Yes", "No"]',
                    "outcomePrices": '["0.42", "0.58"]',
                    "liquidityNum": 15000.0,
                    "volumeNum": 25000.0,
                    "endDate": end_iso,
                }
            ],
        }

    def _poly_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> bytes:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        lim = int((qs.get("limit") or ["20"])[0])
        off = int((qs.get("offset") or ["0"])[0])
        seen_reqs.append((lim, off))
        # 模拟第 2 页 limit=20 体积超 12MB，降级到 limit=10 后成功返回
        if off == 20 and lim >= 20:
            raise BrokerError("RESPONSE_TOO_LARGE", "Polymarket 响应体积超过安全上限 (12582912 bytes)")
        count = lim if off < 30 else 5
        return json.dumps([_make_ev(off + i) for i in range(count)]).encode("utf-8")

    cli = PolymarketClient(transport=_poly_tx)
    mkts = cli.fetch_active_markets(limit=40, max_days_to_expiry=None, now=now_dt)
    assert all(lim <= 20 for lim, _ in seen_reqs)
    assert (10, 20) in seen_reqs  # 触发了自动半降页大小重试
    assert len(mkts) >= 25


def test_binance_prediction_client_auto_syncs_server_time_on_1021() -> None:
    """本机时钟与币安服务器存在显著偏移时，应自动同步 /api/v3/time 并带校准时间戳成功过签。"""
    server_ms = 1_764_550_000_000
    local_dt = datetime.fromtimestamp((server_ms + 3_600_000) / 1000.0, tz=timezone.utc)  # 本机快了 1 小时
    signed_timestamps: list[int] = []

    def _bn_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> bytes:
        if "/api/v3/time" in url:
            return json.dumps({"serverTime": server_ms}).encode("utf-8")
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        ts = int((qs.get("timestamp") or ["0"])[0])
        signed_timestamps.append(ts)
        assert abs(ts - server_ms) <= 1000
        return json.dumps({"code": 0, "data": []}).encode("utf-8")

    cli = BinancePredictionClient(api_key="k", api_secret="s", transport=_bn_tx)
    res = cli.fetch_markets(limit=10, now=local_dt)
    assert res["ok"] is True
    assert signed_timestamps and abs(signed_timestamps[0] - server_ms) <= 1000
