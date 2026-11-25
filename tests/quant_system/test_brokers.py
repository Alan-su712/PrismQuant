"""PaperBroker 撮合/持久化 与 LiveBroker/SchwabClient 假客户端全链路测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quant_system.broker.base import BrokerError, Quote
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.paper_broker import PaperBroker
from quant_system.broker.schwab_client import RateLimiter, SchwabClient


def test_paper_broker_fill_fractional_cancel_and_reload(tmp_path: Path):
    now = datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc)
    ledger = tmp_path / "ledger.json"
    pb = PaperBroker(ledger, initial_capital=100.0, clock=lambda: now)

    # 提交碎股买单
    oid = pb.submit_limit("NVDA", "BUY", 0.4, 125.0)
    assert len(pb.open_orders()) == 1
    assert pb.available_cash() == 50.0

    # 首次 sync 报价 ask <= limit -> 按 ask 成交
    quotes = {"NVDA": Quote("NVDA", 124.90, 124.95, 124.92, now)}
    pb.sync(quotes)
    assert len(pb.open_orders()) == 0
    assert pb.positions()["NVDA"].quantity == 0.4
    assert abs(pb.cash() - (100.0 - 0.4 * 124.95)) < 1e-4

    # 重新加载账本验证持久化恢复
    pb2 = PaperBroker(ledger, initial_capital=100.0, clock=lambda: now)
    assert pb2.positions()["NVDA"].quantity == 0.4
    assert len(pb2.fills()) == 1

    # 未成交挂单 2 个循环后自动撤单
    oid2 = pb2.submit_limit("SPY", "BUY", 0.1, 400.0)
    assert oid2
    far_q = {"SPY": Quote("SPY", 500.0, 500.10, 500.05, now), "NVDA": quotes["NVDA"]}
    pb2.sync(far_q)
    assert len(pb2.open_orders()) == 1
    pb2.sync(far_q)
    assert len(pb2.open_orders()) == 0

    # 卖出持仓平仓
    pb2.submit_limit("NVDA", "SELL", 0.4, 125.0)
    pb2.sync({"NVDA": Quote("NVDA", 125.50, 125.60, 125.55, now)})
    assert "NVDA" not in pb2.positions()
    assert pb2.cash() > 100.0


class _Resp:
    def __init__(self, status_code: int, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        return self._payload


class _FakeRawSchwab:
    def __init__(self):
        self.accounts = [{"accountNumber": "99991234", "hashValue": "HASH1234"}]
        self.cash = 100.0
        self.positions = []
        self.orders = []
        self.order_queries = []
        self.placed_specs = []
        self.force_status = None

    def get_quotes(self, symbols):
        if self.force_status:
            return _Resp(self.force_status)
        return _Resp(200, {
            s: {"quote": {"bidPrice": 99.99, "askPrice": 100.01, "lastPrice": 100.0, "quoteTime": 1700000000000}}
            for s in symbols
        })

    def get_account_numbers(self):
        return _Resp(200, self.accounts)

    def get_account(self, account_hash, *, fields=None):
        assert account_hash == "HASH1234"
        return _Resp(200, {
            "securitiesAccount": {
                "currentBalances": {"cashAvailableForTrading": self.cash},
                "positions": list(self.positions),
            }
        })

    def get_orders_for_account(self, account_hash, *, max_results=None, from_entered_datetime=None, to_entered_datetime=None, status=None):
        self.order_queries.append((from_entered_datetime, to_entered_datetime))
        return _Resp(200, list(self.orders))

    def place_order(self, account_hash, order_spec):
        self.placed_specs.append(order_spec)
        return _Resp(201, headers={"Location": f"/trader/v1/accounts/{account_hash}/orders/778899"})

    def cancel_order(self, order_id, account_hash):
        return _Resp(200)


class _FastLimiter(RateLimiter):
    def acquire(self) -> None:
        return


def test_schwab_client_and_live_broker_guards(tmp_path: Path):
    raw = _FakeRawSchwab()
    now = datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc)
    client = SchwabClient(client_factory=lambda: raw, rate_limiter=_FastLimiter(), clock=lambda: now)

    # 401/429 错误分类
    raw.force_status = 401
    with pytest.raises(BrokerError) as exc_auth:
        client.quotes(["SPY"])
    assert exc_auth.value.category == "auth"
    raw.force_status = None

    # 多个账户拒绝
    raw.accounts = [
        {"accountNumber": "1111", "hashValue": "H1"},
        {"accountNumber": "2222", "hashValue": "H2"},
    ]
    with pytest.raises(BrokerError) as exc_multi:
        client.single_account_hash()
    assert exc_multi.value.category == "rejected"
    raw.accounts = [{"accountNumber": "99991234", "hashValue": "HASH1234"}]

    # LiveBroker 初始化与下单（验证 spec 与 from/to 参数）
    lb = LiveBroker(client, ledger_path=tmp_path / "live_ledger.json", clock=lambda: now)
    lb.sync()
    assert len(raw.order_queries) == 1
    assert raw.order_queries[0][0] is not None and raw.order_queries[0][1] is not None
    assert (raw.order_queries[0][1] - raw.order_queries[0][0]) == timedelta(days=60, minutes=5)

    # 模拟下单后即刻成交：账户持仓更新为 0.5 股 SPY
    def _place_and_fill(account_hash, order_spec):
        raw.placed_specs.append(order_spec)
        raw.positions = [{"longQuantity": 0.5, "averagePrice": 100.0, "marketValue": 50.0, "instrument": {"symbol": "SPY"}}]
        return _Resp(201, headers={"Location": f"/trader/v1/accounts/{account_hash}/orders/889900"})

    raw.place_order = _place_and_fill
    oid = lb.submit_limit("SPY", "BUY", 0.5, 100.05)
    assert oid == "889900"
    spec = raw.placed_specs[-1]
    assert spec["orderType"] == "LIMIT"
    assert spec["session"] == "NORMAL"
    assert spec["duration"] == "DAY"
    assert spec["orderLegCollection"][0]["quantity"] == 0.5
    assert spec["orderLegCollection"][0]["instrument"]["assetType"] == "EQUITY"

    # 验证 LiveBroker 当日盈亏追踪与当日止损屏蔽记录
    raw.cash = 42.0
    lb.sync()
    assert lb.daily_pnl() == -8.0
    lb.mark_stopped_out("SPY")
    assert "SPY" in lb.stopped_out_symbols()

    # 若远端突然出现未记录的持仓（例如网页手动改动），必须阻断停机
    raw.positions.append({"longQuantity": 1.0, "averagePrice": 400.0, "instrument": {"symbol": "QQQ"}})
    with pytest.raises(BrokerError) as exc_blk:
        lb.sync()
    assert exc_blk.value.category == "blocked"
    assert lb.is_blocked() is True


def test_schwab_client_resets_stale_session_on_connect_error(monkeypatch):
    from quant_system.broker import schwab_oauth

    class _ConnectError(OSError):
        pass

    good_raw = _FakeRawSchwab()
    state = {"resets": 0, "calls": 0}

    class _StaleRaw:
        def get_quotes(self, _symbols):
            state["calls"] += 1
            raise _ConnectError("stale pool")

    def _fake_client():
        return _StaleRaw() if state["resets"] == 0 else good_raw

    def _fake_reset():
        state["resets"] += 1

    monkeypatch.setattr(schwab_oauth, "client", _fake_client)
    monkeypatch.setattr(schwab_oauth, "reset_client", _fake_reset)

    cli = SchwabClient(rate_limiter=_FastLimiter(), sleep_fn=lambda _s: None)
    out = cli.quotes(["SPY"])
    assert state["resets"] == 1
    assert state["calls"] == 1
    assert out["SPY"].last == 100.0
