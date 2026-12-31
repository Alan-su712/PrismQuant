from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from quant_system.broker.base import BrokerError, OpenOrder, Position
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.schwab_client import RateLimiter, SchwabClient
from quant_system.prism_core.alpha_x.crypto_runner import _reconcile_crypto_pending_intent
from quant_system.venues.perps.base import (
    PERP_TERMINAL_ORDER_STATUSES,
    is_protective_order_record,
    normalize_open_order_record,
)
from quant_system.venues.perps.bybit_perp import BybitOmniAdapter


NOW = datetime(2026, 11, 29, 15, 0, tzinfo=timezone.utc)


def test_round3_protective_classifier_requires_explicit_reduce_only_evidence() -> None:
    """条件触发类型本身绝不等于保护单，否则 KILL 会漏撤普通开仓条件单。"""
    conditional = {
        "symbol": "SOLUSDT",
        "orderId": "C-1",
        "clientOrderId": "COND-1",
        "side": "BUY",
        "type": "STOP_MARKET",
        "stopOrderType": "Stop",
        "isTrigger": True,
        "reduceOnly": False,
        "closePosition": False,
        "status": "NEW",
    }
    assert is_protective_order_record(conditional) is False
    norm = normalize_open_order_record(
        venue="bybit", symbol="SOLUSDT", order_id="C-1", client_order_id="COND-1",
        side="BUY", order_type="STOP", status="NEW", reduce_only=False,
        close_position=False, reduce_only_unknown=True,
    )
    assert norm["reduce_only"] is False
    assert is_protective_order_record(norm) is False
    assert is_protective_order_record({"isTrigger": True, "reduceOnly": True}) is True
    assert is_protective_order_record({"closePosition": True}) is True
    assert "NOT_FOUND" not in PERP_TERMINAL_ORDER_STATUSES


def test_round3_bybit_list_open_orders_paginates_all_pages() -> None:
    """Bybit 一页只有 50 条；未穷尽分页会让 KILL 把剩余开仓单误判为空。"""
    adapter = object.__new__(BybitOmniAdapter)
    calls: list[dict[str, Any]] = []

    def fake_signed(method: str, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert method == "GET" and path == "/v5/order/realtime"
        assert params is not None
        calls.append(dict(params))
        if not params.get("cursor"):
            return {
                "list": [{"orderId": "P1", "orderLinkId": "CID1", "symbol": "BTCUSDT", "side": "Buy", "orderType": "Limit", "status": "New"}],
                "nextPageCursor": "page-2",
            }
        return {
            "list": [{"orderId": "P2", "orderLinkId": "CID2", "symbol": "ETHUSDT", "side": "Sell", "orderType": "Limit", "status": "New"}],
            "nextPageCursor": "",
        }

    adapter._signed_request = fake_signed  # type: ignore[method-assign]
    rows = adapter.list_open_orders()
    assert [r["order_id"] for r in rows] == ["P1", "P2"]
    assert len(calls) == 2 and "cursor" not in calls[0] and calls[1]["cursor"] == "page-2"

    def repeat_cursor(_method: str, _path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"list": [], "nextPageCursor": "same"}

    adapter._signed_request = repeat_cursor  # type: ignore[method-assign]
    with pytest.raises(Exception):
        adapter.list_open_orders()


class _FSM:
    def __init__(self, *, with_position: bool = False) -> None:
        self.state: dict[str, Any] = {"positions": {}, "pending_live_intents": {}, "wallet_balance_usd": 100.0}
        if with_position:
            self.state["positions"]["SOLUSDT"] = {"symbol": "SOLUSDT", "entry_fee_usd": 0.02, "notional_usd": 20.0}
        self.saved = 0

    def save(self) -> None:
        self.saved += 1


def _intent(**over: Any) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "symbol": "SOLUSDT", "client_order_id": "AXCID-ORDER", "status": "UNKNOWN",
        "side": "BUY", "venue": "binance", "quantity": 0.5,
        "baseline_position_known": True, "baseline_position_long": 0.0, "baseline_position_short": 0.0,
    }
    rec.update(over)
    return rec


def test_round3_crypto_not_found_is_never_terminal_proof_and_keeps_pending() -> None:
    """P0: 查无此单/NOT_FOUND 仅表示索引未命中，绝不能清意图回滚后放任迟到成交。"""
    fsm = _FSM(with_position=True)
    intent = _intent()
    fsm.state["pending_live_intents"]["SOLUSDT"] = intent
    calls = {"flatten": 0, "reduce": 0}

    class _GhostAdapter:
        def get_entry_order_status(self, symbol: str, **kw: Any) -> dict[str, Any]:
            return {"found": False, "terminal": True, "status": "NOT_FOUND"}

        def list_open_orders(self, symbol: str | None = None) -> list[Any]:
            return []

        def account_summary(self) -> dict[str, Any]:
            return {"status": "ready", "positions": []}

        def flatten_position(self, symbol: str) -> dict[str, Any]:
            calls["flatten"] += 1
            return {"ack": "filled"}

        def reduce_position(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            calls["reduce"] += 1
            return {"ack": "filled"}

    ok = _reconcile_crypto_pending_intent(
        _GhostAdapter(), fsm, "SOLUSDT", intent, rt_cfg=SimpleNamespace(),
        live_executions=[], live_errors=[], step_events=[],
    )
    assert ok is False
    assert fsm.state["pending_live_intents"]["SOLUSDT"]["status"] == "UNKNOWN"
    assert "SOLUSDT" in fsm.state["positions"]
    assert calls == {"flatten": 0, "reduce": 0}


def test_round3_crypto_reconcile_cancels_only_owned_entry_and_preserves_manual_order() -> None:
    fsm = _FSM()
    intent = _intent(baseline_position_long=1.0, side="LONG", entry_price=100.)
    fsm.state["pending_live_intents"]["SOLUSDT"] = intent
    initial = [
        {"symbol": "SOLUSDT", "order_id": "TARGET-1", "client_order_id": "AXCID-ORDER", "side": "BUY", "status": "NEW", "type": "LIMIT", "reduceOnly": False,
         "quantity": .5, "price": 100., "filled_quantity": 0.},
        {"symbol": "SOLUSDT", "order_id": "MANUAL-1", "client_order_id": "HUMANCID", "side": "BUY", "status": "NEW", "type": "LIMIT", "reduceOnly": False},
    ]
    cancelled: list[str] = []

    class _ScopeAdapter:
        def __init__(self) -> None:
            self.remote = [dict(x) for x in initial]
            self.gone: list[dict[str, Any]] = []

        def get_entry_order_status(self, symbol: str, **kw: Any) -> dict[str, Any]:
            cid = kw.get("client_order_id")
            oid = kw.get("order_id")
            for o in self.remote:
                if (cid and o["client_order_id"] == cid) or (oid and o["order_id"] == oid):
                    return {"found": True, **o}
            for o in self.gone:
                if (cid and o["client_order_id"] == cid) or (oid and o["order_id"] == oid):
                    return {**o, "found": True, "status": "CANCELED"}
            return {"found": False, "status": "NOT_FOUND"}

        def list_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
            return [dict(o) for o in self.remote]

        def cancel_open_entry_order(self, symbol: str, **kw: Any) -> dict[str, Any]:
            cid = kw.get("client_order_id")
            oid = kw.get("order_id")
            hit = [o for o in self.remote if (cid and o["client_order_id"] == cid) or (oid and o["order_id"] == oid)]
            for o in hit:
                self.gone.append(o)
                self.remote.remove(o)
                cancelled.append(str(o["order_id"]))
            return {"status": "CANCELED", "order_id": oid or "", "client_order_id": cid or ""}

        def account_summary(self) -> dict[str, Any]:
            return {"status": "ready", "positions": [{"symbol": "SOLUSDT", "quantity": 1.0, "side": "LONG"}]}

        def flatten_position(self, symbol: str) -> dict[str, Any]:
            raise AssertionError("不得整标的清仓，必须按基线增量处理")

    ad = _ScopeAdapter()
    ok = _reconcile_crypto_pending_intent(
        ad, fsm, "SOLUSDT", intent, rt_cfg=SimpleNamespace(),
        live_executions=[], live_errors=[], step_events=[],
    )
    assert ok is True
    assert cancelled == ["TARGET-1"]
    assert [o["order_id"] for o in ad.remote] == ["MANUAL-1"]
    assert not fsm.state["pending_live_intents"]


def test_round3_live_broker_cancel_releases_state_lock_during_client_call(tmp_path: Any) -> None:
    entered = threading.Event()
    release = threading.Event()

    class _SlowCancelClient:
        market_track = "us_equity"

        def account_snapshot(self, _h: str | None = None) -> tuple[str, float, dict[str, Any]]:
            return "H1", 20_000.0, {}

        def open_orders(self, _h: str, now: Any = None) -> list[OpenOrder]:
            return []

        def get_order_status(self, _h: str, _oid: str) -> tuple[str, float]:
            return "CANCELED", 0.0

        def cancel(self, _h: str, _oid: str) -> None:
            entered.set()
            assert release.wait(timeout=5.0)

    lb = LiveBroker(_SlowCancelClient(), ledger_path=tmp_path / "live_round3.json", clock=lambda: NOW)
    lb.sync()
    worker = threading.Thread(target=lb.cancel, args=("SLOW-OID",), daemon=True)
    worker.start()
    try:
        assert entered.wait(timeout=2.0)
        done = threading.Event()
        Thread = threading.Thread(target=lambda: (lb.cash(), done.set()), daemon=True)
        Thread.start()
        assert done.wait(timeout=0.7), "网络撤单期间状态锁不得阻塞其他状态读取/保护性 SELL"
    finally:
        release.set()
        worker.join(timeout=3.0)
    assert not worker.is_alive()


def test_round3_us_kill_snapshot_merges_local_pending_and_intent_placeholder() -> None:
    from quant_system.engine.runner import TradingRunner

    make = lambda oid, side: OpenOrder(oid, "QQQ", side, 1.0, 0.0, 100.0, "WORKING", NOW)  # noqa: E731

    class _Broker:
        def __init__(self) -> None:
            self.views = [make("PENDING-1", "BUY"), make("INTENT:CID-1", "BUY"), make("SELL-PROT", "SELL")]
            self.cancelled: list[str] = []

        def refresh_open_orders(self) -> list[OpenOrder]:
            return []

        def open_orders(self) -> list[OpenOrder]:
            return list(self.views)

        def cancel(self, oid: str) -> None:
            self.cancelled.append(oid)
            self.views = [o for o in self.views if o.order_id != oid]

    class _Journal:
        def record(self, *args: Any, **kwargs: Any) -> None:
            pass

    runner = object.__new__(TradingRunner)
    runner.broker = _Broker()
    runner.journal = _Journal()
    runner.mode = "live"
    runner._clock = lambda: NOW
    runner._kill_cancel_verified = False
    ok, visible = runner._fetch_real_open_orders_for_kill()
    assert ok is True
    assert {o.order_id for o in visible} == {"PENDING-1", "INTENT:CID-1", "SELL-PROT"}
    n = runner.cancel_open_buy_orders_on_kill(max_attempts=1)
    assert n == 1
    assert runner.broker.cancelled == ["PENDING-1"]
    assert any(o.order_id == "SELL-PROT" for o in runner.broker.views)
    assert runner._kill_cancel_verified is False, "仍有 INTENT 占位时绝不能缓存清空状态"


def test_p0_3_concurrent_slow_sync_vs_submit_limit_no_false_block_or_double_count(tmp_path: Path) -> None:
    """P0-3: 并发慢 sync() 与 submit_limit() 不得误触发 _block()、不得改写 inflight SUBMITTING 为 UNKNOWN、不得双计 orders_by_day。"""
    slow_entered = threading.Event()
    slow_release = threading.Event()
    place_entered = threading.Event()
    place_release = threading.Event()

    class _ConcurrentClient:
        market_track = "us_equity"

        def __init__(self) -> None:
            self._lock = threading.Lock()
            self.snapshot_calls = 0
            self.positions: dict[str, Position] = {}
            self.orders: list[OpenOrder] = []
            self.status_map: dict[str, tuple[str, float]] = {}

        def account_snapshot(self, _h: str | None = None) -> tuple[str, float, dict[str, Position]]:
            with self._lock:
                self.snapshot_calls += 1
                call_no = self.snapshot_calls
                pos_copy = dict(self.positions)
            if call_no == 2:
                # 模拟后台慢 sync() 拿到下单前的旧空仓快照后阻塞
                slow_entered.set()
                assert slow_release.wait(timeout=5.0)
            return "H1", 20_000.0, pos_copy

        def open_orders(self, _h: str, now: Any = None) -> list[OpenOrder]:
            with self._lock:
                return list(self.orders)

        def get_order_status(self, _h: str, oid: str) -> tuple[str, float]:
            with self._lock:
                return self.status_map.get(oid, ("WORKING", 0.0))

        def place_limit(self, _h: str, sym: str, side: str, qty: float, px: float, **_kw: Any) -> str:
            # 模拟交易所已瞬间成交，但 HTTP 响应仍在途
            with self._lock:
                self.positions[sym] = Position(sym, qty, px, qty * px)
                self.status_map["ORD-CONC-1"] = ("FILLED", qty)
            place_entered.set()
            assert place_release.wait(timeout=5.0)
            return "ORD-CONC-1"

    cli = _ConcurrentClient()
    lb = LiveBroker(cli, ledger_path=tmp_path / "conc_live.json", clock=lambda: NOW)
    lb.sync()  # call 1: 初始化账本

    slow_err: list[BaseException] = []

    def _run_slow_sync() -> None:
        try:
            lb.sync()  # call 2: 拿到旧快照后暂停
        except BaseException as exc:  # noqa: BLE001
            slow_err.append(exc)

    slow_th = threading.Thread(target=_run_slow_sync, daemon=True)
    slow_th.start()
    assert slow_entered.wait(timeout=2.0)

    submit_out: list[str] = []
    submit_err: list[BaseException] = []

    def _run_submit() -> None:
        try:
            submit_out.append(lb.submit_limit("SPY", "BUY", 2.0, 500.0, client_intent_id="CID-INFLIGHT-1"))
        except BaseException as exc:  # noqa: BLE001
            submit_err.append(exc)

    sub_th = threading.Thread(target=_run_submit, daemon=True)
    sub_th.start()
    assert place_entered.wait(timeout=2.0)

    # 在 place_limit 仍在途（且交易所已瞬时成交）时执行一次并发 sync()：
    # 必须跳过 inflight cid（绝不改写为 UNKNOWN），且不得误判持仓不一致而 _block()！
    lb.sync()
    assert lb.is_blocked() is False
    assert lb._ledger["pending_intents"]["CID-INFLIGHT-1"]["status"] == "SUBMITTING"  # noqa: SLF001

    # 放行 place_limit 完成，再放行早先拿了旧快照的慢 sync()
    place_release.set()
    sub_th.join(timeout=3.0)
    assert not submit_err
    assert submit_out == ["ORD-CONC-1"]

    slow_release.set()
    slow_th.join(timeout=3.0)
    assert not slow_err
    assert lb.is_blocked() is False
    assert lb.positions()["SPY"].quantity == pytest.approx(2.0)
    assert lb.orders_today() == 1
    assert lb._ledger["pending_intents"] == {}  # noqa: SLF001


def test_p0_3_native_cid_none_never_adopts_manual_order_and_missing_entered_time(tmp_path: Path) -> None:
    """P0-3: 原生 get_order_by_client_id 返回 None 时绝不跌落模糊匹配误认手动单；缺 enteredTime 绝不排在真实新单之前。"""

    class _NativeCidClient:
        market_track = "us_equity"

        def __init__(self) -> None:
            self.fuzzy_called = 0

        def account_snapshot(self, _h: str | None = None) -> tuple[str, float, dict[str, Position]]:
            return "H1", 20_000.0, {}

        def open_orders(self, _h: str, now: Any = None) -> list[OpenOrder]:
            # 盘面上恰好存在一条同标的/方向/数量/价格的手动挂单
            return [OpenOrder("MANUAL-999", "SPY", "BUY", 2.0, 0.0, 500.0, "WORKING", NOW)]

        def get_order_by_client_id(self, _cid: str) -> dict[str, Any] | None:
            return None

        def find_recent_matching_order(self, *_args: Any, **_kwargs: Any) -> dict[str, Any] | None:
            self.fuzzy_called += 1
            return {
                "order_id": "MANUAL-999",
                "symbol": "SPY",
                "side": "BUY",
                "quantity": 2.0,
                "filled_quantity": 0.0,
                "limit_price": 500.0,
                "status": "WORKING",
            }

    cli = _NativeCidClient()
    lb = LiveBroker(cli, ledger_path=tmp_path / "native_cid.json", clock=lambda: NOW)
    lb.sync()
    lb._ledger["pending_intents"]["PQ-NATIVE-1"] = {  # noqa: SLF001
        "client_intent_id": "PQ-NATIVE-1",
        "symbol": "SPY",
        "side": "BUY",
        "quantity": 2.0,
        "limit_price": 500.0,
        "status": "UNKNOWN",
        "created_at": NOW.isoformat(),
        "known_order_ids": [],
    }
    lb._save()  # noqa: SLF001
    lb.sync()
    assert cli.fuzzy_called == 0
    assert "MANUAL-999" not in lb._ledger["pending_orders"]  # noqa: SLF001
    assert lb._ledger["pending_intents"]["PQ-NATIVE-1"]["status"] == "UNKNOWN"  # noqa: SLF001
    assert lb._ledger["pending_intents"]["PQ-NATIVE-1"]["last_lookup_outcome"] == "not_found"  # noqa: SLF001

    # SchwabClient.find_recent_matching_order: 缺少 enteredTime 绝不赋 now_ref
    class _Resp:
        status_code = 200
        headers: dict[str, str] = {}

        def __init__(self, payload: Any) -> None:
            self._payload = payload

        def json(self) -> Any:
            return self._payload

    class _FastLimiter(RateLimiter):
        def acquire(self) -> None:
            return

    rows_box: list[list[dict[str, Any]]] = [
        [
            {
                "orderId": "OLD-NO-TS",
                "status": "WORKING",
                "quantity": 2.0,
                "filledQuantity": 0.0,
                "price": 500.0,
                "enteredTime": "",
                "orderLegCollection": [{"instruction": "BUY", "quantity": 2.0, "instrument": {"symbol": "SPY"}}],
            },
            {
                "orderId": "RECENT-OK",
                "status": "WORKING",
                "quantity": 2.0,
                "filledQuantity": 0.0,
                "price": 500.0,
                "enteredTime": (NOW - timedelta(seconds=10)).isoformat(),
                "orderLegCollection": [{"instruction": "BUY", "quantity": 2.0, "instrument": {"symbol": "SPY"}}],
            },
        ]
    ]

    class _RawSchwab:
        def get_orders_for_account(self, _h: str, **_kw: Any) -> _Resp:
            return _Resp(rows_box[0])

    sc = SchwabClient(client_factory=lambda: _RawSchwab(), rate_limiter=_FastLimiter(), clock=lambda: NOW)
    # 无 since 时：有效 enteredTime 的 RECENT-OK 必须排在缺失 enteredTime 的 OLD-NO-TS 之前
    hit = sc.find_recent_matching_order("H1", symbol="SPY", side="BUY", qty=2.0, limit_price=500.0, since=None, now=NOW)
    assert hit is not None and hit["order_id"] == "RECENT-OK"

    # 提供 since 且只有缺失 enteredTime 的行时：必须跳过返回 None
    rows_box[0] = [rows_box[0][0]]
    miss = sc.find_recent_matching_order(
        "H1", symbol="SPY", side="BUY", qty=2.0, limit_price=500.0, since=NOW - timedelta(seconds=20), now=NOW
    )
    assert miss is None


def test_p0_4_canceled_zero_fill_rejects_ghost_position_and_fill_grace_from_detected_at(tmp_path: Path) -> None:
    """P0-4: CANCELED(filled=0) 绝不洗白外部幽灵持仓；静置 >60s 后成交的订单按 fill_detected_at 享有 30s 宽限。"""
    now_ref = [NOW]

    class _GhostClient:
        market_track = "us_equity"

        def __init__(self) -> None:
            self.positions: dict[str, Position] = {}
            self.open: list[OpenOrder] = []
            self.status: dict[str, tuple[str, float]] = {}

        def account_snapshot(self, _h: str | None = None) -> tuple[str, float, dict[str, Position]]:
            return "H1", 20_000.0, dict(self.positions)

        def open_orders(self, _h: str, now: Any = None) -> list[OpenOrder]:
            return list(self.open)

        def get_order_status(self, _h: str, oid: str) -> tuple[str, float]:
            return self.status[oid]

        def place_limit(self, _h: str, sym: str, side: str, qty: float, px: float, **_kw: Any) -> str:
            oid = f"OID-{len(self.status) + 1}"
            self.open.append(OpenOrder(oid, sym, side, qty, 0.0, px, "WORKING", now_ref[0]))
            self.status[oid] = ("WORKING", 0.0)
            return oid

    # 1) CANCELED (filled=0) + 外部幽灵持仓 3 股 -> 必须 _block() 绝不洗白！
    cli_ghost = _GhostClient()
    lb_ghost = LiveBroker(cli_ghost, ledger_path=tmp_path / "ghost.json", clock=lambda: now_ref[0])
    lb_ghost.sync()
    oid_c = lb_ghost.submit_limit("SPY", "BUY", 5.0, 500.0)
    cli_ghost.open.clear()
    cli_ghost.status[oid_c] = ("CANCELED", 0.0)
    cli_ghost.positions["SPY"] = Position("SPY", 3.0, 500.0, 1500.0)
    with pytest.raises(BrokerError) as exc_ghost:
        lb_ghost.sync()
    assert exc_ghost.value.category == "blocked"
    assert lb_ghost.is_blocked() is True

    # 2) 挂单静置 65s 后成交，/accounts 延迟 20s 才同步：从 fill_detected_at 享有 30s 宽限，绝不提前丢单或 _block()
    cli_lag = _GhostClient()
    lb_lag = LiveBroker(cli_lag, ledger_path=tmp_path / "lag.json", clock=lambda: now_ref[0])
    lb_lag.sync()
    oid_f = lb_lag.submit_limit("NVDA", "BUY", 4.0, 130.0)

    # 推进 65s（远超 30s submitted_at），订单此时刚 FILLED，但 /accounts 仍为 0 股
    now_ref[0] = NOW + timedelta(seconds=65)
    cli_lag.open.clear()
    cli_lag.status[oid_f] = ("FILLED", 4.0)
    lb_lag.sync()
    assert lb_lag.is_blocked() is False
    assert oid_f in lb_lag._ledger["pending_orders"]  # noqa: SLF001
    detected_iso = lb_lag._ledger["pending_orders"][oid_f]["fill_detected_at"]  # noqa: SLF001
    assert detected_iso == (NOW + timedelta(seconds=65)).isoformat()

    # 再过 20s（距 fill_detected_at 仅 20s < 30s），/accounts 仍延迟为 0 -> 继续宽限等待
    now_ref[0] = NOW + timedelta(seconds=85)
    lb_lag.sync()
    assert lb_lag.is_blocked() is False
    assert oid_f in lb_lag._ledger["pending_orders"]  # noqa: SLF001

    # 再过 5s（距 fill_detected_at 25s），/accounts 追平为 4 股 -> 正常结算清除 pending
    now_ref[0] = NOW + timedelta(seconds=90)
    cli_lag.positions["NVDA"] = Position("NVDA", 4.0, 130.0, 520.0)
    lb_lag.sync()
    assert lb_lag.is_blocked() is False
    assert oid_f not in lb_lag._ledger["pending_orders"]  # noqa: SLF001
    assert lb_lag._ledger["positions"]["NVDA"] == pytest.approx(4.0)  # noqa: SLF001


def test_p0_4_protective_sell_allowed_despite_unresolved_buy_intent(tmp_path: Path) -> None:
    """P0-4: 同标的未决 BUY 意图或不确定 BUY 挂单只阻断 BUY，绝不阻断保护性 SELL 止损出场。"""

    class _ProtSellClient:
        market_track = "us_equity"

        def __init__(self) -> None:
            self.positions: dict[str, Position] = {"AAPL": Position("AAPL", 10.0, 200.0, 2000.0)}
            self.placed: list[tuple[str, str, float]] = []

        def account_snapshot(self, _h: str | None = None) -> tuple[str, float, dict[str, Position]]:
            return "H1", 20_000.0, dict(self.positions)

        def open_orders(self, _h: str, now: Any = None) -> list[OpenOrder]:
            return []

        def get_order_status(self, _h: str, _oid: str) -> tuple[str, float]:
            return "WORKING", 0.0

        def place_limit(self, _h: str, sym: str, side: str, qty: float, _px: float, **_kw: Any) -> str:
            self.placed.append((sym, side, qty))
            return f"ORD-{len(self.placed)}"

    cli = _ProtSellClient()
    lb = LiveBroker(cli, ledger_path=tmp_path / "prot_sell.json", clock=lambda: NOW)
    lb.sync()

    # 写入一条同标的 AAPL 的未决 BUY 意图
    lb._ledger["pending_intents"]["CID-BUY-1"] = {  # noqa: SLF001
        "client_intent_id": "CID-BUY-1",
        "symbol": "AAPL",
        "side": "BUY",
        "quantity": 2.0,
        "limit_price": 195.0,
        "status": "UNKNOWN",
        "created_at": NOW.isoformat(),
        "known_order_ids": [],
    }
    lb._save()  # noqa: SLF001

    assert "AAPL" in lb.blocked_symbols()
    assert "AAPL" in lb.blocked_symbols(side="BUY")
    assert "AAPL" not in lb.blocked_symbols(side="SELL")

    # BUY 被阻断
    with pytest.raises(BrokerError) as exc_buy:
        lb.submit_limit("AAPL", "BUY", 2.0, 195.0)
    assert exc_buy.value.category == "blocked"
    assert cli.placed == []

    # 保护性 SELL 必须放行！
    sell_oid = lb.submit_limit("AAPL", "SELL", 10.0, 185.0)
    assert sell_oid == "ORD-1"
    assert cli.placed == [("AAPL", "SELL", 10.0)]

    # 而一旦已存在未确认终态的 SELL 挂单，重复 SELL 仍会被阻断
    assert "AAPL" in lb.blocked_symbols(side="SELL")
    with pytest.raises(BrokerError) as exc_dup_sell:
        lb.submit_limit("AAPL", "SELL", 10.0, 184.0)
    assert exc_dup_sell.value.category == "blocked"
    assert len(cli.placed) == 1
