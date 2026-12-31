"""预测市场 Phase 3 & Phase 4 专项测试：完备集 Dutch Book、逻辑包含倒挂、原子多腿篮子、EIP-712 Maker 与 5 重实盘门禁。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from tests.quant_system.prediction_evidence import official_evidence
from quant_system.dashboard.server import create_server
from quant_system.prediction.clob_live_executor import (
    POLYGON_CHAIN_ID,
    build_clob_eip712_order_typed_data,
    compute_maker_post_only_price,
    evaluate_prediction_live_gate,
    preview_or_submit_clob_maker_order,
)
from quant_system.prediction.combinatorial_arb import (
    scan_complete_set_arbs,
    scan_monotonicity_arbs,
)
from quant_system.prediction.prediction_ledger import PredictionPaperLedger
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config
from quant_system.secrets_store import LIVE_TRADING_SECRET_KEYS


def test_complete_set_dutch_book_long_yes_and_short_no_detection() -> None:
    """合成单胜者事件的三腿、两种方向在证据完整且显式允许模拟时，验证费用与可见容量。"""
    ev_neg = {
        "id": "ev-fed-rate",
        "slug": "fed-rate-cut",
        "title": "Fed Decision in June?",
        "closed": False,
        "negRisk": True,
        "markets": [
            {
                "id": "m1",
                "groupItemTitle": "Cut 50bps",
                "question": "Cut 50bps?",
                "outcomePrices": '["0.20", "0.80"]',
                "bestBid": 0.19,
                "bestAsk": 0.20,
                "liquidityNum": 5000.0,
                "clobTokenIds": '["t1y", "t1n"]',
            },
            {
                "id": "m2",
                "groupItemTitle": "Cut 25bps",
                "question": "Cut 25bps?",
                "outcomePrices": '["0.44", "0.56"]',
                "bestBid": 0.43,
                "bestAsk": 0.44,
                "liquidityNum": 5000.0,
                "clobTokenIds": '["t2y", "t2n"]',
            },
            {
                "id": "m3",
                "groupItemTitle": "No Cut",
                "question": "No Cut?",
                "outcomePrices": '["0.30", "0.70"]',
                "bestBid": 0.29,
                "bestAsk": 0.30,
                "liquidityNum": 5000.0,
                "clobTokenIds": '["t3y", "t3n"]',
            },
        ],
    }
    # CLOB 卖盘之和 = 0.20 + 0.44 + 0.30 = 0.94 < 1.00（确定性毛套利 +6%）
    books = {
        "t1y": {"asks": [{"price": 0.20, "size": 500.0}], "bids": [{"price": 0.19, "size": 500.0}]},
        "t2y": {"asks": [{"price": 0.44, "size": 500.0}], "bids": [{"price": 0.43, "size": 500.0}]},
        "t3y": {"asks": [{"price": 0.30, "size": 500.0}], "bids": [{"price": 0.29, "size": 500.0}]},
        "t1n": {"asks": [{"price": 0.72, "size": 500.0}], "bids": [{"price": 0.70, "size": 500.0}]},
        "t2n": {"asks": [{"price": 0.52, "size": 500.0}], "bids": [{"price": 0.50, "size": 500.0}]},
        "t3n": {"asks": [{"price": 0.68, "size": 500.0}], "bids": [{"price": 0.66, "size": 500.0}]},
    }
    now = datetime.now(timezone.utc)
    expiry = (now + timedelta(days=7)).isoformat()
    ev_neg.update(active=True, complete_event_verified=True, event_verified=True,
                  negRiskMarketID="fixture", endDate=expiry, resolutionSource="合成裁决源", event_received_ts=now.timestamp() - 1)
    for i, market in enumerate(ev_neg["markets"], 1):
        market.update(active=True, closed=False, acceptingOrders=True, negRisk=True, negRiskMarketID="fixture",
                      conditionId=f"c{i}", endDate=expiry, outcomes=["Yes", "No"])
        for token in json.loads(market["clobTokenIds"]):
            books[token].update(book_verified=True, token_id=token, market=f"c{i}", book_source="CLOB_L2",
                                book_ts=now.timestamp() - .5, book_received_ts=now.timestamp() - .25)
    arbs = scan_complete_set_arbs([ev_neg], clob_books=books, target_stake_usd=100.0,
                                  fee_bps=40.0, observe_only=False, now=now)
    yes_arb = next(a for a in arbs if a["arb_type"] == "COMPLETE_SET_YES")
    no_arb = next(a for a in arbs if a["arb_type"] == "COMPLETE_SET_NO")
    assert yes_arb["executable"] is True
    assert abs(yes_arb["cost_per_unit"] - 0.94) < 1e-4
    # 每份按压力假设 0.0625*p*(1-p) 扣费，净收益低于 6% 毛利。
    assert 1.5 < yes_arb["guaranteed_roi_pct"] < 6.0
    assert yes_arb["clob_leg_count"] == 3
    assert yes_arb["capacity_usd"] > 400.0
    # Short NO: 0.72 + 0.52 + 0.68 = 1.92 < 2.00
    assert no_arb["executable"] is True
    assert no_arb["guaranteed_payout_per_unit"] == 2.0


def test_strike_and_calendar_monotonicity_violation_detection() -> None:
    """跨行权价和跨期限的倒挂保留为研究线索，禁止将文本推断视为确定兑付。"""
    events = [
        {
            "id": "ev-btc-targets",
            "title": "Bitcoin Price Milestones",
            "closed": False,
            "markets": [
                {
                    "id": "m-120k-jun",
                    "question": "Will Bitcoin reach $120,000 by June 30?",
                    "eventStartTime": "2026-01-01T00:00:00Z",
                    "endDate": "2026-06-30T23:59:59Z",
                    "outcomePrices": '["0.62", "0.38"]',
                    "bestBid": 0.61,
                    "bestAsk": 0.62,
                    "liquidityNum": 8000.0,
                    "clobTokenIds": '["t120y", "t120n"]',
                },
                {
                    "id": "m-100k-jun",
                    "question": "Will Bitcoin reach $100,000 by June 30?",
                    "eventStartTime": "2026-01-01T00:00:00Z",
                    "endDate": "2026-06-30T23:59:59Z",
                    "outcomePrices": '["0.52", "0.48"]',
                    "bestBid": 0.51,
                    "bestAsk": 0.52,
                    "liquidityNum": 8000.0,
                    "clobTokenIds": '["t100y", "t100n"]',
                },
                {
                    "id": "m-100k-sep",
                    "question": "Will Bitcoin reach $100,000 by September 30?",
                    "eventStartTime": "2026-01-01T00:00:00Z",
                    "endDate": "2026-09-30T23:59:59Z",
                    "outcomePrices": '["0.44", "0.56"]',
                    "bestBid": 0.43,
                    "bestAsk": 0.44,
                    "liquidityNum": 8000.0,
                    "clobTokenIds": '["t100sy", "t100sn"]',
                },
            ],
        }
    ]
    # 1) 行权价倒挂：NO($120k) = 0.39 + YES($100k) = 0.52 => 成本 0.91 < 1.00
    # 2) 跨期限倒挂：NO($100k Jun) = 0.49 + YES($100k Sep) = 0.44 => 成本 0.93 < 1.00
    arbs = scan_monotonicity_arbs(events, clob_books={}, target_stake_usd=100.0, fee_bps=40.0)
    types = {a["arb_type"] for a in arbs}
    assert all(not a["executable"] and a["observe_only"] for a in arbs)
    assert "STRIKE_MONOTONICITY" in types
    assert "CALENDAR_MONOTONICITY" in types
    strike_a = next(a for a in arbs if a["arb_type"] == "STRIKE_MONOTONICITY")
    assert strike_a["cost_per_unit"] < 0.95
    assert strike_a["guaranteed_roi_pct"] is None and strike_a["hypothetical_roi_pct"] > 5.0


def test_paper_arb_basket_atomic_execution_and_rollback(tmp_path: Path) -> None:
    """多腿套利篮子必须原子扣款落盘；异常腿价格必须原子回滚且禁止同 arb_id 重复开仓。"""
    lg = PredictionPaperLedger(ledger_path=tmp_path / "ledger.json", initial_capital=1000.0)

    bad = lg.place_paper_arb_basket(
        arb_id="arb-bad",
        arb_type="COMPLETE_SET_YES",
        title="Bad Leg",
        legs=[{"market_id": "1", "side": "YES", "ask_price": 0.4}, {"market_id": "2", "side": "YES", "ask_price": 1.5}],
        bundle_units=50.0,
        guaranteed_payout_per_unit=1.0,
    )
    assert bad["ok"] is False
    assert lg.state["cash_usd"] == 1000.0

    ok = lg.place_paper_arb_basket(
        arb_id="arb-ok-1",
        arb_type="COMPLETE_SET_YES",
        title="Fed Rate 3-Leg",
        legs=[
            {"market_id": "m1", "label": "Cut50", "side": "YES", "ask_price": 0.20},
            {"market_id": "m2", "label": "Cut25", "side": "YES", "ask_price": 0.44},
            {"market_id": "m3", "label": "Hold", "side": "YES", "ask_price": 0.30},
        ],
        bundle_units=100.0,
        guaranteed_payout_per_unit=1.0,
    )
    assert ok["ok"] is True
    # V2 真实会计：三腿成本包含名义 94.0 + 真实 Taker 费与 Polygon Gas
    assert 94.0 < ok["basket"]["cost_usd"] < 100.0
    assert ok["basket"]["locked_profit_usd"] == round(100.0 - ok["basket"]["cost_usd"], 2)
    assert ok["basket"]["locked_profit_usd"] > 0.0
    assert lg.state["cash_usd"] == round(1000.0 - ok["basket"]["cost_usd"], 2)
    assert lg.state["equity_usd"] == 1000.0

    # 重复建仓同 arb_id 拦截
    dup = lg.place_paper_arb_basket(
        arb_id="arb-ok-1",
        arb_type="COMPLETE_SET_YES",
        title="Fed Rate 3-Leg",
        legs=[{"market_id": "m1", "side": "YES", "ask_price": 0.45}, {"market_id": "m2", "side": "YES", "ask_price": 0.45}],
        bundle_units=50.0,
        guaranteed_payout_per_unit=1.0,
    )
    assert dup["ok"] is False


def test_eip712_maker_post_only_pricing_and_five_layer_live_gate(tmp_path: Path, monkeypatch) -> None:
    """验证 Maker Post-Only 绝不吃对手盘、EIP-712 载荷合标、polymarket_private_key 在金库白名单、5 重门禁不可绕过。"""
    assert "polymarket_private_key" in LIVE_TRADING_SECRET_KEYS

    mq_buy = compute_maker_post_only_price(best_bid=0.47, best_ask=0.51, side="BUY")
    assert mq_buy["post_only"] is True
    assert mq_buy["maker_limit_price"] == 0.48
    assert mq_buy["maker_limit_price"] < 0.51
    assert mq_buy["estimated_slippage_saved_bps"] > 500.0

    mq_sell = compute_maker_post_only_price(best_bid=0.47, best_ask=0.51, side="SELL")
    assert mq_sell["maker_limit_price"] == 0.50
    assert mq_sell["maker_limit_price"] > 0.47

    import time as _time
    from decimal import Decimal

    eip = build_clob_eip712_order_typed_data(
        token_id="123456789",
        side="BUY",
        limit_price=0.48,
        stake_usd=10.0,
        maker_address="0x1111111111111111111111111111111111111111",
    )
    td = eip["typed_data"]
    assert td["domain"]["chainId"] == POLYGON_CHAIN_ID
    assert td["primaryType"] == "Order"
    assert len(td["types"]["Order"]) == 12
    # 按 Polymarket CLOB 动态 tick_size=0.01 与 0.01 shares 精度量化：20.83 * 0.48 = $9.9984
    assert td["message"]["makerAmount"] == "9998400"
    assert td["message"]["takerAmount"] == "20830000"
    assert Decimal(td["message"]["makerAmount"]) / Decimal(td["message"]["takerAmount"]) == Decimal("0.48")
    assert eip["payload_sha256"].startswith("0x")

    # 样本不足 100 笔时：DRY_RUN 允许预览，但 dry_run=False 必须被 5 重门禁硬阻断！
    sec_p = tmp_path / "secrets.json"
    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(), cfg_p)

    pv = preview_or_submit_clob_maker_order(
        token_id="123456",
        side="BUY",
        best_bid=0.48,
        best_ask=0.52,
        stake_usd=10.0,
        dry_run=True,
        ledger_state={"settled": [], "realized_pnl_usd": 0.0},
        auto_status={"daily_loss_halted": False},
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert pv["ok"] is True
    assert pv["mode"] == "DRY_RUN_PREVIEW"
    assert pv["gate"]["live_unlocked"] is False

    blocked = preview_or_submit_clob_maker_order(
        token_id="123456",
        side="BUY",
        best_bid=0.48,
        best_ask=0.52,
        book_fetched_at_ts=_time.time(),
        book_depth_usd=500.0,
        stake_usd=10.0,
        dry_run=False,
        ledger_state={"settled": [], "realized_pnl_usd": 0.0},
        auto_status={"daily_loss_halted": False},
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert blocked["ok"] is False
    assert blocked["code"] == "LIVE_GATE_BLOCKED"

    # 构造全部 5 重门禁均满足的场景（100 笔跑赢市场 + 金库解封 + 私钥托管 + 无急停 + $10 Maker）
    monkeypatch.setattr("quant_system.prediction.clob_live_executor.is_kill_switch_active", lambda: False)
    monkeypatch.setattr("quant_system.prediction.clob_live_executor.get_secret", lambda *_a, **_kw: "0x" + "11" * 32)

    class _FakeVault:
        def is_enrolled(self) -> bool:
            return True

        def status(self) -> dict[str, Any]:
            return {"sealed": False, "masked_keys": {"polymarket_private_key": "0x11...11"}}

    monkeypatch.setattr("quant_system.prediction.clob_live_executor.get_vault_for_secrets_path", lambda _p=None: _FakeVault())
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    settled_100 = [
        {"model_brier": 0.1296 if i % 2 else 0.1521, "market_brier": 0.2209, "pnl_usd": 5.0,
         "calibrated_prob_side": 0.64 if i % 2 else 0.61, "mid_market_prob_side": 0.53,
         **official_evidence(i, start + timedelta(days=i), price=.54)}
        for i in range(100)
    ]
    gate_ok = evaluate_prediction_live_gate(
        ledger_state={
            "settled": settled_100,
            "venue": "polymarket_paper",
            "updated_utc": settled_100[-1]["settled_utc"],
            "initial_capital_usd": 1000.0,
            "unrealized_pnl_usd": 0.0,
            "brier_score": 0.14,
            "market_baseline_brier": 0.22,
            "realized_pnl_usd": round(sum(r["pnl_usd"] for r in settled_100), 2),
        },
        auto_status={"daily_loss_halted": False},
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        stake_usd=10.0,
        post_only=True,
    )
    assert gate_ok["live_unlocked"] is True
    assert gate_ok["passed_count"] == 5


def test_dashboard_arb_scan_and_clob_preview_endpoints_csrf_protected(tmp_path: Path, monkeypatch) -> None:
    """看板 /api/prediction/arb-scan 与 /api/prediction/clob-preview 必须强制 CSRF 保护并正确返回。"""
    import quant_system.prediction.combinatorial_arb as arb_mod

    arb_out_p = tmp_path / "arb_scan.json"
    monkeypatch.setattr(arb_mod, "PREDICTION_ARB_SCAN_PATH", arb_out_p)
    monkeypatch.setattr(
        arb_mod,
        "fetch_raw_gamma_events",
        lambda _cli, max_events=40: [
            {
                "id": "ev-1",
                "title": "Demo 3-Leg",
                "closed": False,
                "negRisk": True,
                "markets": [
                    {"id": "a", "groupItemTitle": "A", "outcomePrices": '["0.30","0.70"]', "bestAsk": 0.30, "liquidityNum": 3000, "clobTokenIds": '["ta","tan"]'},
                    {"id": "b", "groupItemTitle": "B", "outcomePrices": '["0.31","0.69"]', "bestAsk": 0.31, "liquidityNum": 3000, "clobTokenIds": '["tb","tbn"]'},
                    {"id": "c", "groupItemTitle": "C", "outcomePrices": '["0.32","0.68"]', "bestAsk": 0.32, "liquidityNum": 3000, "clobTokenIds": '["tc","tcn"]'},
                ],
            }
        ],
    )

    monkeypatch.setattr(
        arb_mod.PolymarketClient,
        "fetch_clob_books_batch",
        lambda self, token_ids, **kwargs: {
            "ta": {"asks": [{"price": 0.30, "size": 500.0}], "bids": [{"price": 0.29, "size": 500.0}]},
            "tb": {"asks": [{"price": 0.31, "size": 500.0}], "bids": [{"price": 0.30, "size": 500.0}]},
            "tc": {"asks": [{"price": 0.32, "size": 500.0}], "bids": [{"price": 0.31, "size": 500.0}]},
        },
    )

    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(), cfg_p)
    server = create_server("127.0.0.1", 0, runtime_config_path=cfg_p, secrets_path=tmp_path / "secrets.json")
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        # 无 CSRF 必须 403
        for ep in ("/api/prediction/arb-scan", "/api/prediction/clob-preview"):
            req_bad = urllib.request.Request(
                f"{base}{ep}",
                data=b"{}",
                headers={"Content-Type": "application/json", "Origin": base},
                method="POST",
            )
            try:
                urllib.request.urlopen(req_bad, timeout=5)
                raise AssertionError(f"{ep} 缺少 CSRF 不应通过")
            except urllib.error.HTTPError as err:
                assert err.code == 403

        hdr = {"Content-Type": "application/json", "Origin": base, "X-PrismQuant-Token": server.csrf_token}
        with urllib.request.urlopen(urllib.request.Request(f"{base}/api/prediction/arb-scan", data=b'{"max_events":10}', headers=hdr, method="POST"), timeout=10) as resp:
            d_arb = json.loads(resp.read().decode("utf-8"))
        assert d_arb["ok"] is True
        assert d_arb["executable_count"] == 0
        assert d_arb["opportunities"] and all(r["observe_only"] for r in d_arb["opportunities"])

        with urllib.request.urlopen(
            urllib.request.Request(
                f"{base}/api/prediction/clob-preview",
                data=b'{"stake_usd":10,"token_id":"123456","best_bid":0.48,"best_ask":0.52}',
                headers=hdr,
                method="POST",
            ),
            timeout=10,
        ) as resp:
            d_pv = json.loads(resp.read().decode("utf-8"))
        assert d_pv["ok"] is True
        assert d_pv["mode"] == "DRY_RUN_PREVIEW"
        assert d_pv["eip712"]["typed_data"]["domain"]["chainId"] == 137
    finally:
        server.shutdown()
        server.server_close()


def test_dashboard_sandbox_auto_isolates_vault_and_emergency_gate_blocks_risk_circuit(
    tmp_path: Path, monkeypatch
) -> None:
    """沙箱看板即使未传 secrets_path 也不得触碰真实金库；金库急停锁死时第 4 项风控门禁同步阻断。"""
    srv = create_server("127.0.0.1", 0, status_path=tmp_path / "status.json")
    try:
        assert srv.secrets_path is not None
        assert srv.secrets_path.parent.resolve() == tmp_path.resolve()
        assert srv.vault_path.parent.resolve() == tmp_path.resolve()
    finally:
        srv.server_close()

    monkeypatch.setattr("quant_system.prediction.clob_live_executor.is_kill_switch_active", lambda: False)

    class _EmergencyVault:
        def is_enrolled(self) -> bool:
            return True

        def status(self) -> dict[str, Any]:
            return {"sealed": True, "emergency_locked": True, "masked_keys": {}}

    monkeypatch.setattr("quant_system.prediction.clob_live_executor.get_vault_for_secrets_path", lambda _p=None: _EmergencyVault())
    cfg_p = tmp_path / "cfg.json"
    save_runtime_config(UserRuntimeConfig(), cfg_p)
    gate = evaluate_prediction_live_gate(
        ledger_state={"settled": [], "realized_pnl_usd": 0.0},
        auto_status={"daily_loss_halted": False},
        runtime_config_path=cfg_p,
        secrets_path=tmp_path / "sec.dpapi",
    )
    risk_check = next(c for c in gate["checks"] if c["id"] == "risk_circuit")
    assert risk_check["passed"] is False
    assert "急停锁死" in risk_check["current"]
