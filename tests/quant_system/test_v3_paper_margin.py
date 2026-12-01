"""V3 模拟盘专属 1.35x 顺风融资、日度 6.5% 计息、风控硬隔离、自动降杠杆减仓与看板测试。"""

from __future__ import annotations

import json
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quant_system.__main__ import check_live_gate
from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import ET
from quant_system.config import Settings, settings_for_strategy
from quant_system.dashboard.server import create_server
from quant_system.data.bars import Bar
from quant_system.engine.journal import Journal
from quant_system.engine.runner import TradingRunner
from quant_system.options.live_vol_signal import LiveVolMonitor
from quant_system.risk.gate import Approved, OrderIntent, Rejected, RiskState, check_order
from quant_system.strategy.alpha_stock_swing import ALPHA_STOCK_UNIVERSE
from quant_system.strategy.registry import STRATEGY_REGISTRY


def _et(y: int, m: int, d: int, h: int = 10, mi: int = 30) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=ET)


def _quote(sym: str, px: float, now: datetime, spread: float = 0.02) -> Quote:
    return Quote(
        symbol=sym,
        bid=round(px - spread / 2.0, 2),
        ask=round(px + spread / 2.0, 2),
        last=px,
        timestamp=now - timedelta(seconds=1),
    )


def test_v3_config_and_registry_paper_only_margin():
    base = Settings()
    assert base.paper_calm_bull_margin_enabled is False
    assert base.paper_max_gross_leverage == 1.0
    assert base.paper_margin_rate_annual == 0.065

    spec = STRATEGY_REGISTRY["alpha_stock_swing"]
    assert spec.paper_only is True
    assert spec.history_days == 760 and spec.history_days >= 360
    assert spec.max_position_pct == 0.58

    paper_cfg = settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper")
    assert paper_cfg.mode == "paper"
    assert paper_cfg.max_position_pct == 0.58
    assert paper_cfg.max_order_notional_usd == 8500.0
    assert paper_cfg.paper_calm_bull_margin_enabled is True
    assert paper_cfg.paper_max_gross_leverage == 1.35
    assert paper_cfg.paper_margin_rate_annual == 0.065

    # 非 paper（live）模式下强制关闭模拟融资与杠杆
    live_cfg = settings_for_strategy("alpha_stock_swing", mode="live")
    assert live_cfg.mode == "live"
    assert live_cfg.paper_calm_bull_margin_enabled is False
    assert live_cfg.paper_max_gross_leverage == 1.0
    assert live_cfg.max_order_notional_usd == 100.0

    core_cfg = settings_for_strategy("core_index", capital_usd=10_000.0, mode="paper")
    assert core_cfg.paper_calm_bull_margin_enabled is False
    assert core_cfg.paper_max_gross_leverage == 1.0


def test_paper_broker_margin_buying_power_and_daily_interest(tmp_path: Path):
    now = _et(2026, 11, 23, 10, 30)
    clock = {"now": now}
    ledger = tmp_path / "paper_margin.json"

    pb = PaperBroker(
        ledger,
        initial_capital=10_000.0,
        clock=lambda: clock["now"],
        max_gross_leverage=1.35,
        margin_rate_annual=0.065,
    )
    assert pb.max_gross_leverage() == 1.35
    assert pb.available_cash() == 10_000.0
    assert pb.available_buying_power() == 13_500.0
    assert pb.margin_interest_paid() == 0.0

    # 早盘现金为正时 sync 不得提前标记当日已计息
    q_init = {"NVDA": _quote("NVDA", 100.0, now), "AMD": _quote("AMD", 100.0, now)}
    pb.sync(q_init)
    assert pb._ledger.get("last_margin_interest_date") is None  # noqa: SLF001

    # 挂两笔总计 $13,500 的买单（超出 $10,000 自有现金，但符合 1.35x 购买力）
    pb.submit_limit("NVDA", "BUY", 70.0, 100.0)
    assert pb.available_buying_power() == 6_500.0
    pb.submit_limit("AMD", "BUY", 65.0, 100.0)
    assert pb.available_buying_power() == 0.0

    # 超出 1.35x 购买力必须被拒绝
    with pytest.raises(BrokerError):
        pb.submit_limit("META", "BUY", 1.0, 100.0)

    # 成交：现金变为 -$3,500，净资产维持 $10,000
    q_fill = {
        "NVDA": Quote("NVDA", 99.98, 100.0, 100.0, now),
        "AMD": Quote("AMD", 99.98, 100.0, 100.0, now),
    }
    pb.sync(q_fill)
    assert pb.cash() == -3500.0
    assert pb.available_cash() == 0.0
    assert abs(pb.mark_equity(q_fill) - 10_000.0) < 1.5
    assert pb.margin_interest_paid() == 0.0

    # 同美东日下一次 sync：按 6.5%/252 扣减一次日息
    clock["now"] = _et(2026, 11, 23, 10, 35)
    pb.sync(q_fill)
    expected_day1_int = round(3500.0 * (0.065 / 252.0), 4)
    assert pb.margin_interest_paid() == expected_day1_int
    assert pb.cash() == round(-3500.0 - expected_day1_int, 4)

    # 同一美东日再次 sync：不得重复扣息
    clock["now"] = _et(2026, 11, 23, 14, 0)
    pb.sync(q_fill)
    assert pb.margin_interest_paid() == expected_day1_int

    # 次一美东日 sync：再扣一日利息
    clock["now"] = _et(2026, 11, 24, 10, 0)
    prev_debt = abs(pb.cash())
    pb.sync(q_fill)
    expected_day2_int = round(prev_debt * (0.065 / 252.0), 4)
    assert abs(pb.margin_interest_paid() - round(expected_day1_int + expected_day2_int, 4)) < 1e-4

    # 重载账本后负现金与累计计息完整保留
    pb_reloaded = PaperBroker(
        ledger,
        initial_capital=10_000.0,
        clock=lambda: clock["now"],
        max_gross_leverage=1.35,
        margin_rate_annual=0.065,
    )
    assert pb_reloaded.cash() == pb.cash()
    assert pb_reloaded.margin_interest_paid() == pb.margin_interest_paid()

    # 部分卖出偿还融资，现金转正后次日不再计息
    pb_reloaded.submit_limit("NVDA", "SELL", 40.0, 99.90)
    pb_reloaded.sync(q_fill)
    assert pb_reloaded.cash() > 0.0
    paid_before = pb_reloaded.margin_interest_paid()
    clock["now"] = _et(2026, 11, 25, 10, 0)
    pb_reloaded.sync(q_fill)
    assert pb_reloaded.margin_interest_paid() == paid_before


def test_paper_broker_1x_cash_only_regression_and_legacy_ledger(tmp_path: Path):
    now = _et(2026, 11, 23, 10, 30)
    ledger = tmp_path / "legacy.json"
    # 旧版账本不含 margin_interest_paid / last_margin_interest_date 字段
    ledger.write_text(
        json.dumps({
            "initial_capital": 100.0,
            "cash": 100.0,
            "positions": {},
            "open_orders": [],
            "fills": [],
            "daily_equity": {},
            "orders_by_day": {},
            "stopped_out_by_day": {},
        }),
        encoding="utf-8",
    )
    pb = PaperBroker(ledger, initial_capital=100.0, clock=lambda: now)
    assert pb.max_gross_leverage() == 1.0
    pb.set_max_gross_leverage(0.5)
    assert pb.max_gross_leverage() == 1.0
    assert pb.available_buying_power() == pb.available_cash() == 100.0
    assert pb.margin_interest_paid() == 0.0
    with pytest.raises(BrokerError):
        pb.submit_limit("SPY", "BUY", 1.1, 100.0)
    pb.sync({"SPY": _quote("SPY", 100.0, now)})
    assert pb.cash() == 100.0


def test_risk_gate_paper_only_margin_and_live_hard_block(tmp_path: Path):
    now = _et(2026, 11, 23, 11, 0)
    q_amd = _quote("AMD", 100.0, now)
    q_nvda = _quote("NVDA", 100.0, now)
    held_nvda = {"NVDA": Position("NVDA", 70.0, 100.0, 7000.0)}

    paper_cfg = settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper")
    paper_state = RiskState(
        now=now,
        kill_switch_active=False,
        cash=3000.0,
        positions=held_nvda,
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"NVDA": "green", "AMD": "green"},
        max_gross_leverage=1.35,
        gross_position_notional=7000.0,
        account_equity=10_000.0,
    )
    # 模拟盘 1.35x：可用购买力 = 10000*1.35 - 7000 = $6500，允许超出 $3000 现金买入 $6400
    res_ok = check_order(
        OrderIntent("AMD", "BUY", q_amd, desired_notional=6400.0, reason="calm_bull"),
        paper_state,
        paper_cfg,
    )
    assert isinstance(res_ok, Approved)
    assert 6300.0 <= res_ok.notional_usd <= 6500.0

    # 超出 1.35x 购买力（$6600 > $6500）被拒
    res_over = check_order(
        OrderIntent("AMD", "BUY", q_amd, desired_notional=6600.0, reason="over_bp"),
        paper_state,
        paper_cfg,
    )
    assert isinstance(res_over, Rejected)

    # 在途买单占用 $2000 购买力后，剩余购买力仅 $4500
    state_with_open = RiskState(
        **{
            **paper_state.__dict__,
            "open_orders": [OpenOrder("O1", "META", "BUY", 20.0, 0.0, 100.0, "WORKING", now)],
        }
    )
    assert isinstance(
        check_order(OrderIntent("AMD", "BUY", q_amd, desired_notional=4600.0), state_with_open, paper_cfg),
        Rejected,
    )
    assert isinstance(
        check_order(OrderIntent("AMD", "BUY", q_amd, desired_notional=4400.0), state_with_open, paper_cfg),
        Approved,
    )

    # 硬锁测试：mode="live" 时即便恶意传入 max_gross_leverage=1.35 与 paper_calm_bull_margin_enabled=True，也必须锁死 1.0x 纯现金！
    malicious_live_cfg = Settings(
        mode="live",
        capital_usd=10_000.0,
        max_order_notional_usd=8500.0,
        max_positions=3,
        max_position_pct=0.58,
        max_spread_bps=45.0,
        paper_calm_bull_margin_enabled=True,
        paper_max_gross_leverage=1.35,
    )
    res_live_blocked = check_order(
        OrderIntent("AMD", "BUY", q_amd, desired_notional=3500.0, reason="must_block_live_margin"),
        paper_state,
        malicious_live_cfg,
    )
    assert isinstance(res_live_blocked, Rejected)

    # SELL 部分减仓（sell_quantity）精确放行且绝不做空；sell_quantity=None 保持全仓卖出
    trim_ok = check_order(
        OrderIntent("NVDA", "SELL", q_nvda, sell_quantity=17.5, reason="DELEVERAGE_TRIM"),
        paper_state,
        paper_cfg,
    )
    assert isinstance(trim_ok, Approved) and trim_ok.quantity == 17.5

    full_sell = check_order(
        OrderIntent("NVDA", "SELL", q_nvda, reason="full_exit"),
        paper_state,
        paper_cfg,
    )
    assert isinstance(full_sell, Approved) and full_sell.quantity == 70.0

    clamped_trim = check_order(
        OrderIntent("NVDA", "SELL", q_nvda, sell_quantity=999.0, reason="clamped_trim"),
        paper_state,
        paper_cfg,
    )
    assert isinstance(clamped_trim, Approved) and clamped_trim.quantity == 70.0

    # check_live_gate() 保持原样：超过 $100 资金上限直接拒绝
    ok_over100, msg_over100 = check_live_gate(
        validation_path=tmp_path / "missing.json",
        settings=Settings(mode="live", capital_usd=101.0),
    )
    assert ok_over100 is False and "100.00" in msg_over100


class _DummyFilter:
    def needs_refresh(self, _now):
        return False

    def is_fresh(self, _now):
        return True

    def light_for(self, _sym, _now):
        return "green"

    def snapshot(self, _now):
        return {"fresh": True, "lights": {}}


def _bull_bars(symbol: str, n: int = 240, end_price: float = 100.0, daily_ret: float = 0.0015) -> list[Bar]:
    t0 = datetime(2025, 11, 1, 21, 0, tzinfo=timezone.utc)
    out: list[Bar] = []
    for i in range(n):
        base = end_price / ((1.0 + daily_ret) ** (n - 1 - i))
        # 加入温和日间波动，使 RSI(5) 保持在健康 55–70 区间而不过热
        osc = 1.0 + (0.004 if (i % 3 == 0) else (-0.003 if (i % 3 == 1) else 0.0))
        c = end_price if i == n - 1 else base * osc
        out.append(Bar(symbol, t0 + timedelta(days=i), c * 0.996, c * 1.008, c * 0.992, c, 2_000_000.0))
    return out


def test_runner_calm_bull_turbo_and_auto_deleverage_trim(tmp_path: Path):
    now = _et(2026, 11, 23, 11, 0)
    clock = {"now": now}

    class _MockFeed:
        def quotes(self, syms):
            out = {}
            for s in syms:
                px = 180.0 if s == "QQQ" else 100.0
                out[s] = Quote(s, round(px - 0.01, 2), round(px + 0.01, 2), px, clock["now"] - timedelta(seconds=1))
            return out

        def daily_bars(self, sym, _start, _end):
            if sym == "QQQ":
                return _bull_bars("QQQ", n=240, end_price=180.0, daily_ret=0.0012)
            idx = ALPHA_STOCK_UNIVERSE.index(sym) if sym in ALPHA_STOCK_UNIVERSE else 1
            return _bull_bars(sym, n=240, end_price=100.0, daily_ret=0.0015 + 0.0001 * idx)

        def minute_bars(self, _sym, _s, _e):
            return []

    cfg = settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper")
    cfg = cfg.__class__(**{**cfg.__dict__, "llm_required": False})
    ledger_path = tmp_path / "paper.json"
    broker = PaperBroker(ledger_path, initial_capital=10_000.0, clock=lambda: clock["now"], max_gross_leverage=1.35)

    # 预先放入 1.35x 满仓（现金 -$3,500，持仓 NVDA 67.5 股 + AMD 67.5 股 @ $100 = $13,500，净权益 $10,000）
    broker._ledger["cash"] = -3500.0  # noqa: SLF001
    broker._ledger["positions"] = {  # noqa: SLF001
        "NVDA": {"quantity": 67.5, "avg_price": 100.0, "entry_time": now.isoformat()},
        "AMD": {"quantity": 67.5, "avg_price": 100.0, "entry_time": now.isoformat()},
    }
    broker._save()  # noqa: SLF001

    vol_cache = tmp_path / "cboe_vol.json"
    # 阶段 1：平静牛市（VIX=15.0, VIX3M=17.5 -> term_ratio=0.8571 < 0.96）-> 维持 1.35x，不触发减仓
    vol_cache.write_text(
        json.dumps({"vix": {"2026-11-23": 15.0}, "vix3m": {"2026-11-23": 17.5}, "vvix": {"2026-11-23": 90.0}}),
        encoding="utf-8",
    )
    journal = Journal(tmp_path / "logs")
    status_path = tmp_path / "status.json"
    alpha_state_path = tmp_path / "alpha_state.json"

    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=_MockFeed(),
        risk_filter=_DummyFilter(),
        settings=cfg,
        journal=journal,
        status_path=status_path,
        kill_switch_path=tmp_path / "KILL_SWITCH",
        alpha_state_path=alpha_state_path,
        vol_monitor=LiveVolMonitor(cache_path=vol_cache, allow_network=False),
        clock=lambda: clock["now"],
    )

    st1 = runner.run_cycle()
    assert st1["calm_bull_turbo"]["enabled"] is True
    assert st1["calm_bull_turbo"]["target_gross_mult"] == 1.35
    assert st1["calm_bull_turbo"]["label"] == "1.35× 顺风加速"
    assert st1["calm_bull_turbo"]["margin_borrowed_usd"] >= 3500.0
    assert broker.max_gross_leverage() == 1.35
    assert not any(o.side == "SELL" for o in broker.open_orders())
    alpha_disk = json.loads(alpha_state_path.read_text(encoding="utf-8"))
    assert alpha_disk["calm_bull_turbo"]["label"] == "1.35× 顺风加速"

    # 阶段 2：VIX 飙升至 25.0（term_ratio=1.00），目标仓位倍数从 1.35x 降至 1.00x -> 自动触发 DELEVERAGE_TRIM 部分卖出
    vol_cache.write_text(
        json.dumps({"vix": {"2026-11-23": 25.0}, "vix3m": {"2026-11-23": 25.0}, "vvix": {"2026-11-23": 105.0}}),
        encoding="utf-8",
    )
    runner._vol_monitor = LiveVolMonitor(cache_path=vol_cache, allow_network=False)  # noqa: SLF001
    clock["now"] = _et(2026, 11, 23, 11, 5)
    st2 = runner.run_cycle()
    assert st2["calm_bull_turbo"]["target_gross_mult"] == 1.0
    assert st2["calm_bull_turbo"]["label"] == "1.00× 标准满仓"
    assert broker.max_gross_leverage() == 1.0

    trim_orders = [o for o in broker.open_orders() if o.side == "SELL"]
    assert {o.symbol for o in trim_orders} == {"NVDA", "AMD"}
    for o in trim_orders:
        assert 15.0 <= o.quantity <= 20.0  # 约 17.5 股（25.9% 减仓）
    assert not any(o.side == "BUY" for o in broker.open_orders())
    recent_sigs = [e for e in journal.recent_events(limit=50) if e["event"] == "signal" and e["data"].get("exit_type") == "DELEVERAGE_TRIM"]
    assert len(recent_sigs) == 2

    # 下一周期撮合部分减仓单 -> 现金回到接近 0，总仓位降至 ~1.00x
    clock["now"] = _et(2026, 11, 23, 11, 6)
    st3 = runner.run_cycle()
    assert abs(broker.cash()) < 50.0
    assert 0.96 <= st3["calm_bull_turbo"]["actual_gross_ratio"] <= 1.04

    # 阶段 3：期限结构倒挂（term_ratio=1.12 >= 1.06）-> 目标降至 0.78x -> 再次触发 DELEVERAGE_TRIM
    vol_cache.write_text(
        json.dumps({"vix": {"2026-11-23": 28.0}, "vix3m": {"2026-11-23": 25.0}, "vvix": {"2026-11-23": 120.0}}),
        encoding="utf-8",
    )
    runner._vol_monitor = LiveVolMonitor(cache_path=vol_cache, allow_network=False)  # noqa: SLF001
    clock["now"] = _et(2026, 11, 23, 11, 10)
    st4 = runner.run_cycle()
    assert st4["calm_bull_turbo"]["target_gross_mult"] == 0.78
    assert st4["calm_bull_turbo"]["label"] == "0.78× 期限防卫"
    trim_078 = [o for o in broker.open_orders() if o.side == "SELL"]
    assert {o.symbol for o in trim_078} == {"NVDA", "AMD"}

    clock["now"] = _et(2026, 11, 23, 11, 11)
    st5 = runner.run_cycle()
    assert broker.cash() > 2000.0
    assert 0.74 <= st5["calm_bull_turbo"]["actual_gross_ratio"] <= 0.82


def test_runner_live_mode_forces_zero_margin(tmp_path: Path):
    now = _et(2026, 11, 23, 11, 0)
    paper_cfg = settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper")
    broker = PaperBroker(tmp_path / "p.json", initial_capital=100.0, clock=lambda: now, max_gross_leverage=1.35)
    runner = TradingRunner(
        mode="live",
        broker=broker,
        market_client=object(),
        risk_filter=_DummyFilter(),
        settings=paper_cfg,
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "s.json",
        kill_switch_path=tmp_path / "K",
        clock=lambda: now,
    )
    assert runner.settings.mode == "live"
    assert runner.settings.paper_calm_bull_margin_enabled is False
    assert runner.settings.paper_max_gross_leverage == 1.0
    assert broker.max_gross_leverage() == 1.0


def test_runner_calm_bull_135x_entry_and_fill_end_to_end(tmp_path: Path, monkeypatch):
    """验证冷启动在平静牛市下可突破 $10,000 自有现金按 1.35x 建仓并转入模拟融资负债。"""
    import quant_system.engine.runner as runner_mod

    now = _et(2026, 11, 23, 11, 0)
    clock = {"now": now}

    class _MockFeed:
        def quotes(self, syms):
            return {
                s: Quote(s, 99.99, 100.01, 100.0, clock["now"] - timedelta(seconds=1))
                for s in syms
            }

        def daily_bars(self, sym, _start, _end):
            if sym == "QQQ":
                return _bull_bars("QQQ", n=240, end_price=100.0, daily_ret=0.0010)
            idx = ALPHA_STOCK_UNIVERSE.index(sym) if sym in ALPHA_STOCK_UNIVERSE else 1
            return _bull_bars(sym, n=240, end_price=100.0, daily_ret=0.0020 + 0.0001 * idx)

        def minute_bars(self, _sym, _s, _e):
            return []

    # 模拟 @neon-strategy V3 ScorePower(2.0) 在 vol_size_mult=1.35 下返回合计 1.35 的槽位权重
    def _v3_weights(candidates, *, regime, held_weight_ratio=0.0, vol_size_mult=1.0, params=None):
        n = len(candidates)
        if n == 0:
            return {}
        budget = max(0.0, float(vol_size_mult) - float(held_weight_ratio))
        if n == 3:
            shares = [0.44, 0.33, 0.23]
        else:
            shares = [1.0 / n] * n
        return {c.symbol: round(budget * s, 4) for c, s in zip(candidates, shares)}

    monkeypatch.setattr(runner_mod, "compute_normalized_slot_weights", _v3_weights)

    vol_cache = tmp_path / "cboe_vol.json"
    vol_cache.write_text(
        json.dumps({"vix": {"2026-11-23": 14.5}, "vix3m": {"2026-11-23": 17.5}, "vvix": {"2026-11-23": 88.0}}),
        encoding="utf-8",
    )
    cfg = settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper")
    cfg = cfg.__class__(**{**cfg.__dict__, "llm_required": False})
    broker = PaperBroker(tmp_path / "paper.json", initial_capital=10_000.0, clock=lambda: clock["now"])
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=_MockFeed(),
        risk_filter=_DummyFilter(),
        settings=cfg,
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        alpha_state_path=tmp_path / "alpha_state.json",
        vol_monitor=LiveVolMonitor(cache_path=vol_cache, allow_network=False),
        clock=lambda: clock["now"],
    )

    st1 = runner.run_cycle()
    assert st1["calm_bull_turbo"]["target_gross_mult"] == 1.35
    buys = [o for o in broker.open_orders() if o.side == "BUY"]
    assert len(buys) == 3
    total_buy_notional = sum(o.quantity * o.limit_price for o in buys)
    assert 13_000.0 <= total_buy_notional <= 13_510.0

    # 下一周期撮合成交 -> 进入负现金模拟融资状态，总仓位 ~1.35x
    clock["now"] = _et(2026, 11, 23, 11, 1)
    st2 = runner.run_cycle()
    assert len(broker.positions()) == 3
    assert broker.cash() < -3000.0
    assert st2["calm_bull_turbo"]["margin_borrowed_usd"] > 3000.0
    assert 1.30 <= st2["calm_bull_turbo"]["actual_gross_ratio"] <= 1.37


def test_dashboard_exposes_calm_bull_turbo_and_margin_fields(tmp_path: Path):
    status_path = tmp_path / "status.json"
    ledger_path = tmp_path / "paper.json"
    status_path.write_text(
        json.dumps({
            "mode": "paper",
            "strategy_mode": "alpha_stock_swing",
            "cash": -3500.0,
            "equity": 10_000.0,
            "calm_bull_turbo": {
                "enabled": True,
                "target_gross_mult": 1.35,
                "actual_gross_ratio": 1.35,
                "vix": 15.2,
                "term_ratio": 0.88,
                "margin_borrowed_usd": 3500.0,
                "margin_interest_paid": 2.71,
                "label": "1.35× 顺风加速",
            },
        }),
        encoding="utf-8",
    )
    ledger_path.write_text(
        json.dumps({
            "initial_capital": 10_000.0,
            "cash": -3500.0,
            "positions": {},
            "open_orders": [],
            "fills": [],
            "margin_interest_paid": 2.71,
        }),
        encoding="utf-8",
    )

    srv = create_server(
        "127.0.0.1",
        0,
        status_path=status_path,
        paper_ledger_path=ledger_path,
        live_ledger_path=tmp_path / "live.json",
        validation_path=tmp_path / "val.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        logs_dir=tmp_path / "logs",
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        for endpoint in ("/api/state", "/api/status"):
            data = json.loads(urllib.request.urlopen(base + endpoint).read().decode("utf-8"))
            assert data["calm_bull_turbo"]["label"] == "1.35× 顺风加速"
            assert data["margin_borrowed_usd"] == 3500.0
            assert data["margin_interest_paid"] == 2.71

        bundle = "\n".join(
            urllib.request.urlopen(base + route).read().decode("utf-8")
            for route in ("/", "/static/styles.css", "/static/i18n.js", "/static/app_core.js", "/static/app_panels.js")
        )
        assert "融资借入" in bundle
        assert "累计计息" in bundle
        assert "pill-turbo" in bundle
        assert "calm_bull_turbo" in bundle
    finally:
        srv.shutdown()
        srv.server_close()
