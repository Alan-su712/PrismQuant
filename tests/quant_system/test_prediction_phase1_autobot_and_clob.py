"""预测市场 Phase 1 专项测试：CLOB L2 多档滑点撮合、盘中提前平仓、7×24 自治引擎与看板控制接口。"""

from __future__ import annotations

import json
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from quant_system.dashboard.server import create_server
from quant_system.prediction.auto_runner import PredictionAutoRunner
from quant_system.prediction.polymarket_client import PolymarketClient, simulate_clob_fill
from quant_system.prediction.prediction_ledger import PredictionPaperLedger
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_simulate_clob_fill_buy_sell_vwap_slippage_and_depth_guard() -> None:
    """CLOB L2 多档盘口逐档吃单应精确计算 VWAP、滑点 bps 与深度不足标记。"""
    book = {
        "asks": [
            {"price": "0.50", "size": "40"},   # $20
            {"price": "0.52", "size": "60"},   # $31.2
            {"price": "0.56", "size": "20"},   # $11.2
        ],
        "bids": [
            {"price": "0.49", "size": "50"},
            {"price": "0.46", "size": "50"},
        ],
    }
    buy_fill = simulate_clob_fill(book, side="BUY", stake_usd=40.0)
    assert buy_fill["ok"] is True
    assert buy_fill["depth_ok"] is True
    assert buy_fill["best_ask"] == 0.50
    assert 0.505 < buy_fill["vwap_price"] < 0.515
    assert buy_fill["slippage_bps"] > 50.0

    # 超出总卖盘深度的超额下单必须标记 depth_ok=False
    thin_fill = simulate_clob_fill(book, side="BUY", stake_usd=500.0)
    assert thin_fill["ok"] is True
    assert thin_fill["depth_ok"] is False

    # 盘中提前卖出 80 份，前 50 份砸 0.49，后 30 份砸 0.46
    sell_fill = simulate_clob_fill(book, side="SELL", shares=80.0)
    assert sell_fill["ok"] is True
    assert sell_fill["depth_ok"] is True
    assert sell_fill["best_bid"] == 0.49
    assert abs(sell_fill["proceeds_usd"] - (50 * 0.49 + 30 * 0.46)) <= 0.05
    assert sell_fill["slippage_bps"] > 0.0


def test_prediction_ledger_mtm_and_early_close_preserves_brier(tmp_path: Path) -> None:
    """实时 CLOB 盯市应更新浮盈亏；盘中提前平仓应回收资金且绝不污染标准到期 Brier 分。"""
    ledger_p = tmp_path / "pred_ledger.json"
    lg = PredictionPaperLedger(ledger_path=ledger_p, initial_capital=1000.0)

    # 先有一笔标准到期结算作为 Brier 基准
    b1 = lg.place_paper_bet(
        market_id="mk-exp-1",
        question="BTC 5m Up?",
        side="YES",
        entry_prob=0.50,
        calibrated_prob_side=0.80,
        stake_usd=50.0,
    )
    assert b1["ok"] is True
    s1 = lg.settle_market(market_id="mk-exp-1", outcome_yes_won=True)
    assert s1["ok"] is True
    assert lg.state["brier_score"] == 0.04  # (0.8 - 1.0)^2

    # 第二笔在盘中盯市后提前止盈平仓
    b2 = lg.place_paper_bet(
        market_id="mk-early-2",
        question="ETH 5m Up?",
        side="YES",
        entry_prob=0.50,
        calibrated_prob_side=0.72,
        stake_usd=40.0,
        extra_meta={"book_source": "CLOB_L2", "entry_mode": "AUTO_PILOT"},
    )
    assert b2["ok"] is True
    lg.mark_positions_to_market({"mk-early-2": {"exit_prob_yes": 0.88, "book_source": "CLOB_L2"}})
    pos2 = lg.state["positions"][0]
    assert pos2["current_prob"] == 0.88
    assert pos2["unrealized_pnl_usd"] > 29.0  # 80 shares * 0.88 - 40 = +30.40

    ex = lg.close_position_early(market_id="mk-early-2", exit_prob=0.88, reason="AUTO_EARLY_TP")
    assert ex["ok"] is True
    # V2 真实会计：入场与提前平仓均扣减 Taker 费率 (0.0625*p*(1-p)) + Polygon Gas ($0.02)，净利严格低于毛利 30.40
    assert 28.0 < ex["pnl_usd"] < 30.40
    assert len(lg.state["positions"]) == 0
    # 关键不变量：提前平仓不污染到期 Brier 分！
    assert lg.state["brier_score"] == 0.04
    assert lg.state["brier_resolved_count"] == 1
    assert lg.state["early_exit_count"] == 1


def test_prediction_auto_runner_entry_early_tp_and_daily_loss_halt(tmp_path: Path) -> None:
    """7×24 自治引擎闭环测试：CLOB 扣滑点建仓 -> 盘中涨至 90c 自动止盈 -> 单日亏损超熔断线禁止新开仓。"""
    cfg_p = tmp_path / "user_config.json"
    ledger_p = tmp_path / "pred_ledger.json"
    scan_p = tmp_path / "pred_scan.json"
    status_p = tmp_path / "pred_auto_status.json"

    cfg = UserRuntimeConfig(
        prediction_paper_capital_usd=1000.0,
        prediction_auto_enabled=True,
        prediction_auto_min_edge_pct=5.0,
        prediction_auto_max_open=3,
        prediction_early_tp_prob=0.95,
        prediction_daily_loss_cap_pct=15.0,
        prediction_strategy_profile="balanced",
        prediction_alpha_mode="legacy_5m_twap",
    )
    save_runtime_config(cfg, cfg_p)

    win_ts = 1_796_058_300
    now1 = datetime.fromtimestamp(win_ts + 120, tz=timezone.utc)  # 剩 180s
    start_iso = datetime.fromtimestamp(win_ts, tz=timezone.utc).isoformat(timespec="seconds")
    end_iso = datetime.fromtimestamp(win_ts + 300, tz=timezone.utc).isoformat(timespec="seconds")
    slug = f"btc-updown-5m-{win_ts}"

    phase_state = {"ask_yes": "0.51", "bid_yes": "0.49"}

    def _poly_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> bytes:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        if "/book" in parsed.path:
            tid = (qs.get("token_id") or [""])[0]
            if tid == "tok-btc-yes":
                return json.dumps({
                    "asks": [{"price": phase_state["ask_yes"], "size": "500"}],
                    "bids": [{"price": phase_state["bid_yes"], "size": "500"}],
                }).encode("utf-8")
            return json.dumps({
                "asks": [{"price": "0.52", "size": "500"}],
                "bids": [{"price": "0.48", "size": "500"}],
            }).encode("utf-8")
        if (qs.get("slug") or [""])[0] == slug:
            return json.dumps([
                {
                    "id": "ev-btc-5m",
                    "slug": slug,
                    "title": "Bitcoin Up or Down - 5m",
                    "closed": False,
                    "endDate": end_iso,
                    "markets": [
                        {
                            "id": "mk-auto-btc-5m",
                            "conditionId": "cond-auto-1",
                            "question": "Bitcoin Up or Down - 5m",
                            "slug": slug,
                            "outcomes": '["Up", "Down"]',
                            "outcomePrices": '["0.50", "0.50"]',
                            "bestBid": 0.49,
                            "bestAsk": 0.51,
                            "liquidityNum": 25000.0,
                            "volumeNum": 18000.0,
                            "eventStartTime": start_iso,
                            "endDate": end_iso,
                            "clobTokenIds": '["tok-btc-yes", "tok-btc-no"]',
                        }
                    ],
                }
            ]).encode("utf-8")
        return b"[]"

    def _bn_kline_tx(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> bytes:
        # BTC 窗口开盘 96,000，现价大涨至 96,700 (+0.73%)，新抗过拟合定价看涨概率远高于 51c 卖一价
        rows = []
        base_ms = (win_ts - 20 * 60) * 1000
        for i in range(23):
            oms = base_ms + i * 60_000
            op = 96_000.0
            cl = 96_700.0 if oms >= win_ts * 1000 else (96_000.0 + ((i % 3) - 1) * 35.0)
            rows.append([oms, str(op), str(max(op, cl) + 15.0), str(min(op, cl) - 15.0), str(cl), "10.0", oms + 59999])
        return json.dumps(rows).encode("utf-8")

    pclient = PolymarketClient(transport=_poly_tx)
    runner = PredictionAutoRunner(
        runtime_config_path=cfg_p,
        scan_path=scan_p,
        ledger_path=ledger_p,
        status_path=status_p,
        client=pclient,
        kline_transport=_bn_kline_tx,
    )

    # Round 1: 自动扫描并按 CLOB L2 卖一价建仓
    r1 = runner.run_once(now=now1)
    assert r1["ok"] is True
    assert r1["clob_l2_count"] >= 1
    assert len(r1["entries"]) == 1
    assert r1["entries"][0]["side"] == "YES"
    assert r1["entries"][0]["entry_prob"] == 0.51

    # Round 2: 1 分钟后盘口买一涨至 0.96 (>= 新版 0.92+ 止盈阈值)，自动提前止盈落袋
    phase_state["ask_yes"] = "0.97"
    phase_state["bid_yes"] = "0.96"
    now2 = datetime.fromtimestamp(win_ts + 180, tz=timezone.utc)
    r2 = runner.run_once(now=now2)
    assert len(r2["early_exits"]) == 1
    assert r2["early_exits"][0]["pnl_usd"] > 0.0

    # Round 2b: 同一个 market_id 平仓后，哪怕盘口再次出现高 Edge，也绝不允许二次重入刷单！
    phase_state["ask_yes"] = "0.51"
    phase_state["bid_yes"] = "0.49"
    r2b = runner.run_once(now=datetime.fromtimestamp(win_ts + 190, tz=timezone.utc))
    assert len(r2b["entries"]) == 0

    # Round 3: 构造当日大额已实现亏损超过 -15% (-$150)，校验单日熔断拦截新开仓
    lg = PredictionPaperLedger(ledger_path=ledger_p, initial_capital=1000.0)
    lg.state.setdefault("settled", []).append({
        "market_id": "mk-loss-sim",
        "question": "Simulated Loss",
        "side": "YES",
        "entry_prob": 0.5,
        "stake_usd": 200.0,
        "pnl_usd": -220.0,
        "settled_utc": now2.isoformat(timespec="seconds"),
    })
    lg.save()
    r3 = runner.run_once(now=datetime.fromtimestamp(win_ts + 200, tz=timezone.utc))
    assert r3["daily_loss_halted"] is True
    assert len(r3["entries"]) == 0


def test_clob_zero_bid_and_stale_gamma_cannot_create_phantom_edge_or_profit() -> None:
    """滞后 Gamma=50c 但真实 CLOB 已崩到 1c/无买盘时，严禁产生虚假 Edge 或按 50c 伪平仓。"""
    from quant_system.prediction.superforecaster import evaluate_prediction_market

    mk = {
        "market_id": "mk-dying-1",
        "question": "Bitcoin Up or Down - 5m",
        "slug": "btc-updown-5m-1796058300",
        "is_crypto_short": True,
        "short_interval_sec": 300,
        "underlying_symbol": "BTCUSDT",
        "event_start_utc": "2026-11-30T17:45:00",
        "end_date": "2026-11-30T17:50:00",
        "market_prob_yes": 0.505,  # 滞后 Gamma 缓存仍在 50.5c
        "market_prob_no": 0.495,
        "best_bid_yes": 0.50,
        "best_ask_yes": 0.51,
        "spread_prob": 0.01,
        "liquidity_usd": 20000.0,
        "volume_usd": 5000.0,
        "clob_token_yes": "tok-dying-yes",
        "clob_token_no": "tok-dying-no",
    }
    # 真实 CLOB：UP 买盘清空 (bids=[])、卖一跌至 1c；DOWN 买一 99c
    clob_books = {
        "tok-dying-yes": {
            "bids": [],
            "asks": [{"price": 0.01, "size": 5000.0}],
            "best_bid": 0.0,
            "best_ask": 0.01,
            "bid_depth_usd": 0.0,
            "ask_depth_usd": 50.0,
            "book_source": "CLOB_L2",
        },
        "tok-dying-no": {
            "bids": [{"price": 0.99, "size": 5000.0}],
            "asks": [],
            "best_bid": 0.99,
            "best_ask": 1.0,
            "bid_depth_usd": 4950.0,
            "ask_depth_usd": 0.0,
            "book_source": "CLOB_L2",
        },
    }
    short_ctx = {
        "BTCUSDT": {
            "spot_price": 58880.0,
            "klines": [
                {"open_ms": 1796060700000, "open": 59020.0, "high": 59030.0, "low": 58870.0, "close": 58880.0}
            ],
            "cvd_15s_ratio": 0.7,
        }
    }
    ev = evaluate_prediction_market(
        mk,
        bankroll_usd=1000.0,
        min_edge_pct=3.5,
        short_context_map=short_ctx,
        clob_books=clob_books,
        now=datetime(2026, 11, 30, 17, 49, 25, tzinfo=timezone.utc),
    )
    # 市场概率必须已更新为实时 CLOB 1c，不再被滞后 Gamma 50.5c 污染，且绝不能触发买 UP！
    assert ev["market_prob_yes"] <= 0.05
    assert ev["clob_best_bid_yes"] == 0.0
    assert ev["action"] == "PASS"
    assert ev["clob_depth_ok"] is False


def test_dashboard_prediction_auto_toggle_and_close_early_endpoints(tmp_path: Path, monkeypatch) -> None:
    """看板 /api/prediction/auto-toggle 与 /api/prediction/close-early 接口应强制 CSRF 校验并正确读写。"""
    import quant_system.dashboard.server as srv_mod
    import quant_system.prediction.auto_runner as auto_mod
    import quant_system.prediction.prediction_ledger as ledger_mod

    cfg_p = tmp_path / "user_config.json"
    ledger_p = tmp_path / "pred_ledger.json"
    scan_p = tmp_path / "pred_scan.json"
    status_p = tmp_path / "pred_auto_status.json"
    save_runtime_config(UserRuntimeConfig(prediction_paper_capital_usd=1000.0), cfg_p)

    monkeypatch.setattr(srv_mod, "PREDICTION_PAPER_LEDGER_PATH", ledger_p)
    monkeypatch.setattr(srv_mod, "PREDICTION_SCAN_PATH", scan_p)
    monkeypatch.setattr(ledger_mod, "PREDICTION_PAPER_LEDGER_PATH", ledger_p)
    monkeypatch.setattr(auto_mod, "PREDICTION_PAPER_LEDGER_PATH", ledger_p)
    monkeypatch.setattr(auto_mod, "PREDICTION_SCAN_PATH", scan_p)
    monkeypatch.setattr(auto_mod, "PREDICTION_AUTO_STATUS_PATH", status_p)

    # 预置一笔活跃持仓供手动提前平仓接口测试
    lg = PredictionPaperLedger(ledger_path=ledger_p, initial_capital=1000.0)
    lg.place_paper_bet(
        market_id="mk-http-early",
        question="BTC 5m Up?",
        side="YES",
        entry_prob=0.50,
        calibrated_prob_side=0.70,
        stake_usd=30.0,
    )

    server = create_server(
        "127.0.0.1",
        0,
        runtime_config_path=cfg_p,
        secrets_path=tmp_path / "secrets.json",
    )
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        headers = {
            "Content-Type": "application/json",
            "Origin": base,
            "X-PrismQuant-Token": server.csrf_token,
        }

        # 1) 缺 CSRF Token 调 auto-toggle 必须被 403 拒绝
        req_bad = urllib.request.Request(
            f"{base}/api/prediction/auto-toggle",
            data=json.dumps({"enabled": True}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        try:
            urllib.request.urlopen(req_bad, timeout=5)
            raise AssertionError("缺少 CSRF Token 不应通过")
        except urllib.error.HTTPError as err:
            assert err.code == 403

        # 2) 带合法 CSRF 开启再关闭自治引擎
        req_on = urllib.request.Request(
            f"{base}/api/prediction/auto-toggle",
            data=json.dumps({"enabled": True, "interval_sec": 8, "min_edge_pct": 5.5}).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req_on, timeout=5) as resp:
            d_on = json.loads(resp.read().decode("utf-8"))
        assert d_on["ok"] is True
        assert d_on["auto_status"]["enabled"] is True

        req_off = urllib.request.Request(
            f"{base}/api/prediction/auto-toggle",
            data=json.dumps({"enabled": False}).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req_off, timeout=5) as resp:
            d_off = json.loads(resp.read().decode("utf-8"))
        assert d_off["ok"] is True
        assert d_off["auto_status"]["enabled"] is False

        # 3) 调用盘中提前平仓接口
        req_close = urllib.request.Request(
            f"{base}/api/prediction/close-early",
            data=json.dumps({"market_id": "mk-http-early", "exit_prob": 0.75, "reason": "TEST_CLOSE"}).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req_close, timeout=5) as resp:
            d_cl = json.loads(resp.read().decode("utf-8"))
        assert d_cl["ok"] is True
        # V2 真实会计扣减双边 Taker 费与 Polygon Gas，净利严格低于毛利 15.0
        assert 13.0 < d_cl["pnl_usd"] < 15.0
    finally:
        runner = auto_mod.get_prediction_auto_runner(runtime_config_path=cfg_p, secrets_path=tmp_path / "secrets.json")
        runner.stop()
        server.shutdown()
        server.server_close()
