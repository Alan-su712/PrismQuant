"""加密货币衍生品区（Alpha-X / Crypto Omni）P0+P1+P2 深度加固专项测试。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.data.bars import Bar
from quant_system.engine.runner import _resolve_sidecar_crypto_venue
from quant_system.prism_core.alpha_x.crypto_runner import (
    compute_adaptive_isolated_leverage,
    run_alpha_x_cycle,
)
from quant_system.prism_core.alpha_x.execution_fsm import (
    ConvexityExecutionFSM,
    build_attribution_report,
)
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal
from quant_system.venues.perps.base import ExchangeProfile, OrderBookImbalance
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def _make_signal(
    symbol: str = "SOLUSDT",
    action: str = "LONG",
    entry: float = 100.0,
    stop: float = 98.0,
    tp: float = 106.0,
    leverage: int = 5,
) -> AlphaXSignal:
    return AlphaXSignal(
        symbol=symbol,
        venue_id="binance",
        regime="SQUEEZE_BREAKOUT",
        action=action,
        conviction=86.0,
        expected_rr=3.0,
        entry_price=entry,
        maker_limit_price=entry,
        stop_price=stop,
        take_profit_price=tp,
        stop_dist_pct=round(abs(entry - stop) / max(1e-9, entry) * 100.0, 4),
        recommended_leverage=leverage,
        rationale="unit-test-signal",
    )


def test_five_real_simulated_round_trips_with_clock_controls(tmp_path, futures_history):
    from types import SimpleNamespace

    from quant_system.crypto_derivs.futures_risk_guard import CryptoLiveGate
    from quant_system.prism_core.alpha_x.crypto_runner import step_ws_fast_positions

    start = datetime(2024, 2, 5, 14, tzinfo=timezone.utc)
    state = tmp_path / "binance_paper_state.json"
    cfg = tmp_path / "settings.json"
    cfg.write_text(json.dumps(dict(venue="binance", crypto_strategy_mode="alpha_x",
                                   execution_mode="paper", dry_run_orders=False)), encoding="utf8")
    attr = tmp_path / "stats.json"
    gate = dict(venue_id="binance", strategy_mode="alpha_x", paper_state_path=state,
                futures_paper_ledger_path=tmp_path / "absent.json", kill_switch_path=tmp_path / "stop")
    for i in range(5):
        now = start + timedelta(hours=i)
        sym = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT")[i]
        fsm = ConvexityExecutionFSM("binance", state_path=state, attribution_path=attr)
        fsm.bind_paper_scope("alpha_x")
        assert fsm.try_open_from_signal(_make_signal(sym), max_risk_pct=0.2, now=now)["ok"]
        assert not fsm.update_positions({sym: 97}, now=now - timedelta(milliseconds=1))
        decision = now + timedelta(seconds=10)
        tick = dict(mark_price=97, last_update_ms=int(decision.timestamp() * 1000) + 1)
        feed = SimpleNamespace(all_snapshots=lambda: {sym: tick})
        kwargs = dict(runtime_config_path=cfg, kill_switch_path=tmp_path / "stop",
                      state_path=state, attribution_path=attr, now=decision)
        assert not step_ws_fast_positions("binance", feed, **kwargs)["events"]
        assert not CryptoLiveGate.check(**gate, now=decision)["passed"]
        tick["last_update_ms"] -= 1
        events = step_ws_fast_positions("binance", feed, **kwargs)["events"]
        assert any(e["event"] == "CLOSED" for e in events)
        result = CryptoLiveGate.check(**gate, now=decision)
        assert result["paper_fills"] == i + 1 and result["passed"] == (i == 4)
    assert not CryptoLiveGate.check(**gate, now=decision - timedelta(milliseconds=1))["passed"]


def test_p0_2_current_drawdown_unlocks_historical_max_dd_and_scales_tiers(tmp_path: Path) -> None:
    """历史 max_drawdown_pct=21.87% 不得永久锁死开仓；实时回撤须支持三段式控仓与回落自动解冻。"""
    st_path = tmp_path / "alpha_x_state.json"
    fsm = ConvexityExecutionFSM(
        venue_id="binance",
        state_path=st_path,
        initial_capital_usd=10_000.0,
        risk_profile="standard",
        max_dd_stop_pct=20.0,
    )
    t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)

    # 1) 模拟曾出现 21.87% 历史最大回撤，但当前净值已修复至回撤仅 2.0% -> 必须正常放行满速开仓
    fsm.state["peak_equity_usd"] = 14_000.0
    fsm.state["wallet_balance_usd"] = 13_720.0
    fsm.state["max_drawdown_pct"] = 21.87
    fsm._recompute()
    assert fsm.state["current_drawdown_pct"] == pytest.approx(2.0, abs=0.05)

    res_ok = fsm.try_open_from_signal(
        _make_signal("ETHUSDT", "LONG", entry=2000.0, stop=1960.0, tp=2120.0, leverage=6),
        leverage_override=6,
        max_risk_pct=1.5,
        now=t0,
    )
    assert res_ok["ok"] is True
    full_notional = float(res_ok["position"]["notional_usd"])

    # 2) 实时回撤进入缓冲带 (10.0% >= 8.0%, < 20.0%) -> 自动降半风险预算与杠杆
    fsm.state["positions"].clear()
    fsm.state["peak_equity_usd"] = 14_000.0
    fsm.state["wallet_balance_usd"] = 12_600.0  # current_dd = 10.0%
    fsm._recompute()
    assert fsm.state["current_drawdown_pct"] == pytest.approx(10.0, abs=0.05)

    res_half = fsm.try_open_from_signal(
        _make_signal("BTCUSDT", "LONG", entry=100_000.0, stop=98_000.0, tp=106_000.0, leverage=8),
        leverage_override=8,
        max_risk_pct=1.5,
        now=t0 + timedelta(minutes=1),
    )
    assert res_half["ok"] is True
    assert int(res_half["position"]["leverage"]) <= 5
    assert int(res_half["position"]["leverage"]) < 8
    assert float(res_half["position"]["notional_usd"]) < full_notional * 0.65

    # 3) 实时回撤触及 20.5% -> 触发熔断锁死，拒开新仓
    fsm.state["positions"].clear()
    fsm.state["peak_equity_usd"] = 14_000.0
    fsm.state["wallet_balance_usd"] = 11_130.0  # current_dd = 20.5%
    fsm._recompute()
    res_block = fsm.try_open_from_signal(
        _make_signal("SOLUSDT", "LONG", entry=100.0, stop=98.0, tp=106.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        now=t0 + timedelta(minutes=2),
    )
    assert res_block["ok"] is False
    assert fsm.state["dd_circuit_latched"] is True

    # 4) 净值修复至 current_dd = 15.0% (<= 20% * 0.85 = 17%) -> 自动解冻放行
    fsm.state["wallet_balance_usd"] = 11_900.0  # current_dd = 15.0%
    fsm._recompute()
    res_recover = fsm.try_open_from_signal(
        _make_signal("SOLUSDT", "LONG", entry=100.0, stop=98.0, tp=106.0, leverage=6),
        leverage_override=6,
        max_risk_pct=1.5,
        now=t0 + timedelta(minutes=3),
    )
    assert res_recover["ok"] is True
    assert fsm.state["dd_circuit_latched"] is False


def test_p1_3_standard_leverage_cap_min_stop_width_and_45m_cooldown(tmp_path: Path) -> None:
    """standard 档严格 <=10x、常规杠杆最低止损宽 >=0.60%、硬止损后 45 分钟同币禁反手。"""
    # 1) standard 档即便开高倍沙盒也严控 <= 10x
    lev = compute_adaptive_isolated_leverage(
        base_recommended=25,
        atr_15m_pct=0.20,
        conviction=95.0,
        risk_profile="standard",
        allow_high_leverage_sandbox=True,
    )
    assert lev <= 10

    st_path = tmp_path / "alpha_x_p13.json"
    fsm = ConvexityExecutionFSM(
        venue_id="binance",
        state_path=st_path,
        initial_capital_usd=10_000.0,
        risk_profile="standard",
    )
    t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)

    # 2) 极窄止损 (0.15%) 应自动拉宽至 >= 0.60% 防止超大名义额爆手续费
    res_open = fsm.try_open_from_signal(
        _make_signal("SOLUSDT", "LONG", entry=100.0, stop=99.85, tp=103.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        now=t0,
    )
    assert res_open["ok"] is True
    pos = res_open["position"]
    stop_pct = abs(float(pos["entry_price"]) - float(pos["server_stop_price"])) / float(pos["entry_price"])
    assert stop_pct >= 0.00599

    # 3) 触发 SERVER_STOP_MARKET 硬止损 -> 写入 45 分钟冷却
    events = fsm.update_positions({"SOLUSDT": 99.0}, now=t0 + timedelta(minutes=5))
    assert any(e.get("reason") == "SERVER_STOP_MARKET" for e in events)
    assert "SOLUSDT" in (fsm.state.get("symbol_stop_cooldowns") or {})

    # 4) 10 分钟后立刻尝试反手做空 -> 必须被冷却拦截
    res_flip = fsm.try_open_from_signal(
        _make_signal("SOLUSDT", "SHORT", entry=99.0, stop=101.0, tp=93.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        now=t0 + timedelta(minutes=15),
    )
    assert res_flip["ok"] is False
    assert "冷却" in str(res_flip.get("reason") or "")

    # 5) 冷却 46 分钟后 -> 恢复放行
    res_after = fsm.try_open_from_signal(
        _make_signal("SOLUSDT", "SHORT", entry=99.0, stop=101.0, tp=93.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        now=t0 + timedelta(minutes=51),
    )
    assert res_after["ok"] is True


def test_p1_4_partial_tp_full_lifecycle_accounting_reconciles_exactly(tmp_path: Path) -> None:
    """40% 分批止盈与 60% 尾单平仓必须全额累计到 closed_trades，与 realized_pnl_usd 严丝合缝。"""
    st_path = tmp_path / "alpha_x_p14.json"
    fsm = ConvexityExecutionFSM(
        venue_id="binance",
        state_path=st_path,
        initial_capital_usd=10_000.0,
        risk_profile="standard",
    )
    t0 = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)

    # 入场 100，初始止损 98 (1R = 2.0)，止盈 112 (6R)
    res = fsm.try_open_from_signal(
        _make_signal("ETHUSDT", "LONG", entry=100.0, stop=98.0, tp=112.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        now=t0,
    )
    assert res["ok"] is True
    entry_fee = float(res["position"]["entry_fee_usd"])
    assert entry_fee > 0.0

    # 涨至 102.6 (+1.3R) -> 触发 BREAKEVEN_ARMED (+0.18% = 100.18)
    ev1 = fsm.update_positions({"ETHUSDT": 102.6}, now=t0 + timedelta(minutes=5))
    assert any(e.get("event") == "BREAKEVEN_ARMED" for e in ev1)
    assert fsm.state["positions"]["ETHUSDT"]["server_stop_price"] == pytest.approx(100.18, abs=1e-4)

    # 涨至 105.0 (+2.5R) -> 触发 PARTIAL_TP_40PCT
    ev2 = fsm.update_positions({"ETHUSDT": 105.0}, atr_pcts={"ETHUSDT": 1.0}, now=t0 + timedelta(minutes=10))
    assert any(e.get("event") == "PARTIAL_TP_40PCT" for e in ev2)
    partial_acc = float(fsm.state["positions"]["ETHUSDT"]["partial_realized_pnl_usd"])
    assert partial_acc > 0.0

    # 回撤触及追踪止损 -> 全平归档
    trail_stop = float(fsm.state["positions"]["ETHUSDT"]["server_stop_price"])
    ev3 = fsm.update_positions({"ETHUSDT": trail_stop - 0.1}, atr_pcts={"ETHUSDT": 1.0}, now=t0 + timedelta(minutes=15))
    assert any(e.get("reason") == "TRAILING_STOP_PROFIT" for e in ev3)

    closed = fsm.state["closed_trades"]
    assert len(closed) == 1
    tr = closed[0]
    assert float(tr["partial_pnl_usd"]) == pytest.approx(partial_acc, abs=1e-4)
    assert float(tr["pnl_usd"]) == pytest.approx(
        float(tr["partial_pnl_usd"]) + float(tr["final_leg_pnl_usd"]) - entry_fee,
        abs=1e-3,
    )
    # 全账本 realized_pnl_usd 与 closed_trades 求和分毫不差
    assert sum(float(x["pnl_usd"]) for x in closed) == pytest.approx(
        float(fsm.state["realized_pnl_usd"]),
        abs=1e-2,
    )
    assert float(tr["fee_usd"]) == pytest.approx(float(fsm.state["fees_paid_usd"]), abs=1e-2)

    att = build_attribution_report(fsm.state)
    assert "current_drawdown_pct" in att
    assert float(att["realized_pnl_usd"]) == pytest.approx(float(fsm.state["realized_pnl_usd"]), abs=1e-2)
    assert float(att["payoff_ratio"]) > 0.0


class _FakeOmniAdapter:
    """用于 P2-5 微结构毒性流与脉冲核离线确定性测试的轻量假适配器。"""

    def __init__(self) -> None:
        self.profile = ExchangeProfile(
            venue_id="binance",
            display_name="Binance Fake",
            display_name_zh="币安假适配器",
            domain="crypto",
            perp_api_label="USDT-M",
            supports_perpetuals=True,
            supports_tradfi_perps=True,
            supports_options=True,
            supports_alpha_pool=True,
            supports_funding_arb=True,
            maker_fee_bps=2.0,
            taker_fee_bps=5.0,
            default_min_notional_usd=5.0,
        )

    def has_credentials(self) -> bool:
        return False

    def exchange_info(self) -> dict[str, Any]:
        return {"symbols": {"BTCUSDT": {"symbol": "BTCUSDT", "min_notional": 5.0}}}

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        return {
            "BTCUSDT": {
                "mark_price": 70000.0,
                "last_funding_pct": 0.01,
                "annualized_funding_pct": 10.95,
            }
        }

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        return {"BTCUSDT": {"quote_volume_usd": 2500000000.0, "last_price": 70000.0}}

    def klines(
        self,
        symbol: str,
        *,
        interval: str = "15m",
        limit: int = 80,
        closed_only: bool = True,
    ) -> list[Bar]:
        base = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
        step_min = 15 if interval == "15m" else (60 if interval == "1h" else 240)
        bars: list[Bar] = []
        px = 68_000.0
        for i in range(limit):
            px += 25.0
            bars.append(
                Bar(
                    symbol=symbol,
                    timestamp=base + timedelta(minutes=step_min * i),
                    open=px - 10.0,
                    high=px + 30.0,
                    low=px - 20.0,
                    close=px,
                    volume=120.0,
                )
            )
        return bars

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        return OrderBookImbalance(
            symbol=symbol,
            best_bid=69_999.0,
            best_ask=70_001.0,
            spread_bps=0.28,
            bid_notional_top10=450_000.0,
            ask_notional_top10=280_000.0,
            imbalance_ratio=0.23,
        )

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        return {"oi_change_pct": 1.8}

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        return {"window_ratio": 2.4}


def test_p2_5_vpin_flows_without_ws_and_pulse_uses_current_dd(tmp_path: Path) -> None:
    """无 WS 逐笔流时用真实 24h 量能+CVD 驱动 VPIN>0，且 Pulse 核不再被历史 21.87% 锁死为 DEFENSIVE_FLAT。"""
    cfg_p = tmp_path / "user_config.json"
    st_p = tmp_path / "alpha_x_state.json"
    att_p = tmp_path / "attribution_report.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            crypto_exec_mode="usdm_futures",
            crypto_ws_fast_mode=False,
        ),
        cfg_p,
    )
    # 预先写入一个历史 max_drawdown_pct=21.87% 但当前处于 14.5% 缓冲带 (<20% 硬停机线) 的账本
    fsm = ConvexityExecutionFSM(venue_id="binance", state_path=st_p, initial_capital_usd=10_000.0)
    fsm.state["peak_equity_usd"] = 14_000.0
    fsm.state["wallet_balance_usd"] = 11_970.0  # current_dd = 14.5%
    fsm.state["max_drawdown_pct"] = 21.87
    fsm.save()

    out = run_alpha_x_cycle(
        venue_id="binance",
        symbols=["BTCUSDT"],
        runtime_config_path=cfg_p,
        state_path=st_p,
        attribution_path=att_p,
        adapter=_FakeOmniAdapter(),
        allow_live_execution=False,
    )
    pk = out["state"]["pulse_kernel"]
    assert float(pk["max_vpin_toxicity"]) > 0.0
    assert float(pk["max_hawkes_intensity"]) > 0.25
    assert pk["lead_plan"]["execution_tactic"] != "DEFENSIVE_FLAT"
    assert float(out["state"]["current_drawdown_pct"]) == pytest.approx(14.5, abs=0.2)


def test_p2_5_autopilot_rotates_secondary_scan_pools_readonly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """加密看板调度器须轮询只读保鲜 tradfi_perps 与 binance_alpha，且严禁调用 run_alpha_x_cycle。"""
    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            crypto_exec_mode="usdm_futures",
            crypto_scan_pool="crypto_major",
        ),
        cfg_p,
    )
    called_pools: list[str] = []

    def _fake_scan(**kwargs: Any) -> dict[str, Any]:
        called_pools.append(str(kwargs.get("pool_mode")))
        return {"rows": [{"symbol": "BTCUSDT"}]}

    def _forbidden_alpha_x(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("看板 Autopilot 严禁调用 run_alpha_x_cycle")

    monkeypatch.setattr("quant_system.crypto_derivs.omni_scanner.scan_crypto_omni_matrix", _fake_scan)
    monkeypatch.setattr("quant_system.prism_core.alpha_x.crypto_runner.run_alpha_x_cycle", _forbidden_alpha_x)

    orch = AutopilotOrchestrator(runtime_config_path=cfg_p, auto_register_defaults=False)
    r1 = orch._job_crypto_omni_autopilot()
    r2 = orch._job_crypto_omni_autopilot()
    assert r1["ok"] is True and r2["ok"] is True
    assert "tradfi_perps" in called_pools
    assert "binance_alpha" in called_pools
    assert called_pools.count("crypto_major") == 2


def test_p0_1_sidecar_venue_prefers_exchange_with_open_positions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """美股切换期间，伴生守护线程优先选中有活跃杠杆持仓的加密交易所。"""
    paths = {
        "binance": tmp_path / "binance_state.json",
        "bybit": tmp_path / "bybit_state.json",
        "okx": tmp_path / "okx_state.json",
    }
    ConvexityExecutionFSM(venue_id="binance", state_path=paths["binance"]).save()
    fsm_bybit = ConvexityExecutionFSM(venue_id="bybit", state_path=paths["bybit"])
    fsm_bybit.state["positions"]["ETHUSDT"] = {"symbol": "ETHUSDT", "side": "SHORT", "quantity": 1.0}
    fsm_bybit.save()

    monkeypatch.setattr("quant_system.paths.crypto_alpha_state_path", lambda v: paths[v])
    chosen = _resolve_sidecar_crypto_venue(UserRuntimeConfig(venue="schwab"))
    assert chosen == "bybit"


def test_p0_2_zero_position_drawdown_circuit_enters_recovery_probe_after_cooldown(tmp_path: Path) -> None:
    """空仓触及 >=20% 回撤熔断时不得永久死锁：冷静期满后允许最多 1 笔 <=3x / 0.25x 轻仓爬坑试探。"""
    st_path = tmp_path / "alpha_x_probe.json"
    fsm = ConvexityExecutionFSM(
        venue_id="binance",
        state_path=st_path,
        initial_capital_usd=10_000.0,
        risk_profile="standard",
        max_dd_stop_pct=20.0,
    )
    t0 = datetime(2026, 12, 3, 14, 0, tzinfo=timezone.utc)
    # 模拟总收益仍为 +31.8%，但相对峰值回撤 20.95% 且 0 持仓
    fsm.state["peak_equity_usd"] = 16_673.28
    fsm.state["wallet_balance_usd"] = 13_179.84
    fsm.state["max_drawdown_pct"] = 21.87
    fsm._recompute()

    # 1) 刚触发熔断立即拒单进入冷静期
    r_imm = fsm.try_open_from_signal(
        _make_signal("ETHUSDT", "LONG", entry=2000.0, stop=1960.0, tp=2120.0, leverage=10),
        leverage_override=10,
        max_risk_pct=1.5,
        now=t0,
    )
    assert r_imm["ok"] is False
    assert fsm.state["dd_circuit_latched"] is True

    # 2) 冷静 6 分钟后（盈利账户利润回吐冷静期 5m）允许 1 笔 <=3x 低杠杆轻仓爬坑试探
    r_probe = fsm.try_open_from_signal(
        _make_signal("ETHUSDT", "LONG", entry=2000.0, stop=1960.0, tp=2120.0, leverage=10),
        leverage_override=10,
        max_risk_pct=1.5,
        now=t0 + timedelta(minutes=6),
    )
    assert r_probe["ok"] is True
    assert int(r_probe["position"]["leverage"]) <= 3

    # 3) 爬坑期间严格限制最多 1 槽位，第二笔开仓必须被拒
    r_second = fsm.try_open_from_signal(
        _make_signal("SOLUSDT", "LONG", entry=100.0, stop=98.0, tp=106.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        now=t0 + timedelta(minutes=7),
    )
    assert r_second["ok"] is False



def test_alpha_x_chop_filter_and_range_mean_reversion_router() -> None:
    """收紧 SQUEEZE_BREAKOUT 过滤低效震荡假突破，并在低效震荡超卖极值时触发低杠杆 RANGE_MEAN_REVERSION。"""
    from quant_system.prism_core.alpha_x.feature_bus import MultiTimeframeFeatures
    from quant_system.prism_core.alpha_x.regime_router import route_regime_signal

    def _feat(**kw: Any) -> MultiTimeframeFeatures:
        base = dict(
            symbol="SOLUSDT",
            venue_id="binance",
            mark_price=100.0,
            min_notional_usd=5.0,
            trend_4h_bias=0.15,
            trend_1h_bias=0.16,
            ker_15m=0.26,
            atr_15m_pct=1.0,
            atr_1h_pct=1.5,
            squeeze_ratio=0.90,
            breakout_z_15m=0.40,
            rsi6_15m=52.0,
            wick_lower_atr=0.2,
            wick_upper_atr=0.2,
            funding_rate_pct=0.01,
            annualized_funding_pct=10.95,
            oi_change_pct=0.4,
            taker_cvd_ratio=1.10,
            l2_imbalance=0.02,
            l2_spread_bps=3.0,
            volume_24h_usd=500_000_000.0,
        )
        base.update(kw)
        return MultiTimeframeFeatures(**base)

    # 1) 旧版 KER=0.26 / Z=0.40 震荡假突破必须被过滤观望
    sig_fake = route_regime_signal(_feat(ker_15m=0.26, breakout_z_15m=0.40))
    assert sig_fake.action == "HOLD"

    # 2) 真正高效率强趋势突破 (KER=0.42, Z=0.70, OI>0) 放行 SQUEEZE_BREAKOUT
    sig_real = route_regime_signal(_feat(ker_15m=0.42, breakout_z_15m=0.70, oi_change_pct=0.6))
    assert sig_real.action == "LONG"
    assert sig_real.regime == "SQUEEZE_BREAKOUT"

    # 3) 震荡盘整 (KER=0.18, |4h|<=0.25) 出现超卖极值与买盘支撑 -> 触发低杠杆 RANGE_MEAN_REVERSION
    sig_mr = route_regime_signal(
        _feat(
            ker_15m=0.18,
            trend_4h_bias=0.05,
            trend_1h_bias=-0.04,
            breakout_z_15m=-0.20,
            rsi6_15m=23.5,
            l2_imbalance=0.10,
            taker_cvd_ratio=0.98,
        )
    )
    assert sig_mr.action == "LONG"
    assert sig_mr.regime == "RANGE_MEAN_REVERSION"
    assert sig_mr.recommended_leverage <= 3


def test_alpha_x_tradfi_slot_quota_and_stale_time_stop(tmp_path: Path) -> None:
    """混合域下 TRADFI_PERP 最多占 1 槽保护加密槽位，且僵死超时的传统持仓自动触发 TIME_STOP_STALE 释放槽位。"""
    st_path = tmp_path / "alpha_x_quota.json"
    fsm = ConvexityExecutionFSM(
        venue_id="binance",
        state_path=st_path,
        initial_capital_usd=10_000.0,
        risk_profile="standard",
        stale_tradfi_hours=8.0,
        stale_crypto_hours=16.0,
    )
    t0 = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)

    # 第 1 个传统映射持仓成功开仓
    r1 = fsm.try_open_from_signal(
        _make_signal("QQQUSDT", "LONG", entry=500.0, stop=495.0, tp=515.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        asset_class="TRADFI_PERP",
        max_tradfi_slots=1,
        now=t0,
    )
    assert r1["ok"] is True

    # 第 2 个传统映射持仓必须被配额拦截
    r2 = fsm.try_open_from_signal(
        _make_signal("SPYUSDT", "LONG", entry=600.0, stop=594.0, tp=618.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        asset_class="TRADFI_PERP",
        max_tradfi_slots=1,
        now=t0,
    )
    assert r2["ok"] is False
    assert "配额" in str(r2.get("reason") or "")

    # 加密主流合约仍可顺畅占用其余 2 个专属槽位
    r3 = fsm.try_open_from_signal(
        _make_signal("BTCUSDT", "SHORT", entry=90_000.0, stop=91_500.0, tp=85_500.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        asset_class="CRYPTO_PERP",
        max_tradfi_slots=1,
        now=t0,
    )
    assert r3["ok"] is True

    # 9 小时后 QQQUSDT 仍在原地微利 (+0.2R < 0.5R) -> 触发 TIME_STOP_STALE 自动平仓释放槽位
    evs = fsm.update_positions(
        {"QQQUSDT": 501.0, "BTCUSDT": 89_500.0},
        now=t0 + timedelta(hours=9),
    )
    assert any(e.get("symbol") == "QQQUSDT" and e.get("reason") == "TIME_STOP_STALE" for e in evs)
    assert "QQQUSDT" not in fsm.state["positions"]
    assert "BTCUSDT" in fsm.state["positions"]


def test_alpha_x_two_stage_breakeven_3h_cooldown_and_strict_attribution(tmp_path: Path) -> None:
    """两段式保本 (1.1R 减半风险 -> 1.65R 锁 +0.25R)、3h 硬止损冷却及严口径归因告警回归。"""
    st_path = tmp_path / "alpha_x_two_stage.json"
    fsm = ConvexityExecutionFSM(
        venue_id="binance",
        state_path=st_path,
        initial_capital_usd=10_000.0,
        risk_profile="standard",
        breakeven_r=1.65,
        half_risk_r=1.10,
        breakeven_lock_r=0.25,
        partial_tp_r=2.40,
        stop_cooldown_seconds=10_800.0,
    )
    t0 = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)

    # 入场 100，止损 98 (1R = 2.0)，止盈 112 (6R)
    r_open = fsm.try_open_from_signal(
        _make_signal("ETHUSDT", "LONG", entry=100.0, stop=98.0, tp=112.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        now=t0,
    )
    assert r_open["ok"] is True

    # 1) 涨至 102.3 (+1.15R) -> 仅触发 HALF_RISK_ARMED，止损缩窄至 99.1 (-0.45R)，不贴成本线
    ev1 = fsm.update_positions({"ETHUSDT": 102.3}, now=t0 + timedelta(minutes=10))
    assert any(e.get("event") == "HALF_RISK_ARMED" for e in ev1)
    assert not any(e.get("event") == "BREAKEVEN_ARMED" for e in ev1)
    assert fsm.state["positions"]["ETHUSDT"]["server_stop_price"] == pytest.approx(99.1, abs=1e-4)

    # 2) 正常回调至 100.0 (旧版 1.2R 贴成本线会被扫渣) -> 新版安然持有！
    ev_pb = fsm.update_positions({"ETHUSDT": 100.0}, now=t0 + timedelta(minutes=20))
    assert ev_pb == []
    assert "ETHUSDT" in fsm.state["positions"]

    # 3) 继续拉升至 103.4 (+1.70R) -> 触发 BREAKEVEN_ARMED，锁定 +0.25R (100.5) 真实利润
    ev2 = fsm.update_positions({"ETHUSDT": 103.4}, now=t0 + timedelta(minutes=30))
    assert any(e.get("event") == "BREAKEVEN_ARMED" for e in ev2)
    assert fsm.state["positions"]["ETHUSDT"]["server_stop_price"] == pytest.approx(100.5, abs=1e-4)

    # 4) 验证 3 小时硬止损冷却：SOLUSDT 止损后 2 小时仍拦截、3 小时 5 分钟后放行
    fsm.try_open_from_signal(
        _make_signal("SOLUSDT", "LONG", entry=100.0, stop=98.0, tp=108.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        now=t0 + timedelta(minutes=35),
    )
    ev_sl = fsm.update_positions({"ETHUSDT": 103.4, "SOLUSDT": 97.5}, now=t0 + timedelta(minutes=40))
    assert any(e.get("symbol") == "SOLUSDT" and e.get("reason") == "SERVER_STOP_MARKET" for e in ev_sl)

    res_2h = fsm.try_open_from_signal(
        _make_signal("SOLUSDT", "SHORT", entry=97.0, stop=99.0, tp=91.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        now=t0 + timedelta(minutes=40) + timedelta(hours=2),
    )
    assert res_2h["ok"] is False
    assert "冷却" in str(res_2h.get("reason") or "")

    res_3h = fsm.try_open_from_signal(
        _make_signal("SOLUSDT", "SHORT", entry=97.0, stop=99.0, tp=91.0, leverage=5),
        leverage_override=5,
        max_risk_pct=1.5,
        now=t0 + timedelta(minutes=40) + timedelta(hours=3, minutes=5),
    )
    assert res_3h["ok"] is True

    # 5) 严格归因诊断：低盈亏比 + 高回撤绝不再误报“均衡”
    bad_state = {
        "venue": "binance",
        "risk_profile": "standard",
        "initial_capital_usd": 10_000.0,
        "equity_usd": 11_000.0,
        "current_drawdown_pct": 18.5,
        "max_drawdown_pct": 21.0,
        "realized_pnl_usd": 1000.0,
        "fees_paid_usd": 600.0,
        "closed_trades": [
            {"pnl_usd": 45.0, "reason": "BREAKEVEN_STOP", "regime": "SQUEEZE_BREAKOUT", "mfe_r": 1.4, "mae_r": 0.2},
            {"pnl_usd": 50.0, "reason": "BREAKEVEN_STOP", "regime": "SQUEEZE_BREAKOUT", "mfe_r": 1.5, "mae_r": 0.2},
            {"pnl_usd": 60.0, "reason": "BREAKEVEN_STOP", "regime": "SQUEEZE_BREAKOUT", "mfe_r": 1.6, "mae_r": 0.2},
            {"pnl_usd": -400.0, "reason": "SERVER_STOP_MARKET", "regime": "SQUEEZE_BREAKOUT", "mfe_r": 0.2, "mae_r": 1.0},
            {"pnl_usd": -380.0, "reason": "SERVER_STOP_MARKET", "regime": "SQUEEZE_BREAKOUT", "mfe_r": 0.1, "mae_r": 1.0},
            {"pnl_usd": 300.0, "reason": "TRAILING_STOP_PROFIT", "regime": "SQUEEZE_BREAKOUT", "mfe_r": 2.4, "mae_r": 0.1},
        ],
    }
    att = build_attribution_report(bad_state)
    notes_joined = " ".join(att["tuning_notes"])
    assert "均衡" not in notes_joined
    assert "盈亏比偏低" in notes_joined
    assert "回撤偏大" in notes_joined


def test_fix6_unified_leverage_gate_30x_redline_and_tradfi_guard_authority(tmp_path: Path, futures_history) -> None:
    """FIX-6: 30x 硬上限无论 sandbox=True/False 必拦；guard 批准结果是唯一权威，固定 30x TradFi(正常<=10x/非正常<=3x)实际杠杆与 FSM 仓位/数量/保证金严格一致；Adaptive 上限不受破坏。"""
    from quant_system.crypto_derivs.futures_risk_guard import CryptoLiveGate, FuturesRiskGuard
    from quant_system.prism_core.alpha_x import crypto_runner
    from quant_system.prism_core.alpha_x.crypto_runner import compute_adaptive_isolated_leverage
    from quant_system.venues.perps.base import ExchangeProfile, OrderBookImbalance

    guard = FuturesRiskGuard()
    ks_p = tmp_path / "KS_FIX6"
    regular_et = datetime(2026, 12, 2, 16, 0, tzinfo=timezone.utc)  # Wed 11:00 ET (美股正常时段)
    offhours_et = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)  # Sat 07:00 ET (美股非正常时段)

    # 1) sandbox=True 下 requested_leverage = 31 / 50 / 125 对 BTCUSDT 和 DOGEUSDT 全部拒绝！
    for sym in ("BTCUSDT", "DOGEUSDT"):
        for bad_lev in (31, 50, 125):
            chk = guard.evaluate_entry(
                symbol=sym,
                side="LONG",
                entry_price=100.0,
                stop_price=99.4,
                requested_leverage=bad_lev,
                margin_mode="ISOLATED",
                equity_usd=10_000.0,
                available_balance_usd=10_000.0,
                allow_high_leverage_sandbox=True,
                kill_switch_path=ks_p,
                now=regular_et,
            )
            assert chk.approved is False, f"{sym} {bad_lev}x 必须被拒绝"
            assert "HARD_MAX_LEVERAGE_30X" in chk.triggered_locks

            gate = CryptoLiveGate.check(
                kill_switch_path=ks_p,
                requested_capital_usd=50.0,
                live_capital_cap_usd=100.0,
                requested_leverage=bad_lev,
                allow_high_leverage_sandbox=True,
                margin_mode="ISOLATED",
                min_paper_trades=0,
            )
            assert gate["passed"] is False
            assert gate["max_allowed_leverage"] == 30

    # 合法 30x 在 sandbox=True 下仍可评估（且受 2.2x 强平安全垫约束），非 sandbox 下自动降档 <=10x
    chk_30_sb = guard.evaluate_entry(
        symbol="BTCUSDT",
        side="LONG",
        entry_price=100_000.0,
        stop_price=99_200.0,
        requested_leverage=30,
        margin_mode="ISOLATED",
        equity_usd=10_000.0,
        available_balance_usd=10_000.0,
        allow_high_leverage_sandbox=True,
        kill_switch_path=ks_p,
        now=regular_et,
    )
    assert chk_30_sb.approved is True and chk_30_sb.effective_leverage <= 30

    # 2) 固定模式 30x TradFi (NVDAUSDT): 正常时段实际杠杆 <=10x，非正常时段 <=3x，且 FSM 仓位/数量/保证金与实际下发完全一致
    class _TradFiLiveAdapter:
        observed_at = regular_et

        def __init__(self) -> None:
            self._b15 = _make_bars("NVDAUSDT", n=64, start=140.0, step=0.35, minutes=15, spike=True)
            self._b1h = _make_bars("NVDAUSDT", n=64, start=130.0, step=0.6, minutes=60)
            self._b4h = _make_bars("NVDAUSDT", n=48, start=120.0, step=1.0, minutes=240)
            self.mark = float(self._b15[-1].close)
            self.profile = ExchangeProfile(
                venue_id="binance", display_name="Binance", display_name_zh="币安", domain="crypto",
                perp_api_label="FAPI", supports_perpetuals=True, supports_tradfi_perps=True,
                supports_options=True, supports_alpha_pool=True, supports_funding_arb=True,
                maker_fee_bps=2.0, taker_fee_bps=5.0,
            )
            self.entry_calls: list[dict[str, Any]] = []

        def has_credentials(self) -> bool:
            return True

        def exchange_info(self) -> dict[str, Any]:
            return {"symbols": {"NVDAUSDT": {"min_notional": 5.0, "underlying_type": "EQUITY"}}}

        def premium_index(self, symbol: str | None = None) -> dict[str, Any]:
            return {"NVDAUSDT": {"mark_price": self.mark, "last_funding_pct": 0.01, "annualized_funding_pct": 10.95}}

        def ticker_24hr(self, symbol: str | None = None) -> dict[str, Any]:
            return {"NVDAUSDT": {"last_price": self.mark, "quote_volume_usd": 500_000_000.0}}

        def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
            return {"oi_change_pct": 1.8, "open_interest_usd": 30_000_000.0}

        def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
            return {"window_ratio": 1.25}

        def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
            return OrderBookImbalance("NVDAUSDT", self.mark - 0.02, self.mark + 0.02, 2.0, 200_000.0, 110_000.0, 0.25)

        def klines(self, symbol: str, *, interval: str = "1h", limit: int = 120, closed_only: bool = True) -> list[Any]:
            return (self._b15 if interval == "15m" else self._b1h if interval == "1h" else self._b4h)[-limit:]

        def options_iv_summary(self, underlying: str = "BTCUSDT") -> None:
            return None

        def alpha_hot_tokens(self, limit: int = 15) -> list[dict[str, Any]]:
            return []

        def account_summary(self) -> dict[str, Any]:
            return {"status": "ready", "configured": True, "wallet_balance_usd": 5_000.0, "margin_balance_usd": 5_000.0, "available_balance_usd": 5_000.0, "positions": []}

        def list_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
            return []

        def cancel_open_entry_order(self, symbol: str, *, order_id: str | None = None, client_order_id: str | None = None) -> dict[str, Any]:
            return {"symbol": symbol, "order_id": str(order_id or ""), "status": "CANCELED"}

        def get_entry_order_status(self, symbol: str, *, order_id: str | None = None, client_order_id: str | None = None) -> dict[str, Any]:
            return {"found": False, "terminal": True, "status": "NOT_FOUND"}

        def place_maker_protected_entry(self, **kwargs: Any) -> dict[str, Any]:
            self.entry_calls.append(kwargs)
            return {"entry_order": {"orderId": "tf-1", "status": "NEW"},
                    "stop_order": {"orderId": "tf-stop", "status": "NEW"}, **kwargs}

        def flatten_position(self, symbol: str) -> dict[str, Any]:
            return {"symbol": symbol, "closed": []}

    def _make_bars(sym: str, *, n: int, start: float, step: float, minutes: int, spike: bool = False) -> list[Any]:
        from quant_system.data.bars import Bar
        t0 = regular_et - timedelta(minutes=n * minutes)
        out = []
        px = start
        for i in range(n):
            o = px
            c = px + step * (1.2 if i % 4 else -0.25)
            out.append(Bar(symbol=sym, timestamp=t0 + timedelta(minutes=i * minutes), open=round(o, 4), high=round(max(o, c) + step * 0.4, 4), low=round(min(o, c) - step * 0.2, 4), close=round(c, 4), volume=1500.0))
            px = c
        if spike and out:
            p = out[-1]
            out[-1] = Bar(symbol=sym, timestamp=p.timestamp, open=p.open, high=round(p.close + 2.5, 4), low=round(p.close - 0.1, 4), close=round(p.close + 2.2, 4), volume=5000.0)
        return out

    cfg_tf = tmp_path / "rt_tf.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            execution_mode="live",
            live_auto_trade_enabled=True,
            dry_run_orders=False,
            crypto_exec_mode="usdm_futures",
            crypto_strategy_mode="alpha_x",
            crypto_trade_scope="tradfi_perps",
            crypto_leverage_mode="fixed",
            futures_leverage=30,
            futures_allow_high_leverage_sandbox=True,
            futures_live_capital_cap_usd=2_000.0,
            crypto_paper_capital_usd=2_000.0,
            crypto_ws_fast_mode=False,
        ),
        cfg_tf,
    )

    # 2a) 美股正常交易时段：固定请求 30x NVDAUSDT -> 实际下发与 FSM 均 <= 10x 且保证金/名义额完全一致
    ad_reg = _TradFiLiveAdapter()
    res_reg = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["NVDAUSDT"],
        trade_scope="tradfi_perps",
        leverage_mode="fixed",
        leverage_override=30,
        allow_live_execution=True,
        runtime_config_path=cfg_tf,
        secrets_path=tmp_path / "sec_tf.json",
        kill_switch_path=ks_p,
        adapter=ad_reg,
        state_path=tmp_path / "tf_reg_state.json",
        attribution_path=tmp_path / "tf_reg_attr.json",
        now=regular_et,
    )
    assert res_reg["execution_mode"] == "live"
    assert len(ad_reg.entry_calls) == 1
    sent_reg = ad_reg.entry_calls[0]
    fsm_pos_reg = res_reg["state"]["positions"]["NVDAUSDT"]
    assert 1 <= int(sent_reg["leverage"]) <= 10
    assert int(sent_reg["leverage"]) == int(fsm_pos_reg["leverage"])
    assert abs(float(sent_reg["quantity"]) - float(fsm_pos_reg["quantity"])) <= 1e-6
    assert abs(float(fsm_pos_reg["isolated_margin_usd"]) - float(fsm_pos_reg["notional_usd"]) / int(fsm_pos_reg["leverage"])) <= 0.05

    # 2b) 美股非正常交易时段（周末）：固定请求 30x NVDAUSDT -> 实际下发与 FSM 均 <= 3x 且一致
    ad_off = _TradFiLiveAdapter()
    res_off = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["NVDAUSDT"],
        trade_scope="tradfi_perps",
        leverage_mode="fixed",
        leverage_override=30,
        allow_live_execution=True,
        runtime_config_path=cfg_tf,
        secrets_path=tmp_path / "sec_tf.json",
        kill_switch_path=ks_p,
        adapter=ad_off,
        state_path=tmp_path / "tf_off_state.json",
        attribution_path=tmp_path / "tf_off_attr.json",
        now=offhours_et,
    )
    assert res_off["execution_mode"] == "live"
    assert len(ad_off.entry_calls) == 1
    sent_off = ad_off.entry_calls[0]
    fsm_pos_off = res_off["state"]["positions"]["NVDAUSDT"]
    assert 1 <= int(sent_off["leverage"]) <= 3
    assert int(sent_off["leverage"]) == int(fsm_pos_off["leverage"])
    assert abs(float(sent_off["quantity"]) - float(fsm_pos_off["quantity"])) <= 1e-6
    assert abs(float(fsm_pos_off["isolated_margin_usd"]) - float(fsm_pos_off["notional_usd"]) / int(fsm_pos_off["leverage"])) <= 0.05

    # 3) 验证 reconcile_position_to_guard 契约：guard_quantity=0 拒绝、杠杆只降不升、leverage_override=0 拒绝
    fsm_edge = ConvexityExecutionFSM("binance", state_path=tmp_path / "edge_fsm.json", initial_capital_usd=10_000.0)
    r_zero_lev = fsm_edge.try_open_from_signal(
        _make_signal("BTCUSDT", "LONG", entry=60_000.0, stop=59_000.0, tp=63_000.0, leverage=5),
        leverage_override=0,
        now=regular_et,
    )
    assert r_zero_lev["ok"] is False
    r_open = fsm_edge.try_open_from_signal(
        _make_signal("BTCUSDT", "LONG", entry=60_000.0, stop=59_000.0, tp=63_000.0, leverage=6),
        leverage_override=6,
        now=regular_et,
    )
    assert r_open["ok"] is True
    assert fsm_edge.reconcile_position_to_guard("BTCUSDT", effective_leverage=6, guard_quantity=0.0)["ok"] is False
    rec_no_raise = fsm_edge.reconcile_position_to_guard("BTCUSDT", effective_leverage=10, guard_quantity=0.5)
    assert rec_no_raise["ok"] is True
    assert rec_no_raise["position"]["leverage"] == 6  # 绝不反抬杠杆

    # 4) 验证 Falsy-Zero (equity_usd=0.0) 不绕过风控、脏峰值 (<initial_capital_usd) 仍触发 5% 熔断，以及 FSM 与 guard 杠杆/数量冲突时 guard 为唯一权威
    st_zero = tmp_path / "zero_eq.json"
    st_zero.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "venue": "binance",
                "initial_capital_usd": 100.0,
                "wallet_balance_usd": 0.0,
                "available_balance_usd": 0.0,
                "equity_usd": 0.0,
                "peak_equity_usd": 100.0,
                "positions": {},
                "closed_trades": [],
            }
        ),
        encoding="utf-8",
    )
    ad_zero = _TradFiLiveAdapter()
    res_zero = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["NVDAUSDT"],
        trade_scope="tradfi_perps",
        leverage_mode="fixed",
        leverage_override=10,
        allow_live_execution=True,
        runtime_config_path=cfg_tf,
        secrets_path=tmp_path / "sec_tf.json",
        kill_switch_path=ks_p,
        adapter=ad_zero,
        state_path=st_zero,
        attribution_path=tmp_path / "zero_attr.json",
        now=regular_et,
    )
    assert ad_zero.entry_calls == []
    assert res_zero["opened"] == []

    # 5) Adaptive 模式正常上限不受破坏
    assert 20 <= compute_adaptive_isolated_leverage(base_recommended=15, atr_15m_pct=0.25, conviction=90.0, risk_profile="micro_challenge", allow_high_leverage_sandbox=True, is_tradfi_perp=False) <= 30
    assert compute_adaptive_isolated_leverage(base_recommended=10, atr_15m_pct=0.25, conviction=90.0, risk_profile="standard", allow_high_leverage_sandbox=False, is_tradfi_perp=False) <= 5
    assert compute_adaptive_isolated_leverage(base_recommended=15, atr_15m_pct=0.35, conviction=88.0, risk_profile="micro_challenge", allow_high_leverage_sandbox=True, is_tradfi_perp=True) <= 10


def test_p0_5_binance_protected_entry_safe_rollback_preserves_existing_and_opposite_positions() -> None:
    """P0-5: Binance STOP_MARKET 失败回滚必须按基线增量且上限 <= qty_f，绝不误平既有 2.0 BTC 或对反向仓发 -2022，且 NOT_FOUND 必 fail-closed。"""
    import urllib.parse

    from quant_system.broker.base import BrokerError
    from quant_system.venues.perps.binance_perp import BinanceFuturesClient

    # 场景 1: 已有 +2.0 BTC 多仓，新下 0.1 BTC LIMIT 未成交且 STOP_MARKET 失败 -> 绝不发 MARKET 平仓单
    s1_market_orders: list[dict[str, list[str]]] = []

    def _tr_existing_unfilled(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(p.query)
        if p.path in ("/fapi/v1/marginType", "/fapi/v1/leverage"):
            return {"code": 200, "msg": "ok"}
        if method == "GET" and p.path == "/fapi/v2/positionRisk":
            return [{"symbol": "BTCUSDT", "positionAmt": "2.000"}]
        if method == "POST" and p.path == "/fapi/v1/order":
            otype = (qs.get("type") or [""])[0]
            if otype == "STOP_MARKET":
                raise BrokerError("rejected", "-2021 stop failed")
            if otype == "MARKET":
                s1_market_orders.append(qs)
            return {"orderId": 1001, "status": "NEW", "executedQty": "0.000"}
        if method == "DELETE" and p.path == "/fapi/v1/order":
            return {"orderId": 1001, "status": "CANCELED", "executedQty": "0.000"}
        return {}

    cli1 = BinanceFuturesClient(api_key="k", api_secret="s", transport=_tr_existing_unfilled)
    cli1._meta_cache["BTCUSDT"] = {"step_size": 0.001, "tick_size": 0.1}
    with pytest.raises(BrokerError) as err1:
        cli1.place_protected_entry(
            symbol="BTCUSDT",
            side="BUY",
            quantity=0.1,
            leverage=5,
            stop_price=58000.0,
            limit_price=60000.0,
            order_type="LIMIT",
            post_only=True,
        )
    assert err1.value.category == "rejected"
    assert s1_market_orders == []

    # 场景 2: 已有 +2.0 BTC 多仓，新下 0.1 BTC LIMIT 部分成交 0.04（positionAmt 2.0 -> 2.04）-> 仅回滚 0.04，保护原 2.0 BTC
    s2_market_orders: list[dict[str, list[str]]] = []
    s2_risk_reads = {"n": 0}

    def _tr_existing_partial(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(p.query)
        if p.path in ("/fapi/v1/marginType", "/fapi/v1/leverage"):
            return {"code": 200, "msg": "ok"}
        if method == "GET" and p.path == "/fapi/v2/positionRisk":
            s2_risk_reads["n"] += 1
            amt = "2.000" if s2_risk_reads["n"] == 1 else "2.040"
            return [{"symbol": "BTCUSDT", "positionAmt": amt}]
        if method == "POST" and p.path == "/fapi/v1/order":
            otype = (qs.get("type") or [""])[0]
            if otype == "STOP_MARKET":
                raise BrokerError("rejected", "-2021 stop failed")
            if otype == "MARKET":
                s2_market_orders.append(qs)
            return {"orderId": 1002, "status": "PARTIALLY_FILLED", "executedQty": "0.040"}
        if method == "DELETE" and p.path == "/fapi/v1/order":
            return {"orderId": 1002, "status": "CANCELED", "filled_quantity": 0.04}
        return {}

    cli2 = BinanceFuturesClient(api_key="k", api_secret="s", transport=_tr_existing_partial)
    cli2._meta_cache["BTCUSDT"] = {"step_size": 0.001, "tick_size": 0.1}
    with pytest.raises(BrokerError) as err2:
        cli2.place_protected_entry(
            symbol="BTCUSDT",
            side="BUY",
            quantity=0.1,
            leverage=5,
            stop_price=58000.0,
            limit_price=60000.0,
            order_type="LIMIT",
            post_only=True,
        )
    assert err2.value.category == "rejected"
    assert len(s2_market_orders) == 1
    assert float(s2_market_orders[0]["quantity"][0]) == pytest.approx(0.04)
    assert s2_market_orders[0]["side"][0] == "SELL"

    # 场景 3: 已有 -2.0 BTC 反向空仓，新下 0.1 BTC BUY LIMIT 未成交且 STOP_MARKET 失败 -> 绝不发 SELL reduceOnly 触发 -2022
    s3_market_orders: list[dict[str, list[str]]] = []

    def _tr_opposite_pos(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(p.query)
        if p.path in ("/fapi/v1/marginType", "/fapi/v1/leverage"):
            return {"code": 200, "msg": "ok"}
        if method == "GET" and p.path == "/fapi/v2/positionRisk":
            return [{"symbol": "BTCUSDT", "positionAmt": "-2.000"}]
        if method == "POST" and p.path == "/fapi/v1/order":
            otype = (qs.get("type") or [""])[0]
            if otype == "STOP_MARKET":
                raise BrokerError("rejected", "-2021 stop failed")
            if otype == "MARKET":
                s3_market_orders.append(qs)
                raise BrokerError("rejected", "-2022 ReduceOnly Order is rejected")
            return {"orderId": 1003, "status": "NEW", "executedQty": "0.000"}
        if method == "DELETE" and p.path == "/fapi/v1/order":
            return {"orderId": 1003, "status": "CANCELED", "executedQty": "0.000"}
        return {}

    cli3 = BinanceFuturesClient(api_key="k", api_secret="s", transport=_tr_opposite_pos)
    cli3._meta_cache["BTCUSDT"] = {"step_size": 0.001, "tick_size": 0.1}
    with pytest.raises(BrokerError) as err3:
        cli3.place_protected_entry(
            symbol="BTCUSDT",
            side="BUY",
            quantity=0.1,
            leverage=5,
            stop_price=58000.0,
            limit_price=60000.0,
            order_type="LIMIT",
            post_only=True,
        )
    assert err3.value.category == "rejected"
    assert s3_market_orders == []

    # 场景 4: 撤单失败后查单返回 NOT_FOUND (found=False) -> 绝不视为 cancel_confirmed=True，必抛 fatal
    def _tr_cancel_fail_not_found(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(p.query)
        if p.path in ("/fapi/v1/marginType", "/fapi/v1/leverage"):
            return {"code": 200, "msg": "ok"}
        if method == "GET" and p.path == "/fapi/v2/positionRisk":
            return [{"symbol": "BTCUSDT", "positionAmt": "0.000"}]
        if method == "POST" and p.path == "/fapi/v1/order":
            if (qs.get("type") or [""])[0] == "STOP_MARKET":
                raise BrokerError("rejected", "-2021 stop failed")
            return {"orderId": 1004, "status": "NEW", "executedQty": "0.000"}
        if method == "DELETE" and p.path == "/fapi/v1/order":
            raise BrokerError("network", "DELETE timed out")
        if method == "GET" and p.path == "/fapi/v1/order":
            raise BrokerError("rejected", "Binance Futures 错误 (-2013): Order does not exist.")
        return {}

    cli4 = BinanceFuturesClient(api_key="k", api_secret="s", transport=_tr_cancel_fail_not_found)
    cli4._meta_cache["BTCUSDT"] = {"step_size": 0.001, "tick_size": 0.1}
    with pytest.raises(BrokerError) as err4:
        cli4.place_protected_entry(
            symbol="BTCUSDT",
            side="BUY",
            quantity=0.1,
            leverage=5,
            stop_price=58000.0,
            limit_price=60000.0,
            order_type="LIMIT",
            post_only=True,
        )
    assert err4.value.category == "fatal"

    # 场景 5: 杠杆超限统一强制 30x 硬顶红线拒单
    with pytest.raises(BrokerError) as err_lev:
        cli4.ensure_isolated_and_leverage("BTCUSDT", 150)
    assert "30x" in str(err_lev.value)
    assert "严禁 50x/100x" not in str(err_lev.value)


def test_p0_6_pending_reconcile_positions_skipped_and_reconciled_before_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, futures_history
) -> None:
    """P0-6: pending_reconcile=True 占位仓位在 update_positions 中绝不产生 CLOSED/PARTIAL_TP；run_alpha_x_cycle 先对账再盯市。"""
    from quant_system.prism_core.alpha_x import crypto_runner

    st_path = tmp_path / "p06_fsm.json"
    fsm = ConvexityExecutionFSM(venue_id="binance", state_path=st_path, initial_capital_usd=10_000.0)
    t0 = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    res_open = fsm.try_open_from_signal(
        _make_signal("ETHUSDT", "LONG", entry=2000.0, stop=1960.0, tp=2120.0, leverage=5),
        leverage_override=5,
        now=t0,
    )
    assert res_open["ok"] is True
    fsm.state["positions"]["ETHUSDT"]["pending_reconcile"] = True
    fsm.save()

    # 价格跌穿强平价/止损价或暴涨超过 3R 都不得触发平仓或部分止盈
    evs_crash = fsm.update_positions({"ETHUSDT": 1000.0}, now=t0 + timedelta(minutes=1))
    evs_moon = fsm.update_positions({"ETHUSDT": 3000.0}, now=t0 + timedelta(minutes=2))
    assert evs_crash == []
    assert evs_moon == []
    assert "ETHUSDT" in fsm.state["positions"]
    assert fsm.state["closed_trades"] == []

    # 验证 run_alpha_x_cycle 中周期初 pending_live_intents 对账在 fsm.update_positions 之前执行
    call_order: list[str] = []
    orig_reconcile = crypto_runner._reconcile_crypto_pending_intent
    orig_update = ConvexityExecutionFSM.update_positions

    def _spy_reconcile(*args: Any, **kwargs: Any) -> bool:
        call_order.append("reconcile")
        return orig_reconcile(*args, **kwargs)

    def _spy_update(self: Any, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        call_order.append("update_positions")
        return orig_update(self, *args, **kwargs)

    monkeypatch.setattr(crypto_runner, "_reconcile_crypto_pending_intent", _spy_reconcile)
    monkeypatch.setattr(ConvexityExecutionFSM, "update_positions", _spy_update)

    cycle_state = tmp_path / "p06_cycle_state.json"
    fsm_pre = ConvexityExecutionFSM(venue_id="binance", state_path=cycle_state, initial_capital_usd=500.0)
    fsm_pre.state["positions"]["BTCUSDT"] = {
        "symbol": "BTCUSDT",
        "side": "LONG",
        "entry_price": 70000.0,
        "mark_price": 70000.0,
        "quantity": 0.01,
        "isolated_margin_usd": 140.0,
        "initial_stop_price": 69000.0,
        "server_stop_price": 69000.0,
        "take_profit_price": 73000.0,
        "liquidation_price": 60000.0,
        "r_unit_price": 1000.0,
        "pending_reconcile": True,
    }
    fsm_pre.state["pending_live_intents"]["BTCUSDT"] = {
        "symbol": "BTCUSDT",
        "client_order_id": "AXBNPENDING1",
        "status": "UNKNOWN",
        "side": "LONG",
        "venue": "binance",
        "quantity": 0.01,
        "baseline_position_known": True,
        "baseline_position_long": 0.0,
        "baseline_position_short": 0.0,
    }
    fsm_pre.save()

    class _PendingCycleAdapter(_FakeOmniAdapter):
        observed_at = t0

        def __init__(self) -> None:
            super().__init__()
            self.flatten_calls: list[str] = []

        def has_credentials(self) -> bool:
            return True

        def account_summary(self) -> dict[str, Any]:
            return {"status": "ready", "margin_balance_usd": 500.0, "wallet_balance_usd": 500.0, "positions": []}

        def list_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
            return []

        def cancel_open_entry_order(self, symbol: str, **kw: Any) -> dict[str, Any]:
            return {"status": "NOT_FOUND", "already_gone": True}

        def get_entry_order_status(self, symbol: str, **kw: Any) -> dict[str, Any]:
            return {"found": False, "terminal": False, "status": "NOT_FOUND"}

        def flatten_position(self, symbol: str) -> dict[str, Any]:
            self.flatten_calls.append(symbol)
            return {"symbol": symbol}

    cfg_p = tmp_path / "p06_cfg.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            execution_mode="live",
            live_auto_trade_enabled=True,
            dry_run_orders=False,
            crypto_exec_mode="usdm_futures",
            crypto_strategy_mode="alpha_x",
            futures_leverage=5,
            futures_live_capital_cap_usd=500.0,
            crypto_ws_fast_mode=False,
        ),
        cfg_p,
    )
    ad = _PendingCycleAdapter()
    run_alpha_x_cycle(
        venue_id="binance",
        symbols=["BTCUSDT"],
        allow_live_execution=True,
        runtime_config_path=cfg_p,
        secrets_path=tmp_path / "p06_sec.json",
        kill_switch_path=tmp_path / "p06_ks",
        adapter=ad,
        state_path=cycle_state,
        attribution_path=tmp_path / "p06_attr.json",
        now=t0,
    )
    assert call_order[:2] == ["reconcile", "update_positions"]
    assert ad.flatten_calls == []


def test_p1_11_base_terminal_statuses_and_strict_order_not_found_matching() -> None:
    """P1-11: PERP_TERMINAL_ORDER_STATUSES 含 PARTIALLYFILLEDCANCELED/MMP_CANCELED；is_order_not_found_error 不误匹配时间戳或单号。"""
    from quant_system.venues.perps.base import (
        PERP_TERMINAL_ORDER_STATUSES,
        is_order_not_found_error,
    )

    assert "PARTIALLYFILLEDCANCELED" in PERP_TERMINAL_ORDER_STATUSES
    assert "MMP_CANCELED" in PERP_TERMINAL_ORDER_STATUSES

    for positive in (
        "Binance Futures 错误 (-2011): Unknown order sent.",
        "Binance Futures 错误 (-2013): Order does not exist.",
        "Bybit V5 错误 (110001): order not exists",
        "OKX V5 错误 (51400): Cancellation failed",
        "OKX 子单拒单 (51603): Order does not exist",
        "Bitget Mix V2 API 错误 (43001): not exist",
        '{"code":"40768","msg":"fail"}',
        "51401: cancelled",
    ):
        assert is_order_not_found_error(positive) is True, f"should match: {positive}"

    for false_positive in (
        "network timeout on orderId=51400",
        "timestamp=1765140012345 connection reset",
        "price=51400.5 rejected by risk",
        "GP-2013 portfolio timeout",
        "clientOrderId=AX43001 gateway 502",
        "order 110001 read timed out",
    ):
        assert is_order_not_found_error(false_positive) is False, f"must NOT match: {false_positive}"


def test_p1_12_cid_continuity_r1_reconcile_unique_close_cid_exact_symbol_and_lazy_reduce(monkeypatch) -> None:
    """P1-12: Binance -5022 <=36 _R1 确定性重试、对账查 _R1 + 唯一归因 close_cid、精确 symbol 过滤与三所 reduce_position 懒加载。"""
    import urllib.parse
    from types import SimpleNamespace

    from quant_system.broker.base import BrokerError
    from quant_system.prism_core.alpha_x.crypto_runner import (
        _crypto_position_sides,
        _fetch_live_open_orders,
        _reconcile_crypto_pending_intent,
    )
    from quant_system.venues.perps.binance_perp import BinanceFuturesClient
    from quant_system.venues.perps.bybit_perp import BybitOmniAdapter
    from quant_system.venues.perps.okx_perp import OKXOmniAdapter

    # 1) Binance -5022 重试 cid 严格 <= 36 且以 _R1 结尾
    sent_cids: list[str] = []

    def _bn_5022_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(p.query)
        if p.path in ("/fapi/v1/marginType", "/fapi/v1/leverage"):
            return {"code": 200}
        if method == "GET" and p.path == "/fapi/v2/positionRisk":
            return [{"symbol": "BTCUSDT", "positionAmt": "0"}]
        if method == "POST" and p.path == "/fapi/v1/order":
            otype = (qs.get("type") or [""])[0]
            if otype == "LIMIT":
                cid_now = (qs.get("newClientOrderId") or [""])[0]
                sent_cids.append(cid_now)
                if len(sent_cids) == 1:
                    raise BrokerError("rejected", "-5022 Due to the order could not be executed as maker, the Post Only order will be rejected.")
                return {"orderId": 77, "status": "NEW"}
            return {"orderId": 78, "status": "NEW"}
        return {}

    bn = BinanceFuturesClient(api_key="k", api_secret="s", transport=_bn_5022_tr)
    bn._meta_cache["BTCUSDT"] = {"step_size": 0.001, "tick_size": 0.1}
    long_cid = "A" * 36
    ack = bn.place_protected_entry(
        symbol="BTCUSDT",
        side="BUY",
        quantity=0.01,
        leverage=5,
        stop_price=58000.0,
        limit_price=60000.0,
        order_type="LIMIT",
        post_only=True,
        client_order_id=long_cid,
    )
    assert len(sent_cids) == 2
    assert sent_cids[1] == f"{long_cid[:33]}_R1"
    assert len(sent_cids[1]) == 36
    assert ack["client_order_id"] == sent_cids[1]

    # 2) _fetch_live_open_orders 精确匹配 PEPEUSDT，绝不把 1000PEPEUSDT 混入
    class _FakeOpenEx:
        def list_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
            return [
                {"symbol": "PEPEUSDT", "order_id": "1", "client_order_id": "C1", "status": "NEW"},
                {"symbol": "1000PEPEUSDT", "order_id": "2", "client_order_id": "C2", "status": "NEW"},
                {"symbol": "PEPE-USDT-SWAP", "order_id": "3", "client_order_id": "C3", "status": "NEW"},
            ]

    ok_o, items_o, _ = _fetch_live_open_orders(_FakeOpenEx(), symbol="PEPEUSDT")
    assert ok_o is True
    assert [x["order_id"] for x in items_o] == ["1", "3"]

    # 3) _crypto_position_sides 支持 quantity / qty / size / positionAmt
    assert _crypto_position_sides({"positions": [{"symbol": "SOLUSDT", "qty": 2.5, "side": "LONG"}]}, "SOLUSDT") == {
        "LONG": 2.5,
        "SHORT": 0.0,
    }
    assert _crypto_position_sides({"positions": [{"symbol": "SOLUSDT", "positionAmt": "-3.5"}]}, "SOLUSDT") == {
        "LONG": 0.0,
        "SHORT": 3.5,
    }

    # 4) 同一笔减仓延迟确认不能重发。同毫秒、同前缀的另一笔仍需独立编号。
    class _MiniFSM:
        def __init__(self) -> None:
            self.state: dict[str, Any] = {"positions": {}, "pending_live_intents": {}, "wallet_balance_usd": 100.0}

        def save(self) -> None:
            pass

    reduce_cids: list[str] = []
    pos_state = {"qty": 1.0}

    class _R1ReconcileAdapter:
        def get_entry_order_status(self, symbol: str, **kw: Any) -> dict[str, Any]:
            cid_q = kw.get("client_order_id") or ""
            if cid_q.endswith("_R1"):
                return dict(found=True, order_id="OPEN-" + cid_q, client_order_id=cid_q, status="FILLED",
                            symbol=symbol, side="BUY", quantity=1., filled_quantity=1., price=100.)
            if cid_q in reduce_cids and pos_state["qty"] == 0:
                raw = dict(orderId="CLOSE-" + cid_q, clientOrderId=cid_q, symbol=symbol, side="SELL",
                           executedQty=1., reduceOnly=True, status="FILLED")
                return dict(found=True, client_order_id=cid_q, raw=raw)
            return {"found": False, "terminal": False, "status": "NOT_FOUND"}

        def list_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
            return []

        def account_summary(self) -> dict[str, Any]:
            return {"status": "ready", "positions": [{"symbol": "SOLUSDT", "side": "LONG", "qty": pos_state["qty"]}]}

        def reduce_position(self, symbol: str, side: str, quantity: float, *, client_order_id: str | None = None) -> dict[str, Any]:
            reduce_cids.append(str(client_order_id or ""))
            pos_state["qty"] = 0.5
            return {"ok": True}

    fsm_r1 = _MiniFSM()
    ad_r1 = _R1ReconcileAdapter()
    with monkeypatch.context() as frozen:
        frozen.setattr("time.time", lambda: 1_700_000_000.)
        for i in (1, 2):
            cid = f"AXBN12345678901234567890123{i}"
            submitted = dict(symbol="SOLUSDT", client_order_id=cid, sent_cid=cid+"_R1", side="BUY",
                             requested_quantity=1., requested_price=100., quantity=1., price=100.)
            intent_r1 = dict(symbol="SOLUSDT", client_order_id=cid, status="UNKNOWN", side="LONG",
                             venue="binance", quantity=1., entry_price=100., submitted_entry=submitted,
                             baseline_position_known=True, baseline_position_long=0., baseline_position_short=0.)
            pos_state["qty"] = 1.
            fsm_r1.state["pending_live_intents"]["SOLUSDT"] = intent_r1

            def check():
                return _reconcile_crypto_pending_intent(
                    ad_r1, fsm_r1, "SOLUSDT", intent_r1, rt_cfg=SimpleNamespace(),
                    live_executions=[], live_errors=[], step_events=[],
                )

            ok1 = check()
            assert ok1 is False
            assert check() is False
            assert len(reduce_cids) == i and "SOLUSDT" in fsm_r1.state["pending_live_intents"]
            pos_state["qty"] = 0.
            ok2 = check()
            assert ok2 is True
            assert not fsm_r1.state["pending_live_intents"]
    assert len(reduce_cids) == 2
    assert reduce_cids[0] != reduce_cids[1]
    assert all(c.isalnum() and len(c) <= 28 for c in reduce_cids)

    # 5) Binance / Bybit / OKX reduce_position 规范化非法/超长 client_order_id，并在非 custom_transport 下懒加载 exchange_info
    bn_red_qs: list[dict[str, list[str]]] = []

    def _bn_red_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if p.path == "/fapi/v1/exchangeInfo":
            return {"symbols": [{"symbol": "SOLUSDT", "status": "TRADING", "filters": [{"filterType": "LOT_SIZE", "stepSize": "0.1"}]}]}
        if p.path == "/fapi/v1/order":
            bn_red_qs.append(urllib.parse.parse_qs(p.query))
            return {"orderId": 1}
        return {}

    bn2 = BinanceFuturesClient(api_key="k", api_secret="s", transport=_bn_red_tr)
    bn2._has_custom_transport = False
    bn2.reduce_position("SOLUSDT", "LONG", 0.57, client_order_id="bad cid!@" + "x" * 40)
    assert bn_red_qs[0]["quantity"][0] == "0.5"
    assert len(bn_red_qs[0]["newClientOrderId"][0]) <= 36

    by_bodies: list[dict[str, Any]] = []

    def _by_red_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if p.path == "/v5/market/instruments-info":
            return {"retCode": 0, "result": {"list": [{"symbol": "SOLUSDT", "status": "Trading", "lotSizeFilter": {"qtyStep": "0.1"}}]}}
        if body:
            by_bodies.append(json.loads(body.decode("utf-8")))
        return {"retCode": 0, "result": {"orderId": "by1"}}

    by2 = BybitOmniAdapter(api_key="k", api_secret="s", transport=_by_red_tr)
    by2._has_custom_transport = False
    by2.reduce_position("SOLUSDT", "LONG", 0.57, client_order_id="bad cid!@" + "y" * 40)
    assert by_bodies[0]["qty"] == "0.5"
    assert len(by_bodies[0]["orderLinkId"]) <= 36

    ok_bodies: list[dict[str, Any]] = []

    def _ok_red_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if p.path == "/api/v5/public/instruments":
            return {"code": "0", "data": [{"instId": "BTC-USDT-SWAP", "state": "live", "ctVal": "0.01", "lotSz": "1"}]}
        if body:
            ok_bodies.append(json.loads(body.decode("utf-8")))
        return {"code": "0", "data": [{"ordId": "ok1", "sCode": "0"}]}

    ok2 = OKXOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_ok_red_tr)
    ok2._has_custom_transport = False
    ok2.reduce_position("BTCUSDT", "LONG", 0.035, client_order_id="bad-cid!@" + "z" * 40)
    assert ok_bodies[0]["sz"] == "3"
    assert ok_bodies[0]["clOrdId"].isalnum() and len(ok_bodies[0]["clOrdId"]) <= 32


def test_p1_12_alt_perps_bitget_kucoin_gateio_hyperliquid_hardening() -> None:
    """P1-12: Bitget entrustedList=None / set-margin-mode / 不吞 set-leverage / reduce_position；4 所 NOT_FOUND terminal=False；KuCoin & HL 标志修复。"""
    import urllib.parse

    from quant_system.broker.base import BrokerError
    from quant_system.venues.perps.alt_perps import (
        BitgetOmniAdapter,
        GateIOOmniAdapter,
        HyperliquidOmniAdapter,
        KuCoinOmniAdapter,
    )

    # 1) Bitget: entrustedList=None -> []; set-margin-mode + set-leverage 不吞错 + 严格参数校验 + reduce_position
    bg_calls: list[tuple[str, dict[str, Any]]] = []
    fail_leverage = {"on": False}

    def _bg_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> dict[str, Any]:
        p = urllib.parse.urlparse(url).path
        payload = json.loads(body.decode("utf-8")) if body else {}
        bg_calls.append((p, payload))
        if p == "/api/v2/mix/order/orders-pending":
            return {"code": "00000", "data": {"entrustedList": None, "endId": None}}
        if p == "/api/v2/mix/account/set-leverage" and fail_leverage["on"]:
            return {"code": "40001", "msg": "leverage rejected"}
        if p == "/api/v2/mix/order/detail":
            return {"code": "43001", "msg": "order not exist"}
        return {"code": "00000", "data": {"orderId": "bg-ord-1"}}

    bg = BitgetOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_bg_tr)
    bg._meta_cache["BTCUSDT"] = {"step_size": 0.001, "tick_size": 0.1}
    assert bg.list_open_orders("BTCUSDT") == []

    # 严格校验 side & stop_price > 0
    with pytest.raises(BrokerError):
        bg.place_maker_protected_entry(
            symbol="BTCUSDT", side="HOLD", quantity=0.01, leverage=5, limit_price=60000.0, stop_price=58000.0
        )
    with pytest.raises(BrokerError):
        bg.place_maker_protected_entry(
            symbol="BTCUSDT", side="LONG", quantity=0.01, leverage=5, limit_price=60000.0, stop_price=0.0
        )

    # set-leverage 失败绝不静默吞错
    fail_leverage["on"] = True
    with pytest.raises(BrokerError):
        bg.place_maker_protected_entry(
            symbol="BTCUSDT", side="LONG", quantity=0.01, leverage=5, limit_price=60000.0, stop_price=58000.0
        )
    assert any(p == "/api/v2/mix/account/set-margin-mode" and pl.get("marginMode") == "isolated" for p, pl in bg_calls)

    # 正常开仓 + reduce_position
    fail_leverage["on"] = False
    bg_calls.clear()
    bg.place_maker_protected_entry(
        symbol="BTCUSDT", side="LONG", quantity=0.01, leverage=5, limit_price=60000.0, stop_price=58000.0
    )
    assert [p for p, _ in bg_calls] == [
        "/api/v2/mix/account/set-margin-mode",
        "/api/v2/mix/account/set-leverage",
        "/api/v2/mix/order/place-order",
    ]
    red_res = bg.reduce_position("BTCUSDT", "LONG", 0.005, client_order_id="BGRED1")
    assert red_res["side"] == "SELL" and red_res["quantity"] == "0.005"
    assert bg_calls[-1][1]["reduceOnly"] == "YES" and bg_calls[-1][1]["orderType"] == "market"

    # NOT_FOUND -> found=False, terminal=False
    bg_nf = bg.get_entry_order_status("BTCUSDT", order_id="missing")
    assert bg_nf["found"] is False and bg_nf["terminal"] is False

    # 2) Gate.io NOT_FOUND -> found=False, terminal=False
    def _gt_nf_tr(_m: str, _u: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        raise BrokerError("rejected", "Gate.io HTTP 404 ORDER_NOT_FOUND")

    gt = GateIOOmniAdapter(api_key="k", api_secret="s", transport=_gt_nf_tr)
    gt_nf = gt.get_entry_order_status("BTCUSDT", order_id="999")
    assert gt_nf["found"] is False and gt_nf["terminal"] is False

    # 3) KuCoin: NOT_FOUND terminal=False; parse_bool_flag("false"); 拒单(dealSize=0)绝不报 FILLED; stop 开仓单不标 reduce_only=True
    def _kc_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url).path
        if p == "/api/v1/orders":
            return {
                "code": "200000",
                "data": {
                    "items": [
                        {"id": "K1", "symbol": "XBTUSDTM", "side": "buy", "type": "limit", "isActive": "false", "reduceOnly": False}
                    ]
                },
            }
        if p.endswith("/nf"):
            raise BrokerError("rejected", "KuCoin order_not_found")
        if p.endswith("/rej"):
            return {
                "code": "200000",
                "data": {
                    "id": "rej",
                    "isActive": "false",
                    "cancelExist": "false",
                    "dealSize": 0,
                    "status": "done",
                    "stop": "down",
                    "reduceOnly": False,
                    "closeOrder": False,
                },
            }
        return {"code": "200000", "data": {}}

    kc = KuCoinOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_kc_tr)
    kc_open = kc.list_open_orders("BTCUSDT")
    assert kc_open[0]["status"] == "DONE"
    kc_nf = kc.get_entry_order_status("BTCUSDT", order_id="nf")
    assert kc_nf["found"] is False and kc_nf["terminal"] is False
    kc_rej = kc.get_entry_order_status("BTCUSDT", order_id="rej")
    assert kc_rej["status"] == "REJECTED"
    assert kc_rej["terminal"] is True
    assert kc_rej["reduce_only"] is False

    # 4) Hyperliquid: isTrigger=True + reduceOnly=False 不误标 reduce_only=True; unknownOid -> found=False, terminal=False
    def _hl_tr(_m: str, _u: str, _h: dict, body: bytes | None, _t: float) -> Any:
        req = json.loads((body or b"{}").decode("utf-8"))
        if req.get("type") == "frontendOpenOrders":
            return [
                {"coin": "BTC", "oid": 101, "side": "B", "isTrigger": True, "reduceOnly": False, "isPositionTpsl": False, "sz": "0.1", "triggerPx": "61000"},
                {"coin": "BTC", "oid": 102, "side": "A", "isTrigger": True, "reduceOnly": True, "isPositionTpsl": True, "sz": "0.1", "triggerPx": "58000"},
            ]
        return {"status": "unknownOid"}

    hl = HyperliquidOmniAdapter(wallet_address="0x" + "b" * 40, transport=_hl_tr)
    hl_orders = hl.list_open_orders("BTCUSDT")
    assert hl_orders[0]["reduce_only"] is False
    assert hl_orders[1]["reduce_only"] is True
    hl_nf = hl.get_entry_order_status("BTCUSDT", order_id="12345")
    assert hl_nf["found"] is False and hl_nf["terminal"] is False


def test_p1_13_live_degrade_ledger_isolation_fail_closed_lock_and_daemon_forwarding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, futures_history
) -> None:
    """P1-13: 实盘降级绝不写 paper 账本且阻断新开仓；状态锁超时必抛 TimeoutError；daemon 透传 kill_switch/runtime_config/adapter。"""
    import threading

    from quant_system.prism_core.alpha_x import crypto_runner
    from quant_system.prism_core.alpha_x.execution_fsm import alpha_x_state_lock

    # 1) 锁超时 Fail-Closed（另一个线程持锁时必须抛 TimeoutError，绝不无锁放行）
    lock_target = tmp_path / "lock_test.json"
    held = threading.Event()
    release = threading.Event()

    def _holder() -> None:
        with alpha_x_state_lock(lock_target, timeout_s=2.0):
            held.set()
            release.wait(timeout=3.0)

    th = threading.Thread(target=_holder, daemon=True)
    th.start()
    try:
        assert held.wait(timeout=2.0)
        with pytest.raises(TimeoutError):
            with alpha_x_state_lock(lock_target, timeout_s=0.1, poll_s=0.01):
                pass
    finally:
        release.set()
        th.join(timeout=3.0)

    # 2) allow_live_execution=True + live 配置降级（KILL_SWITCH 或 account_summary 失败）-> 绝不写 paper 状态且 opened==[]
    paper_p = tmp_path / "binance_paper_state.json"
    live_p = tmp_path / "binance_live_state.json"
    monkeypatch.setattr(
        crypto_runner,
        "crypto_alpha_state_path",
        lambda venue, mode="paper": live_p if mode == "live" else paper_p,
    )
    monkeypatch.setattr(
        crypto_runner,
        "crypto_attribution_path",
        lambda venue: tmp_path / f"{venue}_attr.json",
    )
    cfg_p = tmp_path / "p13_cfg.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            execution_mode="live",
            live_auto_trade_enabled=True,
            dry_run_orders=False,
            crypto_exec_mode="usdm_futures",
            crypto_strategy_mode="alpha_x",
            futures_leverage=5,
            futures_live_capital_cap_usd=500.0,
            crypto_ws_fast_mode=False,
        ),
        cfg_p,
    )

    class _ErrAcctAdapter(_FakeOmniAdapter):
        def has_credentials(self) -> bool:
            return True

        def account_summary(self) -> dict[str, Any]:
            return {"status": "error", "message": "upstream 503", "positions": []}

        def list_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
            return []

        def cancel_open_entry_order(self, symbol: str, **kw: Any) -> dict[str, Any]:
            return {"status": "CANCELED"}

    lock_seen: list[Path] = []
    orig_lock = crypto_runner.alpha_x_state_lock

    def _spy_lock(path: Path | str, **kw: Any) -> Any:
        lock_seen.append(Path(path))
        return orig_lock(path, **kw)

    monkeypatch.setattr(crypto_runner, "alpha_x_state_lock", _spy_lock)
    prior = json.dumps({"wallet_balance_usd": 100, "execution_mode": "live", "positions": {"BTCUSDT": {}}})
    live_p.write_text(prior, encoding="utf8")
    res_deg = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["BTCUSDT"],
        allow_live_execution=True,
        runtime_config_path=cfg_p,
        secrets_path=tmp_path / "p13_sec.json",
        kill_switch_path=tmp_path / "p13_ks",
        adapter=_ErrAcctAdapter(),
    )
    assert res_deg["opened"] == []
    assert not paper_p.exists()
    assert live_p.read_text(encoding="utf8") == prior
    assert res_deg["ok"] is False
    assert lock_seen == [live_p]

    # step_ws_fast_positions 在 live 降级时也绝不写 paper 状态
    ks_p = tmp_path / "p13_ks"
    ks_p.write_text("kill\n", encoding="utf-8")

    class _FakeFeed:
        def all_snapshots(self) -> dict[str, Any]:
            return {"BTCUSDT": {"mark_price": 70000.0, "timestamp_ms": int(datetime.now(timezone.utc).timestamp() * 1000)}}

        def status(self) -> dict[str, Any]:
            return {"avg_latency_ms": 12.0}

    ws_deg = crypto_runner.step_ws_fast_positions(
        "binance",
        _FakeFeed(),
        allow_live_execution=True,
        runtime_config_path=cfg_p,
        secrets_path=tmp_path / "p13_sec.json",
        kill_switch_path=ks_p,
        adapter=_ErrAcctAdapter(),
    )
    assert ws_deg["live_armed"] is False
    assert ws_deg["events"] == []
    assert not paper_p.exists()

    # 3) run_crypto_paper_daemon 透传 kill_switch_path / runtime_config_path / adapter 给 step_ws_fast_positions
    forwarded_ws: list[dict[str, Any]] = []
    sentinel_adapter = _ErrAcctAdapter()

    cfg_ws = tmp_path / "p13_daemon_cfg.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            execution_mode="paper",
            crypto_ws_fast_mode=True,
        ),
        cfg_ws,
    )

    monkeypatch.setattr("quant_system.engine.runner._acquire_single_instance_lock", lambda _p: object())
    monkeypatch.setattr("quant_system.engine.runner._release_single_instance_lock", lambda _fh: None)
    monkeypatch.setattr(crypto_runner, "get_realtime_feed", lambda *a, **kw: _FakeFeed())
    monkeypatch.setattr(
        crypto_runner,
        "run_alpha_x_cycle",
        lambda **kw: {
            "state": {"updated_utc": "2026-12-05T00:00:00Z", "equity_usd": 1000.0, "positions": {}},
            "attribution": {"total_return_pct": 0.0, "closed_trades_count": 0, "win_rate_pct": 0.0, "fees_paid_usd": 0.0},
        },
    )
    sleep_calls = {"n": 0}

    def _fake_sleep(_s: float) -> None:
        sleep_calls["n"] += 1
        if sleep_calls["n"] >= 2:
            raise KeyboardInterrupt()

    def _spy_ws(vid: str, feed: Any, **kw: Any) -> dict[str, Any]:
        forwarded_ws.append({"vid": vid, **kw})
        return {"events": [], "live_executions": [], "live_errors": [], "live_armed": False}

    monkeypatch.setattr(crypto_runner.time, "sleep", _fake_sleep)
    monkeypatch.setattr(crypto_runner, "step_ws_fast_positions", _spy_ws)

    rc = crypto_runner.run_crypto_paper_daemon(
        venue_id="binance",
        interval_seconds=10,
        once=False,
        allow_live_execution=False,
        kill_switch_path=ks_p,
        runtime_config_path=cfg_ws,
        adapter=sentinel_adapter,
    )
    assert rc == 0
    assert len(forwarded_ws) == 1
    assert forwarded_ws[0]["kill_switch_path"] == ks_p
    assert forwarded_ws[0]["runtime_config_path"] == cfg_ws
    assert forwarded_ws[0]["adapter"] is sentinel_adapter


def test_p1_omni_scanner_451_vision_fallback_ssl_urlencode_and_skips_oclient(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """omni_scanner 451 回退 data-api.binance.vision 时须 URL 编码 symbol、启用加固 SSL 且清空 oclient 跳过 3 次期权超时。"""
    import urllib.request as _ureq

    pin = tmp_path / "market.pin"
    pin.write_text("http://127.0.0.1:32456")
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(pin))
    monkeypatch.setenv("NO_PROXY", "*")

    from quant_system.crypto_derivs import omni_scanner
    from quant_system.security.host_sentinel import HostSecuritySentinel
    from quant_system.venues.perps import registry as perps_registry

    opt_calls: list[str] = []

    class _RestrictedBinance:
        profile = ExchangeProfile(
            venue_id="binance",
            display_name="Binance",
            display_name_zh="币安",
            domain="crypto",
            perp_api_label="FAPI",
            supports_perpetuals=True,
            supports_tradfi_perps=True,
            supports_options=True,
            supports_alpha_pool=True,
            supports_funding_arb=True,
            maker_fee_bps=2.0,
            taker_fee_bps=5.0,
        )

        def exchange_info(self) -> dict[str, Any]:
            raise RuntimeError("Binance HTTP 451 restricted location")

        def options_iv_summary(self, underlying: str = "BTCUSDT") -> dict[str, Any]:
            opt_calls.append(underlying)
            raise AssertionError("451 vision fallback 必须清空 oclient，绝不再调 options_iv_summary")

    class _FailFallback:
        def exchange_info(self) -> dict[str, Any]:
            raise RuntimeError("fallback unavailable")

    def _fake_get_adapter(venue: str, **_kw: Any) -> Any:
        if venue == "binance":
            return _RestrictedBinance()
        return _FailFallback()

    monkeypatch.setattr(perps_registry, "get_omni_adapter", _fake_get_adapter)

    sentinel_ctx = object()
    ssl_calls = {"n": 0}

    def _fake_ssl_ctx(*, verify_cert: bool = True) -> Any:
        assert verify_cert is True
        ssl_calls["n"] += 1
        return sentinel_ctx

    monkeypatch.setattr(HostSecuritySentinel, "create_hardened_ssl_context", staticmethod(_fake_ssl_ctx))

    requested_urls: list[str] = []
    seen_contexts: list[Any] = []

    class _FakeResp:
        code = 200
        msg = "OK"

        def info(self) -> dict:
            return {}

        def __init__(self, payload: Any) -> None:
            self._data = json.dumps(payload).encode("utf-8")

        def read(self, _n: int = -1) -> bytes:
            return self._data

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    def _fake_https_open(handler: Any, req: Any) -> _FakeResp:
        assert req.host == "127.0.0.1:32456"
        requested_urls.append(str(req.full_url))
        seen_contexts.append(handler._context)
        if "/api/v3/ticker/24hr" in req.full_url:
            return _FakeResp([{"symbol": "BTC&INJ=1USDT", "lastPrice": "70000", "priceChangePercent": "2.0", "quoteVolume": "1000000"}])
        return _FakeResp([[1700000000000 + i * 3600000, "69000", "70500", "68800", "70000", "100"] for i in range(20)])

    monkeypatch.setattr(_ureq.HTTPSHandler, "https_open", _fake_https_open)
    from types import SimpleNamespace

    monkeypatch.setattr(
        omni_scanner,
        "load_runtime_config",
        lambda _p=None: SimpleNamespace(
            venue="binance",
            api_timeout_seconds=5.0,
            crypto_universe=("BTC&INJ=1USDT",),
            tradfi_perp_universe=(),
        ),
    )

    res = omni_scanner.scan_crypto_omni_matrix(
        venue="binance",
        pool_mode="crypto_major",
        use_llm=False,
        limit=4,
        save_path=tmp_path / "vision_scan.json",
    )
    assert res["effective_feed_venue"] == "binance_vision"
    assert ssl_calls["n"] == 1
    assert all(ctx is sentinel_ctx for ctx in seen_contexts)
    assert any("symbol=BTC%26INJ%3D1USDT" in u for u in requested_urls)
    assert opt_calls == []



