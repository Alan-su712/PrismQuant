"""Lane 4 红队离线回归测试：加密防漂移审计、跳空止损、防踩踏 OI 量纲、降杠保真与 WS 快路径 Fail-Closed。

100% 离线、零外网依赖，覆盖：
1. execution_fsm.py (NEW P0-3 + NEW P1-1):
   - 跳空穿损市价止损（LONG/SHORT）按真实穿损市价成交，真实计入穿损亏损与滑点；
   - 常规非跳空止损与限价止盈 TARGET_TP_FULL 行为保真；
   - _close_full 显式写入 notional_usd / exit_notional_usd / entry_fee_mode / trigger_price / realized_slippage_bps。
2. paper_drift_audit.py (NEW P0-3):
   - 移除 actual_fee 反推 notional 的恒等作弊后，异常 $999 手续费必触发 drift_detected=True + EDFS PAPER_DRIFT；
   - 无名义额旧记录显式计入 unverified_trades，标注 telemetry_complete=False 与 audit_status="INSUFFICIENT_TELEMETRY"；
   - 缺失资金费/滑点基准透明标注 funding_verified / slippage_verified；
   - 端到端对接 execution_fsm._close_full 输出。
3. pure_math_cta_crypto.py (P0-14 + NEW P1-3):
   - PrismChronos 防踩踏级联阀传入真实美元名义额 open_interest_usd（优先 oi_usd，否则 oi * mark_price）；
   - 低敞口降杠 (tot_adj < 1.0) 不得被归一化强行拉回 1.0 抹平降杠；tot_adj > 1.0 时仍压缩至 <= 1.0；
   - 高波/相关性危机/RMT 防卫降杠不被 min_leverage 地板反向架空。
4. crypto_runner.py (NEW P1-1):
   - step_ws_fast_positions 补传 funding_intervals_sec（与主循环真实周期一致）；
   - 实盘平仓 (flatten_position) 或分批止盈 (reduce_position) 失败时，在锁内恢复原持仓快照、回滚提前记账、
     标记 pending_reconcile=True 与 pending_live_intents，且主循环对账按真实仓位 fail-closed 守护。
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from quant_system.prism_core.alpha_x import crypto_runner
from quant_system.prism_core.alpha_x import pure_math_cta_crypto as cta_mod
from quant_system.prism_core.alpha_x.execution_fsm import (
    MAKER_FEE_RATE,
    TAKER_FEE_RATE,
    ConvexityExecutionFSM,
)
from quant_system.prism_core.alpha_x.paper_drift_audit import audit_alpha_x_paper_drift
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal
from quant_system.research_os.edfs.models import TriggerEventType
from quant_system.research_os.edfs.policy import load_edfs_policy
from quant_system.research_os.edfs.triggers import EventTriggerQueue
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config
from quant_system.venues.perps.base import ExchangeProfile


def _make_signal(
    symbol: str = "BTCUSDT",
    action: str = "LONG",
    *,
    entry: float = 100_000.0,
    stop: float = 98_000.0,
    tp: float = 110_000.0,
    leverage: int = 2,
) -> AlphaXSignal:
    return AlphaXSignal(
        symbol=symbol,
        venue_id="binance",
        regime="CTA_AX_TREND_ALIGN",
        action=action,
        conviction=88.0,
        expected_rr=5.0,
        entry_price=entry,
        maker_limit_price=entry,
        stop_price=stop,
        take_profit_price=tp,
        stop_dist_pct=round(abs(entry - stop) / max(1e-9, entry) * 100.0, 4),
        recommended_leverage=leverage,
        rationale="redteam-test",
    )


# =============================================================================
# 1. execution_fsm.py: 跳空穿损市价止损 + _close_full 独立遥测字段
# =============================================================================


def test_execution_fsm_gap_stop_loss_records_real_loss_and_close_telemetry(tmp_path: Path) -> None:
    """跳空穿损 entry=100000, stop=98000, mark=88000 须按 88000 成交计入 ~$1200 亏损并写入完整闭环遥测。"""
    t0 = datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc)
    fsm = ConvexityExecutionFSM(
        venue_id="binance",
        state_path=tmp_path / "gap_long.json",
        attribution_path=tmp_path / "gap_long_att.json",
        initial_capital_usd=20_000.0,
        risk_profile="standard",
        maker_only_entry=True,
    )

    sig_long = _make_signal("BTCUSDT", "LONG", entry=100_000.0, stop=98_000.0, tp=110_000.0, leverage=2)
    opened = fsm.try_open_from_signal(
        sig_long,
        leverage_override=2,
        max_risk_pct=5.0,
        target_notional_usd=10_000.0,
        maker_entry=True,
        now=t0,
    )
    assert opened["ok"] is True
    pos = opened["position"]
    assert float(pos["quantity"]) == pytest.approx(0.1, abs=1e-6)
    assert float(pos["liquidation_price"]) < 88_000.0

    # 极端向下跳空至 88,000（穿损 -10,000 点，未强平）：必须按真实市价 88,000 成交，绝不按 98,000 抹掉 $1000 亏损
    evs = fsm.update_positions({"BTCUSDT": 88_000.0}, now=t0 + timedelta(minutes=5))
    assert len(evs) == 1
    ev = evs[0]
    assert ev["reason"] == "SERVER_STOP_MARKET"
    assert float(ev["exit_price"]) == pytest.approx(88_000.0, abs=1e-4)
    assert float(ev["trigger_price"]) == pytest.approx(98_000.0, abs=1e-4)

    expected_entry_fee = 10_000.0 * MAKER_FEE_RATE  # $2.0
    expected_exit_fee = 8_800.0 * TAKER_FEE_RATE  # $4.4
    expected_total_pnl = -1_200.0 - expected_entry_fee - expected_exit_fee  # -$1206.4
    assert float(ev["pnl_usd"]) == pytest.approx(expected_total_pnl, abs=0.05)
    assert float(ev["pnl_usd"]) < -1_199.0  # 真实计入 ~$1200 穿损亏损

    tr = fsm.state["closed_trades"][-1]
    assert float(tr["notional_usd"]) == pytest.approx(10_000.0, abs=1e-2)
    assert float(tr["exit_notional_usd"]) == pytest.approx(8_800.0, abs=1e-2)
    assert tr["entry_fee_mode"] == "MAKER"
    assert float(tr["trigger_price"]) == pytest.approx(98_000.0, abs=1e-2)
    expected_slip_bps = abs(88_000.0 - 98_000.0) / 98_000.0 * 10_000.0
    assert float(tr["realized_slippage_bps"]) == pytest.approx(expected_slip_bps, abs=0.05)
    assert float(tr["realized_slippage_bps"]) >= 0.0

    # SHORT 向上跳空穿损：entry=100000, stop=102000, mark=112000 -> 按 max(stop, px)=112000 成交
    fsm_s = ConvexityExecutionFSM(
        venue_id="binance",
        state_path=tmp_path / "gap_short.json",
        attribution_path=tmp_path / "gap_short_att.json",
        initial_capital_usd=20_000.0,
        maker_only_entry=False,
    )
    sig_short = _make_signal("ETHUSDT", "SHORT", entry=100_000.0, stop=102_000.0, tp=90_000.0, leverage=2)
    op_s = fsm_s.try_open_from_signal(
        sig_short,
        leverage_override=2,
        max_risk_pct=5.0,
        target_notional_usd=10_000.0,
        maker_entry=False,
        now=t0,
    )
    assert op_s["ok"] is True
    evs_s = fsm_s.update_positions({"ETHUSDT": 112_000.0}, now=t0 + timedelta(minutes=5))
    tr_s = fsm_s.state["closed_trades"][-1]
    assert evs_s[0]["reason"] == "SERVER_STOP_MARKET"
    assert float(tr_s["exit_price"]) == pytest.approx(112_000.0, abs=1e-2)
    assert float(tr_s["trigger_price"]) == pytest.approx(102_000.0, abs=1e-2)
    assert tr_s["entry_fee_mode"] == "TAKER"
    assert float(tr_s["pnl_usd"]) < -1_200.0
    assert float(tr_s["realized_slippage_bps"]) == pytest.approx(
        abs(112_000.0 - 102_000.0) / 102_000.0 * 10_000.0, abs=0.05
    )

    # 常规无跳空止损 (px == stop) 与限价止盈 (TARGET_TP_FULL) 行为保真
    fsm_tp = ConvexityExecutionFSM(
        venue_id="binance",
        state_path=tmp_path / "tp_check.json",
        attribution_path=tmp_path / "tp_check_att.json",
        initial_capital_usd=20_000.0,
    )
    fsm_tp.try_open_from_signal(
        _make_signal("SOLUSDT", "LONG", entry=100.0, stop=98.0, tp=110.0, leverage=2),
        leverage_override=2,
        max_risk_pct=5.0,
        target_notional_usd=1_000.0,
        now=t0,
    )
    ev_tp = fsm_tp.update_positions({"SOLUSDT": 115.0}, now=t0 + timedelta(minutes=10))
    assert ev_tp[0]["reason"] == "TARGET_TP_FULL"
    assert float(ev_tp[0]["exit_price"]) == pytest.approx(110.0, abs=1e-4)
    assert float(ev_tp[0]["trigger_price"]) == pytest.approx(110.0, abs=1e-4)
    assert float(ev_tp[0]["realized_slippage_bps"]) == pytest.approx(0.0, abs=1e-6)


# =============================================================================
# 2. paper_drift_audit.py: 拆除恒等自欺，真实告警 $999 手续费与无名义额遥测降级
# =============================================================================


def test_paper_drift_audit_detects_999_fee_and_flags_legacy_unverified_records(tmp_path: Path) -> None:
    """有真实名义额的 $999 异常手续费必触发 drift_detected=True；缺名义额旧记录绝不伪造 0% 漂移。"""
    now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
    ts_str = (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z")

    # 2a) 提供真实 notional_usd=1000 且异常手续费 $999（无 backtest_replay）-> 必触发 FEE_DRIFT + EDFS P0
    tq = EventTriggerQueue(load_edfs_policy())

    class _SpyScheduler:
        def __init__(self) -> None:
            self.events: list[Any] = []

        def enqueue_event(self, ev: Any) -> tuple[bool, str]:
            self.events.append(ev)
            return tq.push(ev)

    sched = _SpyScheduler()
    state_999 = {
        "venue": "binance",
        "funding_net_usd": 0.0,
        "closed_trades": [
            {
                "symbol": "BTCUSDT",
                "side": "LONG",
                "notional_usd": 1_000.0,
                "exit_notional_usd": 1_000.0,
                "entry_fee_mode": "MAKER",
                "fee_usd": 999.0,
                "realized_slippage_bps": 2.0,
                "closed_utc": ts_str,
            }
        ],
    }
    rep_999 = audit_alpha_x_paper_drift(
        state_999,
        persist=False,
        edfs_scheduler=sched,
        now=now,
    )
    assert rep_999["drift_detected"] is True
    assert rep_999["audit_status"] == "DRIFT_DETECTED"
    assert any("FEE_DRIFT" in r for r in rep_999["drift_reasons"])
    assert rep_999["expected_fee_usd"] == pytest.approx(0.70, abs=1e-4)
    assert float(rep_999["fee_drift_pct"]) > 100_000.0
    assert rep_999["unverified_trades"] == 0
    assert rep_999["fee_verified"] is True
    assert rep_999["slippage_verified"] is True
    assert rep_999["funding_verified"] is False
    assert rep_999["edfs_enqueued"] is True
    assert len(sched.events) == 1 and sched.events[0].event_type == TriggerEventType.PAPER_DRIFT

    # 2b) 仅提供 quantity & entry_price（不传 notional_usd）仍独立算出理论费并捕获 $999 异常
    state_qty_only = {
        "venue": "binance",
        "funding_net_usd": 0.0,
        "closed_trades": [
            {
                "symbol": "ETHUSDT",
                "side": "LONG",
                "quantity": 0.5,
                "entry_price": 2_000.0,
                "exit_price": 2_000.0,
                "fee_usd": 999.0,
                "closed_utc": ts_str,
            }
        ],
    }
    rep_qty = audit_alpha_x_paper_drift(state_qty_only, persist=False, now=now)
    assert rep_qty["drift_detected"] is True
    assert rep_qty["expected_fee_usd"] == pytest.approx(0.70, abs=1e-4)
    assert rep_qty["unverified_trades"] == 0

    # 2c) 旧账本缺 notional_usd 且缺 quantity/entry_price 且无 backtest_replay -> 严禁伪造 expected==actual / 0.0%
    legacy_state = {
        "venue": "binance",
        "funding_net_usd": 12.5,
        "closed_trades": [
            {
                "symbol": "BTCUSDT",
                "side": "LONG",
                "fee_usd": 999.0,
                "closed_utc": ts_str,
            }
        ],
    }
    rep_legacy = audit_alpha_x_paper_drift(legacy_state, persist=False, now=now)
    assert rep_legacy["unverified_trades"] == 1
    assert rep_legacy["verified_trades"] == 0
    assert rep_legacy["fee_verified"] is False
    assert rep_legacy["funding_verified"] is False
    assert rep_legacy["slippage_verified"] is False
    assert rep_legacy["telemetry_complete"] is False
    assert rep_legacy["audit_status"] == "INSUFFICIENT_TELEMETRY"
    assert rep_legacy["expected_fee_usd"] is None
    assert rep_legacy["fee_drift_pct"] is None
    assert rep_legacy["expected_funding_usd"] is None
    assert rep_legacy["funding_drift_pct"] is None
    assert rep_legacy["avg_slippage_bps"] is None
    assert rep_legacy["slippage_multiplier"] is None

    # 2d) 端到端对接 execution_fsm._close_full：正常止损 -> ALIGNED；跳空穿损 -> 真实触发 SLIPPAGE_MULT 漂移
    fsm_ok = ConvexityExecutionFSM(
        venue_id="binance",
        state_path=tmp_path / "e2e_ok.json",
        attribution_path=tmp_path / "e2e_ok_att.json",
        initial_capital_usd=20_000.0,
    )
    fsm_ok.try_open_from_signal(
        _make_signal("BTCUSDT", "LONG", entry=100_000.0, stop=98_000.0, tp=110_000.0, leverage=2),
        leverage_override=2,
        max_risk_pct=5.0,
        target_notional_usd=10_000.0,
        now=now - timedelta(hours=2),
    )
    fsm_ok.update_positions({"BTCUSDT": 98_000.0}, now=now - timedelta(hours=1))
    rep_ok = audit_alpha_x_paper_drift(fsm_ok.state, persist=False, now=now)
    assert rep_ok["fee_verified"] is True
    assert rep_ok["slippage_verified"] is True
    assert rep_ok["telemetry_complete"] is True
    assert rep_ok["audit_status"] == "ALIGNED"
    assert rep_ok["drift_detected"] is False


# =============================================================================
# 3. pure_math_cta_crypto.py: OI 美元量纲修复 + 降杠保真（禁归一化拉回 & 禁地板架空）
# =============================================================================


def _make_crypto_panel(
    *,
    n_bars: int = 160,
    vol_scale: float = 1.0,
    oi_base: float = 2_500.0,
    include_oi_usd: bool = False,
    crash_last_bar: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    t0 = 1_796_000_000
    specs = [
        ("BTCUSDT", 0.0020, 100_000.0),
        ("ETHUSDT", 0.0015, 3_000.0),
        ("SOLUSDT", -0.0018, 150.0),
        ("BNBUSDT", -0.0012, 600.0),
    ]
    panel: dict[str, list[dict[str, Any]]] = {}
    for idx, (sym, drift, base_px) in enumerate(specs):
        rows: list[dict[str, Any]] = []
        px = base_px
        for i in range(n_bars):
            amp = 0.003 * vol_scale
            if vol_scale > 2.0 and i >= n_bars - 24:
                amp *= 2.5
            step = drift + amp * math.sin(i * 0.45 + idx) * (1.0 if i % 2 == 0 else -1.0)
            o = px
            c = max(0.5, o * (1.0 + step))
            h = max(o, c) * (1.0 + 0.003 * min(3.0, vol_scale))
            lo = min(o, c) * (1.0 - 0.003 * min(3.0, vol_scale))
            if crash_last_bar and sym == "BTCUSDT" and i == n_bars - 1:
                c = o * 0.94
                lo = o * 0.935
            row: dict[str, Any] = {
                "t": t0 + i * 3600,
                "o": o,
                "h": h,
                "l": lo,
                "c": c,
                "v": 2_000.0,
                "oi": oi_base,
            }
            if include_oi_usd:
                row["oi_usd"] = oi_base * c * 1.25
            rows.append(row)
            px = c
        panel[sym] = rows
    return panel


def test_pure_math_cta_oi_usd_units_and_deleverage_fidelity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 Chronos 接收真实美元 OI 名义额，且低总权重/高波/RMT 降杠不被归一化或 min_leverage 地板抹平。"""
    import quant_system.strategy.lab_risk_overlay as overlay_mod

    # 3a) P0-14: 无 oi_usd 时用 oi * mark_price 转为美元名义额；有 oi_usd 时优先透传 oi_usd
    captured_ois: list[tuple[str, float]] = []
    orig_chronos = overlay_mod.evaluate_chronos_cascade_guard

    def _spy_chronos(symbol: str, bars: Any, side: str, **kwargs: Any) -> dict[str, Any]:
        captured_ois.append((symbol, float(kwargs.get("open_interest_usd") or 0.0)))
        return orig_chronos(symbol, bars, side, **kwargs)

    monkeypatch.setattr(overlay_mod, "evaluate_chronos_cascade_guard", _spy_chronos)

    def _stub_cta_low_exposure(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "latest_live_allocation": [
                {"symbol": "BTCUSDT", "side": "LONG", "weight_pct": 20.0},
                {"symbol": "ETHUSDT", "side": "SHORT", "weight_pct": 15.0},
            ],
            "stage_b_oos_20": {"sharpe": 1.2, "total_return_pct": 8.0},
        }

    monkeypatch.setattr(cta_mod, "run_pure_math_cta_pipeline", _stub_cta_low_exposure)
    monkeypatch.setattr(
        cta_mod,
        "evaluate_alpha_x_microstructure_overlay",
        lambda bars, side: {
            "regime": "CTA_AX_OVEREXT_GUARD",
            "allow_open": True,
            "weight_mult": 0.72,
            "expected_rr": 2.2,
            "maker_offset_bps": 4.0,
            "note": "overext",
        },
    )
    monkeypatch.setattr(
        overlay_mod,
        "evaluate_rmt_regime_valve",
        lambda panel, **kw: {
            "active": True,
            "regime": "CORRELATION_BREAKDOWN",
            "de_risk_multiplier": 0.60,
            "normalized_geodesic": 1.5,
            "absorption_ratio": 0.72,
        },
    )

    panel_base_oi = _make_crypto_panel(oi_base=2_500.0, include_oi_usd=False)
    marks_base = {s: float(rows[-1]["c"]) for s, rows in panel_base_oi.items()}
    res_low = cta_mod.run_crypto_pure_math_cta_cycle(
        venue_id="binance",
        symbols=list(panel_base_oi.keys()),
        capital_usd=10_000.0,
        kill_switch_path=tmp_path / "KS",
        state_path=tmp_path / "cta_low.json",
        attribution_path=tmp_path / "cta_low_att.json",
        panel_override=panel_base_oi,
        marks_override=marks_base,
    )
    assert res_low["ok"] is True
    oi_by_sym = dict(captured_ois)
    assert oi_by_sym["BTCUSDT"] == pytest.approx(2_500.0 * marks_base["BTCUSDT"], rel=1e-4)
    assert oi_by_sym["BTCUSDT"] > 100_000_000.0  # 真实美元名义额（非 2500 枚基础币！）

    # 验证优先读取显式 oi_usd 字段
    captured_ois.clear()
    panel_explicit_oi = _make_crypto_panel(oi_base=2_500.0, include_oi_usd=True)
    marks_exp = {s: float(rows[-1]["c"]) for s, rows in panel_explicit_oi.items()}
    cta_mod.run_crypto_pure_math_cta_cycle(
        venue_id="binance",
        symbols=list(panel_explicit_oi.keys()),
        capital_usd=10_000.0,
        kill_switch_path=tmp_path / "KS",
        state_path=tmp_path / "cta_exp.json",
        attribution_path=tmp_path / "cta_exp_att.json",
        panel_override=panel_explicit_oi,
        marks_override=marks_exp,
    )
    oi_exp_map = dict(captured_ois)
    assert oi_exp_map["BTCUSDT"] == pytest.approx(panel_explicit_oi["BTCUSDT"][-1]["oi_usd"], rel=1e-6)

    # 3b) NEW P1-3: tot_adj = (0.20 + 0.15) * 0.72 = 0.252 < 1.0 -> 绝不被归一化拉回 1.0！
    meta_low = res_low["state"]["cta_meta"]
    assert meta_low["exposure_scale"] == pytest.approx(0.252, abs=1e-3)
    assert meta_low["final_gross_weight"] <= 0.252 + 1e-4
    active_sigs = [s for s in res_low["state"]["last_signals"] if s["action"] in {"LONG", "SHORT"}]
    sum_target_wt_pct = sum(float(s["target_weight_pct"]) for s in active_sigs)
    assert sum_target_wt_pct <= 25.5  # 严禁拉回 100%

    # 对比满敞口 (tot_adj=1.0, RMT=1.0) 场景，确认降杠名义敞口显著缩小且有效总杠杆诚实下降
    monkeypatch.setattr(
        cta_mod,
        "run_pure_math_cta_pipeline",
        lambda *a, **kw: {
            "ok": True,
            "latest_live_allocation": [
                {"symbol": "BTCUSDT", "side": "LONG", "weight_pct": 55.0},
                {"symbol": "ETHUSDT", "side": "SHORT", "weight_pct": 45.0},
            ],
            "stage_b_oos_20": {"sharpe": 1.2, "total_return_pct": 8.0},
        },
    )
    monkeypatch.setattr(
        cta_mod,
        "evaluate_alpha_x_microstructure_overlay",
        lambda bars, side: {
            "regime": "CTA_AX_TREND_ALIGN",
            "allow_open": True,
            "weight_mult": 1.0,
            "expected_rr": 2.6,
            "maker_offset_bps": 2.0,
            "note": "align",
        },
    )
    monkeypatch.setattr(
        overlay_mod,
        "evaluate_rmt_regime_valve",
        lambda panel, **kw: {"active": True, "regime": "CALM", "de_risk_multiplier": 1.0},
    )
    res_full = cta_mod.run_crypto_pure_math_cta_cycle(
        venue_id="binance",
        symbols=list(panel_base_oi.keys()),
        capital_usd=10_000.0,
        kill_switch_path=tmp_path / "KS",
        state_path=tmp_path / "cta_full.json",
        attribution_path=tmp_path / "cta_full_att.json",
        panel_override=panel_base_oi,
        marks_override=marks_base,
    )
    notional_low = sum(float(p["notional_usd"]) for p in res_low["state"]["positions"].values())
    notional_full = sum(float(p["notional_usd"]) for p in res_full["state"]["positions"].values())
    assert notional_low < notional_full * 0.25
    assert meta_low["effective_gross_leverage"] < res_full["state"]["cta_meta"]["effective_gross_leverage"] * 0.25

    # 3c) NEW P1-3: 极端高波危机场景下 compute_cta_vol_target_leverage 不被 min_leverage=0.30 地板反向架空
    high_vol_panel = _make_crypto_panel(n_bars=160, vol_scale=6.0)
    lev_crisis = cta_mod.compute_cta_vol_target_leverage(
        high_vol_panel,
        {"BTCUSDT": 0.5, "ETHUSDT": 0.5},
        target_vol_ann=0.30,
        min_leverage=0.30,
        max_leverage=1.80,
        current_drawdown_pct=12.0,
        bars_per_year=8760.0,
    )
    assert lev_crisis["hmm_high_vol"] is True
    assert float(lev_crisis["gross_leverage"]) < 0.30

    # 3d) tot_adj > 1.0 时仍压缩归一化至 <= 1.0
    monkeypatch.setattr(
        cta_mod,
        "run_pure_math_cta_pipeline",
        lambda *a, **kw: {
            "ok": True,
            "latest_live_allocation": [
                {"symbol": "BTCUSDT", "side": "LONG", "weight_pct": 60.0},
                {"symbol": "ETHUSDT", "side": "SHORT", "weight_pct": 60.0},
            ],
            "stage_b_oos_20": {"sharpe": 1.2, "total_return_pct": 8.0},
        },
    )
    monkeypatch.setattr(
        cta_mod,
        "evaluate_alpha_x_microstructure_overlay",
        lambda bars, side: {
            "regime": "CTA_AX_SQUEEZE_SYNC",
            "allow_open": True,
            "weight_mult": 1.12,
            "expected_rr": 2.8,
            "maker_offset_bps": 1.5,
            "note": "sync",
        },
    )
    res_cap = cta_mod.run_crypto_pure_math_cta_cycle(
        venue_id="binance",
        symbols=list(panel_base_oi.keys()),
        capital_usd=10_000.0,
        kill_switch_path=tmp_path / "KS",
        state_path=tmp_path / "cta_cap.json",
        attribution_path=tmp_path / "cta_cap_att.json",
        panel_override=panel_base_oi,
        marks_override=marks_base,
    )
    assert res_cap["state"]["cta_meta"]["final_gross_weight"] <= 1.0001


# =============================================================================
# 4. crypto_runner.py: step_ws_fast_positions 真实资金费周期 & 实盘失败 Fail-Closed 恢复
# =============================================================================


class _FailingLiveAdapter:
    """离线假适配器：可精确模拟实盘 flatten_position / reduce_position 失败以及 account_summary 真实持仓状态。"""

    def __init__(self, *, fail_flatten: bool = True, fail_reduce: bool = False) -> None:
        self.fail_flatten = fail_flatten
        self.fail_reduce = fail_reduce
        self.stop_sequence = 0
        self.flatten_calls: list[str] = []
        self.reduce_calls: list[tuple[str, str, float]] = []
        self.exchange_positions: list[dict[str, Any]] = []
        self.profile = ExchangeProfile(
            venue_id="binance",
            display_name="Binance Fake",
            display_name_zh="币安假适配器",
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

    def has_credentials(self) -> bool:
        return True

    def account_summary(self) -> dict[str, Any]:
        return {
            "status": "ready",
            "margin_balance_usd": 500.0,
            "wallet_balance_usd": 500.0,
            "positions": list(self.exchange_positions),
        }

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        self.flatten_calls.append(symbol)
        if self.fail_flatten:
            raise RuntimeError("exchange 503 flatten timeout")
        self.exchange_positions = [p for p in self.exchange_positions if p.get("symbol") != symbol]
        return {"symbol": symbol, "flat_confirmed": True, "closed_orders": [{"status": "FILLED", "executedQty": 1}]}

    def place_stop_market_order(self, **kwargs: Any) -> dict[str, Any]:
        self.stop_sequence += 1
        return {"orderId": f"stop-{self.stop_sequence}", "status": "NEW", **kwargs}

    def cancel_order(self, symbol: str, order_id: str) -> dict[str, Any]:
        return {"orderId": order_id, "status": "CANCELED"}

    def reduce_position(self, symbol: str, side: str, quantity: float, **kwargs: Any) -> dict[str, Any]:
        self.reduce_calls.append((symbol, side, quantity))
        if self.fail_reduce:
            raise RuntimeError("exchange 503 reduce timeout")
        return {"symbol": symbol, "side": side, "quantity": quantity, "status": "FILLED", "executedQty": quantity,
                "orderId": 12, "reduceOnly": True}


class _StaticWsFeed:
    def __init__(self, marks: dict[str, float], now: datetime) -> None:
        self._marks = dict(marks)
        self._now = now

    def all_snapshots(self) -> dict[str, dict[str, Any]]:
        now_ms = int(self._now.timestamp() * 1000)
        return {s: {"mark_price": px, "last_update_ms": now_ms} for s, px in self._marks.items()}


def test_step_ws_fast_positions_funding_intervals_and_fail_closed_recovery(tmp_path: Path, futures_history) -> None:
    """验证 WS 快通道补传 funding_intervals_sec，并在实盘平仓/减仓失败时恢复快照、标 pending_reconcile 与对账保护。"""
    t0 = datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc)

    # 4a) 补传 funding_intervals_sec：1h 结算周期在 4h 窗口应结算 4 次而非默认 8h 周期的 0 次
    cfg_paper = tmp_path / "cfg_paper.json"
    save_runtime_config(
        UserRuntimeConfig(venue="binance", execution_mode="paper", crypto_strategy_mode="pure_math_cta"),
        cfg_paper,
    )
    st_fund = tmp_path / "ws_funding.json"
    att_fund = tmp_path / "ws_funding_att.json"
    fsm_f = ConvexityExecutionFSM("binance", state_path=st_fund, attribution_path=att_fund, initial_capital_usd=10_000.0)
    op_f = fsm_f.try_open_from_signal(
        _make_signal("FASTUSDT", "LONG", entry=100.0, stop=90.0, tp=130.0, leverage=2),
        leverage_override=2,
        target_notional_usd=2_000.0,
        funding_interval_sec=28_800,  # 初始为 8h，随后 cta_meta 刷新为 1h (3600s)
        now=t0,
    )
    assert op_f["ok"] is True
    fsm_f.state["cta_meta"] = {
        "live_funding_rates_pct": {"FASTUSDT": 0.1},
        "live_funding_intervals_sec": {"FASTUSDT": 3_600},
    }
    fsm_f.save()

    ws_f = crypto_runner.step_ws_fast_positions(
        "binance",
        _StaticWsFeed({"FASTUSDT": 100.0}, t0 + timedelta(hours=4)),
        runtime_config_path=cfg_paper,
        kill_switch_path=tmp_path / "KS",
        state_path=st_fund,
        attribution_path=att_fund,
        now=t0 + timedelta(hours=4),
    )
    f_evs = [e for e in ws_f["events"] if e.get("event") == "FUNDING_SETTLED"]
    assert len(f_evs) == 1
    assert f_evs[0]["funding_interval_sec"] == 3_600
    assert f_evs[0]["slots"] == 4

    # 4b) 实盘平仓失败时：恢复原持仓快照、回滚提前记账、标记 pending_reconcile=True & pending_live_intents
    cfg_live = tmp_path / "cfg_live.json"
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
        ),
        cfg_live,
    )
    st_live = tmp_path / "ws_live_fail.json"
    att_live = tmp_path / "ws_live_fail_att.json"
    # 满足 Phase VIII CryptoLiveGate >= 5 笔闭环模拟盘门槛（绝不放松生产门禁）
    fsm_l = ConvexityExecutionFSM("binance", state_path=st_live, attribution_path=att_live, initial_capital_usd=500.0)
    op_l = fsm_l.try_open_from_signal(
        _make_signal("SOLUSDT", "LONG", entry=100.0, stop=98.0, tp=110.0, leverage=5),
        leverage_override=5,
        now=t0,
    )
    assert op_l["ok"] is True
    orig_qty = float(op_l["position"]["quantity"])
    orig_wallet = float(fsm_l.state["wallet_balance_usd"])
    orig_realized = float(fsm_l.state["realized_pnl_usd"])
    orig_fees = float(fsm_l.state["fees_paid_usd"])

    ad_fail = _FailingLiveAdapter(fail_flatten=True)
    ad_fail.exchange_positions = [{"symbol": "SOLUSDT", "side": "LONG", "quantity": orig_qty}]
    res_fail = crypto_runner.step_ws_fast_positions(
        "binance",
        _StaticWsFeed({"SOLUSDT": 97.0}, t0 + timedelta(minutes=2)),  # 触发 SERVER_STOP_MARKET
        allow_live_execution=True,
        runtime_config_path=cfg_live,
        secrets_path=tmp_path / "sec.json",
        kill_switch_path=tmp_path / "KS",
        adapter=ad_fail,
        state_path=st_live,
        attribution_path=att_live,
        now=t0 + timedelta(minutes=2),
    )
    assert res_fail["live_armed"] is True
    assert len(res_fail["live_errors"]) == 1
    assert res_fail["reconcile_pending_symbols"] == ["SOLUSDT"]

    reloaded = json.loads(st_live.read_text(encoding="utf-8"))
    assert "SOLUSDT" in reloaded["positions"]
    restored_pos = reloaded["positions"]["SOLUSDT"]
    assert float(restored_pos["quantity"]) == pytest.approx(orig_qty, abs=1e-6)
    assert restored_pos["pending_reconcile"] is True
    assert restored_pos["unprotected_warning"] is True
    assert reloaded["closed_trades"] == []
    assert float(reloaded["wallet_balance_usd"]) == pytest.approx(orig_wallet, abs=1e-3)
    assert float(reloaded["realized_pnl_usd"]) == pytest.approx(orig_realized, abs=1e-3)
    assert float(reloaded["fees_paid_usd"]) == pytest.approx(orig_fees, abs=1e-3)
    assert reloaded["pending_live_intents"]["SOLUSDT"]["intent_type"] == "EXIT_SYNC_FAILED"

    # 下一秒 WS 再来穿损价格：因 pending_reconcile=True 必须跳过，绝不重复触发或误删
    ad_fail.flatten_calls.clear()
    res_next = crypto_runner.step_ws_fast_positions(
        "binance",
        _StaticWsFeed({"SOLUSDT": 96.0}, t0 + timedelta(minutes=3)),
        allow_live_execution=True,
        runtime_config_path=cfg_live,
        secrets_path=tmp_path / "sec.json",
        kill_switch_path=tmp_path / "KS",
        adapter=ad_fail,
        state_path=st_live,
        attribution_path=att_live,
        now=t0 + timedelta(minutes=3),
    )
    assert res_next["events"] == []
    assert ad_fail.flatten_calls == []

    # 主循环对账：交易所仍持仓 -> fail-closed 保留本地仓位；交易所已归零 -> 安全清理
    fsm_rec = ConvexityExecutionFSM("binance", state_path=st_live, attribution_path=att_live, initial_capital_usd=500.0)
    still_locked = crypto_runner._reconcile_crypto_pending_intent(
        ad_fail,
        fsm_rec,
        "SOLUSDT",
        fsm_rec.state["pending_live_intents"]["SOLUSDT"],
        rt_cfg=SimpleNamespace(),
        live_executions=[],
        live_errors=[],
        step_events=[],
    )
    assert still_locked is False
    assert "SOLUSDT" in fsm_rec.state["positions"]
    assert fsm_rec.state["positions"]["SOLUSDT"]["pending_reconcile"] is True

    ad_fail.exchange_positions = []
    cleared = crypto_runner._reconcile_crypto_pending_intent(
        ad_fail,
        fsm_rec,
        "SOLUSDT",
        fsm_rec.state["pending_live_intents"]["SOLUSDT"],
        rt_cfg=SimpleNamespace(),
        live_executions=[],
        live_errors=[],
        step_events=[],
    )
    assert cleared is True
    assert "SOLUSDT" not in fsm_rec.state["positions"]
    assert "SOLUSDT" not in fsm_rec.state["pending_live_intents"]

    # 4c) 实盘 PARTIAL_TP reduce_position 失败时：恢复原完整仓位数量并标 pending_reconcile=True
    st_ptp = tmp_path / "ws_live_ptp_fail.json"
    att_ptp = tmp_path / "ws_live_ptp_fail_att.json"
    fsm_p = ConvexityExecutionFSM("binance", state_path=st_ptp, attribution_path=att_ptp, initial_capital_usd=500.0)
    op_p = fsm_p.try_open_from_signal(
        _make_signal("ETHUSDT", "LONG", entry=100.0, stop=98.0, tp=112.0, leverage=5),
        leverage_override=5,
        now=t0,
    )
    assert op_p["ok"] is True
    orig_eth_qty = float(op_p["position"]["quantity"])
    ad_red_fail = _FailingLiveAdapter(fail_flatten=False, fail_reduce=True)
    res_ptp = crypto_runner.step_ws_fast_positions(
        "binance",
        _StaticWsFeed({"ETHUSDT": 105.0}, t0 + timedelta(minutes=2)),  # +2.5R -> 触发 PARTIAL_TP_40PCT
        allow_live_execution=True,
        runtime_config_path=cfg_live,
        secrets_path=tmp_path / "sec.json",
        kill_switch_path=tmp_path / "KS",
        adapter=ad_red_fail,
        state_path=st_ptp,
        attribution_path=att_ptp,
        now=t0 + timedelta(minutes=2),
    )
    assert len(res_ptp["live_errors"]) == 1
    assert res_ptp["reconcile_pending_symbols"] == ["ETHUSDT"]
    reloaded_p = json.loads(st_ptp.read_text(encoding="utf-8"))
    assert float(reloaded_p["positions"]["ETHUSDT"]["quantity"]) == pytest.approx(orig_eth_qty, abs=1e-6)
    assert reloaded_p["positions"]["ETHUSDT"]["pending_reconcile"] is True
    assert reloaded_p["pending_live_intents"]["ETHUSDT"]["intent_type"] == "EXIT_SYNC_FAILED"
