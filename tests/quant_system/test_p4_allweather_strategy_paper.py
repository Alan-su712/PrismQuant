"""Phase IV 美股模拟盘同源实装 `allweather_hrp_dual_mom` 纯数学机构策略回归测试。"""

from __future__ import annotations

import ast
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from quant_system.__main__ import STRATEGY_CHOICES, check_live_gate
from quant_system.broker.base import Position, Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import ET
from quant_system.config import settings_for_strategy
from quant_system.data.bars import Bar
from quant_system.engine.journal import Journal
from quant_system.engine.runner import TradingRunner
from quant_system.engine.strategy_executors import execute_swing_intents
from quant_system.risk.gate import Approved, OrderIntent, Rejected, RiskState, check_order
from quant_system.strategy.registry import (
    ALLWEATHER_HRP_UNIVERSE,
    ALLWEATHER_SAFE_HAVEN_SYMBOLS,
    BROAD_QUANT_50_UNIVERSE,
    STRATEGY_REGISTRY,
    _allweather_hrp_dual_mom_target,
    strategy_choices,
)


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


def _make_daily_bars(
    symbol: str,
    n_days: int,
    *,
    drift: float,
    vol: float,
    seed: int,
    base_px: float = 100.0,
) -> list[Bar]:
    rng = np.random.default_rng(seed)
    rets = drift + vol * rng.standard_normal(n_days)
    prices = base_px * np.cumprod(1.0 + np.clip(rets, -0.15, 0.15))
    start_dt = datetime(2025, 1, 2, 21, 0, tzinfo=timezone.utc)
    bars: list[Bar] = []
    cur = start_dt
    idx = 0
    while idx < n_days:
        if cur.weekday() < 5:
            c = float(prices[idx])
            o = float(prices[idx - 1]) if idx > 0 else c * 0.999
            h = max(o, c) * 1.004
            lo = max(0.01, min(o, c) * 0.996)
            bars.append(Bar(symbol, cur, o, h, lo, c, 2_000_000.0))
            idx += 1
        cur += timedelta(days=1)
    return bars


# ---------------------------------------------------------------------------
# 1. 注册表、配置自洽、90 天实盘门禁与 lazy import 架构契约
# ---------------------------------------------------------------------------
def test_allweather_strategy_registered_and_settings_consistent() -> None:
    assert "allweather_hrp_dual_mom" in STRATEGY_REGISTRY
    assert "allweather_hrp_dual_mom" in strategy_choices()
    assert "allweather_hrp_dual_mom" in STRATEGY_CHOICES

    spec = STRATEGY_REGISTRY["allweather_hrp_dual_mom"]
    assert spec.name == "allweather_hrp_dual_mom"
    assert spec.label_cn == "全天候双动量避风港 HRP (Bridgewater×AQR)"
    assert spec.label_en == "All-Weather Dual-Mom HRP (Bridgewater×AQR)"
    assert spec.defensive_symbol == "SHY"
    assert spec.max_positions == 12
    assert spec.max_position_pct == 0.50
    assert spec.history_days == 300
    assert spec.llm_required is False
    assert spec.rebalance_mode == "monthly"
    assert spec.paper_only is True
    assert spec.validated is False
    assert callable(spec.target_fn)

    # 股票池必须包含全部安全港 ETF 与宽基核心美股且无重复
    assert spec.universe == ALLWEATHER_HRP_UNIVERSE
    assert len(spec.universe) == len(set(spec.universe))
    for haven in ALLWEATHER_SAFE_HAVEN_SYMBOLS:
        assert haven in spec.universe
    for core_sym in BROAD_QUANT_50_UNIVERSE:
        assert core_sym in spec.universe

    cfg = settings_for_strategy("allweather_hrp_dual_mom", capital_usd=10_000.0)
    assert cfg.strategy_mode == "allweather_hrp_dual_mom"
    assert cfg.universe == ALLWEATHER_HRP_UNIVERSE
    assert cfg.max_positions == 12
    assert cfg.max_position_pct == 0.50
    assert cfg.defensive_symbol == "SHY"
    assert cfg.mode == "paper"
    assert cfg.paper_calm_bull_margin_enabled is False
    assert cfg.paper_max_gross_leverage == 1.0

    # 实盘启动闸门（90 天模拟盘门禁 + paper_only=True）100% 拒绝实盘启动
    live_cfg = settings_for_strategy("allweather_hrp_dual_mom", capital_usd=100.0, mode="live")
    ok_live, reason_live = check_live_gate(settings=live_cfg)
    assert ok_live is False
    assert "模拟盘" in reason_live or "实盘" in reason_live

    # 架构契约核验：registry.py 模块顶层不得直接 import research_os / lab_risk_overlay
    reg_path = Path(__file__).resolve().parents[2] / "quant_system" / "strategy" / "registry.py"
    tree = ast.parse(reg_path.read_text(encoding="utf-8"), filename=str(reg_path))
    top_imports: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            top_imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_imports.append(node.module)
    assert not any("institutional_portfolio_engine" in m for m in top_imports)
    assert not any("lab_risk_overlay" in m for m in top_imports)


# ---------------------------------------------------------------------------
# 2. 数据不足优雅降级 & 熊市行情自动泊入 SHY/GLD（总敞口 <= 1.0）
# ---------------------------------------------------------------------------
def test_allweather_target_graceful_fallback_on_insufficient_data() -> None:
    # 空输入 -> 无 SHY -> 返回 {}
    assert _allweather_hrp_dual_mom_target({}, []) == {}

    # 有短债行情也不能把缺少日线解释成全仓避险。
    short_bars_with_shy = {
        "AAPL": _make_daily_bars("AAPL", 12, drift=-0.001, vol=0.01, seed=1),
        "SHY": _make_daily_bars("SHY", 12, drift=0.0001, vol=0.0005, seed=2),
    }
    assert _allweather_hrp_dual_mom_target(short_bars_with_shy, []) == {}
    assert _allweather_hrp_dual_mom_target(short_bars_with_shy, ["AAPL"]) == {}

    # 不含 SHY 且数据不足 -> 返回 {}
    short_bars_no_shy = {
        "AAPL": _make_daily_bars("AAPL", 12, drift=-0.001, vol=0.01, seed=3),
        "MSFT": _make_daily_bars("MSFT", 12, drift=-0.001, vol=0.01, seed=4),
    }
    assert _allweather_hrp_dual_mom_target(short_bars_no_shy, []) == {}


def test_allweather_target_bear_market_parks_in_safe_havens_within_unit_exposure(monkeypatch) -> None:
    # 屏蔽外部本机可选文件/期权快照干扰，让风控层纯粹基于输入行情运行
    monkeypatch.setattr(
        "quant_system.strategy.lab_risk_overlay.evaluate_manifold_crisis_valve",
        lambda **_kw: {"active": False, "de_risk_multiplier": 1.0, "alerts": [], "as_of_date": ""},
    )
    monkeypatch.setattr(
        "quant_system.strategy.lab_risk_overlay.evaluate_tradfi_gex_and_8k_valve",
        lambda *_a, **_kw: {
            "active": False,
            "macro_de_risk_multiplier": 1.0,
            "symbol_penalties": {},
            "anchor_gamma_regime": "UNAVAILABLE",
            "real_opra_count": 0,
        },
    )

    n_days = 260
    bear_bars: dict[str, list[Bar]] = {}
    # 8 只核心美股持续单边熊市阴跌
    for idx, sym in enumerate(("AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "JPM", "XOM")):
        bear_bars[sym] = _make_daily_bars(
            sym, n_days, drift=-0.0028, vol=0.016, seed=100 + idx, base_px=150.0
        )
    # 避风港资产：SHY 稳健正收益低波动，GLD 强势走牛避险，IEF/TLT 温和走弱
    bear_bars["SHY"] = _make_daily_bars("SHY", n_days, drift=0.00025, vol=0.0006, seed=201, base_px=82.0)
    bear_bars["GLD"] = _make_daily_bars("GLD", n_days, drift=0.0014, vol=0.007, seed=202, base_px=210.0)
    bear_bars["IEF"] = _make_daily_bars("IEF", n_days, drift=-0.0003, vol=0.004, seed=203, base_px=95.0)
    bear_bars["TLT"] = _make_daily_bars("TLT", n_days, drift=-0.0006, vol=0.008, seed=204, base_px=90.0)

    weights = _allweather_hrp_dual_mom_target(bear_bars, [])
    assert weights
    assert len(weights) <= 12
    assert all(w > 0.0 for w in weights.values())
    total_w = sum(weights.values())
    assert 0.0 < total_w <= 1.0 + 1e-6

    # 非 SHY 单票严格 <= 0.50
    for sym, w in weights.items():
        if sym != "SHY":
            assert w <= 0.50 + 1e-6

    # 熊市下核心仓位必须自动泊入避风港 SHY / GLD（避风港占比主导）
    haven_w = sum(w for sym, w in weights.items() if sym in {"SHY", "GLD", "IEF", "TLT"})
    assert haven_w >= 0.80 * total_w
    assert ("SHY" in weights) or ("GLD" in weights)


# ---------------------------------------------------------------------------
# 3. 低敞口防御权重绝不被 registry 拉回 100% 满仓（降杠保真）
# ---------------------------------------------------------------------------
def test_allweather_target_preserves_low_gross_exposure_without_renormalizing(monkeypatch) -> None:
    low_upstream = {"AAPL": 0.14, "MSFT": 0.11, "GLD": 0.10}

    def _fake_live_weights(bars_map, *, vol_target_ann=0.10, max_positions=12, rebalance_bars=10):
        assert vol_target_ann == 0.10
        assert max_positions == 12
        assert rebalance_bars == 10
        return dict(low_upstream)

    def _passthrough_overlay(weights, panel, **kwargs):
        return dict(weights), {"combined_multiplier": 1.0}

    monkeypatch.setattr(
        "quant_system.research_os.institutional_portfolio_engine.compute_live_allweather_hrp_target_weights",
        _fake_live_weights,
    )
    monkeypatch.setattr(
        "quant_system.strategy.lab_risk_overlay.apply_tradfi_lab_risk_overlay",
        _passthrough_overlay,
    )

    bars = {
        sym: _make_daily_bars(sym, 80, drift=0.0005, vol=0.01, seed=300 + i)
        for i, sym in enumerate(("AAPL", "MSFT", "GLD", "SHY"))
    }
    out = _allweather_hrp_dual_mom_target(bars, [])
    assert out == low_upstream
    assert abs(sum(out.values()) - 0.35) < 1e-6

    # 单票超 0.50 上限但总敞口 <= 1.0 时，仅截断超限标的，绝不拉高总敞口
    def _fake_single_over_cap(*_a, **_kw):
        return {"GLD": 0.65, "MSFT": 0.15}

    monkeypatch.setattr(
        "quant_system.research_os.institutional_portfolio_engine.compute_live_allweather_hrp_target_weights",
        _fake_single_over_cap,
    )
    capped_out = _allweather_hrp_dual_mom_target(bars, [])
    assert capped_out == {"GLD": 0.50, "MSFT": 0.15}
    assert abs(sum(capped_out.values()) - 0.65) < 1e-6

    # 上游返回 12 只股票且风控叠加层额外转入 SHY -> 严格裁剪至 <= 12 只且保留 SHY、总敞口 <= 1.0
    twelve_stocks = {f"STK{i:02d}": 0.06 for i in range(12)}

    def _fake_twelve(*_a, **_kw):
        return dict(twelve_stocks)

    def _de_risk_overlay(weights, panel, **kwargs):
        out_w = {k: round(v * 0.8, 6) for k, v in weights.items()}
        out_w["SHY"] = round(sum(weights.values()) * 0.2, 6)
        return out_w, {"combined_multiplier": 0.8}

    monkeypatch.setattr(
        "quant_system.research_os.institutional_portfolio_engine.compute_live_allweather_hrp_target_weights",
        _fake_twelve,
    )
    monkeypatch.setattr(
        "quant_system.strategy.lab_risk_overlay.apply_tradfi_lab_risk_overlay",
        _de_risk_overlay,
    )
    bars_13 = {
        sym: _make_daily_bars(sym, 80, drift=0.0005, vol=0.01, seed=400 + i)
        for i, sym in enumerate((*twelve_stocks.keys(), "SHY"))
    }
    trimmed_12 = _allweather_hrp_dual_mom_target(bars_13, [])
    assert len(trimmed_12) <= 12
    assert "SHY" in trimmed_12
    assert 0.0 < sum(trimmed_12.values()) <= 0.72 + 1e-6


# ---------------------------------------------------------------------------
# 4. 残留 yellow 黄灯不误截半 + SHY 全仓泊车 + 在池超配减仓解死锁
# ---------------------------------------------------------------------------
def test_allweather_ignores_stale_yellow_light_and_keeps_limits_and_red_gate(tmp_path: Path) -> None:
    now = _et(2026, 12, 1, 10, 30)
    q_aapl = _quote("AAPL", 100.0, now)
    q_shy = _quote("SHY", 100.0, now)
    q_spy = _quote("SPY", 100.0, now)

    cfg_aw = replace(
        settings_for_strategy("allweather_hrp_dual_mom", capital_usd=10_000.0),
        llm_required=True,
    )
    st_yellow = RiskState(
        now=now,
        kill_switch_active=False,
        cash=10_000.0,
        positions={},
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"AAPL": "yellow", "SPY": "yellow"},
    )
    # 1) allweather_hrp_dual_mom 即使 llm_required=True 且残留 yellow，仍按全额 50% 上限放行（$4,800 不被腰斩成 $2,500）
    assert isinstance(
        check_order(OrderIntent("AAPL", "BUY", q_aapl, desired_notional=4_800.0), st_yellow, cfg_aw),
        Approved,
    )
    # 2) 单仓 50% 硬上限依然严格生效（$5,500 必须拦截）
    assert isinstance(
        check_order(OrderIntent("AAPL", "BUY", q_aapl, desired_notional=5_500.0), st_yellow, cfg_aw),
        Rejected,
    )
    # 3) SHY 避风港防御腿即使 LLM 离线（llm_fresh=False, missing）也可 100% 满仓泊车
    st_offline = RiskState(
        now=now,
        kill_switch_active=False,
        cash=10_000.0,
        positions={},
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=False,
        llm_lights={"SHY": "missing"},
    )
    assert isinstance(
        check_order(OrderIntent("SHY", "BUY", q_shy, desired_notional=9_800.0), st_offline, cfg_aw),
        Approved,
    )
    # 4) 对照组：普通 LLM 策略的 yellow 截半与 red 熔断一丝未松
    cfg_llm = replace(settings_for_strategy("core_index", capital_usd=10_000.0), llm_required=True)
    assert isinstance(
        check_order(OrderIntent("SPY", "BUY", q_spy, desired_notional=4_500.0), st_yellow, cfg_llm),
        Rejected,
    )
    st_red = RiskState(
        now=now,
        kill_switch_active=False,
        cash=10_000.0,
        positions={},
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"SPY": "red"},
    )
    assert isinstance(
        check_order(OrderIntent("SPY", "BUY", q_spy, desired_notional=1_000.0), st_red, cfg_llm),
        Rejected,
    )

    # 5) execute_swing_intents 中 allweather_hrp_dual_mom 遇到残留 yellow 同样不截半
    clock = _Clock(now)
    feed = _StaticFeed(clock, {"AAPL": 100.0, "SHY": 100.0})
    broker = PaperBroker(tmp_path / "p_aw_yellow.json", initial_capital=10_000.0, clock=clock)
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=feed,
        settings=cfg_aw,
        risk_filter=_StubFilter({"AAPL": "yellow"}),
        journal=Journal(tmp_path / "logs_aw_yellow"),
        status_path=tmp_path / "status_aw_yellow.json",
        kill_switch_path=tmp_path / "K_aw_yellow",
        clock=clock,
        swing_state_path=tmp_path / "swing_aw_yellow.json",
    )
    runner._swing_targets = lambda _n, _d, _h: {"AAPL": 0.45}
    _ex, entries, _sig = execute_swing_intents(
        runner,
        now,
        quotes={"AAPL": q_aapl},
        positions={},
        open_orders=[],
        cash=10_000.0,
        stopped_out=set(),
        llm_lights={"AAPL": "yellow"},
        llm_fresh=True,
    )
    assert len(entries) == 1
    assert entries[0][1].desired_notional >= 4_490.0  # 45% 全额 $4,500，绝不被截半成 $2,500


def test_allweather_overweight_shy_trim_unblocks_rebalance(tmp_path: Path) -> None:
    clock = _Clock(_et(2026, 12, 1, 10, 30))
    prices = {"SHY": 100.0, "AAPL": 100.0, "MSFT": 100.0, "GLD": 100.0}
    feed = _StaticFeed(clock, prices)
    cfg = replace(
        settings_for_strategy("allweather_hrp_dual_mom", capital_usd=10_000.0),
        universe=("SHY", "AAPL", "MSFT", "GLD"),
        max_positions=12,
        max_position_pct=0.50,
    )
    broker = PaperBroker(tmp_path / "p_aw_trim.json", initial_capital=10_000.0, clock=clock)
    broker.submit_limit("SHY", "BUY", 99.9, 100.05)
    broker.sync(feed.quotes(["SHY"]))
    assert abs(broker.positions()["SHY"].quantity - 99.9) < 1e-6

    swing_state = tmp_path / "swing_aw_trim.json"
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=feed,
        settings=cfg,
        risk_filter=_StubFilter({"AAPL": "yellow", "MSFT": "yellow", "GLD": "yellow"}),
        journal=Journal(tmp_path / "logs_aw_trim"),
        status_path=tmp_path / "status_aw_trim.json",
        kill_switch_path=tmp_path / "K_aw_trim",
        clock=clock,
        swing_state_path=swing_state,
    )
    runner._swing_targets = lambda _n, _d, _h: {"SHY": 0.25, "AAPL": 0.25, "MSFT": 0.25, "GLD": 0.25}

    # 第 1 轮：卖出超配 SHY 释放现金
    runner.run_cycle()
    open1 = broker.open_orders()
    assert len(open1) == 1
    assert open1[0].symbol == "SHY" and open1[0].side == "SELL"
    assert not swing_state.exists()

    # 第 2 轮：SHY 减仓成交后为 AAPL/MSFT/GLD 建仓
    clock.now = _et(2026, 12, 1, 10, 31)
    runner.run_cycle()
    buy_syms = {o.symbol for o in broker.open_orders() if o.side == "BUY"}
    assert buy_syms == {"AAPL", "MSFT", "GLD"}
    assert not swing_state.exists()

    # 第 3 轮：全部成交并完成月度调仓落盘
    clock.now = _et(2026, 12, 1, 10, 32)
    runner.run_cycle()
    pos3 = broker.positions()
    assert set(pos3.keys()) == {"SHY", "AAPL", "MSFT", "GLD"}
    assert swing_state.exists()
    assert json.loads(swing_state.read_text(encoding="utf-8"))["last_rebalance_ym"] == "2026-12"


# ---------------------------------------------------------------------------
# 5. KILL_SWITCH 与保护性 SELL 100% 生效
# ---------------------------------------------------------------------------
def test_allweather_kill_switch_blocks_buy_and_allows_protective_sell() -> None:
    now = _et(2026, 12, 1, 10, 30)
    cfg_aw = settings_for_strategy("allweather_hrp_dual_mom", capital_usd=10_000.0)
    q_aapl = _quote("AAPL", 100.0, now)
    q_shy = _quote("SHY", 82.0, now)

    st_kill = RiskState(
        now=now,
        kill_switch_active=True,
        cash=10_000.0,
        positions={"AAPL": Position("AAPL", 20.0, 105.0, 2_000.0)},
        open_orders=[],
        orders_today=0,
        daily_pnl=-200.0,
        llm_fresh=False,
        llm_lights={"AAPL": "red", "SHY": "missing"},
    )

    # KILL_SWITCH 激活时，严禁任何 BUY（包括股票与避风港 SHY）
    res_buy_stock = check_order(OrderIntent("AAPL", "BUY", q_aapl, desired_notional=1_000.0), st_kill, cfg_aw)
    res_buy_shy = check_order(OrderIntent("SHY", "BUY", q_shy, desired_notional=2_000.0), st_kill, cfg_aw)
    assert isinstance(res_buy_stock, Rejected)
    assert "KILL_SWITCH" in res_buy_stock.reason
    assert isinstance(res_buy_shy, Rejected)
    assert "KILL_SWITCH" in res_buy_shy.reason

    # 保护性 SELL 永不被 KILL_SWITCH 或 LLM 红灯/过期阻拦
    res_sell = check_order(
        OrderIntent("AAPL", "SELL", q_aapl, desired_quantity=20.0, reason="盘中硬止损触发"),
        st_kill,
        cfg_aw,
    )
    assert isinstance(res_sell, Approved)
    assert res_sell.side == "SELL"
    assert res_sell.quantity == 20.0

    # 严禁裸卖空未持有标的
    res_naked_short = check_order(
        OrderIntent("MSFT", "SELL", _quote("MSFT", 100.0, now), desired_quantity=5.0, reason="naked"),
        st_kill,
        cfg_aw,
    )
    assert isinstance(res_naked_short, Rejected)
