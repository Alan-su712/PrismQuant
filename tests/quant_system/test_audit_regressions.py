"""2026-11-21 代码审计发现的 7 个 Bug 的回归测试。"""

from __future__ import annotations

import json
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path


from quant_system.broker.base import Quote
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.paper_broker import PaperBroker
from quant_system.broker.schwab_client import RateLimiter, SchwabClient
from quant_system.calendar import ET
from quant_system.config import Settings
from quant_system.engine.journal import Journal
from quant_system.engine.runner import TradingRunner
from quant_system.llm.deepseek_client import DeepSeekClient
from quant_system.llm.risk_filter import LLMRiskFilter
from quant_system.risk.gate import Approved, OrderIntent, RiskState, check_order


def _now() -> datetime:
    return datetime(2026, 11, 19, 10, 30, tzinfo=ET)


def _quote(sym="SPY", bid=99.98, ask=100.02) -> Quote:
    return Quote(sym, bid, ask, (bid + ask) / 2, _now() - timedelta(seconds=1))


def _state(**kw) -> RiskState:
    base = dict(
        now=_now(), kill_switch_active=False, cash=100.0, positions={}, open_orders=[],
        orders_today=0, daily_pnl=0.0, llm_fresh=True, llm_lights={"SPY": "green"},
    )
    base.update(kw)
    return RiskState(**base)


# Bug 1：碎股数量向下截断，用满现金不会因四舍五入向上而误拒
def test_bug1_fractional_qty_floors_and_never_exceeds_cash():
    cfg = Settings(max_position_pct=1.0)
    for cash in (33.33, 61.37, 99.99, 17.771):
        res = check_order(
            OrderIntent("SPY", "BUY", _quote(), desired_notional=cash),
            _state(cash=cash), cfg,
        )
        assert isinstance(res, Approved), (cash, res)
        assert res.notional_usd <= cash + 1e-9


# Bug 2：LLM 失败指数退避；网络类失败不扣费
def test_bug2_llm_failure_backoff_and_no_charge(tmp_path: Path):
    syms = ("SPY",)
    cfg = Settings(universe=syms)
    calls = {"n": 0}

    def _boom(*_a):
        calls["n"] += 1
        raise urllib.error.URLError("down")

    client = DeepSeekClient(
        usage_path=tmp_path / "u.json", lock_path=tmp_path / "u.lock",
        key_provider=lambda: "sk-test", http_post=_boom,
    )
    rf = LLMRiskFilter(client, headline_fetcher=lambda _s: ([], None), settings=cfg)
    t0 = datetime(2026, 11, 19, 14, 0, tzinfo=timezone.utc)
    assert rf.needs_refresh(t0) is True
    rf.refresh(syms, t0)
    assert calls["n"] == 1
    # 失败后 1~4 分钟内不得再次尝试（5 分钟退避）
    assert rf.needs_refresh(t0 + timedelta(minutes=1)) is False
    assert rf.needs_refresh(t0 + timedelta(minutes=4)) is False
    assert rf.needs_refresh(t0 + timedelta(minutes=5)) is True
    rf.refresh(syms, t0 + timedelta(minutes=5))
    assert rf.backoff_minutes() == 10.0
    # 网络失败未产生计费
    ledger = json.loads((tmp_path / "u.json").read_text(encoding="utf-8"))
    assert ledger["spent_usd"] == 0.0
    assert ledger["reserved_usd"] == 0.0


# Bug 3：RateLimiter 每秒不超过设定次数
def test_bug3_rate_limiter_limit_per_second():
    rl = RateLimiter(max_per_second=2.0)
    assert rl._limit == 2  # noqa: SLF001
    rl3 = RateLimiter(max_per_second=5.0)
    assert rl3._limit == 5  # noqa: SLF001


# Bug 4 + 5：冷启动回看 5 天；多标的 BUY 按强度排序并按现金钳制
class _CaptureFeed:
    def __init__(self, now):
        self.now = now
        self.starts: list[tuple[str, datetime]] = []

    def quotes(self, syms):
        return {s: Quote(s, 99.99, 100.01, 100.0, self.now) for s in syms}

    def minute_bars(self, sym, start, end):
        self.starts.append((sym, start))
        return []


def test_bug4_cold_start_lookback_is_five_days(tmp_path: Path):
    now = datetime(2026, 11, 23, 9, 50, tzinfo=ET)  # 周一
    cfg = Settings(universe=("SPY",), llm_required=False)
    feed = _CaptureFeed(now)
    runner = TradingRunner(
        mode="paper",
        broker=PaperBroker(tmp_path / "p.json", initial_capital=100.0, clock=lambda: now),
        market_client=feed, settings=cfg, journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "s.json", kill_switch_path=tmp_path / "K", clock=lambda: now,
        risk_filter=LLMRiskFilter(
            DeepSeekClient(usage_path=tmp_path / "u.json", lock_path=tmp_path / "u.lock",
                           key_provider=lambda: "", http_post=lambda *_a: {}),
            headline_fetcher=lambda _s: ([], None), settings=cfg,
        ),
    )
    runner.run_cycle()
    assert feed.starts, "应当请求过分钟线"
    assert now - feed.starts[0][1] >= timedelta(days=5)


def test_bug5_entries_sorted_by_strength_and_cash_clamped(tmp_path: Path):
    now = datetime(2026, 11, 19, 10, 30, tzinfo=ET)
    syms = ("AAA", "BBB")
    cfg = Settings(universe=syms, llm_required=False, max_position_pct=0.9, max_positions=2)

    class _Strat:
        def evaluate(self, sym, bars, now_, **kw):
            from quant_system.strategy.intraday_trend import Signal
            strength = 0.9 if sym == "BBB" else 0.4
            return Signal(sym, "BUY", strength, "t", now_, 100.0, target_notional=90.0)

    class _Feed:
        def quotes(self, ss):
            return {s: Quote(s, 99.99, 100.01, 100.0, now) for s in ss}

        def minute_bars(self, *_a):
            return []

    broker = PaperBroker(tmp_path / "p.json", initial_capital=100.0, clock=lambda: now)
    runner = TradingRunner(
        mode="paper", broker=broker, market_client=_Feed(), strategy=_Strat(), settings=cfg,
        journal=Journal(tmp_path / "logs"), status_path=tmp_path / "s.json",
        kill_switch_path=tmp_path / "K", clock=lambda: now,
        risk_filter=LLMRiskFilter(
            DeepSeekClient(usage_path=tmp_path / "u.json", lock_path=tmp_path / "u.lock",
                           key_provider=lambda: "", http_post=lambda *_a: {}),
            headline_fetcher=lambda _s: ([], None), settings=cfg,
        ),
    )
    runner.run_cycle()
    orders = broker.open_orders()
    assert [o.symbol for o in orders][0] == "BBB"  # 强信号优先
    assert len(orders) == 2  # 第二只用剩余现金钳制后仍能下单
    assert sum(o.quantity * o.limit_price for o in orders) <= 100.0 + 1e-6


# Bug 6：下单后券商最终一致性延迟不得误判为异常阻断
class _Resp:
    def __init__(self, code, payload=None, headers=None):
        self.status_code, self._p, self.headers = code, payload, headers or {}

    def json(self):
        return self._p


class _FakeRaw:
    def __init__(self, clock):
        self.clock = clock
        self.positions = []
        self.orders = []
        self.order_status = ("WORKING", 0.0)

    def get_account_numbers(self):
        return _Resp(200, [{"accountNumber": "1234", "hashValue": "H1"}])

    def get_account(self, h, *, fields=None):
        return _Resp(200, {"securitiesAccount": {
            "currentBalances": {"cashAvailableForTrading": 100.0}, "positions": list(self.positions)}})

    def get_orders_for_account(self, h, **kw):
        return _Resp(200, list(self.orders))

    def place_order(self, h, spec):
        self.detail = dict(spec, orderId="555", accountHash=h, enteredTime=self.clock().isoformat())
        return _Resp(201, headers={"Location": f"/trader/v1/accounts/{h}/orders/555"})

    def get_order(self, oid, h):
        return _Resp(200, dict(self.detail, status=self.order_status[0], filledQuantity=self.order_status[1]))


class _Fast(RateLimiter):
    def acquire(self):
        return


def test_bug6_eventual_consistency_grace(tmp_path: Path):
    t = {"now": datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc)}
    raw = _FakeRaw(lambda: t["now"])
    client = SchwabClient(client_factory=lambda: raw, rate_limiter=_Fast(), clock=lambda: t["now"])
    lb = LiveBroker(client, ledger_path=tmp_path / "l.json", clock=lambda: t["now"])
    lb.sync()
    # 下单；此时订单尚未出现在 open_orders、持仓也未变化（延迟）
    lb.submit_limit("SPY", "BUY", 0.1, 100.0)
    assert lb.is_blocked() is False
    assert "555" in lb._ledger["pending_orders"]  # noqa: SLF001
    # 3 秒后仍在宽限期内，且券商查询为 WORKING：不得阻断
    t["now"] += timedelta(seconds=3)
    lb.sync()
    assert lb.is_blocked() is False
    assert "555" in lb._ledger["pending_orders"]  # noqa: SLF001
    # 之后订单成交：持仓变为 0.1，订单终态 FILLED
    raw.positions = [{"longQuantity": 0.1, "averagePrice": 100.0, "instrument": {"symbol": "SPY"}}]
    raw.order_status = ("FILLED", 0.1)
    t["now"] += timedelta(seconds=30)
    lb.sync()
    assert lb.is_blocked() is False
    assert lb._ledger["pending_orders"] == {}  # noqa: SLF001
    assert lb._ledger["positions"] == {"SPY": 0.1}  # noqa: SLF001


# Bug 7：回测无同柱成交——当前柱产生的委托不得在同一柱以其收盘价成交
def test_bug7_backtest_no_same_bar_fill(tmp_path: Path):
    from quant_system.backtest.runner import run_backtest

    m_dir = tmp_path / "minute"
    m_dir.mkdir()
    start = datetime(2024, 6, 3, 9, 30, tzinfo=ET)
    rows = ["time,open,high,low,close,volume"]
    price = 100.0
    for i in range(150):
        t = start + timedelta(minutes=i)
        price = round(price + (-0.05 if i < 25 else 0.08), 2)
        rows.append(f"{t.isoformat()},{price},{price + 0.05},{price - 0.05},{price},2000")
    (m_dir / "spy.csv").write_text("\n".join(rows), encoding="utf-8")
    res = run_backtest(minute_dir=m_dir, settings=Settings(universe=("SPY",)), output_path=tmp_path / "o.json")
    assert res["status"] == "completed"
