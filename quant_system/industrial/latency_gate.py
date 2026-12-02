"""L2 工业基石 A：全站统一「延迟敏感度与执行衰减压测闸门」（Infra > Data > Model）。

核心思想：
1. 任何策略在进入纸面或实盘前，必须接受多档网络/执行延迟（0ms / 50ms / 200ms / 500ms / 2000ms）压测；
2. 严格因果（Zero Look-Ahead）：局部波动率仅使用 t 及之前历史 bar 计算，跨 bar 延迟采用因果右移；
3. 若策略在 0ms 看似有正夏普、但在本地真实延迟（默认 500ms）下夏普归零或翻负，直接判定 LATENCY_KILLED 一票否决。
"""

from __future__ import annotations

import math
from typing import Any, Sequence

DEFAULT_LATENCY_LADDER_MS: tuple[int, ...] = (0, 50, 200, 500, 2000)


def infer_bar_seconds_for_domain(domain: str) -> float:
    """按资产域推断默认 bar 物理时长（秒）。"""
    d = str(domain or "").strip().lower()
    if d in {"prediction", "polymarket", "pred"}:
        return 300.0  # 5m 周期
    if d in {"crypto", "futures", "perp"}:
        return 3600.0  # 1h 周期
    return 86400.0  # tradfi 日线


def _causal_bar_volatility(closes: list[float], window: int = 20) -> list[float]:
    """严格因果局部单 bar 收益率波动率估计（仅使用 <= t 数据）。"""
    n = len(closes)
    if n == 0:
        return []
    rets = [0.0] * n
    for i in range(1, n):
        p0 = closes[i - 1]
        p1 = closes[i]
        rets[i] = ((p1 / p0) - 1.0) if (p0 > 0.0 and p1 > 0.0) else 0.0

    vols = [0.005] * n
    for i in range(1, n):
        lo = max(1, i - window + 1)
        seg = rets[lo : i + 1]
        m = len(seg)
        if m < 2:
            vols[i] = max(1e-4, abs(seg[0]))
            continue
        mu = sum(seg) / m
        var = sum((x - mu) ** 2 for x in seg) / max(1, m - 1)
        vols[i] = max(1e-4, math.sqrt(max(0.0, var)))
    return vols


def _eval_latency_point(
    closes: list[float],
    vols: list[float],
    raw_signals: list[float],
    *,
    latency_ms: int,
    bar_seconds: float,
    fee_bps_roundtrip: float,
    base_slippage_bps: float,
    funding_bps_per_bar: float,
    periods_per_year: float,
    adverse_selection_coeff: float,
    start_idx: int,
) -> dict[str, Any]:
    n = len(closes)
    bar_ms = max(1000.0, float(bar_seconds) * 1000.0)
    lat = max(0, int(latency_ms))
    lag_bars = int(lat // bar_ms)
    frac_bar = (lat - lag_bars * bar_ms) / bar_ms  # [0.0, 1.0)
    sqrt_frac = math.sqrt(max(0.0, frac_bar))

    # 因果右移 lag_bars：当延迟 >= 1 根 bar 时，只能按更早的信号成交
    eff_sig = [0.0] * n
    for i in range(n):
        src = i - lag_bars
        eff_sig[i] = float(raw_signals[src]) if src >= 0 else 0.0

    half_fee = max(0.0, float(fee_bps_roundtrip)) * 0.5 / 10000.0
    base_slip = max(0.0, float(base_slippage_bps)) / 10000.0
    funding_rate = max(0.0, float(funding_bps_per_bar)) / 10000.0
    adv_k = max(0.0, float(adverse_selection_coeff))

    eq = 1.0
    peak = 1.0
    max_dd = 0.0
    bar_rets: list[float] = []
    turnover_events = 0
    total_turnover = 0.0
    lat_slip_bps_sum = 0.0

    prev_pos = 0.0
    s0 = max(0, min(n - 2, int(start_idx)))
    for i in range(s0, n - 1):
        p0 = closes[i]
        p1 = closes[i + 1]
        if p0 <= 0.0 or p1 <= 0.0:
            continue
        pos = max(-1.0, min(1.0, eff_sig[i]))
        delta = abs(pos - prev_pos)
        cost = 0.0
        if delta > 1e-9:
            turnover_events += 1
            total_turnover += delta
            lat_slip = (delta * adv_k * vols[i] * sqrt_frac) if lat > 0 else 0.0
            lat_slip_bps_sum += (lat_slip / delta) * 10000.0
            cost = delta * (half_fee + base_slip) + lat_slip
        if abs(pos) > 1e-9 and funding_rate > 0.0:
            cost += abs(pos) * funding_rate

        gross = pos * ((p1 / p0) - 1.0)
        net = gross - cost
        bar_rets.append(net)
        eq *= max(1e-6, 1.0 + net)
        if eq > peak:
            peak = eq
        dd = (eq / peak) - 1.0
        if dd < max_dd:
            max_dd = dd
        prev_pos = pos

    m = len(bar_rets)
    if m < 2:
        sharpe = 0.0
    else:
        mu = sum(bar_rets) / m
        var = sum((r - mu) ** 2 for r in bar_rets) / max(1, m - 1)
        sd = math.sqrt(max(0.0, var))
        sharpe = (mu / sd) * math.sqrt(max(1.0, float(periods_per_year))) if sd > 1e-12 else 0.0

    avg_lat_slip_bps = (lat_slip_bps_sum / turnover_events) if turnover_events > 0 else 0.0
    return {
        "latency_ms": lat,
        "lag_bars": lag_bars,
        "sharpe": round(sharpe, 3),
        "total_return_pct": round((eq - 1.0) * 100.0, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "turnover_events": turnover_events,
        "total_turnover": round(total_turnover, 2),
        "avg_latency_slippage_bps": round(avg_lat_slip_bps, 2),
    }


def run_latency_sensitivity_gate(
    bars: Sequence[dict[str, float]],
    signals: Sequence[int | float],
    *,
    bar_seconds: float = 86400.0,
    latencies_ms: Sequence[int] = DEFAULT_LATENCY_LADDER_MS,
    fee_bps_roundtrip: float = 10.0,
    base_slippage_bps: float = 2.0,
    funding_bps_per_bar: float = 0.0,
    periods_per_year: float = 252.0,
    local_infra_latency_ms: int = 500,
    adverse_selection_coeff: float = 0.65,
    eval_start_idx: int = 0,
) -> dict[str, Any]:
    """运行多档延迟衰减压测并返回可解释的生存判定。"""
    n = min(len(bars), len(signals))
    if n < 10:
        return {
            "ok": False,
            "passed": False,
            "verdict": "INSUFFICIENT_DATA",
            "bar_seconds": float(bar_seconds),
            "local_infra_latency_ms": int(local_infra_latency_ms),
            "baseline_sharpe": 0.0,
            "local_sharpe": 0.0,
            "sharpe_retention_at_local_pct": 0.0,
            "alpha_half_life_ms": None,
            "profile": [],
            "reason_zh": "样本 bar 数量不足（<10），无法执行延迟敏感度压测。",
        }

    closes = [float(bars[i].get("close") or 0.0) for i in range(n)]
    raw_sigs = [float(signals[i]) for i in range(n)]
    vols = _causal_bar_volatility(closes, window=20)

    ladder = sorted({0, int(local_infra_latency_ms), *(max(0, int(x)) for x in latencies_ms)})
    profile: list[dict[str, Any]] = []
    for lat in ladder:
        pt = _eval_latency_point(
            closes,
            vols,
            raw_sigs,
            latency_ms=lat,
            bar_seconds=bar_seconds,
            fee_bps_roundtrip=fee_bps_roundtrip,
            base_slippage_bps=base_slippage_bps,
            funding_bps_per_bar=funding_bps_per_bar,
            periods_per_year=periods_per_year,
            adverse_selection_coeff=adverse_selection_coeff,
            start_idx=eval_start_idx,
        )
        profile.append(pt)

    base_pt = profile[0]
    base_sr = float(base_pt["sharpe"])
    local_pt = next((p for p in profile if p["latency_ms"] == int(local_infra_latency_ms)), profile[-1])
    local_sr = float(local_pt["sharpe"])

    for p in profile:
        if base_sr > 1e-6:
            p["sharpe_retention_pct"] = round(max(0.0, min(150.0, (float(p["sharpe"]) / base_sr) * 100.0)), 1)
        else:
            p["sharpe_retention_pct"] = 0.0

    retention_local = float(local_pt["sharpe_retention_pct"])

    # 估算夏普半衰期（插值找到首次跌破 50% 保留率的延迟）
    half_life_ms: int | str | None = None
    if base_sr > 1e-6:
        prev = profile[0]
        for cur in profile[1:]:
            if float(cur["sharpe_retention_pct"]) <= 50.0:
                r0 = float(prev["sharpe_retention_pct"])
                r1 = float(cur["sharpe_retention_pct"])
                l0 = int(prev["latency_ms"])
                l1 = int(cur["latency_ms"])
                if r0 > r1:
                    frac = (r0 - 50.0) / (r0 - r1)
                    half_life_ms = int(round(l0 + frac * (l1 - l0)))
                else:
                    half_life_ms = l1
                break
            prev = cur
        if half_life_ms is None:
            half_life_ms = f">{ladder[-1]}"

    if base_sr <= 0.0:
        verdict = "NO_BASELINE_EDGE"
        passed = False
        reason_zh = f"0ms 理想零延迟下夏普仅 {base_sr:.2f}（<=0），策略本身缺乏正向统计优势。"
    elif local_sr <= 0.0:
        verdict = "LATENCY_KILLED"
        passed = False
        reason_zh = (
            f"一票否决：0ms 理想夏普 {base_sr:.2f}，但在本地 {local_infra_latency_ms}ms 延迟下衰减至 {local_sr:.2f}，"
            f"该策略强依赖托管级低延迟 Infra，本地运行必亏滑点。"
        )
    elif retention_local >= 80.0:
        verdict = "LATENCY_IMMUNE"
        passed = True
        reason_zh = (
            f"延迟免疫型策略：本地 {local_infra_latency_ms}ms 下保留 {retention_local:.1f}% 夏普"
            f"（{base_sr:.2f} -> {local_sr:.2f}），适合本地终端稳健执行。"
        )
    elif retention_local >= 50.0:
        verdict = "LATENCY_TOLERABLE"
        passed = True
        reason_zh = (
            f"延迟可容忍：本地 {local_infra_latency_ms}ms 下保留 {retention_local:.1f}% 夏普"
            f"（{base_sr:.2f} -> {local_sr:.2f}），需控单边换手与滑点。"
        )
    else:
        verdict = "LATENCY_DEGRADED"
        passed = False
        reason_zh = (
            f"严重衰减警示：本地 {local_infra_latency_ms}ms 下夏普保留率仅 {retention_local:.1f}%"
            f"（{base_sr:.2f} -> {local_sr:.2f}），半衰期约 {half_life_ms}ms，建议降频或放弃。"
        )

    return {
        "ok": True,
        "passed": passed,
        "verdict": verdict,
        "bar_seconds": float(bar_seconds),
        "local_infra_latency_ms": int(local_infra_latency_ms),
        "baseline_sharpe": base_sr,
        "local_sharpe": local_sr,
        "sharpe_retention_at_local_pct": retention_local,
        "alpha_half_life_ms": half_life_ms,
        "profile": profile,
        "reason_zh": reason_zh,
    }
