"""美股与加密主模拟盘全面接入纯数学 CTA 策略端到端单测。"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

from quant_system.data.bars import Bar
from quant_system.prism_core.alpha_x.pure_math_cta_crypto import (
    compute_cta_vol_target_leverage,
    evaluate_alpha_x_microstructure_overlay,
    run_crypto_pure_math_cta_cycle,
)
from quant_system.strategy.registry import STRATEGY_REGISTRY


def _synth_bars(sym: str, n: int, drift: float, base_px: float = 100.0) -> list[Bar]:
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    out: list[Bar] = []
    px = base_px
    for i in range(n):
        step = drift + 0.004 * math.sin(i * 0.35 + (sum(map(ord, sym)) % 7))
        o = px
        c = max(1.0, px * (1.0 + step))
        h = max(o, c) * 1.005
        l = min(o, c) * 0.995
        out.append(Bar(symbol=sym, timestamp=t0 + timedelta(days=i), open=o, high=h, low=l, close=c, volume=1e6 + i * 5000))
        px = c
    return out


def _synth_panel_crypto(n: int = 160) -> dict[str, list[dict]]:
    t0 = 1796000000
    specs = [
        ("BTCUSDT", 0.0022, 42000.0),
        ("ETHUSDT", 0.0018, 2300.0),
        ("SOLUSDT", 0.0031, 140.0),
        ("BNBUSDT", -0.0016, 510.0),
        ("XRPUSDT", -0.0024, 0.62),
        ("DOGEUSDT", -0.0011, 0.14),
    ]
    panel: dict[str, list[dict]] = {}
    for sym, drift, base_px in specs:
        rows = []
        px = base_px
        for i in range(n):
            step = drift + 0.003 * math.sin(i * 0.27 + (len(sym) % 5))
            o = px
            c = max(0.01, px * (1.0 + step))
            h = max(o, c) * 1.004
            l = min(o, c) * 0.996
            rows.append({"t": t0 + i * 900, "o": o, "h": h, "l": l, "c": c, "v": 2000.0 + i * 10})
            px = c
        panel[sym] = rows
    return panel


def test_tradfi_pure_math_cta_registered_and_produces_bounded_weights() -> None:
    assert "pure_math_cta" in STRATEGY_REGISTRY
    spec = STRATEGY_REGISTRY["pure_math_cta"]
    assert spec.target_fn is not None
    assert spec.max_position_pct <= 0.35

    bars = {
        "NVDA": _synth_bars("NVDA", 180, 0.0045, 130.0),
        "MSFT": _synth_bars("MSFT", 180, 0.0028, 420.0),
        "AAPL": _synth_bars("AAPL", 180, 0.0019, 225.0),
        "TSLA": _synth_bars("TSLA", 180, -0.0025, 250.0),
        "AMD": _synth_bars("AMD", 180, -0.0018, 150.0),
        "SPY": _synth_bars("SPY", 180, 0.0012, 580.0),
    }
    assert spec.target_fn({s: seq[:120] for s, seq in bars.items()}, []) == {}
    weights = spec.target_fn(bars, [])
    assert isinstance(weights, dict) and len(weights) >= 1
    assert weights.keys() & bars.keys()
    assert sum(weights.values()) <= 1.0001
    for sym, w in weights.items():
        assert w > 0
        if sym != "SHY":
            assert w <= 0.3201


def test_crypto_pure_math_cta_cycle_runs_without_fapi_and_persists_state(tmp_path: Path) -> None:
    panel = _synth_panel_crypto(160)
    marks = {sym: rows[-1]["c"] for sym, rows in panel.items()}
    st_path = tmp_path / "alpha_x_state.json"
    att_path = tmp_path / "attribution_report.json"

    res = run_crypto_pure_math_cta_cycle(
        venue_id="binance",
        symbols=list(panel.keys()),
        capital_usd=10_000.0,
        kill_switch_path=tmp_path / "KILL_SWITCH",
        state_path=st_path,
        attribution_path=att_path,
        panel_override=panel,
        marks_override=marks,
    )
    assert res["ok"] is True
    assert res["strategy_mode"] == "pure_math_cta"
    assert res["state"]["engine"] == "pure_math_cta_alphax_v2"
    assert res["state"]["leverage_mode"] == "cta_vol_target"
    assert res["state"]["cycles_run"] == 1
    assert st_path.is_file()
    assert len(res["state"]["last_signals"]) >= 2
    assert res["state"]["cta_meta"]["feed"] == "binance_vision_no451"
    assert res["state"]["cta_meta"]["alpha_x_fusion"] is True
    vt = res["state"]["cta_meta"]["vol_targeting"]
    assert 0.30 <= vt["gross_leverage"] <= 1.80
    # 校验组合总名义敞口严格服从目标波动率自适应总杠杆（不再失控拉满 2.2x+）
    total_notional = sum(float(p.get("notional_usd") or 0.0) for p in (res["state"].get("positions") or {}).values())
    assert total_notional <= 10_000.0 * vt["gross_leverage"] * 1.05

    # 验证高波/回撤下自适应杠杆严格下降
    lev_calm = compute_cta_vol_target_leverage(panel, {"BTCUSDT": 0.5, "SOLUSDT": -0.5}, current_drawdown_pct=0.0)
    lev_dd = compute_cta_vol_target_leverage(panel, {"BTCUSDT": 0.5, "SOLUSDT": -0.5}, current_drawdown_pct=14.0)
    assert lev_dd["gross_leverage"] <= lev_calm["gross_leverage"]

    # 验证 Alpha-X 微结构战术叠加返回合法体制与系数
    ov = evaluate_alpha_x_microstructure_overlay(panel["BTCUSDT"], "LONG")
    assert ov["regime"].startswith("CTA_AX_")
    assert 0.70 <= ov["weight_mult"] <= 1.15

    # 验证调仓节流锁：未走满 4 根 1h 收盘柱时，30s 再次调用绝不触发高频轮动平仓
    res2 = run_crypto_pure_math_cta_cycle(
        venue_id="binance",
        symbols=list(panel.keys()),
        capital_usd=10_000.0,
        kill_switch_path=tmp_path / "KILL_SWITCH",
        state_path=st_path,
        attribution_path=att_path,
        panel_override=panel,
        marks_override=marks,
    )
    assert res2["ok"] is True
    assert res2["rebalanced"] is False
    assert res2["state"]["cta_meta"]["rebalance_skipped_cooldown"] is True
    assert not any(ev.get("event") == "CTA_ROTATE_CLOSE" for ev in res2["step_events"])

    # 验证锯齿震荡市 (KER < 0.24) 直接拒开新仓
    chop_bars = [
        {"t": 1796000000 + i * 3600, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0 + (1.0 if i % 2 == 0 else -1.0), "v": 1000.0}
        for i in range(40)
    ]
    ov_chop = evaluate_alpha_x_microstructure_overlay(chop_bars, "LONG")
    assert ov_chop["regime"] == "CTA_AX_CHOP_DAMP"
    assert ov_chop["allow_open"] is False
    assert ov_chop["weight_mult"] == 0.0


def test_bybit_and_okx_derivatives_enrichment_causal_fallback() -> None:
    """验证 Binance fapi 451 不可用时自动切 Bybit V5 / OKX V5，并保持严格因果无前视对齐。"""
    from quant_system.research_os.data_warehouse import _enrich_crypto_derivatives_fields

    t0 = 1796000000
    bars = [
        {"t": t0 + i * 3600, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0 + i * 0.5, "v": 1000.0}
        for i in range(6)
    ]

    # 1) Binance fapi 451 -> 自动回退 Bybit V5
    def _mock_bybit(url: str, _timeout: float) -> object:
        if "fapi.binance.com" in url:
            raise RuntimeError("HTTP 451")
        if "api.bybit.com/v5/market/funding/history" in url:
            return {
                "retCode": 0,
                "result": {
                    "list": [
                        {"fundingRate": "0.0003", "fundingRateTimestamp": str((t0 + 4 * 3600) * 1000)},
                        {"fundingRate": "0.0001", "fundingRateTimestamp": str((t0 + 2 * 3600) * 1000)},
                    ]
                },
            }
        if "api.bybit.com/v5/market/open-interest" in url:
            return {
                "retCode": 0,
                "result": {
                    "list": [
                        {"openInterest": "2500.0", "timestamp": str((t0 + 3 * 3600) * 1000)},
                        {"openInterest": "2000.0", "timestamp": str((t0 + 1 * 3600) * 1000)},
                    ],
                    "nextPageCursor": "",
                },
            }
        raise AssertionError(f"unexpected url: {url}")

    enriched = _enrich_crypto_derivatives_fields("BTCUSDT", "1h", [dict(b) for b in bars], http_get_json=_mock_bybit)
    # 严格因果：t0+0 和 t0+1 早于首条 funding (t0+2)，必须仍为 0.0（零前视）
    assert enriched[0]["funding_rate"] == 0.0
    assert enriched[1]["funding_rate"] == 0.0
    assert enriched[2]["funding_rate"] == 0.0001
    assert enriched[3]["funding_rate"] == 0.0001
    assert enriched[4]["funding_rate"] == 0.0003
    assert enriched[0]["oi"] == 0.0
    assert enriched[1]["oi"] == 2000.0
    assert enriched[3]["oi"] == 2500.0
    assert enriched[3]["oi_usd"] > 0.0
    assert enriched[-1]["derivs_source"] == "bybit_v5"

    # 2) Binance & Bybit 全失败 -> 自动二级兜底 OKX V5
    def _mock_okx(url: str, _timeout: float) -> object:
        if "fapi.binance.com" in url or "api.bybit.com" in url:
            raise RuntimeError("blocked")
        if "okx.com/api/v5/public/funding-rate-history" in url:
            assert "instId=BTC-USDT-SWAP" in url
            return {
                "code": "0",
                "data": [{"fundingTime": str((t0 + 1 * 3600) * 1000), "realizedRate": "-0.0002"}],
            }
        if "okx.com/api/v5/rubik/stat/contracts/open-interest-history" in url:
            return {
                "code": "0",
                "data": [[str((t0 + 2 * 3600) * 1000), "100", "1800.0", "180000.0"]],
            }
        raise AssertionError(f"unexpected url: {url}")

    enriched_okx = _enrich_crypto_derivatives_fields("BTCUSDT", "1h", [dict(b) for b in bars], http_get_json=_mock_okx)
    assert enriched_okx[0]["funding_rate"] == 0.0
    assert enriched_okx[1]["funding_rate"] == -0.0002
    assert enriched_okx[2]["oi"] == 1800.0
    assert enriched_okx[2]["oi_usd"] == 180000.0
    assert enriched_okx[-1]["derivs_source"] == "okx_v5"


def test_multi_horizon_trend_causal_and_derivatives_cta_pipeline() -> None:
    """验证 1h+4h+1d 多周期趋势合成严格因果，且真实 Funding/OI 正交数据激活 CTA 引擎门控。"""
    import numpy as np

    from quant_system.research_os.cta_engine import _compute_multi_horizon_trend, run_pure_math_cta_pipeline

    rng = np.random.default_rng(7)
    T, N = 220, 4
    close_a = 100.0 * np.exp(np.cumsum(rng.normal(0.0005, 0.008, size=(T, N)), axis=0))
    rv_a = np.full((T, N), 0.01, dtype=np.float64)
    score_a, dir_a = _compute_multi_horizon_trend(close_a, rv_a, "1h")

    # 剧烈篡改 t >= 150 之后的价格，前 150 根多周期趋势分必须逐元素完全相等（严格零前视）
    close_b = close_a.copy()
    close_b[150:] *= 3.0
    score_b, dir_b = _compute_multi_horizon_trend(close_b, rv_a, "1h")
    assert np.allclose(score_a[:150], score_b[:150], atol=1e-12)
    assert np.array_equal(dir_a[:150], dir_b[:150])

    # 带真实 Funding/OI 序列运行 CTA 引擎
    panel: dict[str, list[dict[str, float | int]]] = {}
    syms = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")
    drifts = (0.0022, 0.0012, -0.0015, -0.0008)
    for idx, (sym, dr) in enumerate(zip(syms, drifts)):
        bars: list[dict[str, float | int]] = []
        px = 100.0 * (idx + 1)
        oi = 50_000.0
        for i in range(220):
            px = max(1.0, px * (1.0 + dr + 0.002 * math.sin(i / 5.0 + idx)))
            oi *= 1.0 + (0.004 if dr > 0 else -0.002)
            fr = 0.0006 if sym == "BTCUSDT" and i % 10 == 0 else (0.0001 if dr > 0 else -0.00015)
            bars.append(
                {
                    "t": 1796000000 + i * 3600,
                    "o": px * 0.999,
                    "h": px * 1.004,
                    "l": px * 0.996,
                    "c": px,
                    "v": 2000.0,
                    "qv": 2000.0 * px,
                    "n": 150,
                    "tbv": 1150.0 if dr > 0 else 850.0,
                    "tbqv": (1150.0 if dr > 0 else 850.0) * px,
                    "oi": oi,
                    "oi_usd": oi * px,
                    "funding_rate": fr,
                }
            )
        panel[sym] = bars

    res = run_pure_math_cta_pipeline(
        panel,
        market="crypto",
        interval="1h",
        rebalance_bars=4,
        mtf_trend_filter=True,
        enable_pyramiding=True,
    )
    assert res["ok"] is True
    assert res["multi_horizon_enabled"] is True
    assert res["paper_kernels"]["rebalance_bars"] == 4
    assert res["derivatives_active"] is True
    assert res["derivatives_coverage_pct"] >= 80.0
    assert res["pyramiding_enabled"] is True


def test_execution_fsm_maker_fee_and_winner_pyramiding(tmp_path: Path) -> None:
    """验证 Maker 0.02% 降费记账，以及赢家在保本后 +1.65R 触发一次 +35% 零本金风险安全加仓。"""
    from quant_system.prism_core.alpha_x.execution_fsm import (
        MAKER_FEE_RATE,
        TAKER_FEE_RATE,
        ConvexityExecutionFSM,
    )
    from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal

    sig = AlphaXSignal(
        symbol="ETHUSDT",
        venue_id="binance",
        regime="CTA_AX_TREND_ALIGN",
        action="LONG",
        conviction=88.0,
        expected_rr=3.0,
        entry_price=2000.0,
        maker_limit_price=1999.6,
        stop_price=1960.0,   # R = 40
        take_profit_price=2140.0,
        stop_dist_pct=2.0,
        recommended_leverage=2,
        rationale="test pyramid",
    )

    fsm_maker = ConvexityExecutionFSM(
        "binance",
        state_path=tmp_path / "m_state.json",
        attribution_path=tmp_path / "m_att.json",
        initial_capital_usd=10_000.0,
        breakeven_r=1.2,
        partial_tp_r=2.4,
        enable_pyramiding=True,
        pyramid_trigger_r=1.65,
        pyramid_add_ratio=0.35,
    )
    open_m = fsm_maker.try_open_from_signal(sig, leverage_override=2, target_notional_usd=2000.0, maker_entry=True)
    assert open_m["ok"] is True
    pos_m = open_m["position"]
    assert pos_m["entry_fee_mode"] == "MAKER"
    assert abs(pos_m["entry_fee_usd"] - pos_m["notional_usd"] * MAKER_FEE_RATE) < 0.02

    # 对比 Taker 费用严格是 Maker 的 2.5 倍
    fsm_taker = ConvexityExecutionFSM(
        "binance",
        state_path=tmp_path / "t_state.json",
        attribution_path=tmp_path / "t_att.json",
        initial_capital_usd=10_000.0,
    )
    open_t = fsm_taker.try_open_from_signal(sig, leverage_override=2, target_notional_usd=2000.0, maker_entry=False)
    assert open_t["ok"] is True
    assert open_t["position"]["entry_fee_mode"] == "TAKER"
    assert abs(open_t["position"]["entry_fee_usd"] - open_t["position"]["notional_usd"] * TAKER_FEE_RATE) < 0.02
    assert open_t["position"]["entry_fee_usd"] > pos_m["entry_fee_usd"] * 2.0

    # 1) 价格先走到 2052 (+1.3R) -> 触发保本，不触发加仓
    init_qty = float(pos_m["quantity"])
    evs1 = fsm_maker.update_positions({"ETHUSDT": 2052.0})
    assert any(e["event"] == "BREAKEVEN_ARMED" for e in evs1)
    assert not any(e["event"] == "PYRAMID_ADD_35PCT" for e in evs1)

    # 2) 价格涨到 2070 (+1.75R) -> 触发一次 +35% 赢家安全加仓，新保护止损必须高于新均价（零本金风险）
    evs2 = fsm_maker.update_positions({"ETHUSDT": 2070.0})
    pyr_evs = [e for e in evs2 if e["event"] == "PYRAMID_ADD_35PCT"]
    assert len(pyr_evs) == 1
    p_after = fsm_maker.state["positions"]["ETHUSDT"]
    assert p_after["pyramided"] is True
    assert abs(p_after["quantity"] - init_qty * 1.35) < 1e-4
    assert p_after["server_stop_price"] > p_after["entry_price"]

    # 3) 继续涨到 2085 (+2.1R) -> 绝不重复加仓
    evs3 = fsm_maker.update_positions({"ETHUSDT": 2085.0})
    assert not any(e["event"] == "PYRAMID_ADD_35PCT" for e in evs3)


def test_cta_backtest_stop_loss_does_not_zero_out_realized_loss() -> None:
    """回归防作弊：CTA 高保真回测触发单标的 ATR 硬止损时，必须真实记入止损亏损，绝不能先清零权重导致亏损蒸发。"""
    from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline

    panel: dict[str, list[dict[str, float | int]]] = {}
    syms = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")
    for idx, sym in enumerate(syms):
        bars: list[dict[str, float | int]] = []
        px = 100.0 * (idx + 1)
        for i in range(200):
            # 前 160 根单边拉升吸引做多，第 161 根突然单日暴跌 -12% 触发硬止损
            if i == 161:
                px *= 0.88
            else:
                px *= 1.0 + (0.003 if idx < 2 else -0.001)
            bars.append(
                {
                    "t": 1796000000 + i * 3600,
                    "o": px,
                    "h": px * 1.003,
                    "l": px * 0.997,
                    "c": px,
                    "v": 2000.0,
                    "qv": 2000.0 * px,
                    "n": 100,
                    "tbv": 1200.0,
                    "tbqv": 1200.0 * px,
                }
            )
        panel[sym] = bars

    res = run_pure_math_cta_pipeline(
        panel,
        market="crypto",
        interval="1h",
        rebalance_bars=4,
        enable_alphax_tactical=True,
        fast_mode=True,
    )
    assert res["ok"] is True
    assert res["alphax_stops_triggered"] >= 1
    # 暴跌触发止损后全段最大回撤必须真实反映止损冲击（> 0.5%），绝不能被抹成 0%
    assert res["stage_b_hifi_full"]["max_drawdown_pct"] > 0.5


def test_cta_opened_collection_atr_units_and_cooldown_meta_refresh(tmp_path: Path, monkeypatch) -> None:
    """回归：修复 opened 永远为空、atr_pcts 百分数单位差 100 倍、以及冷却分支同步刷新 cta_meta。"""
    from quant_system.prism_core.alpha_x import pure_math_cta_crypto as mod

    panel = _synth_panel_crypto(160)
    marks = {sym: rows[-1]["c"] for sym, rows in panel.items()}
    st_path = tmp_path / "alpha_x_state.json"
    att_path = tmp_path / "attribution_report.json"

    captured_atrs: list[dict[str, float]] = []
    orig_update = mod.ConvexityExecutionFSM.update_positions

    def _spy_update(self, marks_in, atr_pcts_in=None, **kwargs):
        if isinstance(atr_pcts_in, dict):
            captured_atrs.append(dict(atr_pcts_in))
        return orig_update(self, marks_in, atr_pcts_in, **kwargs)

    monkeypatch.setattr(mod.ConvexityExecutionFSM, "update_positions", _spy_update)

    res1 = run_crypto_pure_math_cta_cycle(
        venue_id="binance",
        symbols=list(panel.keys()),
        capital_usd=10_000.0,
        kill_switch_path=tmp_path / "KILL_SWITCH",
        state_path=st_path,
        attribution_path=att_path,
        panel_override=panel,
        marks_override=marks,
    )
    assert res1["ok"] is True
    # 只要实际建仓了，opened 就必须如实包含新开仓位字典（不再永远为空 []）
    assert len(res1["state"]["positions"]) >= 1
    assert len(res1["opened"]) == len(res1["state"]["positions"])
    assert all("symbol" in p for p in res1["opened"])
    # 传入 FSM 的 atr_pcts 必须是百分数口径（>= 0.4 而非 0.004 小数）
    assert captured_atrs and all(v >= 0.4 for v in captured_atrs[0].values())

    # 手动把磁盘上的 recipe_id / rebalance_bars 改成旧版本，再走冷却跳过分支，必须刷新为最新配方
    import json

    raw_st = json.loads(st_path.read_text(encoding="utf-8"))
    raw_st["cta_meta"]["recipe_id"] = "legacy_v1_stale"
    raw_st["cta_meta"]["rebalance_bars"] = 99
    st_path.write_text(json.dumps(raw_st), encoding="utf-8")

    res2 = run_crypto_pure_math_cta_cycle(
        venue_id="binance",
        symbols=list(panel.keys()),
        capital_usd=10_000.0,
        kill_switch_path=tmp_path / "KILL_SWITCH",
        state_path=st_path,
        attribution_path=att_path,
        panel_override=panel,
        marks_override=marks,
    )
    assert res2["rebalanced"] is False
    assert res2["state"]["cta_meta"]["recipe_id"] == mod._DEFAULT_CTA_RECIPE["id"]
    assert res2["state"]["cta_meta"]["rebalance_bars"] == int(mod._DEFAULT_CTA_RECIPE["rebalance_bars"])


def test_cta_panel_decouples_klines_from_slow_derivatives_and_caches(monkeypatch) -> None:
    """回归：衍生品 enrich 超时或报错时绝不丢弃已拿到的 K 线，且同收盘柱缓存命中不重复请求。"""
    import time
    from quant_system.prism_core.alpha_x import pure_math_cta_crypto as mod

    mod._DERIVS_ENRICH_CACHE.clear()
    base_bars = [
        {"t": 1796000000 + i * 3600, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.0 + i * 0.1, "v": 1000.0}
        for i in range(60)
    ]

    monkeypatch.setattr(
        mod,
        "_fetch_one_vision_klines",
        lambda sym, interval, limit, enrich_derivatives=False: [dict(b) for b in base_bars],
    )

    # 1) 模拟衍生品接口极慢（超时）-> 必须快速优雅降级并完整保留全部 K 线，绝不出现 0 标的
    def _slow_enrich(sym, interval, bars, prefer_fapi=False):
        time.sleep(2.0)
        return bars

    monkeypatch.setattr(mod, "_enrich_crypto_derivatives_fields", _slow_enrich)
    t_start = time.monotonic()
    panel_degraded = mod._fetch_crypto_cta_panel(
        ["BTCUSDT", "ETHUSDT"],
        interval="1h",
        limit=60,
        enrich_derivatives=True,
        kline_timeout_s=2.0,
        derivs_timeout_s=0.25,
    )
    elapsed = time.monotonic() - t_start
    assert set(panel_degraded.keys()) == {"BTCUSDT", "ETHUSDT"}
    assert elapsed < 1.2

    # 2) 正常 enrich -> 首次调用写入缓存，同收盘柱二次调用直接命中缓存（不再请求衍生品）
    enrich_calls = {"n": 0}

    def _fast_enrich(sym, interval, bars, prefer_fapi=False):
        enrich_calls["n"] += 1
        for b in bars:
            b["funding_rate"] = 0.0001
            b["derivs_source"] = "bybit_v5"
        return bars

    monkeypatch.setattr(mod, "_enrich_crypto_derivatives_fields", _fast_enrich)
    p1 = mod._fetch_crypto_cta_panel(["BTCUSDT", "ETHUSDT"], interval="1h", limit=60, enrich_derivatives=True)
    assert enrich_calls["n"] == 2
    assert p1["BTCUSDT"][-1]["derivs_source"] == "bybit_v5"

    p2 = mod._fetch_crypto_cta_panel(["BTCUSDT", "ETHUSDT"], interval="1h", limit=60, enrich_derivatives=True)
    assert enrich_calls["n"] == 2  # 命中缓存，零重复外部请求
    assert p2["ETHUSDT"][-1]["funding_rate"] == 0.0001


def test_cta_engine_latest_live_allocation_and_ker16_alignment() -> None:
    """回归：latest_live_allocation 基于最新收盘柱实时求解，不受中途回撤熔断或相位滞后影响，且 KER=16/0.24 对齐。"""
    import numpy as np
    from quant_system.research_os.cta_engine import (
        _precompute_alphax_tactical_overlays,
        run_pure_math_cta_pipeline,
    )

    panel = _synth_panel_crypto(160)
    res = run_pure_math_cta_pipeline(
        panel,
        market="crypto",
        interval="1h",
        rebalance_bars=12,
        max_dd_halt_pct=1.0,  # 极低回撤熔断阈值也绝不影响 latest_live_allocation 求解
        fast_mode=True,
    )
    assert res["ok"] is True
    assert "latest_live_allocation" in res
    assert isinstance(res["latest_live_allocation"], list)
    assert len(res["latest_live_allocation"]) >= 1
    assert "latest_sim_allocation" in res

    # 验证 KER 震荡阈值 0.24 对齐：构造 KER ≈ 0.23（介于旧 0.22 与新 0.24 之间）
    T = 40
    # 16 步交替 +1/-1 再叠加微小漂移，使 KER16 落在 (0.22, 0.24)
    c_arr = np.zeros((T, 1), dtype=np.float64)
    px = 100.0
    for i in range(T):
        step = 1.23 if i % 2 == 0 else -0.77  # |step| sum over 16 = 16, net = 8*0.46 = 3.68 -> KER = 3.68/16 = 0.23
        px += step
        c_arr[i, 0] = px
    rv_arr = np.full((T, 1), 0.01, dtype=np.float64)
    mult, _ = _precompute_alphax_tactical_overlays(c_arr, rv_arr)
    assert abs(float(mult[-1, 0]) - 0.82) < 1e-9


def test_pyramid_add_updates_liquidation_price_and_reports_add_ratio_pct(tmp_path: Path) -> None:
    """回归：赢家加仓后立即重算 liquidation_price 并在事件中附带 add_ratio_pct。"""
    from quant_system.crypto_derivs.futures_risk_guard import estimate_isolated_liquidation_price
    from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM
    from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal

    sig = AlphaXSignal(
        symbol="SOLUSDT",
        venue_id="binance",
        regime="CTA_AX_TREND_ALIGN",
        action="LONG",
        conviction=88.0,
        expected_rr=3.0,
        entry_price=100.0,
        maker_limit_price=100.0,
        stop_price=98.0,  # R = 2
        take_profit_price=110.0,
        stop_dist_pct=2.0,
        recommended_leverage=3,
        rationale="test pyramid liq",
    )
    fsm = ConvexityExecutionFSM(
        "binance",
        state_path=tmp_path / "p_state.json",
        attribution_path=tmp_path / "p_att.json",
        initial_capital_usd=10_000.0,
        breakeven_r=1.2,
        partial_tp_r=2.5,
        enable_pyramiding=True,
        pyramid_trigger_r=1.80,
        pyramid_add_ratio=0.25,
    )
    op = fsm.try_open_from_signal(sig, leverage_override=3, target_notional_usd=1500.0, maker_entry=True)
    assert op["ok"] is True
    old_liq = float(op["position"]["liquidation_price"])
    fsm.update_positions({"SOLUSDT": 102.6})  # +1.3R -> breakeven
    evs = fsm.update_positions({"SOLUSDT": 103.8})  # +1.9R -> pyramid +25%
    pyr = [e for e in evs if e["event"] == "PYRAMID_ADD_35PCT"]
    assert len(pyr) == 1
    assert pyr[0]["add_ratio_pct"] == 25.0
    pos = fsm.state["positions"]["SOLUSDT"]
    expected_liq = round(
        estimate_isolated_liquidation_price(entry_price=pos["entry_price"], side="LONG", leverage=3),
        6,
    )
    assert pos["liquidation_price"] == expected_liq
    assert pos["liquidation_price"] > old_liq




