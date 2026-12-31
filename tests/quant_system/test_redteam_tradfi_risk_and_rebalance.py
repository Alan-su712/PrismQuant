"""美股降杠保真、月度调仓解死锁、残留黄灯门控、纯多头 FIP 与防未来穿越红队回归测试。"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from quant_system.broker.base import Position, Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import ET
from quant_system.config import settings_for_strategy
from quant_system.data.bars import Bar
from quant_system.engine.journal import Journal
from quant_system.engine.runner import TradingRunner
from quant_system.engine.strategy_executors import execute_alpha_swing_intents, execute_swing_intents
from quant_system.risk.gate import Approved, OrderIntent, Rejected, RiskState, check_order
from quant_system.strategy.dynamic_universe import rank_causal_dynamic_universe
from quant_system.strategy.lab_risk_overlay import evaluate_manifold_crisis_valve
from quant_system.strategy.registry import _cap_and_normalize_weights, _pure_math_cta_target


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class _StubFilter:
    def __init__(self, lights: dict[str, str] | None = None, fresh: bool = True) -> None:
        self.lights = dict(lights or {})
        self.fresh = fresh
        self._last_error = None

    def needs_refresh(self, now):
        return False

    def refresh(self, universe, now):
        return {}

    def is_fresh(self, now):
        return self.fresh

    def light_for(self, sym, now):
        return self.lights.get(sym, "green")

    def snapshot(self, now):
        return {}


class _StaticFeed:
    def __init__(self, clock: _Clock, prices: dict[str, float]) -> None:
        self.clock = clock
        self.prices = dict(prices)

    def quotes(self, symbols):
        now = self.clock.now
        out = {}
        for sym in symbols:
            px = self.prices.get(sym, 100.0)
            out[sym] = Quote(
                symbol=sym,
                bid=round(px - 0.01, 4),
                ask=round(px + 0.01, 4),
                last=px,
                timestamp=now - timedelta(seconds=1),
            )
        return out

    def minute_bars(self, *_a):
        return []

    def daily_bars(self, symbol, start, end):
        last_day = end.astimezone(ET).date()
        px = self.prices.get(symbol, 100.0)
        bars: list[Bar] = []
        for step in range(80):
            day = last_day - timedelta(days=80 - step)
            ts = datetime(day.year, day.month, day.day, 21, 0, tzinfo=timezone.utc)
            bars.append(Bar(symbol, ts, px, px * 1.005, px * 0.995, px, 1_000_000.0))
        return bars


def _et(y: int, m: int, d: int, h: int = 10, mi: int = 30) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=ET)


def _quote(sym: str, px: float, now: datetime) -> Quote:
    return Quote(
        symbol=sym,
        bid=round(px - 0.01, 4),
        ask=round(px + 0.01, 4),
        last=px,
        timestamp=now - timedelta(seconds=1),
    )


# ---------------------------------------------------------------------------
# 1. P0-13: _cap_and_normalize_weights & _pure_math_cta_target 低敞口降杠保真
# ---------------------------------------------------------------------------
def test_cap_and_normalize_weights_preserves_low_gross_defensive_exposure(monkeypatch) -> None:
    # 低总敞口防御权重（0.30 <= 1.0）绝不能被除以 sum(raw) 拉回 100% 满仓
    low_raw = {"NVDA": 0.12, "MSFT": 0.10, "AAPL": 0.08}
    out_low = _cap_and_normalize_weights(low_raw, max_weight=0.32)
    assert out_low == {"NVDA": 0.12, "MSFT": 0.10, "AAPL": 0.08}
    assert abs(sum(out_low.values()) - 0.30) < 1e-6

    # 单票低敞口（len * cap <= 1.0）也不得被放大到 cap
    single_low = _cap_and_normalize_weights({"NVDA": 0.18}, max_weight=0.32)
    assert single_low == {"NVDA": 0.18}

    # 总敞口 <= 1.0 但单票超 cap：仅截断超帽个股，绝不放大总敞口
    partial_over_cap = _cap_and_normalize_weights({"NVDA": 0.45, "MSFT": 0.15}, max_weight=0.32)
    assert partial_over_cap == {"NVDA": 0.32, "MSFT": 0.15}
    assert sum(partial_over_cap.values()) <= 0.470001

    # 原始正打分总和 > 1.0：仍正常压缩归一化到 <= 1.0 且严格遵守单票硬帽
    scores = {"A": 4.0, "B": 3.0, "C": 2.0, "D": 1.0}
    norm_scores = _cap_and_normalize_weights(scores, max_weight=0.35)
    assert max(norm_scores.values()) <= 0.350001
    assert abs(sum(norm_scores.values()) - 1.0) < 1e-4
    assert norm_scores["A"] == 0.35

    # len * cap <= 1.0 且总和 > 1.0：归一后再截断单票上限，剩余留现金
    few_scores = _cap_and_normalize_weights({"A": 3.0, "B": 2.0}, max_weight=0.32)
    assert few_scores == {"A": 0.32, "B": 0.32}

    # 端到端校验 _pure_math_cta_target 不放大上游 CTA 引擎输出的低总敞口权重
    def _fake_cta_pipeline(panel, **kwargs):
        return {
            "ok": True,
            "latest_live_allocation": [
                {"symbol": "NVDA", "side": "LONG", "weight_pct": 12.0},
                {"symbol": "MSFT", "side": "LONG", "weight_pct": 10.0},
                {"symbol": "AAPL", "side": "LONG", "weight_pct": 8.0},
            ]
        }

    def _passthrough_overlay(weights, panel, **kwargs):
        return dict(weights), {"combined_multiplier": 1.0}

    monkeypatch.setattr("quant_system.research_os.cta_engine.run_pure_math_cta_pipeline", _fake_cta_pipeline)
    monkeypatch.setattr("quant_system.strategy.lab_risk_overlay.apply_tradfi_lab_risk_overlay", _passthrough_overlay)

    t0 = datetime(2026, 1, 2, 21, 0, tzinfo=timezone.utc)
    bars = {
        sym: [
            Bar(sym, t0 + timedelta(days=i), 100.0 + i * 0.2, 101.0 + i * 0.2, 99.0 + i * 0.2, 100.0 + i * 0.2, 1e6)
            for i in range(45)
        ]
        for sym in ("NVDA", "MSFT", "AAPL")
    }
    target_w = _pure_math_cta_target(bars, [])
    assert target_w == {"NVDA": 0.12, "MSFT": 0.10, "AAPL": 0.08}
    assert abs(sum(target_w.values()) - 0.30) < 1e-6


# ---------------------------------------------------------------------------
# 2. NEW P0-2: 100% SHY -> 25% SHY + 75% 股票，在池超配减仓与解月度死锁
# ---------------------------------------------------------------------------
def test_swing_rebalance_trims_overweight_shy_and_unblocks_monthly_rotation(tmp_path: Path) -> None:
    clock = _Clock(_et(2026, 12, 1, 10, 30))
    prices = {"SHY": 100.0, "NVDA": 100.0, "MSFT": 100.0, "AAPL": 100.0}
    feed = _StaticFeed(clock, prices)
    cfg = replace(
        settings_for_strategy("pure_math_cta", capital_usd=10_000.0),
        universe=("SHY", "NVDA", "MSFT", "AAPL"),
        max_positions=4,
        max_position_pct=0.32,
        llm_required=False,
    )
    broker = PaperBroker(tmp_path / "paper.json", initial_capital=10_000.0, clock=clock)
    # 预先构建 ~100% SHY 满仓状态（现金极少，不足以建仓股票）
    broker.submit_limit("SHY", "BUY", 99.9, 100.05)
    broker.sync(feed.quotes(["SHY"]))
    assert abs(broker.positions()["SHY"].quantity - 99.9) < 1e-6
    assert broker.cash() < 20.0

    swing_state = tmp_path / "swing_state.json"
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=feed,
        settings=cfg,
        risk_filter=_StubFilter(),
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        clock=clock,
        swing_state_path=swing_state,
    )
    target_alloc = {"SHY": 0.25, "NVDA": 0.25, "MSFT": 0.25, "AAPL": 0.25}
    runner._swing_targets = lambda now, today_et, held: dict(target_alloc)

    # 第 1 轮：必须触发 SHY 部分卖出（约 75 股），不发 BUY，且绝不提前标 settled=True
    runner.run_cycle()
    open1 = broker.open_orders()
    assert len(open1) == 1
    assert open1[0].symbol == "SHY"
    assert open1[0].side == "SELL"
    assert 70.0 <= open1[0].quantity <= 80.0
    assert not swing_state.exists()

    # 第 2 轮：SHY 卖单成交释放 ~75% 现金，随后为 3 只目标股下 BUY 建仓单
    clock.now = _et(2026, 12, 1, 10, 31)
    runner.run_cycle()
    pos2 = broker.positions()
    assert 20.0 <= pos2["SHY"].quantity <= 30.0
    buy_syms = {o.symbol for o in broker.open_orders() if o.side == "BUY"}
    assert buy_syms == {"NVDA", "MSFT", "AAPL"}
    assert not swing_state.exists()

    # 第 3 轮：买单成交，4 只标的权重全部到位
    clock.now = _et(2026, 12, 1, 10, 32)
    runner.run_cycle()
    pos3 = broker.positions()
    assert set(pos3.keys()) == {"SHY", "NVDA", "MSFT", "AAPL"}
    for sym in ("SHY", "NVDA", "MSFT", "AAPL"):
        assert 20.0 <= pos3[sym].quantity <= 30.0

    # 本月调仓完成，状态落盘为 2026-12
    assert swing_state.exists()
    assert json.loads(swing_state.read_text(encoding="utf-8"))["last_rebalance_ym"] == "2026-12"


def test_swing_overweight_trim_respects_whole_shares_and_never_false_settles(tmp_path: Path) -> None:
    now = _et(2026, 12, 1, 10, 30)
    clock = _Clock(now)
    prices = {"SHY": 100.0, "NVDA": 100.0}
    feed = _StaticFeed(clock, prices)

    # 1) 整股模式下（allow_fractional=False）减仓股数必须为正整数
    cfg_whole = replace(
        settings_for_strategy("pure_math_cta", capital_usd=10_000.0),
        universe=("SHY", "NVDA"),
        max_positions=2,
        max_position_pct=0.80,
        allow_fractional=False,
        qty_decimals=0,
        llm_required=False,
    )
    broker = PaperBroker(tmp_path / "p_whole.json", initial_capital=10_000.0, clock=clock)
    swing_state_whole = tmp_path / "swing_whole.json"
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=feed,
        settings=cfg_whole,
        risk_filter=_StubFilter(),
        journal=Journal(tmp_path / "logs1"),
        status_path=tmp_path / "status1.json",
        kill_switch_path=tmp_path / "K1",
        clock=clock,
        swing_state_path=swing_state_whole,
    )
    runner._swing_targets = lambda _n, _d, _h: {"SHY": 0.253, "NVDA": 0.747}
    exits, entries, signals = execute_swing_intents(
        runner,
        now,
        quotes={"SHY": _quote("SHY", 100.0, now), "NVDA": _quote("NVDA", 100.0, now)},
        positions={"SHY": Position("SHY", 100.0, 100.0)},
        open_orders=[],
        cash=0.0,
        stopped_out=set(),
        llm_lights={},
        llm_fresh=True,
    )
    assert len(exits) == 1
    assert not entries
    intent, is_stop = exits[0]
    assert is_stop is False
    assert intent.symbol == "SHY" and intent.side == "SELL"
    assert intent.reason == "月度调仓超配减仓"
    assert intent.desired_quantity == 74.0 and float(intent.desired_quantity).is_integer()
    assert signals["SHY"]["action"] == "SELL"
    assert not swing_state_whole.exists()

    # 2) 若存在未处理的在池超配（例如 SHY 缺实时报价无法发出减仓单）且 cash=0 导致 NVDA 买单 desired < min_order：
    #    绝不能把 settled 错标为 True 锁死本月！
    swing_state_unres = tmp_path / "swing_unres.json"
    runner.swing_state_path = swing_state_unres
    exits2, entries2, _ = execute_swing_intents(
        runner,
        now,
        quotes={"NVDA": _quote("NVDA", 100.0, now)},  # SHY 暂缺报价 -> unresolved_overweight
        positions={"SHY": Position("SHY", 100.0, 100.0)},
        open_orders=[],
        cash=0.0,
        stopped_out=set(),
        llm_lights={},
        llm_fresh=True,
    )
    assert not exits2
    assert not entries2
    assert not swing_state_unres.exists()


# ---------------------------------------------------------------------------
# 3. NEW P1-2: llm_required=False / pure_math_cta 下残留 yellow 灯不截半仓位
# ---------------------------------------------------------------------------
def test_stale_yellow_light_ignored_when_llm_disabled_or_pure_math_cta(tmp_path: Path) -> None:
    now = _et(2026, 12, 1, 10, 30)
    q_spy = _quote("SPY", 100.0, now)
    q_nvda = _quote("NVDA", 100.0, now)

    # A. gate.py: 现金模式 (eff_lev=1.0)
    # 1) llm_required=True + core_index -> yellow 仍严格腰斩 50% (60% * 50% = $3000)
    cfg_llm_on = replace(settings_for_strategy("core_index", capital_usd=10_000.0), llm_required=True)
    st_yellow = RiskState(
        now=now,
        kill_switch_active=False,
        cash=10_000.0,
        positions={},
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"SPY": "yellow", "NVDA": "yellow"},
    )
    assert isinstance(check_order(OrderIntent("SPY", "BUY", q_spy, desired_notional=5_000.0), st_yellow, cfg_llm_on), Rejected)
    assert isinstance(check_order(OrderIntent("SPY", "BUY", q_spy, desired_notional=2_900.0), st_yellow, cfg_llm_on), Approved)

    # 2) llm_required=False -> 忽略残留 yellow，全额 60% ($6000) 放行
    cfg_llm_off = replace(cfg_llm_on, llm_required=False)
    assert isinstance(check_order(OrderIntent("SPY", "BUY", q_spy, desired_notional=5_500.0), st_yellow, cfg_llm_off), Approved)

    # 3) pure_math_cta (即使 llm_required=True) -> 忽略残留 yellow，全额 32% ($3200) 放行
    cfg_cta = replace(settings_for_strategy("pure_math_cta", capital_usd=10_000.0), llm_required=True)
    assert isinstance(check_order(OrderIntent("NVDA", "BUY", q_nvda, desired_notional=3_000.0), st_yellow, cfg_cta), Approved)

    # B. gate.py: 模拟盘顺风杠杆路径 (eff_lev=1.35)
    st_lev_yellow = RiskState(
        now=now,
        kill_switch_active=False,
        cash=10_000.0,
        positions={},
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"NVDA": "yellow"},
        max_gross_leverage=1.35,
    )
    cfg_alpha_off = replace(
        settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper"),
        llm_required=False,
    )
    # 10000 * 0.58 * 1.35 = 7830；若被错误腰斩则仅 3915
    assert isinstance(check_order(OrderIntent("NVDA", "BUY", q_nvda, desired_notional=6_000.0), st_lev_yellow, cfg_alpha_off), Approved)
    cfg_alpha_on = replace(cfg_alpha_off, llm_required=True)
    assert isinstance(check_order(OrderIntent("NVDA", "BUY", q_nvda, desired_notional=6_000.0), st_lev_yellow, cfg_alpha_on), Rejected)

    # C. strategy_executors.py execute_swing_intents: pure_math_cta 下残留 yellow 不截半仓位
    clock = _Clock(now)
    feed = _StaticFeed(clock, {"NVDA": 100.0})
    broker = PaperBroker(tmp_path / "p_cta.json", initial_capital=10_000.0, clock=clock)
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=feed,
        settings=cfg_cta,
        risk_filter=_StubFilter({"NVDA": "yellow"}),
        journal=Journal(tmp_path / "logs_cta"),
        status_path=tmp_path / "status_cta.json",
        kill_switch_path=tmp_path / "K_cta",
        clock=clock,
        swing_state_path=tmp_path / "swing_cta.json",
    )
    runner._swing_targets = lambda _n, _d, _h: {"NVDA": 0.30}
    _ex, entries_cta, _sig = execute_swing_intents(
        runner,
        now,
        quotes={"NVDA": q_nvda},
        positions={},
        open_orders=[],
        cash=10_000.0,
        stopped_out=set(),
        llm_lights={"NVDA": "yellow"},
        llm_fresh=True,
    )
    assert len(entries_cta) == 1
    assert entries_cta[0][1].desired_notional >= 2_990.0  # 30% 全额 $3000，而非被截半成 $1600

    # D. strategy_executors.py execute_alpha_swing_intents: llm_required=False 下 yellow 与 green 仓位完全一致
    t0 = datetime(2025, 1, 2, 21, 0, tzinfo=timezone.utc)
    bull_qqq = [
        Bar("QQQ", t0 + timedelta(days=i), 100.0 * (1.001 ** i) * 0.995, 100.0 * (1.001 ** i) * 1.012, 100.0 * (1.001 ** i) * 0.988, 100.0 * (1.001 ** i), 5e6)
        for i in range(80)
    ]
    nvda_closes = [100.0 * (1.0055 ** i) for i in range(76)]
    nvda_closes.extend([nvda_closes[-1] * 0.995, nvda_closes[-1] * 0.992, nvda_closes[-1] * 0.996, nvda_closes[-1] * 1.002])
    bull_nvda = [
        Bar("NVDA", t0 + timedelta(days=i), c * 0.995, c * 1.012, c * 0.988, c, 8e6)
        for i, c in enumerate(nvda_closes)
    ]
    last_qqq = bull_qqq[-1].close
    last_nvda = bull_nvda[-1].close

    class _AlphaFeed:
        def quotes(self, symbols):
            return {"QQQ": _quote("QQQ", last_qqq, now), "NVDA": _quote("NVDA", last_nvda, now)}

        def minute_bars(self, *_a):
            return []

        def daily_bars(self, symbol, start, end):
            return bull_qqq if symbol == "QQQ" else bull_nvda

    cfg_alpha_runner = replace(
        settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper"),
        universe=("NVDA",),
        llm_required=False,
    )
    broker_a = PaperBroker(tmp_path / "p_alpha.json", initial_capital=10_000.0, clock=clock)
    runner_a = TradingRunner(
        mode="paper",
        broker=broker_a,
        market_client=_AlphaFeed(),
        settings=cfg_alpha_runner,
        risk_filter=_StubFilter({"NVDA": "yellow"}),
        journal=Journal(tmp_path / "logs_alpha"),
        status_path=tmp_path / "status_alpha.json",
        kill_switch_path=tmp_path / "K_alpha",
        clock=clock,
        alpha_state_path=tmp_path / "alpha_state.json",
    )
    quotes_a = {"QQQ": _quote("QQQ", last_qqq, now), "NVDA": _quote("NVDA", last_nvda, now)}
    _, entries_green, _ = execute_alpha_swing_intents(
        runner_a, now, quotes_a, {}, [], 10_000.0, set(), llm_lights={"NVDA": "green"}, llm_fresh=True
    )
    _, entries_yellow, _ = execute_alpha_swing_intents(
        runner_a, now, quotes_a, {}, [], 10_000.0, set(), llm_lights={"NVDA": "yellow"}, llm_fresh=True
    )
    assert len(entries_green) == 1 and len(entries_yellow) == 1
    assert abs(entries_yellow[0][1].desired_notional - entries_green[0][1].desired_notional) < 1e-6


# ---------------------------------------------------------------------------
# 4. NEW P1-4: dynamic_universe.py 纯多头有向 FIP（慢牛最高、急涨次之、阴跌最低）
# ---------------------------------------------------------------------------
def _bars_from_daily_rets(sym: str, start_d: date, rets: list[float], base_px: float = 50.0) -> list[Bar]:
    bars: list[Bar] = []
    px = base_px
    cur = start_d
    idx = 0
    while idx < len(rets):
        if cur.weekday() < 5:
            px = max(12.0, px * (1.0 + rets[idx]))
            ts = datetime(cur.year, cur.month, cur.day, 21, 0, tzinfo=timezone.utc)
            bars.append(Bar(sym, ts, px * 0.998, px * 1.005, px * 0.995, px, 2_000_000.0))
            idx += 1
        cur += timedelta(days=1)
    return bars


def test_dynamic_universe_fip_penalizes_steady_downtrend_and_ranks_steady_uptrend_highest() -> None:
    start_d = date(2023, 8, 1)
    # 135 个交易日：前 72 日温和横盘，近 63 日构造 4 种鲜明路径
    prefix = [0.0005 if i % 2 == 0 else -0.0004 for i in range(72)]
    # 1) 稳步连贯慢牛（58 天涨 +0.35%、5 天微跌 -0.10%）
    slow_bull_63 = [0.0035 if i % 13 != 0 else -0.0010 for i in range(63)]
    # 2) 急涨跳空妖股（仅 5 天暴涨 +5.2%、58 天微跌 -0.12%，总涨幅仍为正）
    spike_up_63 = [0.052 if i in (10, 22, 34, 46, 58) else -0.0012 for i in range(63)]
    # 3) 温和震荡微跌（35 天跌 -0.25%、28 天涨 +0.15%）
    chop_down_63 = [-0.0025 if i % 9 < 5 else 0.0015 for i in range(63)]
    # 4) 连贯阴跌熊股（58 天跌 -0.35%、5 天微涨 +0.10%）-> 旧公式曾因 (-1)*(-1)=+1.0 拿全场最高 FIP！
    slow_bear_63 = [-0.0035 if i % 13 != 0 else 0.0010 for i in range(63)]

    bars_map = {
        "AAPL": _bars_from_daily_rets("AAPL", start_d, prefix + slow_bull_63),
        "MSFT": _bars_from_daily_rets("MSFT", start_d, prefix + spike_up_63),
        "JPM": _bars_from_daily_rets("JPM", start_d, prefix + chop_down_63),
        "XOM": _bars_from_daily_rets("XOM", start_d, prefix + slow_bear_63),
    }
    as_of = date(2024, 6, 3)
    ranked = rank_causal_dynamic_universe(
        bars_map,
        ["AAPL", "MSFT", "JPM", "XOM"],
        as_of,
        top_k=4,
        min_history=100,
    )
    by_sym = {r["symbol"]: r for r in ranked}
    assert set(by_sym.keys()) == {"AAPL", "MSFT", "JPM", "XOM"}

    # FIP 数值校验：稳步慢牛正高分 > 急涨跳空低正分 > 0 > 震荡微跌 > 连贯阴跌强负分
    assert by_sym["AAPL"]["fip_63d"] > 0.75
    assert 0.0 <= by_sym["MSFT"]["fip_63d"] < 0.25
    assert by_sym["JPM"]["fip_63d"] < 0.0
    assert by_sym["XOM"]["fip_63d"] < -0.75
    assert by_sym["AAPL"]["fip_63d"] > by_sym["MSFT"]["fip_63d"] > by_sym["JPM"]["fip_63d"] > by_sym["XOM"]["fip_63d"]

    # 综合排名校验：稳步慢牛第一、连贯阴跌垫底
    assert ranked[0]["symbol"] == "AAPL"
    assert ranked[-1]["symbol"] == "XOM"
    assert by_sym["AAPL"]["score"] > by_sym["MSFT"]["score"] > by_sym["XOM"]["score"]


# ---------------------------------------------------------------------------
# 5. NEW P2-2: evaluate_manifold_crisis_valve 拦截未来时间戳快照（age_days < 0）
# ---------------------------------------------------------------------------
def test_manifold_crisis_valve_blocks_future_snapshot_lookahead(tmp_path: Path) -> None:
    gpath = tmp_path / "evolved_genome.json"
    crisis_payload = {
        "last_processed_date": "2026-12-15",
        "telemetry": {
            "as_of_date": "2026-12-15",
            "hawkes_eta": 0.96,
            "wasserstein_fragility": 0.88,
            "tda_instability_ratio": 2.25,
            "koopman_radius": 1.30,
        },
    }
    gpath.write_text(json.dumps(crisis_payload), encoding="utf-8")

    # 1) 历史回测时间早于快照日期 (age_days < 0) -> 严禁未来穿越，安全回退 1.0x
    past_now = datetime(2025, 6, 1, 12, 0, tzinfo=timezone.utc)
    future_blocked = evaluate_manifold_crisis_valve(genome_path=gpath, now=past_now)
    assert future_blocked["active"] is False
    assert future_blocked["de_risk_multiplier"] == 1.0
    assert future_blocked["alerts"] == []
    assert future_blocked.get("future_snapshot") is True

    # 2) 同日未来时刻 ISO 时间戳 (age_days = -0.25 < 0) -> 同样拦截
    gpath_iso = tmp_path / "evolved_genome_iso.json"
    iso_payload = json.loads(json.dumps(crisis_payload))
    iso_payload["telemetry"]["as_of_date"] = "2026-12-15T18:00:00Z"
    gpath_iso.write_text(json.dumps(iso_payload), encoding="utf-8")
    same_day_earlier = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
    iso_blocked = evaluate_manifold_crisis_valve(genome_path=gpath_iso, now=same_day_earlier)
    assert iso_blocked["active"] is False
    assert iso_blocked["de_risk_multiplier"] == 1.0
    assert iso_blocked.get("future_snapshot") is True

    # 3) 正常因果窗口 (0 <= age_days <= max_age_days) -> 正常触发降仓
    valid_now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    valid_res = evaluate_manifold_crisis_valve(genome_path=gpath, now=valid_now)
    assert valid_res["active"] is True
    assert valid_res["de_risk_multiplier"] < 0.70
    assert len(valid_res["alerts"]) == 4

    # 4) 过期快照 (age_days > max_age_days) -> 仍安全回退 1.0x
    stale_now = datetime(2027, 1, 10, 12, 0, tzinfo=timezone.utc)
    stale_res = evaluate_manifold_crisis_valve(genome_path=gpath, max_age_days=10, now=stale_now)
    assert stale_res["active"] is False
    assert stale_res["de_risk_multiplier"] == 1.0
    assert stale_res.get("stale") is True
