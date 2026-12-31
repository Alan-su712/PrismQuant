"""加密货币 Alpha-X 引擎 Phase 0 / Phase 1 / Phase 2 全离线验收测试套件。

覆盖：
- Phase 0 G1: 逐合约真实资金费周期 (1h / 4h / 8h) 结算与历史 8h 仓位无损迁移 + CTA 回测逐合约周期折算
- Phase 0 G4: Alpha-X v3 参数冻结哈希打标 + 3x 硬杠杆上限 (禁高杠杆沙盒)
- Phase 0 G5: Paper-vs-Backtest 成本/滑点/信号漂移审计 + EDFS PAPER_DRIFT (P0) 自动唤醒
- Phase 1 G2/G3/G6: PIT 合约快照与活跃窗口、Binance Vision 下架合约离线 ZIP 解析、资金费翻页与周期推断、合约面值拆分复权、PIT 宇宙掩码阻断退市/未上市币种
- Phase 2 Carry Shadow: 1.5x 资金乘数 + RF/VIP0 门槛 + 真实周期收息 + 负费率连续退场 + 独立状态文件隔离
- Phase 2 EDFS Experiments: 扩币池硬性阻断无 PIT 前置、OI/Funding 过滤与 4h 周期实验记入 Append-Only 账本、2025+ HoldoutAirGapError 硬拦截、挑战者独立影子账本规格
"""

from __future__ import annotations

import io
import math
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.prism_core.alpha_x.carry_shadow_ledger import (
    compute_carry_net_apy_pct,
    load_carry_shadow_state,
    step_carry_shadow_ledger,
)
from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM
from quant_system.prism_core.alpha_x.paper_drift_audit import (
    audit_alpha_x_paper_drift,
    load_alpha_x_paper_drift,
)
from quant_system.prism_core.alpha_x.pure_math_cta_crypto import (
    CTA_FROZEN_VERSION,
    CTA_HARD_LEVERAGE_CAP,
    compute_cta_frozen_param_hash,
)
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal
from quant_system.research_os.crypto_cta_experiments import (
    create_challenger_shadow_spec,
    resample_panel_1h_to_4h,
    run_crypto_cta_edfs_experiment,
)
from quant_system.research_os.crypto_pit_universe import (
    adjust_bars_for_contract_splits,
    backfill_delisted_contract_klines,
    build_pit_active_windows,
    get_contract_multiplier,
    get_pit_crypto_universe,
    parse_binance_vision_funding_zip,
    parse_binance_vision_klines_zip,
    snapshot_exchange_contracts,
)
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.data_warehouse import (
    _fetch_binance_funding_history,
    infer_funding_interval_sec,
)
from quant_system.research_os.edfs.ledger import AppendOnlyTrialLedger
from quant_system.research_os.edfs.models import (
    HoldoutAirGapError,
    TriggerEventType,
)
from quant_system.research_os.edfs.policy import load_edfs_policy
from quant_system.research_os.edfs.triggers import EventTriggerQueue


def _make_synthetic_panel(
    symbols: list[str],
    *,
    n_bars: int = 240,
    start_ts: int = 1_704_067_200,  # 2024-01-01T00:00:00Z
    bar_sec: int = 3600,
    funding_rate_by_sym: dict[str, float] | None = None,
    funding_iv_by_sym: dict[str, int] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """生成 100% 确定性的离线合成加密货币 1h 面板数据。"""
    panel: dict[str, list[dict[str, Any]]] = {}
    for s_idx, sym in enumerate(symbols):
        bars: list[dict[str, Any]] = []
        base_px = 100.0 * (s_idx + 1)
        drift = 0.0012 if (s_idx % 2 == 0) else -0.0008
        fr = float((funding_rate_by_sym or {}).get(sym, 0.0001))
        iv = int((funding_iv_by_sym or {}).get(sym, 28_800))
        px = base_px
        for i in range(n_bars):
            ts = start_ts + i * bar_sec
            wave = 0.004 * math.sin((i + s_idx * 7) * 0.17) + 0.002 * math.cos(i * 0.09)
            ret = drift + wave
            o = px
            c = max(1.0, o * (1.0 + ret))
            h = max(o, c) * 1.003
            l = min(o, c) * 0.997
            v = 1000.0 + 250.0 * (1.0 + math.sin(i * 0.23 + s_idx))
            oi = 500_000.0 * (1.0 + 0.002 * i + 0.02 * math.sin(i * 0.11))
            bars.append(
                {
                    "t": ts,
                    "o": round(o, 6),
                    "h": round(h, 6),
                    "l": round(l, 6),
                    "c": round(c, 6),
                    "v": round(v, 4),
                    "taker_buy_vol": round(v * (0.55 if ret > 0 else 0.45), 4),
                    "funding_rate": fr,
                    "funding_interval_sec": iv,
                    "oi": round(oi, 2),
                }
            )
            px = c
        panel[sym] = bars
    return panel


def _make_zip_bytes(filename: str, csv_text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(filename, csv_text)
    return buf.getvalue()


# =============================================================================
# Phase 0 — G1: Per-Symbol Real Funding Interval (FSM & CTA Engine)
# =============================================================================


def test_g1_fsm_real_funding_intervals_and_legacy_migration(tmp_path: Path) -> None:
    """1h / 4h / 8h 合约在 8 小时窗口内应分别按 8 / 2 / 1 次结算，老 8h 仓位切 4h 不产生幽灵补扣。"""
    t0 = datetime(2026, 12, 10, 0, 0, 0, tzinfo=timezone.utc)
    fsm = ConvexityExecutionFSM(
        venue_id="binance",
        state_path=tmp_path / "ax_state.json",
        initial_capital_usd=10_000.0,
    )

    for sym, iv_sec in [("BTCUSDT", 28_800), ("SOLUSDT", 14_400), ("FASTUSDT", 3_600)]:
        sig = AlphaXSignal(
            symbol=sym,
            venue_id="binance",
            regime="CTA_PURE_MATH",
            action="LONG",
            conviction=85.0,
            expected_rr=2.5,
            entry_price=100.0,
            maker_limit_price=100.0,
            stop_price=90.0,
            take_profit_price=130.0,
            stop_dist_pct=10.0,
            recommended_leverage=2,
            rationale="test",
        )
        res = fsm.try_open_from_signal(
            sig,
            leverage_override=2,
            allow_high_leverage_sandbox=False,
            funding_interval_sec=iv_sec,
            now=t0,
        )
        assert res["ok"] is True
        assert fsm.state["positions"][sym]["funding_interval_sec"] == iv_sec

    # 8 小时推进：8h 合约 1 次，4h 合约 2 次，1h 合约 8 次（费率 0.1% = 0.001）
    t1 = t0 + timedelta(hours=8)
    marks = {"BTCUSDT": 100.0, "SOLUSDT": 100.0, "FASTUSDT": 100.0}
    fr_pct_map = {"BTCUSDT": 0.1, "SOLUSDT": 0.1, "FASTUSDT": 0.1}
    iv_map = {"BTCUSDT": 28_800, "SOLUSDT": 14_400, "FASTUSDT": 3_600}
    evs1 = fsm.update_positions(marks, funding_rates_pct=fr_pct_map, funding_intervals_sec=iv_map, now=t1)
    by_sym1 = {e["symbol"]: e for e in evs1 if e.get("event") == "FUNDING_SETTLED"}
    assert by_sym1["BTCUSDT"]["slots"] == 1
    assert by_sym1["SOLUSDT"]["slots"] == 2
    assert by_sym1["FASTUSDT"]["slots"] == 8
    btc_f = abs(float(by_sym1["BTCUSDT"]["funding_usd"]))
    sol_f = abs(float(by_sym1["SOLUSDT"]["funding_usd"]))
    fast_f = abs(float(by_sym1["FASTUSDT"]["funding_usd"]))
    assert btc_f > 0.0
    # 同一资金池下单笔开仓名义接近，验证按实际 slots 缩放
    ratio_sol = sol_f / (float(fsm.state["positions"]["SOLUSDT"]["notional_usd"]) * 0.001)
    ratio_fast = fast_f / (float(fsm.state["positions"]["FASTUSDT"]["notional_usd"]) * 0.001)
    assert ratio_sol == pytest.approx(2.0, rel=0.05)
    assert ratio_fast == pytest.approx(8.0, rel=0.05)

    # 老 8h 仓位切到 4h 周期：再推进 4 小时只应补扣 1 次（不能按旧 slot 差值产生幽灵巨额补扣）
    t2 = t1 + timedelta(hours=4)
    evs2 = fsm.update_positions(
        marks,
        funding_rates_pct=fr_pct_map,
        funding_intervals_sec={"BTCUSDT": 14_400, "SOLUSDT": 14_400, "FASTUSDT": 3_600},
        now=t2,
    )
    by_sym2 = {e["symbol"]: e for e in evs2 if e.get("event") == "FUNDING_SETTLED"}
    assert fsm.state["positions"]["BTCUSDT"]["funding_interval_sec"] == 14_400
    assert by_sym2["BTCUSDT"]["slots"] == 1
    assert abs(float(by_sym2["BTCUSDT"]["funding_usd"])) == pytest.approx(btc_f, rel=0.05)


def test_g1_cta_engine_prorates_real_funding_intervals() -> None:
    """CTA 回测中，同等单期费率下 4h 周期的资金费成本应高于 8h 周期。"""
    syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"]
    panel_8h = _make_synthetic_panel(
        syms,
        n_bars=220,
        funding_rate_by_sym={s: 0.002 for s in syms},
        funding_iv_by_sym={s: 28_800 for s in syms},
    )
    panel_4h = _make_synthetic_panel(
        syms,
        n_bars=220,
        funding_rate_by_sym={s: 0.002 for s in syms},
        funding_iv_by_sym={s: 14_400 for s in syms},
    )
    res_8h = run_pure_math_cta_pipeline(
        panel_8h,
        interval="1h",
        rebalance_bars=12,
        funding_intervals_sec={s: 28_800 for s in syms},
        allow_short=False,
        fast_mode=True,
    )
    res_4h = run_pure_math_cta_pipeline(
        panel_4h,
        interval="1h",
        rebalance_bars=12,
        funding_intervals_sec={s: 14_400 for s in syms},
        allow_short=False,
        fast_mode=True,
    )
    assert res_8h["ok"] and res_4h["ok"]
    assert res_4h["funding_intervals_sec"]["BTCUSDT"] == 14_400
    # 纯多头 + 正费率下，4h 结算每 bar 扣 2 倍资金费，总收益必严格低于 8h
    ret_4h = float((res_4h.get("stage_b_hifi_full") or {})["total_return_pct"])
    ret_8h = float((res_8h.get("stage_b_hifi_full") or {})["total_return_pct"])
    assert ret_4h < ret_8h


# =============================================================================
# Phase 0 — G4: Strategy Freeze Hash & 3x Hard Cap
# =============================================================================


def test_g4_frozen_version_hash_and_hard_leverage_cap() -> None:
    """验证 Alpha-X v3 冻结版本常量、确定性参数哈希与 3x 硬杠杆封顶。"""
    assert CTA_FROZEN_VERSION == "alpha_x_cta_v3_frozen_202612"
    assert CTA_HARD_LEVERAGE_CAP == 3
    h1 = compute_cta_frozen_param_hash({"top_k": 3, "rebalance_bars": 12})
    h2 = compute_cta_frozen_param_hash({"rebalance_bars": 12, "top_k": 3})
    h3 = compute_cta_frozen_param_hash({"top_k": 4, "rebalance_bars": 12})
    assert len(h1) == 12
    assert h1 == h2
    assert h1 != h3


# =============================================================================
# Phase 0 — G5: Paper-vs-Backtest Drift Audit & EDFS PAPER_DRIFT Trigger
# =============================================================================


def test_g5_paper_drift_audit_clean_and_alert_triggers_edfs(tmp_path: Path) -> None:
    """容差内不报漂移；手续费/资金费超 20% 或滑点超 1.5x 时自动发出 P0 PAPER_DRIFT 事件。"""
    now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=timezone.utc)
    ts_str = (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z")

    clean_state = {
        "venue": "binance",
        "funding_net_usd": 0.50,
        "cta_meta": {"frozen_strategy_version": CTA_FROZEN_VERSION},
        "closed_trades": [
            {
                "symbol": "BTCUSDT",
                "side": "LONG",
                "notional_usd": 1000.0,
                "fee_usd": 0.40,
                "closed_utc": ts_str,
            }
            for _ in range(5)
        ],
    }
    save_p = tmp_path / "drift_clean.json"
    rep_clean = audit_alpha_x_paper_drift(
        clean_state,
        backtest_replay={
            "expected_fee_usd": 2.0,
            "expected_funding_usd": 0.50,
            "actual_slippage_bps": 3.5,
        },
        save_path=save_p,
        now=now,
    )
    assert rep_clean["drift_detected"] is False
    assert rep_clean["edfs_event"] is None
    assert load_alpha_x_paper_drift(save_p)["drift_detected"] is False

    # 制造严重漂移：实际手续费翻倍、实际资金费漂移、实际滑点 6 bps (2.0x > 1.5x)
    drifted_state = {
        "venue": "binance",
        "funding_net_usd": 2.50,
        "cta_meta": {"frozen_strategy_version": CTA_FROZEN_VERSION},
        "closed_trades": [
            {
                "symbol": "SOLUSDT",
                "side": "SHORT",
                "notional_usd": 1000.0,
                "fee_usd": 1.60,
                "closed_utc": ts_str,
            }
            for _ in range(5)
        ],
    }
    policy = load_edfs_policy()
    tq = EventTriggerQueue(policy)

    class _DummyScheduler:
        def __init__(self, q: EventTriggerQueue) -> None:
            self.trigger_queue = q
            self.enqueued: list[Any] = []

        def enqueue_event(self, ev: Any) -> tuple[bool, str]:
            self.enqueued.append(ev)
            return self.trigger_queue.push(ev)

    dummy_sched = _DummyScheduler(tq)
    rep_drift = audit_alpha_x_paper_drift(
        drifted_state,
        backtest_replay={
            "expected_fee_usd": 2.0,
            "expected_funding_usd": 0.50,
            "actual_slippage_bps": 6.0,
        },
        save_path=tmp_path / "drift_alert.json",
        edfs_scheduler=dummy_sched,
        now=now,
    )
    assert rep_drift["drift_detected"] is True
    assert len(rep_drift["drift_reasons"]) >= 2
    assert rep_drift["edfs_enqueued"] is True
    assert len(dummy_sched.enqueued) == 1
    ev = dummy_sched.enqueued[0]
    assert ev.event_type == TriggerEventType.PAPER_DRIFT
    assert ev.priority == 0


# =============================================================================
# Phase 1 — G2 / G3 / G6: PIT Universe, Delisted ZIP Backfill, Paginated FR, Splits
# =============================================================================


def test_g3_funding_interval_inference_and_pagination() -> None:
    """验证 1h/4h/8h 周期推断与 Binance 资金费历史多页翻页拉取。"""
    assert infer_funding_interval_sec([(0, 0.0001), (3600, 0.0001), (7200, 0.0001)]) == 3600
    assert infer_funding_interval_sec([(0, 0.0001), (14400, 0.0001), (28800, 0.0001)]) == 14400
    assert infer_funding_interval_sec([(0, 0.0001), (28800, 0.0001), (57600, 0.0001)]) == 28800

    # 模拟向过去翻页（2 页：第 1 页返回较晚的 1000 条，第 2 页返回较早的 200 条）
    calls: list[str] = []

    def _mock_get(url: str, timeout: float) -> Any:
        calls.append(url)
        page_idx = len(calls) - 1
        if page_idx == 0:
            # 较晚批次：1_730_000_000 起 1000 条（早于 end_ts，晚于 start_ts）
            base_ms = 1_730_000_000 * 1000
            return [
                {"fundingTime": base_ms + i * 28_800 * 1000, "fundingRate": "0.0001"}
                for i in range(1000)
            ]
        if page_idx == 1:
            base_ms = 1_700_000_000 * 1000
            return [
                {"fundingTime": base_ms + i * 28_800 * 1000, "fundingRate": "0.0001"}
                for i in range(200)
            ]
        return []

    pts = _fetch_binance_funding_history(
        "BTCUSDT",
        start_ts=1_700_000_000,
        end_ts=1_750_000_000,
        max_pages=5,
        http_get_json=_mock_get,
    )
    assert len(calls) == 2
    assert len(pts) == 1200
    assert pts[0][0] < pts[-1][0]


def test_g6_contract_multiplier_and_split_notional_invariance() -> None:
    """验证 1000PEPE 等面值注册表与合约拆分复权前后名义成交额 c*v 严格守恒。"""
    assert get_contract_multiplier("1000PEPEUSDT") == 1000.0
    assert get_contract_multiplier("BTCUSDT") == 1.0

    raw_bars = [
        {"t": 1000, "o": 10.0, "h": 11.0, "l": 9.0, "c": 10.0, "v": 100.0},
        {"t": 2000, "o": 1.0, "h": 1.1, "l": 0.9, "c": 1.0, "v": 1000.0},
    ]
    adj = adjust_bars_for_contract_splits(
        raw_bars,
        symbol="TESTUSDT",
        split_events=[{"effective_ts": 1500, "price_ratio": 0.1}],
    )
    assert adj[0]["c"] == pytest.approx(1.0)
    assert adj[0]["v"] == pytest.approx(1000.0)
    assert adj[0]["c"] * adj[0]["v"] == pytest.approx(raw_bars[0]["c"] * raw_bars[0]["v"])
    assert adj[1]["c"] == pytest.approx(1.0)

    pepe_bars = [{"t": 1000, "o": 10.0, "h": 12.0, "l": 9.0, "c": 11.0, "v": 50.0}]
    pepe_unit = adjust_bars_for_contract_splits(pepe_bars, symbol="1000PEPEUSDT", normalize_to_unit_spot=True)
    assert pepe_unit[0]["c"] == pytest.approx(0.011)
    assert pepe_unit[0]["v"] == pytest.approx(50_000.0)
    assert pepe_unit[0]["c"] * pepe_unit[0]["v"] == pytest.approx(pepe_bars[0]["c"] * pepe_bars[0]["v"])


def test_g2_pit_snapshot_universe_delisted_zip_and_cta_pit_mask(tmp_path: Path) -> None:
    """验证 PIT 合约快照、活跃宇宙截断、Binance Vision 离线 ZIP 解析及 CTA PIT 掩码零持仓。"""
    snap_path = tmp_path / "pit_snapshots.jsonl"
    raw_ex = {
        "symbols": [
            {
                "symbol": "BTCUSDT",
                "contractType": "PERPETUAL",
                "status": "TRADING",
                "quoteAsset": "USDT",
                "onboardDate": 1567900800000,  # 2019-09-08
            },
            {
                "symbol": "NEWCOINUSDT",
                "contractType": "PERPETUAL",
                "status": "TRADING",
                "quoteAsset": "USDT",
                "onboardDate": 1719792000000,  # 2024-07-01
            },
        ]
    }
    snap = snapshot_exchange_contracts(
        venue="binance",
        raw_exchange_info=raw_ex,
        funding_intervals_map={"BTCUSDT": 28_800, "NEWCOINUSDT": 14_400},
        snapshot_path=snap_path,
        persist=True,
        now=datetime(2024, 8, 1, tzinfo=timezone.utc),
    )
    assert snap["trading_count"] == 2

    from quant_system.research_os.crypto_pit_universe import load_pit_contract_snapshots

    snap_rows = load_pit_contract_snapshots(snap_path)
    assert len(snap_rows) == 2

    # 2022-03-01 时：BTCUSDT/LUNAUSDT 已上市且未下架，NEWCOINUSDT 尚未上市
    u_2022 = get_pit_crypto_universe("2022-03-01", snap_rows, min_days_listed=7)
    assert "BTCUSDT" in u_2022
    assert "LUNAUSDT" in u_2022
    assert "NEWCOINUSDT" not in u_2022

    # 2023-01-01 时：LUNAUSDT 与 FTTUSDT 均已下架
    u_2023 = get_pit_crypto_universe("2023-01-01", snap_rows, min_days_listed=7)
    assert "BTCUSDT" in u_2023
    assert "LUNAUSDT" not in u_2023
    assert "FTTUSDT" not in u_2023

    # 离线模拟 Binance Vision ZIP 回补
    kline_csv = (
        "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore\n"
        "1651363200000,80.0,82.0,79.0,81.0,1000.0,1651366799999,81000,100,550.0,44550,0\n"
        "1651366800000,81.0,83.0,80.0,82.0,1200.0,1651370399999,98400,120,620.0,50840,0\n"
    )
    fr_csv = (
        "calc_time,funding_interval_hours,last_funding_rate\n"
        "1651363200000,8,0.0001\n"
        "1651392000000,8,-0.0003\n"
    )
    k_zip = _make_zip_bytes("LUNAUSDT-1h-2022-05.csv", kline_csv)
    f_zip = _make_zip_bytes("LUNAUSDT-fundingRate-2022-05.csv", fr_csv)
    assert len(parse_binance_vision_klines_zip(k_zip)) == 2
    assert len(parse_binance_vision_funding_zip(f_zip)) == 2

    def _mock_zip_fetch(url: str, timeout: float) -> bytes:
        return f_zip if "fundingRate" in url else k_zip

    bf = backfill_delisted_contract_klines(
        "LUNAUSDT",
        ["2022-05"],
        interval="1h",
        include_funding=True,
        http_get_bytes=_mock_zip_fetch,
    )
    assert bf["ok"] is True
    assert bf["bars_count"] == 2
    assert bf["bars"][0]["funding_rate"] == pytest.approx(0.0001)

    # 验证 CTA 引擎的 pit_active_windows 掩码强制排除区间外币种
    start_ts = 1_704_067_200
    syms = ["BTCUSDT", "ETHUSDT", "LUNAUSDT", "BNBUSDT"]
    panel = _make_synthetic_panel(syms, n_bars=220, start_ts=start_ts)
    windows = build_pit_active_windows(snap_rows, include_delisted_registry=True)
    # LUNAUSDT 在 2022-05-12 已下架，2024 年全部 bar 都应被 pit_mask 屏蔽
    insufficient = run_pure_math_cta_pipeline(
        panel, interval="1h", rebalance_bars=12, pit_active_windows=windows, fast_mode=True,
    )
    assert not insufficient["ok"] and "4 个有效标的" in insufficient["error"]
    # 退市合约不能凑齐最低样本数。再补一个有效标的，验证实际持仓。
    panel = _make_synthetic_panel([*syms, "SOLUSDT"], n_bars=220, start_ts=start_ts)
    res = run_pure_math_cta_pipeline(
        panel,
        interval="1h",
        rebalance_bars=12,
        pit_active_windows=windows,
        fast_mode=True,
    )
    assert res["ok"] is True
    assert res["pit_mask_applied"] is True
    held_syms = {p["symbol"] for p in (res.get("latest_positions") or [])}
    live_syms = {p["symbol"] for p in (res.get("latest_live_positions") or [])}
    assert "LUNAUSDT" not in held_syms
    assert "LUNAUSDT" not in live_syms


# =============================================================================
# Phase 2 — Carry Shadow Ledger (Zero-Order, 1.5x Capital, RF Hurdle, Neg-FR Exit)
# =============================================================================


def test_phase2_carry_shadow_ledger_lifecycle(tmp_path: Path) -> None:
    """验证 Carry 影子账本：门槛过滤、1.5x 资金乘数、真实周期收息、基差回撤追踪、连续 2 期负费率退场。"""
    apy_low = compute_carry_net_apy_pct(funding_rate_dec=0.00001, funding_interval_sec=28_800)
    apy_high = compute_carry_net_apy_pct(funding_rate_dec=0.0008, funding_interval_sec=28_800)
    assert apy_low["net_apy_on_capital_pct"] < 7.0
    assert apy_high["net_apy_on_capital_pct"] > 20.0

    st_path = tmp_path / "carry_shadow.json"
    t0 = datetime(2026, 12, 10, 0, 0, 0, tzinfo=timezone.utc)

    # 低费率不建仓
    r0 = step_carry_shadow_ledger(
        {"BTCUSDT": {"spot_price": 50000.0, "perp_price": 50005.0, "funding_rate": 0.00001, "funding_interval_sec": 28_800}},
        state_path=st_path,
        now=t0,
    )
    assert len(r0["state"]["positions"]) == 0

    # 高正费率建仓（0.08% / 8h，净年化远超 7% 门槛）
    r1 = step_carry_shadow_ledger(
        {"SOLUSDT": {"spot_price": 100.0, "perp_price": 100.2, "funding_rate": 0.0008, "funding_interval_sec": 14_400}},
        state_path=st_path,
        now=t0,
    )
    assert "SOLUSDT" in r1["state"]["positions"]
    pos = r1["state"]["positions"]["SOLUSDT"]
    assert float(pos["capital_locked_usd"]) == pytest.approx(float(pos["notional_usd"]) * 1.5, rel=0.01)

    # 8 小时后（4h 周期应结算 2 次正费率收益），同时模拟基差走阔出现轻微基差回撤
    t1 = t0 + timedelta(hours=8)
    r2 = step_carry_shadow_ledger(
        {"SOLUSDT": {"spot_price": 100.0, "perp_price": 100.8, "funding_rate": 0.0008, "funding_interval_sec": 14_400}},
        state_path=st_path,
        now=t1,
    )
    assert float(r2["state"]["funding_earned_usd"]) > 0.0
    assert float(r2["state"]["max_basis_drawdown_usd"]) < 0.0

    # 连续 2 个结算周期负费率 → 自动退场并记入闭环
    t2 = t1 + timedelta(hours=4)
    step_carry_shadow_ledger(
        {"SOLUSDT": {"spot_price": 100.0, "perp_price": 100.0, "funding_rate": -0.0002, "funding_interval_sec": 14_400}},
        state_path=st_path,
        now=t2,
    )
    t3 = t2 + timedelta(hours=4)
    r4 = step_carry_shadow_ledger(
        {"SOLUSDT": {"spot_price": 100.0, "perp_price": 100.0, "funding_rate": -0.0002, "funding_interval_sec": 14_400}},
        state_path=st_path,
        now=t3,
    )
    assert "SOLUSDT" not in r4["state"]["positions"]
    assert len(r4["state"]["closed_positions"]) == 1
    assert r4["state"]["closed_positions"][0]["reason"] == "NEGATIVE_FUNDING_EXIT"
    reloaded = load_carry_shadow_state(st_path)
    assert reloaded["shadow_only"] is True
    assert reloaded["cycles"] >= 4


# =============================================================================
# Phase 2 — Offline CTA Experiments via EDFS + 2025+ Holdout Air-Gap + Shadow Spec
# =============================================================================


def test_phase2_edfs_experiments_pit_guard_ledger_and_airgap(tmp_path: Path) -> None:
    """验证无 PIT 前置硬阻断、Append-Only 账本记账、2025+ 气隙拦截以及挑战者影子隔离规格。"""
    syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"]
    panel_1h = _make_synthetic_panel(syms, n_bars=480, start_ts=1_704_067_200)
    panel_4h = resample_panel_1h_to_4h(panel_1h)
    assert len(panel_4h["BTCUSDT"]) == 120

    ledger_p = tmp_path / "edfs_trials.csv"
    breaker_p = tmp_path / "edfs_breaker.json"

    # 1) exp_pit_universe_30 缺少 pit_active_windows 时必须硬阻断
    blocked = run_crypto_cta_edfs_experiment(
        "exp_pit_universe_30",
        panel_1h,
        data_end_date="2024-12-15",
        pit_active_windows=None,
        ledger_path=ledger_p,
        breaker_state_path=breaker_p,
    )
    assert blocked["ok"] is False
    assert blocked["reason"] == "PIT_UNIVERSE_REQUIRED_BEFORE_ALTCOIN_EXPANSION"

    # 2) 合法时间窗 (2024-12-15) 跑 exp_funding_oi_filter 与 exp_4h_base_timeframe，必写入 Append-Only 账本
    res_oi = run_crypto_cta_edfs_experiment(
        "exp_funding_oi_filter",
        panel_1h,
        data_end_date="2024-12-15",
        ledger_path=ledger_p,
        breaker_state_path=breaker_p,
    )
    assert res_oi["ok"] is True
    assert float(res_oi["effective_n_weight"]) >= 1.0

    res_4h = run_crypto_cta_edfs_experiment(
        "exp_4h_base_timeframe",
        panel_1h,
        data_end_date="2024-12-15",
        ledger_path=ledger_p,
        breaker_state_path=breaker_p,
    )
    assert res_4h["ok"] is True
    ledger = AppendOnlyTrialLedger(ledger_p)
    assert ledger.get_cumulative_effective_n() >= 2.0

    # 3) 2025+ 留出集必须触发 HoldoutAirGapError
    with pytest.raises(HoldoutAirGapError):
        run_crypto_cta_edfs_experiment(
            "exp_funding_oi_filter",
            panel_1h,
            data_end_date="2025-06-01",
            ledger_path=ledger_p,
            breaker_state_path=breaker_p,
        )

    # 4) Phase 3 挑战者影子账本路径必须严格隔离于主 alpha_x_state.json
    spec = create_challenger_shadow_spec("exp_4h_base_timeframe", venue="binance")
    assert spec["champion_untouched"] is True
    assert "alpha_x_state.json" not in spec["shadow_state_path"]
    assert "shadow_challenger_" in spec["shadow_state_path"]


def test_leverage_40x_removed_and_5x_plus_risk_modal_enforced() -> None:
    """验证 40x 极危档位已从前后端彻底移除，且固定杠杆 >= 5x 强制弹出风险确认弹窗、auto 禁开沙盒。"""
    from quant_system.crypto_derivs.futures_risk_guard import run_leverage_ruin_audit
    from quant_system.runtime_config import UserRuntimeConfig

    cfg_high = UserRuntimeConfig.from_dict(
        {"futures_allow_high_leverage_sandbox": True, "futures_leverage": 40}
    )
    assert cfg_high.futures_leverage == 30
    cfg_norm = UserRuntimeConfig.from_dict(
        {"futures_allow_high_leverage_sandbox": False, "futures_leverage": 40}
    )
    assert cfg_norm.futures_leverage == 20

    audit = run_leverage_ruin_audit(symbol="BTCUSDT", venue="binance")
    assert audit["hard_max_leverage"] == 30
    assert 40 in audit["blocked_tiers"]
    tiers = {t["leverage"]: t for t in audit["tiers"]}
    assert tiers[30]["allowed_in_prismquant"] is True
    assert tiers[40]["allowed_in_prismquant"] is False

    dash_dir = Path(__file__).resolve().parents[2] / "quant_system" / "dashboard"
    html_txt = (dash_dir / "index.html").read_text(encoding="utf-8")
    js_txt = (dash_dir / "app_panels.js").read_text(encoding="utf-8")
    assert 'data-lev="40"' not in html_txt
    assert 'id="levRiskConfirmBackdrop"' in html_txt
    assert 'max="30" id="cfgFuturesLev"' in html_txt
    assert "if (clamped >= 5)" in js_txt
    assert "if (levVal >= 5 && levVal !== prevLev)" in js_txt
    assert "openLeverageRiskModal(" in js_txt
    assert "crypto_leverage_mode: 'auto',\n          futures_allow_high_leverage_sandbox: false," in js_txt

