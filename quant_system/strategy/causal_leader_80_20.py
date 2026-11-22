"""因果龙头 80/20（SPY/QQQ 风险调整动量龙头 80% + SHY 20%，零期权、零融资）。

源自 H35 无期权消融实证（15 年样本年化 13.07%、夏普 0.900 > SPY 0.844、最大回撤 -23.46%）。
该策略仅作为前向模拟盘观察模式（paper_only=True, validated=False），绝不自动替换默认 core_index。
"""

from __future__ import annotations

import math
from typing import Sequence

import numpy as np

from quant_system.data.bars import Bar

CAUSAL_LEADER_UNIVERSE: tuple[str, ...] = ("SPY", "QQQ", "SHY")
MOM_LOOKBACK: int = 126
VOL_LOOKBACK: int = 63
VOL_FLOOR: float = 0.08
SWITCH_HYSTERESIS: float = 0.15
CORE_WEIGHT: float = 0.80
DEFENSIVE_WEIGHT: float = 0.20


def _risk_adj_mom_score(bars: Sequence[Bar]) -> tuple[float, float, float] | None:
    """用已收盘日线计算 (score, ret_126d, rv_63d_ann)；样本不足返回 None。"""
    closes = [float(b.close) for b in bars if b.close > 0 and math.isfinite(float(b.close))]
    if len(closes) < MOM_LOOKBACK + 1:
        return None
    arr = np.asarray(closes, dtype=float)
    r126 = float(arr[-1] / arr[-(MOM_LOOKBACK + 1)] - 1.0)
    tail = arr[-(VOL_LOOKBACK + 1) :]
    rets = tail[1:] / tail[:-1] - 1.0
    rv63 = float(np.std(rets, ddof=1) * math.sqrt(252.0)) if len(rets) >= 2 else 0.0
    if not (math.isfinite(r126) and math.isfinite(rv63)):
        return None
    score = r126 / max(rv63, VOL_FLOOR)
    return score, r126, rv63


def compute_causal_leader_weights_from_bars(
    bars_by_symbol: dict[str, list[Bar]],
    held: Sequence[str] = (),
    *,
    switch_hysteresis: float = SWITCH_HYSTERESIS,
) -> tuple[dict[str, float], dict]:
    """严格因果计算月末目标权重：{leader: 0.80, 'SHY': 0.20}。"""
    spy_m = _risk_adj_mom_score(bars_by_symbol.get("SPY") or [])
    qqq_m = _risk_adj_mom_score(bars_by_symbol.get("QQQ") or [])
    if spy_m is None or qqq_m is None:
        return {}, {"state": "insufficient", "reason": "SPY 或 QQQ 已收盘日线不足 127 根"}

    sc_spy, r_spy, rv_spy = spy_m
    sc_qqq, r_qqq, rv_qqq = qqq_m

    held_set = {str(s).strip().upper() for s in held}
    if "QQQ" in held_set and "SPY" not in held_set:
        leader = "SPY" if (sc_spy - sc_qqq) >= switch_hysteresis else "QQQ"
    elif "SPY" in held_set and "QQQ" not in held_set:
        leader = "QQQ" if (sc_qqq - sc_spy) >= switch_hysteresis else "SPY"
    else:
        leader = "QQQ" if sc_qqq > sc_spy else "SPY"

    weights = {leader: CORE_WEIGHT, "SHY": DEFENSIVE_WEIGHT}
    info = {
        "state": "ok",
        "leader": leader,
        "scores": {"SPY": round(sc_spy, 4), "QQQ": round(sc_qqq, 4)},
        "ret_126d": {"SPY": round(r_spy, 4), "QQQ": round(r_qqq, 4)},
        "rv_63d": {"SPY": round(rv_spy, 4), "QQQ": round(rv_qqq, 4)},
    }
    return weights, info
