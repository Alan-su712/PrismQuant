"""加密货币衍生品区（Alpha-X / Crypto Omni）P0+P1+P2 深度加固专项测试。"""

from __future__ import annotations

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
from quant_system.prism_core.exchanges.base import ExchangeProfile, OrderBookImbalance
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
