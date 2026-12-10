"""实验室 4 大纯数学风控护城河接入 Pure-Math CTA 主引擎集成回归测试。

覆盖：
1. Valve 1: RMT 随机矩阵 × SPD Fisher-Rao 测地距离体制漂移阀（相关性崩塌自动减仓并转入 SHY）；
2. Valve 2: 十维数学流形危机预警阀（Hawkes η / Wasserstein / TDA H1 / Koopman 联合触发 + 过期快照安全回退 1.0x）；
3. Valve 3: OPRA 真实负 Gamma 宏观防御 + SEC 8-K 重大公告个股 0.70x 折扣；
4. Valve 4: PrismChronos 贝叶斯强平级联势能场超临界雪崩反挡车拦截（逆势拦、顺势放）。
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

from quant_system.strategy.lab_risk_overlay import (
    apply_tradfi_lab_risk_overlay,
    evaluate_chronos_cascade_guard,
    evaluate_manifold_crisis_valve,
    evaluate_rmt_regime_valve,
    evaluate_tradfi_gex_and_8k_valve,
)


def _make_panel_with_regime_break() -> dict[str, list[dict[str, float | int]]]:
    """构造前 50 根低相关平稳、后 20 根高度同步暴跌暴涨的收益率面板，触发 SPD Fisher-Rao 体制漂移。"""
    panel: dict[str, list[dict[str, float | int]]] = {}
    syms = ["AAPL", "MSFT", "NVDA", "SPY"]
    for idx, sym in enumerate(syms):
        px = 100.0
        rows = []
        for t in range(72):
            if t < 50:
                ret = 0.004 * math.sin((t + 1) * (0.4 + idx * 0.35)) + (0.001 if idx % 2 == 0 else -0.0005)
            else:
                # 同步极端剧烈波动 -> 协方差与吸收率骤变
                common = -0.045 if (t % 2 == 0) else 0.038
                ret = common * (1.0 + 0.05 * idx)
            px = max(10.0, px * math.exp(ret))
            rows.append({"t": (t + 1) * 86400, "o": px, "h": px * 1.01, "l": px * 0.99, "c": px, "v": 1_000_000.0})
        panel[sym] = rows
    return panel


def test_rmt_and_manifold_valves_de_risk_and_shift_to_shy(tmp_path: Path, monkeypatch) -> None:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    panel = _make_panel_with_regime_break()

    rmt = evaluate_rmt_regime_valve(panel)
    assert rmt["active"] is True
    assert rmt["regime"] in {"REGIME_SHIFT", "CORRELATION_BREAKDOWN"}
    assert rmt["de_risk_multiplier"] < 1.0

    # 1) 新鲜十维流形危机遥测触发降仓
    gpath = tmp_path / "evolved_genome.json"
    gpath.write_text(
        json.dumps(
            {
                "last_processed_date": "2026-12-06",
                "telemetry": {
                    "as_of_date": "2026-12-06",
                    "hawkes_eta": 0.93,
                    "wasserstein_fragility": 0.82,
                    "tda_instability_ratio": 2.05,
                    "koopman_radius": 1.05,
                },
            }
        ),
        encoding="utf-8",
    )
    mf = evaluate_manifold_crisis_valve(genome_path=gpath, now=now)
    assert mf["active"] is True
    assert mf["de_risk_multiplier"] < 0.75
    assert len(mf["alerts"]) >= 3

    # 2) 过期快照 (>10天) 必须安全回退 1.0x
    stale_mf = evaluate_manifold_crisis_valve(genome_path=gpath, max_age_days=10, now=datetime(2027, 1, 15, tzinfo=timezone.utc))
    assert stale_mf["active"] is False
    assert stale_mf["de_risk_multiplier"] == 1.0

    # 3) 叠加 OPRA 负 Gamma + SEC 8-K 个股折扣 -> 自动缩仓并将释放仓位转入 SHY
    def _fake_alt_overlay(symbols, **kwargs):
        return {
            "ok": True,
            "real_opra_count": 2,
            "anchor_gamma_regime": "NEGATIVE_GAMMA",
            "items": [
                {"symbol": "SPY", "gamma_regime": "NEGATIVE_GAMMA", "left_tail_prob": 0.12, "has_material_8k": False},
                {"symbol": "NVDA", "gamma_regime": "NEGATIVE_GAMMA", "left_tail_prob": 0.10, "has_material_8k": True},
                {"symbol": "AAPL", "gamma_regime": "POSITIVE_GAMMA", "left_tail_prob": 0.02, "has_material_8k": False},
            ],
        }

    monkeypatch.setattr("quant_system.research_os.tradfi_alt_factors.compute_tradfi_alt_overlay", _fake_alt_overlay)
    gex_diag = evaluate_tradfi_gex_and_8k_valve(["NVDA", "AAPL"])
    assert gex_diag["active"] is True
    assert gex_diag["macro_de_risk_multiplier"] == 0.82
    assert gex_diag["symbol_penalties"] == {"NVDA": 0.70}

    out_w, diag = apply_tradfi_lab_risk_overlay(
        {"NVDA": 0.45, "AAPL": 0.45},
        panel,
        genome_path=gpath,
        now=now,
    )
    assert diag["combined_multiplier"] < 0.75
    assert out_w["NVDA"] < out_w["AAPL"]  # NVDA 命中 8-K 额外打 0.70x 折扣
    assert out_w.get("SHY", 0.0) >= 0.25  # 释放的防御敞口自动转入 SHY


def test_chronos_cascade_anti_knife_guard_blocks_counter_trend_only() -> None:
    bars = [
        {"t": (i + 1) * 3600, "o": 50000.0, "h": 50100.0, "l": 49900.0, "c": 50000.0, "v": 200.0}
        for i in range(19)
    ] + [
        {"t": 20 * 3600, "o": 50000.0, "h": 50050.0, "l": 47400.0, "c": 47500.0, "v": 2400.0}
    ]

    long_chk = evaluate_chronos_cascade_guard("BTCUSDT", bars, "LONG", funding_8h_pct=0.03, open_interest_usd=2e8)
    short_chk = evaluate_chronos_cascade_guard("BTCUSDT", bars, "SHORT", funding_8h_pct=0.03, open_interest_usd=2e8)
    assert long_chk["allow_open"] is False
    assert "SUPERCRITICAL_DOWN" in long_chk["reason"]
    assert short_chk["allow_open"] is True
