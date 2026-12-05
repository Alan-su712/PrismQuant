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
        step = drift + 0.004 * math.sin(i * 0.35 + (hash(sym) % 7))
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
        "NVDA": _synth_bars("NVDA", 120, 0.0045, 130.0),
        "MSFT": _synth_bars("MSFT", 120, 0.0028, 420.0),
        "AAPL": _synth_bars("AAPL", 120, 0.0019, 225.0),
        "TSLA": _synth_bars("TSLA", 120, -0.0025, 250.0),
        "AMD": _synth_bars("AMD", 120, -0.0018, 150.0),
        "SPY": _synth_bars("SPY", 120, 0.0012, 580.0),
    }
    weights = spec.target_fn(bars, [])
    assert isinstance(weights, dict) and len(weights) >= 1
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
