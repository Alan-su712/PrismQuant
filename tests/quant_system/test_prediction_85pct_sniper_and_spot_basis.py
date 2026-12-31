"""预测市场 85%+ 黄金狙击引擎：防永续/现货基差错配、3-Judge Jury、动态 Taker 费率与账本重置测试。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from quant_system.dashboard.server import create_server
from quant_system.prediction.crypto_short_pricer import (
    DEFAULT_BINANCE_SPOT_KLINES,
    fetch_binance_1m_klines,
    fetch_crypto_short_context_batch,
)
from quant_system.prediction.prediction_ledger import PredictionPaperLedger
from quant_system.prediction.superforecaster import (
    evaluate_three_judge_jury,
    polymarket_dynamic_taker_fee_prob,
)
from quant_system.prism_core.realtime import ws_stream


def test_spot_klines_preferred_and_futures_ws_basis_cannot_corrupt_spot_price() -> None:
    """K 线必须优先 Binance Spot，且永续 WS 贴水绝不可覆盖同源现货价导致把真涨盘误判为假跌盘。"""
    seen_urls: list[str] = []

    def _tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> bytes:
        seen_urls.append(url)
        # 构造现货实际收涨 +0.10% (60000 -> 60060)
        return json.dumps([
            [1_700_000_000_000, "60000.0", "60080.0", "59990.0", "60060.0", "15.0", 1_700_000_059_999],
        ]).encode("utf-8")

    bars = fetch_binance_1m_klines("BTCUSDT", limit=5, transport=_tx)
    assert bars and bars[-1]["close"] == 60060.0
    assert seen_urls[0].startswith(DEFAULT_BINANCE_SPOT_KLINES)

    # 注入一个存在 -90 美元贴水的永续 WS 快照，核验 spot_price 仍严格锚定同源现货 60060.0
    class _FakeFeed:
        def all_snapshots(self) -> dict:
            import time

            return {
                "BTCUSDT": {
                    "mark_price": 59970.0,
                    "last_price": 59970.0,
                    "cvd_15s_ratio": 1.35,
                    "bid_qty": 80.0,
                    "ask_qty": 20.0,
                    "last_update_ms": int(time.time() * 1000),
                }
            }

    with ws_stream._FEED_LOCK:
        old = ws_stream._FEEDS.get("binance")
        ws_stream._FEEDS["binance"] = _FakeFeed()  # type: ignore[assignment]
    try:
        ctx = fetch_crypto_short_context_batch(["BTCUSDT"], transport=_tx)
        assert ctx["BTCUSDT"]["spot_price"] == 60060.0
        assert ctx["BTCUSDT"]["price_source"] == "BINANCE_SPOT"
        # 永续 WS 仍正常贡献无量纲微结构 CVD & OBI
        assert ctx["BTCUSDT"]["cvd_15s_ratio"] == 1.35
        assert ctx["BTCUSDT"]["obi_imbalance"] > 0.5
    finally:
        with ws_stream._FEED_LOCK:
            if old is None:
                ws_stream._FEEDS.pop("binance", None)
            else:
                ws_stream._FEEDS["binance"] = old


def test_three_judge_jury_blocks_contrarian_lotteries_and_passes_high_win_snipes() -> None:
    """3-Judge Jury 必须拦截 16c/35c 逆势彩票与动量背离，仅放行 85%+ 高确信顺势狙击。"""
    # 1) 统一权威动态 Taker 费率在 50c 处峰值 1.5625% (0.0625 * 0.5 * 0.5)，85c 处显著降低
    assert polymarket_dynamic_taker_fee_prob(0.50) > polymarket_dynamic_taker_fee_prob(0.85)
    assert abs(polymarket_dynamic_taker_fee_prob(0.50) - 0.015625) < 1e-6

    # 2) 逆势买 16c / 35c 彩票：必须拦截
    bad_lottery = evaluate_three_judge_jury(
        side="NO",
        calibrated_prob_side=0.58,
        market_prob_side=0.35,
        entry_prob=0.35,
        net_edge_pct=22.0,
        min_edge_pct=3.5,
        z_price=-0.30,
        ret_1m_pct=-0.02,
        ret_3m_pct=-0.04,
        window_started=True,
        strategy_profile="sniper_85",
    )
    assert bad_lottery["passed"] is False
    assert bad_lottery["block_code"] == "CONTRARIAN_LOTTERY"

    # 3) 顺势高确信狙击：3/3 放行
    good_snipe = evaluate_three_judge_jury(
        side="YES",
        calibrated_prob_side=0.86,
        market_prob_side=0.66,
        entry_prob=0.68,
        net_edge_pct=17.5,
        min_edge_pct=3.5,
        z_price=1.25,
        ret_1m_pct=0.06,
        ret_3m_pct=0.14,
        window_started=True,
        strategy_profile="sniper_85",
    )
    assert good_snipe["passed"] is True
    assert good_snipe["score"] == 3

    # 4) 现货 1m 动量剧烈反向砸盘：Judge 3 拦截
    mom_flip = evaluate_three_judge_jury(
        side="YES",
        calibrated_prob_side=0.84,
        market_prob_side=0.65,
        entry_prob=0.67,
        net_edge_pct=16.5,
        min_edge_pct=3.5,
        z_price=1.05,
        ret_1m_pct=-0.09,
        ret_3m_pct=0.05,
        window_started=True,
        strategy_profile="sniper_85",
    )
    assert mom_flip["passed"] is False
    assert mom_flip["block_code"] == "MOMENTUM_DIVERGENCE"


def test_prediction_ledger_reset_and_csrf_endpoint(tmp_path: Path, monkeypatch) -> None:
    """PredictionPaperLedger.reset() 与 /api/prediction/reset 必须强制 CSRF 并将账本清零恢复初始本金。"""
    lp = tmp_path / "pred_ledger.json"
    lg = PredictionPaperLedger(lp, initial_capital=1000.0)
    lg.place_paper_bet(market_id="m1", question="Test", side="YES", entry_prob=0.60, calibrated_prob_side=0.82, stake_usd=40.0)
    assert len(lg.state["positions"]) == 1
    st = lg.reset(initial_capital=1000.0)
    assert st["equity_usd"] == 1000.0
    assert st["positions"] == []
    assert st["settled"] == []

    # 看板接口 CSRF 校验（隔离路径，绝不触碰真实运行期账本与自治状态）
    import quant_system.prediction.auto_runner as auto_mod
    import quant_system.prediction.prediction_ledger as pl_mod

    monkeypatch.setattr(pl_mod, "PREDICTION_PAPER_LEDGER_PATH", tmp_path / "srv_ledger.json")
    monkeypatch.setattr(auto_mod, "PREDICTION_AUTO_STATUS_PATH", tmp_path / "srv_auto_status.json")
    monkeypatch.setattr(auto_mod, "_GLOBAL_RUNNERS", {})
    server = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "st.json",
        runtime_config_path=tmp_path / "cfg.json",
    )
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        req_bad = urllib.request.Request(
            f"{base}/api/prediction/reset",
            data=b'{"capital_usd":1000}',
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        try:
            urllib.request.urlopen(req_bad, timeout=5)
            raise AssertionError("缺少 CSRF 不应允许重置账本")
        except urllib.error.HTTPError as err:
            assert err.code == 403

        hdr = {"Content-Type": "application/json", "Origin": base, "X-PrismQuant-Token": server.csrf_token}
        with urllib.request.urlopen(
            urllib.request.Request(f"{base}/api/prediction/reset", data=b'{"capital_usd":1000}', headers=hdr, method="POST"),
            timeout=10,
        ) as resp:
            out = json.loads(resp.read().decode("utf-8"))
        assert out["ok"] is True
        assert out["ledger"]["equity_usd"] == 1000.0
    finally:
        server.shutdown()
        server.server_close()


def test_early_exit_brier_auto_backfills_after_window_expiry(tmp_path: Path):
    """提前止盈后只有官方裁决可以回填到期评分，资金与已实现盈亏保持不变。"""
    from datetime import datetime, timedelta, timezone
    from quant_system.prediction.clob_live_executor import evaluate_prediction_live_gate
    from quant_system.prediction.crypto_short_pricer import auto_settle_expired_crypto_bets
    from quant_system.prediction.prediction_ledger import PredictionPaperLedger

    ledger_path = tmp_path / "pred_ledger.json"
    lg = PredictionPaperLedger(ledger_path=ledger_path, initial_capital=1000.0)
    t_open = datetime(2026, 12, 1, 10, 30, 0, tzinfo=timezone.utc)
    t_early = datetime(2026, 12, 1, 10, 32, 30, tzinfo=timezone.utc)
    t_end = datetime(2026, 12, 1, 10, 35, 0, tzinfo=timezone.utc)
    t_after = datetime(2026, 12, 1, 10, 35, 25, tzinfo=timezone.utc)

    lg.place_paper_bet(
        market_id="btc-5m-test",
        question="【5分钟涨跌】比特币 (BTC) 10:30–10:35 UTC 收盘高于开盘？",
        side="YES",
        entry_prob=0.78,
        calibrated_prob_side=0.88,
        stake_usd=40.0,
        extra_meta={
            "is_crypto_short": True,
            "event_id": "btc-5m-event",
            "condition_id": "cond", "outcome_yes": "Up", "outcome_no": "Down",
            "book_source": "CLOB_L2",
            "venue": "polymarket",
            "underlying_symbol": "BTCUSDT",
            "event_start_utc": t_open.isoformat(),
            "end_date": t_end.isoformat(),
            "short_interval_sec": 300,
        },
        now=t_open,
    )
    res_close = lg.close_position_early(
        market_id="btc-5m-test",
        exit_prob=0.95,
        reason="AUTO_EARLY_TP",
        now=t_early,
    )
    assert res_close["ok"] is True
    cash_after_tp = lg.state["cash_usd"]
    pnl_after_tp = lg.state["realized_pnl_usd"]
    assert lg.state["brier_resolved_count"] == 0

    def _mock_binance_kline(method, url, headers, body, timeout):
        s_ms = int(t_open.timestamp() * 1000)
        e_ms = int((t_end - timedelta(seconds=60)).timestamp() * 1000)
        bars = [
            [s_ms, "61000.0", "61080.0", "60990.0", "61050.0", "10.0"],
            [e_ms, "61050.0", "61120.0", "61040.0", "61110.0", "12.0"],
        ]
        return bars

    # 窗口尚未到期时不回填
    auto_settle_expired_crypto_bets(lg, now=t_early, transport=_mock_binance_kline)
    assert lg.state["brier_resolved_count"] == 0

    # 窗口到期后也不能用币安收盘价代替官方裁决。
    auto_settle_expired_crypto_bets(lg, now=t_after, transport=_mock_binance_kline)
    assert lg.state["brier_resolved_count"] == 0
    assert lg.state["settled"][0]["pending_brier_backfill"]

    class _Official:
        def fetch_market_resolution(self, market_id, timeout):
            from quant_system.prediction.polymarket_client import _GammaReceipt
            return _GammaReceipt(dict(market_id=market_id, closed=True, resolved=True, outcome_yes_won=True,
                                      received_utc=t_after.isoformat(), payout_yes=1.0, event_id="btc-5m-event",
                                      condition_id="cond", outcome_yes="Up", outcome_no="Down"))

    auto_settle_expired_crypto_bets(lg, now=t_after, transport=_mock_binance_kline, client=_Official())
    assert lg.state["brier_resolved_count"] == 1
    assert lg.state["cash_usd"] == cash_after_tp
    assert lg.state["realized_pnl_usd"] == pnl_after_tp
    rec = lg.state["settled"][0]
    assert rec["settlement_type"] == "EARLY_EXIT"
    assert rec["expiry_outcome_won"] is True
    assert rec["model_brier"] == round((0.88 - 1.0) ** 2, 4)
    assert rec["market_brier"] == round((0.78 - 1.0) ** 2, 4)

    gate = evaluate_prediction_live_gate(
        ledger_state=lg.state,
        auto_status={"daily_loss_halted": False},
        secrets_path=tmp_path / "sec.dpapi",
    )
    c1 = next(c for c in gate["checks"] if c["id"] == "brier_samples")
    # 已提前离场的记录只作对照，不增加正式准入样本。
    assert c1["current"].startswith("0 / 100")
