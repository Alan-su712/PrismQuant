"""Phase D 回归测试：三所私有 WS 成交/仓位解析、动态 STOP_MARKET 改单闭环、仓位对账器与云端签名防重放信封。"""

from __future__ import annotations

from pathlib import Path

from quant_system.cloud import SignedControlChannel
from quant_system.prism_core.realtime.reconciler import ExchangePositionReconciler
from quant_system.prism_core.realtime.ws_private_exec import (
    OrderFillEvent,
    PositionSyncEvent,
    PrivateExecutionSyncManager,
    parse_private_ws_event,
)


class _DummyAdapter:
    def __init__(self) -> None:
        self.canceled: list[tuple[str, str]] = []
        self.placed: list[dict] = []
        self._seq = 100

    def cancel_order(self, symbol: str, order_id: str) -> dict:
        self.canceled.append((symbol, order_id))
        return {"orderId": order_id, "status": "CANCELED"}

    def place_stop_market_order(self, **kwargs) -> dict:
        self._seq += 1
        self.placed.append(kwargs)
        return {"orderId": f"stop-{self._seq}", "status": "NEW"}


def test_parse_private_ws_events_across_binance_bybit_okx() -> None:
    bn_order = parse_private_ws_event(
        "binance",
        {
            "e": "ORDER_TRADE_UPDATE",
            "E": 1733000000000,
            "o": {"s": "BTCUSDT", "i": "991", "c": "ax-1", "S": "BUY", "X": "FILLED", "z": "0.05", "ap": "52100.5", "m": True},
        },
    )
    assert len(bn_order) == 1 and isinstance(bn_order[0], OrderFillEvent)
    assert bn_order[0].status == "FILLED" and bn_order[0].is_maker is True

    by_pos = parse_private_ws_event(
        "bybit",
        {
            "topic": "position",
            "creationTime": 1733000001000,
            "data": [{"symbol": "ETHUSDT", "side": "Sell", "size": "1.5", "entryPrice": "2500.0", "unrealisedPnl": "42.5"}],
        },
    )
    assert len(by_pos) == 1 and isinstance(by_pos[0], PositionSyncEvent)
    assert by_pos[0].side == "SHORT" and by_pos[0].quantity == 1.5

    okx_ord = parse_private_ws_event(
        "okx",
        {
            "arg": {"channel": "orders"},
            "data": [{"instId": "SOL-USDT-SWAP", "ordId": "ok-7", "clOrdId": "c7", "side": "buy", "state": "filled", "accFillSz": "10", "avgPx": "65.2", "execType": "M"}],
        },
    )
    assert len(okx_ord) == 1 and isinstance(okx_ord[0], OrderFillEvent)
    assert okx_ord[0].symbol == "SOLUSDT" and okx_ord[0].is_maker is True


def test_private_exec_sync_manager_fill_ack_and_dynamic_stop_replace() -> None:
    mgr = PrivateExecutionSyncManager("binance")
    mgr.register_pending_order("ord-1", symbol="BTCUSDT", side="BUY", qty=0.05)
    assert "ord-1" in mgr.pending_orders

    ev = OrderFillEvent("binance", "BTCUSDT", "ord-1", "c1", "BUY", "FILLED", 0.05, 52000.0, True, 1733000000000)
    mgr.ingest_event(ev)
    assert "ord-1" not in mgr.pending_orders
    assert "ord-1" in mgr.confirmed_fills

    # 第一次挂止损 + 触发保本上移时自动撤销旧止损并重挂新价
    ad = _DummyAdapter()
    r1 = mgr.sync_dynamic_stop_order(ad, symbol="BTCUSDT", position_side="LONG", quantity=0.05, new_stop_price=51000.0)
    assert r1["ok"] is True and r1["canceled_old"] is False and r1["new_order_id"] == "stop-101"

    r2 = mgr.sync_dynamic_stop_order(ad, symbol="BTCUSDT", position_side="LONG", quantity=0.05, new_stop_price=52250.0)
    assert r2["ok"] is True and r2["canceled_old"] is True and r2["new_order_id"] == "stop-102"
    assert ad.canceled == [("BTCUSDT", "stop-101")]
    assert ad.placed[-1]["stop_price"] == 52250.0 and ad.placed[-1]["reduce_only"] is True


def test_position_reconciler_detects_all_drifts_and_triggers_kill_switch(tmp_path: Path) -> None:
    kill_p = tmp_path / "KILL_SWITCH"
    rec = ExchangePositionReconciler(qty_rel_tol=0.02, engage_kill_on_critical=True, kill_switch_path=kill_p)

    # 1) 完全一致时不报警
    ok_res = rec.reconcile(
        {"BTCUSDT": {"side": "LONG", "quantity": 0.10}},
        {"BTCUSDT": {"side": "LONG", "quantity": 0.1005}},
    )
    assert ok_res["in_sync"] is True and not kill_p.exists()

    # 2) 同时存在幽灵本地仓、孤儿交易所仓、方向反向 -> 全部检出并自动拉闸 KILL_SWITCH
    bad_res = rec.reconcile(
        {
            "BTCUSDT": {"side": "LONG", "quantity": 0.10},  # ghost
            "ETHUSDT": {"side": "LONG", "quantity": 1.0},  # side mismatch
        },
        {
            "ETHUSDT": {"side": "SHORT", "quantity": 1.0},
            "SOLUSDT": {"side": "LONG", "quantity": 10.0},  # orphan
        },
    )
    assert bad_res["in_sync"] is False
    dtypes = {d["drift_type"] for d in bad_res["drifts"]}
    assert dtypes == {"GHOST_LOCAL_POSITION", "ORPHAN_EXCHANGE_POSITION", "SIDE_MISMATCH"}
    assert bad_res["kill_switch_triggered"] is True
    assert kill_p.exists()


def test_signed_control_channel_hmac_anti_tamper_and_anti_replay() -> None:
    ch = SignedControlChannel("super-secret-cloud-tunnel-key-2026", max_skew_s=30.0)
    t0 = 1_733_000_000_000
    env = ch.sign("ENGAGE_KILL", {"reason": "latency spike"}, now_ms=t0)

    # 1) 正常验签通过
    ok, msg = ch.verify(env, now_ms=t0 + 2000)
    assert ok is True and msg == "ok"

    # 2) 重放同一信封立即拦截
    ok_rep, msg_rep = ch.verify(env, now_ms=t0 + 3000)
    assert ok_rep is False and msg_rep == "replay_nonce_detected"

    # 3) 篡改 payload 立即拦截
    env2 = ch.sign("PUSH_CONFIG", {"half_risk_r": 1.2}, now_ms=t0 + 4000)
    env2["payload"]["half_risk_r"] = 9.9
    ok_tamper, msg_tamper = ch.verify(env2, now_ms=t0 + 5000)
    assert ok_tamper is False and msg_tamper == "invalid_hmac_signature"

    # 4) 过期时间戳立即拦截
    env3 = ch.sign("PING", {}, now_ms=t0)
    ok_old, msg_old = ch.verify(env3, now_ms=t0 + 60_000)
    assert ok_old is False and "timestamp_skew_exceeded" in msg_old
