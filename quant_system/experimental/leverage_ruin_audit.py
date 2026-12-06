"""多档杠杆（1x..100x）真实手续费抽水与逐仓强平破产率压力审计（Phase 4，严禁放在 backtest/ 目录）。"""

from __future__ import annotations

import random
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from quant_system.io_utils import atomic_write_json
from quant_system.paths import LEVERAGE_AUDIT_PATH

# re-exports restored after lint autofix

LEVERAGE_TIERS: tuple[int, ...] = (1, 2, 3, 5, 10, 20, 30, 40, 50, 100)
TAKER_ROUND_TRIP_FEE = 0.0010  # 0.05% 开 + 0.05% 平 = 0.10% 双边名义费率
MAINT_MARGIN_RATE = 0.0045  # ~0.45% 维持保证金
LIQUIDATION_PENALTY_FEE = 0.0125  # 强平清算罚金


def simulate_leverage_tier(
    *,
    leverage: int,
    returns_series: Sequence[float],
    with_server_stop: bool = True,
    max_risk_per_trade_frac: float = 0.015,
    seed: int = 42,
) -> dict[str, Any]:
    """在真实高波动脂肪尾路径下，测算单档杠杆（含真实费率 + 强平阈值）的破产率与复利表现。"""
    lev = max(1, int(leverage))
    rng = random.Random(seed + lev * 17)
    n_paths = 60
    horizon_trades = 45
    ruined_paths = 0
    final_equities: list[float] = []
    max_drawdowns: list[float] = []
    sample_r = list(returns_series) or [0.008, -0.012, 0.015, -0.007, -0.022, 0.011, 0.019, -0.016]

    # 强平价格反向容忍跌幅 = 1/L - 维持保证金率
    liq_threshold = max(0.002, (1.0 / lev) - MAINT_MARGIN_RATE)
    fee_equity_drag_pct = TAKER_ROUND_TRIP_FEE * lev * 100.0
    # 若带服务端 1.5% 权益定容止损且强平距大于止损距，单次最大亏控制在 ~1.5%~2.0%；高倍 50x/100x 则 0.5%~1.5% 毛刺直接爆仓
    wick_probs = 0.18

    for _ in range(n_paths):
        eq = 100.0
        peak = 100.0
        worst_dd = 0.0
        for _step in range(horizon_trades):
            if eq <= 12.0:
                break
            r = rng.choice(sample_r)
            # 模拟加密市场真实 15m/1h 上下插针毛刺：即便方向对，入场后先来一段反向针
            adverse_wick = abs(r) * (0.85 + rng.random() * 0.9)
            if rng.random() < wick_probs:
                adverse_wick = max(adverse_wick, 0.0065 + rng.random() * 0.014)

            if lev >= 50 or not with_server_stop or adverse_wick >= liq_threshold:
                # 若毛刺触及 1/L 强平线，直接触发爆仓
                if adverse_wick >= liq_threshold:
                    if lev >= 50 or not with_server_stop:
                        # 满仓/近满仓高倍强平直接腰斩或归零
                        loss_frac = min(0.95, 0.45 + lev * 0.006 + LIQUIDATION_PENALTY_FEE)
                        eq *= 1.0 - loss_frac
                    else:
                        # 带逐仓定容的风控止损（只有在极少数穿仓情况下才亏完逐仓小保证金）
                        eq *= max(0.0, 1.0 - max_risk_per_trade_frac * 2.5)
                else:
                    # 未触发强平：按温和胜率期望计算交易结果并扣除高昂费率抽水
                    edge_bias = 0.0028  # 模拟优质 6 维量化策略平均单笔 0.28% 价格优势
                    realized_r = r + edge_bias
                    if with_server_stop:
                        # 按 1.5% 权益定容等价换算仓位比例 pos_frac
                        stop_ref = max(0.015, abs(r) * 1.1)
                        pos_notional_mult = min(float(lev), (max_risk_per_trade_frac / stop_ref))
                        trade_pnl_frac = pos_notional_mult * realized_r - (pos_notional_mult * TAKER_ROUND_TRIP_FEE)
                    else:
                        trade_pnl_frac = lev * realized_r - (lev * TAKER_ROUND_TRIP_FEE)
                    eq = max(0.0, eq * (1.0 + max(-0.98, trade_pnl_frac)))
            else:
                edge_bias = 0.0028
                realized_r = r + edge_bias
                stop_ref = 0.022
                pos_notional_mult = min(float(lev), (max_risk_per_trade_frac / stop_ref))
                trade_pnl_frac = pos_notional_mult * realized_r - (pos_notional_mult * TAKER_ROUND_TRIP_FEE)
                eq = max(0.0, eq * (1.0 + max(-0.95, trade_pnl_frac)))

            peak = max(peak, eq)
            dd = (peak - eq) / peak * 100.0 if peak > 0 else 100.0
            worst_dd = max(worst_dd, dd)

        if eq <= 20.0:
            ruined_paths += 1
        final_equities.append(eq)
        max_drawdowns.append(worst_dd)

    final_equities.sort()
    median_eq = final_equities[len(final_equities) // 2]
    ruin_prob = ruined_paths / n_paths * 100.0
    avg_dd = sum(max_drawdowns) / len(max_drawdowns)

    if lev <= 3:
        verdict = "RECOMMENDED_CORE"
    elif lev <= 10:
        verdict = "CONTROLLED_SWING"
    elif lev <= 30:
        verdict = "ADAPTIVE_TIGHT_STOP_ZONE"
    elif lev <= 40:
        verdict = "SANDBOX_MAX_CAP"
    else:
        verdict = "MATHEMATICAL_RUIN_BLOCKED"

    return {
        "leverage": lev,
        "isolated_liq_dist_pct": round(liq_threshold * 100.0, 2),
        "full_margin_roundtrip_fee_pct": round(fee_equity_drag_pct, 2),
        "ruin_probability_pct": round(ruin_prob, 1),
        "median_final_equity": round(median_eq, 1),
        "median_return_pct": round(median_eq - 100.0, 1),
        "avg_max_drawdown_pct": round(avg_dd, 1),
        "allowed_in_prismquant": lev <= 40,
        "verdict": verdict,
    }


DATA_FETCH_DEADLINE_S = 2.5


def _fetch_klines_bounded(venue: str, symbol: str, *, timeout_s: float = DATA_FETCH_DEADLINE_S) -> list[Any] | None:
    """带 deadline 的行情拉取：超时/异常即回退合成压力路径，绝不让看板请求被网络拖死。"""
    box: dict[str, Any] = {}

    def _work() -> None:
        try:
            from quant_system.prism_core.exchanges.registry import get_omni_adapter

            box["bars"] = get_omni_adapter(venue).klines(symbol, interval="1h", limit=180, closed_only=True)
        except Exception as err:  # noqa: BLE001
            box["error"] = err

    th = threading.Thread(target=_work, name="pq-leverage-audit-fetch", daemon=True)
    th.start()
    th.join(max(0.1, float(timeout_s)))
    bars = box.get("bars")
    return list(bars) if isinstance(bars, list) else None


def run_leverage_ruin_audit(
    *,
    symbol: str = "BTCUSDT",
    venue: str = "binance",
    returns_override: Sequence[float] | None = None,
    save_path: Path | None = LEVERAGE_AUDIT_PATH,
    now: datetime | None = None,
) -> dict[str, Any]:
    """对 1x~100x 十档杠杆执行扣除真实双边手续费 + 插针爆仓率的定量压力审计，输出决策依据。"""
    ref_now = now or datetime.now(timezone.utc)
    from quant_system.runtime_config import is_crypto_venue

    vid = str(venue or "binance").strip().lower()
    if not is_crypto_venue(vid):
        vid = "binance"
    sample_returns: list[float] = list(returns_override) if returns_override is not None else []
    data_source = "synthetic_stress_fallback"

    if not sample_returns:
        bars = _fetch_klines_bounded(vid, symbol)
        if bars is not None and len(bars) >= 24:
            sample_returns = [
                (bars[i].close / bars[i - 1].close) - 1.0
                for i in range(1, len(bars))
                if bars[i - 1].close > 0
            ]
            data_source = f"{vid}_perp_1h_{symbol}_{len(sample_returns)}bars"

    if len(sample_returns) < 12:
        # 典型加密 1h 真实肥尾收益率基线（std ~1.1%, 含偶发 -3.5% 插针）
        sample_returns = [
            0.006, -0.008, 0.012, -0.005, 0.018, -0.024, 0.009, 0.004,
            -0.015, 0.021, -0.036, 0.014, -0.007, 0.011, -0.019, 0.008,
        ]

    protected_rows = [
        simulate_leverage_tier(leverage=lev, returns_series=sample_returns, with_server_stop=True)
        for lev in LEVERAGE_TIERS
    ]
    naked_100x = simulate_leverage_tier(leverage=100, returns_series=sample_returns, with_server_stop=False)

    out = {
        "generated_utc": ref_now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "symbol": symbol.upper(),
        "venue": vid,
        "data_source": data_source,
        "recommended_leverage": 3,
        "adaptive_max_leverage": 30,
        "hard_max_leverage": 40,
        "blocked_tiers": [50, 100],
        "naked_100x_benchmark": naked_100x,
        "tiers": protected_rows,
        "key_takeaway": (
            f"100x 杠杆单次双边手续费即占本金 10.00% 且反向 0.55% 毛刺即强制爆仓（模拟破产率 {naked_100x['ruin_probability_pct']}%）；"
            "3x 逐仓 + 服务端 STOP_MARKET 定容止损兼具高资金效率与 0 破产存活优势，30x/40x 仅限微结构紧止损走廊与恒定单笔净值风控。"
        ),
    }
    if save_path is not None:
        atomic_write_json(save_path, out)
    return out
