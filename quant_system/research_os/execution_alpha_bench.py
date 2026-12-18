"""Phase VII B 路线 · Execution Alpha 队列排位回放与 Perold (1988) 四维 IS 降本基准引擎。

严格遵循架构分层与研究纪律（research_os L2）：
1. 函数内 lazy import `QueueAwarePerpSimulator`（来自 `quant_system.prism_core.alpha_x.queue_sim`）
   与 `adaptive_execution_policy`（同层 L2），确保 0 模块级跨包依赖与 0 架构倒流；
2. 严守零未来函数（Zero Lookahead）：
   - 跳过前 20 根预热期，均匀抽取最多 `n_episodes` 个不重叠窗口 `[t0, t0 + horizon_bars - 1]`，
     交替分配 BUY / SELL 以对称消除单边牛熊漂移偏差；
   - 窗口内每一步 `k` 的盘口（bid/ask/spread_bps/depth/queue_ahead）与微结构代理（sigma_bps/med_qv/OFI/VPIN）
     仅使用 `<= t0 + k - 1` 历史与当下可见开盘价 `open[t0 + k]`（加可选 `l2_context`），绝不偷看任何未来 K 线；
   - 撮合流量严格使用 `bar[t0 + k]` 的真实主动买额 `tbqv` 与主动卖额 `qv - tbqv`（缺失时按 `(c-l)/(h-l)` 近似拆流），
     通过 `QueueAwarePerpSimulator.on_bar_fill_check()` 推进队列排位与逆向毒流撮合；
3. Perold (1988) 四维 Implementation Shortfall 精确恒等加和：
   `total_is_bps == explicit_fee_bps + spread_and_impact_bps + adverse_selection_bps + opportunity_cost_bps`
   （舍入误差 `< 1e-4` bps），未成交尾单强制按窗口收盘价相对到达价的不利漂移计入真实机会成本；
4. 全程离线、只读研究沙盒：强制 `paper_only=True`, `shadow_only=True`, `live_unlock_allowed=False`。
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from quant_system.io_utils import atomic_write_json
from quant_system.paths import RUNTIME

EXECUTION_ALGO_NAMES: tuple[str, ...] = (
    "NAIVE_TAKER",
    "STATIC_POST_ONLY",
    "UNIFORM_TWAP",
    "ADAPTIVE_AS_OFI_MAKER",
)

DEFAULT_CRYPTO_BENCH_SYMBOLS: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")
DEFAULT_TRADFI_BENCH_SYMBOLS: tuple[str, ...] = ("SPY", "QQQ", "NVDA", "AAPL")
DEFAULT_EXECUTION_ALPHA_REPORT_PATH: Path = RUNTIME / "research_os" / "execution_alpha_report.json"

WARMUP_BARS: int = 20
_LOOKBACK_VOL_BARS: int = 20
_LOOKBACK_VPIN_BARS: int = 10
_IMPACT_COEFF_BPS: float = 8.0

_DEFAULT_FEES_BPS: dict[str, tuple[float, float]] = {
    "crypto": (2.0, 5.0),
    "tradfi": (0.2, 0.5),
}
_DEFAULT_TURNOVER_ONE_WAY: dict[str, float] = {
    "crypto": 60.0,
    "tradfi": 12.0,
}
_DEFAULT_ADVERSE_BASE_BPS: dict[str, float] = {
    "crypto": 1.5,
    "tradfi": 0.5,
}

__all__ = [
    "EXECUTION_ALGO_NAMES",
    "DEFAULT_CRYPTO_BENCH_SYMBOLS",
    "DEFAULT_TRADFI_BENCH_SYMBOLS",
    "DEFAULT_EXECUTION_ALPHA_REPORT_PATH",
    "WARMUP_BARS",
    "run_execution_alpha_ab_benchmark",
    "run_warehouse_execution_alpha_report",
]


def _safe_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return float(default)
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return float(default)
    return out if math.isfinite(out) else float(default)


def _safe_int(value: Any, default: int, *, lo: int, hi: int) -> int:
    if isinstance(value, bool) or value is None:
        out = default
    else:
        try:
            f = float(value)
            out = int(f) if math.isfinite(f) else default
        except (TypeError, ValueError, OverflowError):
            out = default
    return max(lo, min(hi, out))


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(value)))


def _normalize_market(market: str) -> str:
    norm = str(market or "crypto").strip().lower()
    if norm in {"tradfi", "us_equity", "us", "stock", "stocks", "equity", "tradfi_50"}:
        return "tradfi"
    return "crypto"


def _resolve_fees_and_turnover(
    market: str,
    maker_fee_bps: float | None,
    taker_fee_bps: float | None,
    annual_turnover_one_way: float | None,
) -> tuple[float, float, float]:
    mkt = _normalize_market(market)
    def_maker, def_taker = _DEFAULT_FEES_BPS[mkt]
    def_turnover = _DEFAULT_TURNOVER_ONE_WAY[mkt]
    eff_maker = def_maker if maker_fee_bps is None else max(0.0, _safe_float(maker_fee_bps, def_maker))
    eff_taker = def_taker if taker_fee_bps is None else max(0.0, _safe_float(taker_fee_bps, def_taker))
    eff_turnover = (
        def_turnover
        if annual_turnover_one_way is None
        else max(0.0, _safe_float(annual_turnover_one_way, def_turnover))
    )
    return eff_maker, eff_taker, eff_turnover


def _parse_bars(bars: Sequence[Mapping[str, Any]]) -> list[dict[str, float]]:
    """清洗输入 K 线序列为标准因果内部结构（仅逐 bar 独立解析，零跨 bar 前视）。"""
    cleaned: list[dict[str, float]] = []
    last_close = 100.0
    for idx, raw in enumerate(bars):
        if not isinstance(raw, Mapping):
            continue
        ts_raw = raw.get("t", raw.get("ts", raw.get("timestamp", idx)))
        ts_val = _safe_float(ts_raw, float(idx))

        c_raw = _safe_float(raw.get("c", raw.get("close")), 0.0)
        c_val = c_raw if c_raw > 0.0 else last_close
        o_raw = _safe_float(raw.get("o", raw.get("open")), c_val)
        o_val = o_raw if o_raw > 0.0 else c_val
        h_raw = _safe_float(raw.get("h", raw.get("high")), max(o_val, c_val))
        l_raw = _safe_float(raw.get("l", raw.get("low")), min(o_val, c_val))
        h_val = max(h_raw if h_raw > 0.0 else max(o_val, c_val), o_val, c_val)
        l_val = min(l_raw if l_raw > 0.0 else min(o_val, c_val), o_val, c_val)
        l_val = max(l_val, 1e-12)
        h_val = max(h_val, l_val)

        v_val = max(0.0, _safe_float(raw.get("v", raw.get("volume")), 0.0))
        qv_raw = _safe_float(raw.get("qv", raw.get("quote_volume")), 0.0)
        qv_val = qv_raw if qv_raw > 0.0 else (v_val * c_val if v_val > 0.0 else 0.0)

        has_tbqv = "tbqv" in raw or "taker_buy_quote_vol" in raw
        tbqv_raw = _safe_float(raw.get("tbqv", raw.get("taker_buy_quote_vol")), -1.0)
        tbv_raw = _safe_float(raw.get("tbv", raw.get("taker_buy_base_vol")), -1.0)

        if qv_val > 0.0:
            if has_tbqv and tbqv_raw > 0.0:
                buy_qv = _clamp(tbqv_raw, 0.0, qv_val)
            elif tbv_raw > 0.0:
                buy_qv = _clamp(tbv_raw * c_val, 0.0, qv_val)
            else:
                span = h_val - l_val
                buy_ratio = (c_val - l_val) / span if span > 1e-12 else 0.5
                buy_qv = qv_val * _clamp(buy_ratio, 0.0, 1.0)
            sell_qv = max(0.0, qv_val - buy_qv)
        else:
            buy_qv = 0.0
            sell_qv = 0.0

        cleaned.append(
            {
                "t": ts_val,
                "o": o_val,
                "h": h_val,
                "l": l_val,
                "c": c_val,
                "v": v_val,
                "qv": qv_val,
                "buy_qv": buy_qv,
                "sell_qv": sell_qv,
            }
        )
        last_close = c_val
    return cleaned


def _median_positive(values: Sequence[float], fallback: float) -> float:
    pos = sorted(v for v in values if v > 0.0 and math.isfinite(v))
    if not pos:
        return float(fallback)
    n = len(pos)
    mid = n // 2
    if n % 2 == 1:
        return float(pos[mid])
    return float(0.5 * (pos[mid - 1] + pos[mid]))


def _extract_l2_overrides(l2_context: Mapping[str, Any] | None) -> dict[str, float | None]:
    """仅提取结构性对称 L2 标定参数（点差与对称平均深度），严禁泄露当下单边盘口不对称性或瞬时 OFI。"""
    if not isinstance(l2_context, Mapping) or not l2_context:
        return {
            "spread_bps": None,
            "sym_depth_usd": None,
        }
    spread = _safe_float(l2_context.get("spread_bps"), -1.0)
    sym_raw = _safe_float(l2_context.get("sym_depth_usd"), -1.0)
    bid_d = _safe_float(l2_context.get("bid_depth_usd"), -1.0)
    ask_d = _safe_float(l2_context.get("ask_depth_usd"), -1.0)
    if sym_raw > 0.0:
        sym_depth: float | None = sym_raw
    elif bid_d > 0.0 and ask_d > 0.0:
        # 强制对称化 L2 深度，斩断当下最新单边买卖失衡泄露进历史回放 depth_ofi 的前视通道
        sym_depth = 0.5 * (bid_d + ask_d)
    elif bid_d > 0.0:
        sym_depth = bid_d
    elif ask_d > 0.0:
        sym_depth = ask_d
    else:
        sym_depth = None
    return {
        "spread_bps": spread if spread > 0.0 else None,
        "sym_depth_usd": sym_depth,
    }


def _estimate_causal_book_state(
    bars: Sequence[dict[str, float]],
    idx: int,
    *,
    market: str,
    order_notional_usd: float,
    l2_overrides: Mapping[str, float | None],
) -> dict[str, float]:
    """严格因果盘口与微结构估计：仅使用历史 `bars[..idx-1]` 与当下可见开盘价 `bars[idx]['o']`。"""
    cur_bar = bars[idx]
    mid = cur_bar["o"] if cur_bar["o"] > 0.0 else bars[idx - 1]["c"]
    hist_start = max(0, idx - _LOOKBACK_VOL_BARS)
    hist = bars[hist_start:idx]

    # 1) 因果滚动对数收益率波动率（辅以历史高低波幅兜底）
    log_rets: list[float] = []
    parkinson_vars: list[float] = []
    for j in range(len(hist)):
        b = hist[j]
        if j > 0 and hist[j - 1]["c"] > 0.0 and b["c"] > 0.0:
            log_rets.append(math.log(b["c"] / hist[j - 1]["c"]))
        if b["h"] > b["l"] > 0.0:
            hl = math.log(b["h"] / b["l"])
            parkinson_vars.append((hl * hl) / (4.0 * math.log(2.0)))

    if len(log_rets) >= 2:
        mean_r = sum(log_rets) / len(log_rets)
        var_r = sum((r - mean_r) ** 2 for r in log_rets) / len(log_rets)
        sigma_cc = math.sqrt(max(0.0, var_r))
    else:
        sigma_cc = 0.0
    sigma_pk = math.sqrt(sum(parkinson_vars) / len(parkinson_vars)) if parkinson_vars else 0.0
    sigma_bar = _clamp(max(sigma_cc, 0.7 * sigma_pk), 2e-4, 0.08)
    sigma_bps = sigma_bar * 10_000.0

    # 2) 因果滚动中位成交额
    fallback_qv = max(50_000.0, order_notional_usd * 25.0)
    med_qv = _median_positive([b["qv"] for b in hist], fallback=fallback_qv)

    # 3) 因果滚动 OFI 与 VPIN 代理（仅使用历史 idx-1 及更早 K 线！）
    imbs: list[float] = []
    for b in hist:
        if b["qv"] > 1e-9:
            imbs.append(_clamp((b["buy_qv"] - b["sell_qv"]) / b["qv"], -1.0, 1.0))
        else:
            imbs.append(0.0)

    if imbs:
        recent = imbs[-3:]
        weights = [0.20, 0.30, 0.50][-len(recent) :]
        w_sum = sum(weights)
        ofi_raw = sum(w * v for w, v in zip(weights, recent)) / max(w_sum, 1e-9)
        imb_rms = math.sqrt(sum(v * v for v in imbs) / len(imbs))
        # 严格因果标准化到微结构订单流特征尺度，使 15m/1h 聚合 bar 的单边失衡映射到 [-1, 1]
        ofi_scale = max(0.22, imb_rms * 1.45)
        ofi_hist = _clamp(ofi_raw / ofi_scale, -1.0, 1.0)
    else:
        ofi_hist = 0.0
        imb_rms = 0.25

    # 严格纯因果历史 OFI：绝不把当下静态 L2 快照的瞬时 OFI 注入历史回放窗口
    ofi = _clamp(ofi_hist, -1.0, 1.0)

    vpin_slice = hist[-_LOOKBACK_VPIN_BARS:]
    tot_qv = sum(b["qv"] for b in vpin_slice)
    if tot_qv > 1e-9:
        vpin_vol_weighted = sum(abs(b["buy_qv"] - b["sell_qv"]) for b in vpin_slice) / tot_qv
    else:
        vpin_vol_weighted = 0.0
    short_imbs = imbs[-2:] if imbs else [0.0]
    short_vpin = sum(abs(x) for x in short_imbs) / len(short_imbs)
    vpin_raw = 0.60 * vpin_vol_weighted + 0.40 * short_vpin
    # 仅在近期单边流显著突破历史常规水平时触发毒流高 VPIN，避免常规阳/阴线误报
    vpin_burst = vpin_raw / max(0.45, imb_rms * 1.65) if vpin_raw > 0.0 else 0.0
    vpin = _clamp(max(vpin_raw, 0.65 * vpin_burst), 0.0, 1.0)

    # 4) 因果点差与 BBO 估计
    if market == "tradfi":
        base_spread_bps = _clamp(1.0 + 0.08 * sigma_bps, 1.0, 18.0)
    else:
        base_spread_bps = _clamp(1.6 + 0.10 * sigma_bps, 1.6, 28.0)
    l2_spread = l2_overrides.get("spread_bps")
    if l2_spread is not None:
        spread_bps = _clamp(0.60 * l2_spread + 0.40 * base_spread_bps, 0.8, 40.0)
    else:
        spread_bps = base_spread_bps

    half_spread_rate = spread_bps * 0.5 * 1e-4
    bid = mid * (1.0 - half_spread_rate)
    ask = mid * (1.0 + half_spread_rate)
    tick_size = max(1e-8, min(mid * 1e-4, (ask - bid) / 4.0))

    # 5) 一档盘口深度估计与前方队列深度（静态 L2 深度强制对称化，杜绝未来盘口不对称泄漏）
    est_top_depth = max(3_000.0, 0.08 * med_qv)
    l2_sym_depth = l2_overrides.get("sym_depth_usd")
    if l2_sym_depth is not None and l2_sym_depth > 0.0:
        sym_top_depth = max(1_500.0, min(l2_sym_depth * 0.25, est_top_depth * 3.0))
        bid_depth = sym_top_depth
        ask_depth = sym_top_depth
    else:
        bid_depth = max(1_500.0, est_top_depth * (1.0 + 0.30 * ofi))
        ask_depth = max(1_500.0, est_top_depth * (1.0 - 0.30 * ofi))

    return {
        "mid": mid,
        "bid": bid,
        "ask": ask,
        "spread_bps": spread_bps,
        "half_spread_rate": half_spread_rate,
        "tick_size": tick_size,
        "bid_depth_usd": bid_depth,
        "ask_depth_usd": ask_depth,
        "sigma_bar": sigma_bar,
        "sigma_bps": sigma_bps,
        "med_qv": med_qv,
        "ofi": ofi,
        "vpin": vpin,
    }


def _bar_flows(bar: Mapping[str, float], fallback_qv: float) -> tuple[float, float]:
    """提取 bar 的真实/近似主动买额与主动卖额（零前视，仅读当前撮合 bar）。"""
    qv = bar["qv"]
    if qv > 1e-9:
        return max(0.0, bar["buy_qv"]), max(0.0, bar["sell_qv"])
    eff_qv = max(1_000.0, fallback_qv)
    span = bar["h"] - bar["l"]
    buy_ratio = _clamp((bar["c"] - bar["l"]) / span, 0.0, 1.0) if span > 1e-12 else 0.5
    buy_qv = eff_qv * buy_ratio
    return buy_qv, max(0.0, eff_qv - buy_qv)


def _reachable_order_flows(
    *,
    bar: Mapping[str, float],
    limit_price: float,
    side: str,
    buy_qv: float,
    sell_qv: float,
    spread_bps: float,
) -> tuple[float, float]:
    """仅返回单 bar 真实落在挂单价位区间的可达主动流量（绝不提前减去 queue_ahead_usd）。

    队列排位消耗与浅击穿逐 bar 递减完全交由 QueueAwarePerpSimulator.on_bar_fill_check 统一维护，
    彻底消除队列双扣与多 bar 浅击穿永不递减死锁。
    """
    bar_h = bar["h"]
    bar_l = bar["l"]
    span = bar_h - bar_l
    tol = max(1e-12, limit_price * 1e-9)
    # 精确触价带宽：当 bar 极值刚好触及限价时，按半点差宽度折算落在该价位上的可达主动流
    touch_band = max(limit_price * max(0.5, float(spread_bps)) * 0.5 * 1e-4, 1e-9)

    if side == "BUY":
        if bar_l > limit_price + tol:
            return buy_qv, 0.0
        if span <= 1e-12 or limit_price >= bar_h:
            reach_frac = 1.0
        else:
            raw_depth = max(0.0, limit_price - bar_l)
            reach_frac = _clamp(max(raw_depth, touch_band) / span, 0.0, 1.0)
        return buy_qv, sell_qv * reach_frac

    # SELL
    if bar_h < limit_price - tol:
        return 0.0, sell_qv
    if span <= 1e-12 or limit_price <= bar_l:
        reach_frac = 1.0
    else:
        raw_depth = max(0.0, bar_h - limit_price)
        reach_frac = _clamp(max(raw_depth, touch_band) / span, 0.0, 1.0)
    return buy_qv * reach_frac, sell_qv


def _calibrate_adverse_selection_bps(
    *,
    sim_adverse_bps: float,
    fill_price: float,
    bar: Mapping[str, float],
    side: str,
    buy_qv: float,
    sell_qv: float,
    base_adverse_bps: float,
    spread_bps: float,
) -> float:
    """按真实成交后至当步收盘的因果 markout 亏损与单边毒流归因权重计提逆向选择成本（非负）。

    彻底移除旧版 0.055 打折魔数与人工上限封顶：
    - markout_loss_bps 为成交后至当根 bar 收盘的不利价格偏离（严格处于当步窗口内，零跨窗口未来泄漏）；
    - 净逆向订单流失衡度 ofi_adverse = max(0, (adverse_flow - favorable_flow) / tot_flow) ∈ [0, 1]；
    - 真实归因权重 adv_weight = 0.20 + 0.65 * ofi_adverse ∈ [0.20, 0.85]，高毒流砸盘如实反映真实逆向损失；
    - 若盘中触及后收盘反弹回有利侧（markout_loss_bps == 0），不将均值回归做市误记为逆向亏损。
    """
    _ = (sim_adverse_bps, base_adverse_bps, spread_bps)
    if fill_price <= 0.0:
        return 0.0

    bar_close = bar["c"]
    tot_flow = max(buy_qv + sell_qv, 1e-9)
    if side == "BUY":
        markout_loss_bps = max(0.0, (fill_price - bar_close) / fill_price * 10_000.0)
        adverse_flow_share = sell_qv / tot_flow
    else:
        markout_loss_bps = max(0.0, (bar_close - fill_price) / fill_price * 10_000.0)
        adverse_flow_share = buy_qv / tot_flow

    if markout_loss_bps <= 0.0:
        return 0.0

    ofi_adverse = _clamp(2.0 * adverse_flow_share - 1.0, 0.0, 1.0)
    adv_weight = 0.20 + 0.65 * ofi_adverse
    return max(0.0, markout_loss_bps * adv_weight)


def _sqrt_impact_bps(notional_usd: float, med_qv: float) -> float:
    return _IMPACT_COEFF_BPS * math.sqrt(max(0.0, notional_usd) / max(med_qv, 1.0))


def _empty_episode_acc() -> dict[str, Any]:
    return {
        "fee_num": 0.0,
        "spread_impact_num": 0.0,
        "adverse_num": 0.0,
        "filled_usd": 0.0,
        "maker_filled_usd": 0.0,
        "taker_filled_usd": 0.0,
        "action_counts": {},
        "fills": [],
        "max_submitted_clip_usd": 0.0,
        "step_submitted_clips_count": 0,
    }


def _record_fill(
    acc: dict[str, Any],
    *,
    notional_usd: float,
    exec_price: float,
    arrival_price: float,
    side_sign: float,
    fee_bps: float,
    impact_bps: float,
    adverse_bps: float,
    is_maker: bool,
) -> None:
    if notional_usd <= 1e-12:
        return
    eff_adverse = max(0.0, float(adverse_bps))
    price_diff_bps = side_sign * (exec_price - arrival_price) / max(arrival_price, 1e-12) * 10_000.0
    spread_impact_bps = price_diff_bps + float(impact_bps)
    acc["fee_num"] += notional_usd * fee_bps
    acc["spread_impact_num"] += notional_usd * spread_impact_bps
    acc["adverse_num"] += notional_usd * eff_adverse
    acc["filled_usd"] += notional_usd
    if is_maker:
        acc["maker_filled_usd"] += notional_usd
    else:
        acc["taker_filled_usd"] += notional_usd
    # 独立原始成交账本：用于独立复算 Perold (1988) 总实现短缺并交叉核对四维拆解
    acc["fills"].append(
        {
            "notional_usd": float(notional_usd),
            "exec_price": float(exec_price),
            "fee_usd": float(notional_usd) * float(fee_bps) * 1e-4,
            "impact_usd": float(notional_usd) * float(impact_bps) * 1e-4,
            "adverse_usd": float(notional_usd) * eff_adverse * 1e-4,
            "is_maker": bool(is_maker),
        }
    )


def _finalize_episode_metrics(
    acc: dict[str, Any],
    *,
    order_notional_usd: float,
    arrival_price: float,
    end_price: float,
    side_sign: float,
) -> dict[str, Any]:
    q = max(order_notional_usd, 1e-9)
    filled = min(q, max(0.0, acc["filled_usd"]))
    unfilled = max(0.0, q - filled)
    unfilled_ratio = unfilled / q
    fill_rate = filled / q

    # 1) 四维分项拆解
    explicit_fee_bps = acc["fee_num"] / q
    spread_and_impact_bps = acc["spread_impact_num"] / q
    adverse_selection_bps = max(0.0, acc["adverse_num"] / q)
    # 严禁忽略未成交尾单：按窗口收盘价相对到达价的不利漂移严格记入踏空机会成本
    if unfilled > 1e-9 and arrival_price > 0.0:
        opportunity_cost_bps = side_sign * (end_price - arrival_price) / arrival_price * unfilled_ratio * 10_000.0
    else:
        opportunity_cost_bps = 0.0
    decomposed_sum_bps = (
        explicit_fee_bps + spread_and_impact_bps + adverse_selection_bps + opportunity_cost_bps
    )

    # 2) 独立核算 Perold (1988) 总差额（真实成交现金流 + 未成交收盘估值 vs 到达基准价）
    fills_ledger: list[dict[str, Any]] = acc["fills"]
    ledger_filled_usd = sum(float(item["notional_usd"]) for item in fills_ledger)
    ledger_unfilled_usd = max(0.0, q - ledger_filled_usd)
    realized_shortfall_usd = 0.0
    for item in fills_ledger:
        qn = float(item["notional_usd"])
        px_diff_usd = (
            qn * side_sign * (float(item["exec_price"]) - arrival_price) / max(arrival_price, 1e-12)
        )
        realized_shortfall_usd += (
            px_diff_usd
            + float(item["fee_usd"])
            + float(item["impact_usd"])
            + float(item["adverse_usd"])
        )
    unfilled_mtm_usd = (
        ledger_unfilled_usd * side_sign * (end_price - arrival_price) / max(arrival_price, 1e-12)
        if ledger_unfilled_usd > 1e-9 and arrival_price > 0.0
        else 0.0
    )
    independent_total_is_bps = (realized_shortfall_usd + unfilled_mtm_usd) / q * 10_000.0
    identity_error_bps = abs(independent_total_is_bps - decomposed_sum_bps)

    return {
        "explicit_fee_bps": explicit_fee_bps,
        "spread_and_impact_bps": spread_and_impact_bps,
        "adverse_selection_bps": adverse_selection_bps,
        "opportunity_cost_bps": opportunity_cost_bps,
        "total_is_bps": independent_total_is_bps,
        "decomposed_is_bps": decomposed_sum_bps,
        "identity_error_bps": identity_error_bps,
        "fill_rate": fill_rate,
        "maker_fill_ratio": min(1.0, acc["maker_filled_usd"] / q),
        "taker_fill_ratio": min(1.0, acc["taker_filled_usd"] / q),
        "unfilled_ratio": unfilled_ratio,
        "max_submitted_clip_ratio": min(1.0, acc["max_submitted_clip_usd"] / q),
        "step_submitted_clips_count": int(acc["step_submitted_clips_count"]),
        "action_counts": dict(acc["action_counts"]),
    }


def _bump_action(acc: dict[str, Any], action: str) -> None:
    counts: dict[str, int] = acc["action_counts"]
    counts[action] = counts.get(action, 0) + 1


def _simulate_naive_taker_episode(
    *,
    book_0: Mapping[str, float],
    order_notional_usd: float,
    arrival_price: float,
    end_price: float,
    side: str,
    side_sign: float,
    taker_fee_bps: float,
) -> dict[str, Any]:
    acc = _empty_episode_acc()
    cross_px = book_0["ask"] if side == "BUY" else book_0["bid"]
    impact_bps = _sqrt_impact_bps(order_notional_usd, book_0["med_qv"])
    _record_fill(
        acc,
        notional_usd=order_notional_usd,
        exec_price=cross_px,
        arrival_price=arrival_price,
        side_sign=side_sign,
        fee_bps=taker_fee_bps,
        impact_bps=impact_bps,
        adverse_bps=0.0,
        is_maker=False,
    )
    _bump_action(acc, "CROSS_IOC")
    return _finalize_episode_metrics(
        acc,
        order_notional_usd=order_notional_usd,
        arrival_price=arrival_price,
        end_price=end_price,
        side_sign=side_sign,
    )


def _simulate_static_post_only_episode(
    *,
    bars: Sequence[dict[str, float]],
    t0: int,
    horizon_bars: int,
    book_0: Mapping[str, float],
    symbol: str,
    order_notional_usd: float,
    arrival_price: float,
    end_price: float,
    side: str,
    side_sign: float,
    maker_fee_bps: float,
    base_adverse_bps: float,
    sim_cls: Any,
) -> dict[str, Any]:
    acc = _empty_episode_acc()
    sim = sim_cls(default_adverse_penalty_bps=base_adverse_bps)
    limit_px = book_0["bid"] if side == "BUY" else book_0["ask"]
    same_depth = book_0["bid_depth_usd"] if side == "BUY" else book_0["ask_depth_usd"]
    queue_ahead = 0.55 * same_depth
    order = sim.submit_maker_order(
        symbol=symbol,
        side=side,
        limit_price=limit_px,
        order_notional_usd=order_notional_usd,
        queue_ahead_usd=queue_ahead,
    )
    acc["max_submitted_clip_usd"] = max(acc["max_submitted_clip_usd"], order_notional_usd)
    acc["step_submitted_clips_count"] += 1
    _bump_action(acc, "JOIN_BBO")
    shallow_thr_0 = max(3.0, 2.5 * float(book_0["spread_bps"]))

    for k in range(horizon_bars):
        if not order.is_active:
            break
        bar = bars[t0 + k]
        buy_qv, sell_qv = _bar_flows(bar, book_0["med_qv"])
        eff_buy, eff_sell = _reachable_order_flows(
            bar=bar,
            limit_price=order.limit_price,
            side=side,
            buy_qv=buy_qv,
            sell_qv=sell_qv,
            spread_bps=book_0["spread_bps"],
        )
        events = sim.on_bar_fill_check(
            symbol=symbol,
            high=bar["h"],
            low=bar["l"],
            aggressive_sell_notional_usd=eff_sell,
            aggressive_buy_notional_usd=eff_buy,
            adverse_penalty_bps=base_adverse_bps,
            shallow_breach_bps=shallow_thr_0,
        )
        for ev in events:
            if ev.filled_delta_usd <= 1e-12:
                continue
            adv_bps = _calibrate_adverse_selection_bps(
                sim_adverse_bps=ev.adverse_selection_bps,
                fill_price=ev.fill_price,
                bar=bar,
                side=side,
                buy_qv=buy_qv,
                sell_qv=sell_qv,
                base_adverse_bps=base_adverse_bps,
                spread_bps=book_0["spread_bps"],
            )
            _record_fill(
                acc,
                notional_usd=ev.filled_delta_usd,
                exec_price=ev.fill_price,
                arrival_price=arrival_price,
                side_sign=side_sign,
                fee_bps=maker_fee_bps,
                impact_bps=0.0,
                adverse_bps=adv_bps,
                is_maker=True,
            )

    if order.is_active:
        sim.abort_simulated_order(order.order_id)

    return _finalize_episode_metrics(
        acc,
        order_notional_usd=order_notional_usd,
        arrival_price=arrival_price,
        end_price=end_price,
        side_sign=side_sign,
    )


def _simulate_uniform_twap_episode(
    *,
    bars: Sequence[dict[str, float]],
    t0: int,
    horizon_bars: int,
    step_books: Sequence[Mapping[str, float]],
    symbol: str,
    order_notional_usd: float,
    arrival_price: float,
    end_price: float,
    side: str,
    side_sign: float,
    maker_fee_bps: float,
    taker_fee_bps: float,
    base_adverse_bps: float,
    sim_cls: Any,
) -> dict[str, Any]:
    acc = _empty_episode_acc()
    slice_q = order_notional_usd / max(1, horizon_bars)
    sim = sim_cls(default_adverse_penalty_bps=base_adverse_bps)

    for k in range(horizon_bars):
        book_k = step_books[k]
        bar = bars[t0 + k]
        buy_qv, sell_qv = _bar_flows(bar, book_k["med_qv"])

        # 每片 50% 开盘跨盘口 Taker + 50% BBO Maker 排队，未成交 Maker 残片步末按收盘价转 Taker 收口
        taker_half = 0.5 * slice_q
        maker_half = slice_q - taker_half

        cross_px = book_k["ask"] if side == "BUY" else book_k["bid"]
        taker_impact = _sqrt_impact_bps(taker_half, book_k["med_qv"])
        _record_fill(
            acc,
            notional_usd=taker_half,
            exec_price=cross_px,
            arrival_price=arrival_price,
            side_sign=side_sign,
            fee_bps=taker_fee_bps,
            impact_bps=taker_impact,
            adverse_bps=0.0,
            is_maker=False,
        )
        _bump_action(acc, "TWAP_TAKER_HALF")

        limit_px = book_k["bid"] if side == "BUY" else book_k["ask"]
        same_depth = book_k["bid_depth_usd"] if side == "BUY" else book_k["ask_depth_usd"]
        order = sim.submit_maker_order(
            symbol=symbol,
            side=side,
            limit_price=limit_px,
            order_notional_usd=maker_half,
            queue_ahead_usd=0.55 * same_depth,
        )
        acc["max_submitted_clip_usd"] = max(acc["max_submitted_clip_usd"], maker_half)
        acc["step_submitted_clips_count"] += 1
        _bump_action(acc, "JOIN_BBO")

        eff_buy, eff_sell = _reachable_order_flows(
            bar=bar,
            limit_price=order.limit_price,
            side=side,
            buy_qv=buy_qv,
            sell_qv=sell_qv,
            spread_bps=book_k["spread_bps"],
        )
        shallow_thr_k = max(3.0, 2.5 * float(book_k["spread_bps"]))
        events = sim.on_bar_fill_check(
            symbol=symbol,
            high=bar["h"],
            low=bar["l"],
            aggressive_sell_notional_usd=eff_sell,
            aggressive_buy_notional_usd=eff_buy,
            adverse_penalty_bps=base_adverse_bps,
            shallow_breach_bps=shallow_thr_k,
        )
        maker_filled_k = 0.0
        for ev in events:
            if ev.order_id != order.order_id or ev.filled_delta_usd <= 1e-12:
                continue
            maker_filled_k += ev.filled_delta_usd
            adv_bps = _calibrate_adverse_selection_bps(
                sim_adverse_bps=ev.adverse_selection_bps,
                fill_price=ev.fill_price,
                bar=bar,
                side=side,
                buy_qv=buy_qv,
                sell_qv=sell_qv,
                base_adverse_bps=base_adverse_bps,
                spread_bps=book_k["spread_bps"],
            )
            _record_fill(
                acc,
                notional_usd=ev.filled_delta_usd,
                exec_price=ev.fill_price,
                arrival_price=arrival_price,
                side_sign=side_sign,
                fee_bps=maker_fee_bps,
                impact_bps=0.0,
                adverse_bps=adv_bps,
                is_maker=True,
            )

        rem_slice = max(0.0, maker_half - maker_filled_k)
        if order.is_active:
            sim.abort_simulated_order(order.order_id)
        sim.prune_inactive(symbol=symbol)

        if rem_slice > 1e-9:
            # 步末未成交残片严格按当步收盘价跨半点差转 Taker 收口（杜绝回溯至 (open + close)/2 的时间穿越）
            close_cross_px = bar["c"] * (1.0 + side_sign * book_k["half_spread_rate"])
            rem_impact = _sqrt_impact_bps(rem_slice, book_k["med_qv"])
            _record_fill(
                acc,
                notional_usd=rem_slice,
                exec_price=close_cross_px,
                arrival_price=arrival_price,
                side_sign=side_sign,
                fee_bps=taker_fee_bps,
                impact_bps=rem_impact,
                adverse_bps=0.0,
                is_maker=False,
            )
            _bump_action(acc, "TWAP_SWEEP_END")

    return _finalize_episode_metrics(
        acc,
        order_notional_usd=order_notional_usd,
        arrival_price=arrival_price,
        end_price=end_price,
        side_sign=side_sign,
    )


def _normalize_ac_slices(
    raw_slices: Sequence[Any],
    *,
    horizon_bars: int,
    total_notional_usd: float,
) -> list[float]:
    """将 Almgren-Chriss 切片精确映射为长度 `horizon_bars` 且总和守恒的预算列表。"""
    vals = [max(0.0, _safe_float(x, 0.0)) for x in raw_slices]
    if not vals or sum(vals) <= 1e-9:
        return [total_notional_usd / max(1, horizon_bars)] * max(1, horizon_bars)
    if len(vals) > horizon_bars:
        folded = list(vals[:horizon_bars])
        folded[-1] += sum(vals[horizon_bars:])
        vals = folded
    elif len(vals) < horizon_bars:
        vals = vals + [0.0] * (horizon_bars - len(vals))
    tot = sum(vals)
    scale = total_notional_usd / tot if tot > 1e-9 else 0.0
    return [v * scale for v in vals]


def _simulate_adaptive_as_ofi_episode(
    *,
    bars: Sequence[dict[str, float]],
    t0: int,
    horizon_bars: int,
    step_books: Sequence[Mapping[str, float]],
    symbol: str,
    order_notional_usd: float,
    arrival_price: float,
    end_price: float,
    side: str,
    side_sign: float,
    urgency: float,
    maker_fee_bps: float,
    taker_fee_bps: float,
    base_adverse_bps: float,
    sim_cls: Any,
    compute_ac_fn: Any,
    compute_quote_fn: Any,
) -> dict[str, Any]:
    acc = _empty_episode_acc()
    book_0 = step_books[0]

    # 1) Almgren-Chriss 最优执行进度规划（严格因果波动率 + 规模感知临时冲击 eta_bps + 参与率封顶）
    #    订单相对市场成交额占比越小，有效临时冲击越低 -> AC 自动前端加载，避免小单无谓拖延承受多期漂移；
    #    大单占比越高 -> 有效临时冲击越大且触发参与率封顶 -> AC 自动平滑切片吸收冲击。
    participation_0 = order_notional_usd / max(book_0["med_qv"], 1.0)
    scale_eta_bps = _clamp(4.0 * math.sqrt(participation_0 / 0.02), 0.15, 25.0)
    scale_gamma_bps = _clamp(1.5 * math.sqrt(participation_0 / 0.02), 0.05, 8.0)
    max_slice_cap = max(
        order_notional_usd / max(1, horizon_bars),
        0.12 * book_0["med_qv"],
    )
    ac_res = compute_ac_fn(
        order_notional_usd,
        horizon_bars,
        sigma_bar=book_0["sigma_bar"],
        urgency=urgency,
        eta_bps=scale_eta_bps,
        gamma_bps=scale_gamma_bps,
        max_slice_notional_usd=max_slice_cap,
    )
    slice_notionals = _normalize_ac_slices(
        ac_res.get("slice_notionals", []) if isinstance(ac_res, Mapping) else [],
        horizon_bars=horizon_bars,
        total_notional_usd=order_notional_usd,
    )
    cum_targets: list[float] = []
    running = 0.0
    for s_val in slice_notionals:
        running += s_val
        cum_targets.append(running)

    sim = sim_cls(default_adverse_penalty_bps=base_adverse_bps)
    active_order_id: str | None = None

    for k in range(horizon_bars):
        remaining_usd = max(0.0, order_notional_usd - acc["filled_usd"])
        if remaining_usd <= 1e-6:
            break

        book_k = step_books[k]
        bar = bars[t0 + k]
        buy_qv, sell_qv = _bar_flows(bar, book_k["med_qv"])
        same_depth = book_k["bid_depth_usd"] if side == "BUY" else book_k["ask_depth_usd"]
        remaining_ratio = remaining_usd / max(order_notional_usd, 1e-9)

        prev_order = sim.get_order(active_order_id) if active_order_id else None
        if prev_order is not None and prev_order.is_active:
            curr_queue_ahead = prev_order.queue_ahead_usd
        else:
            prev_order = None
            active_order_id = None
            curr_queue_ahead = 0.55 * same_depth

        # 2) 调用 Avellaneda-Stoikov × OFI 五态挂单状态机（严格因果特征）
        quote = compute_quote_fn(
            side=side,
            bid=book_k["bid"],
            ask=book_k["ask"],
            bid_depth_usd=book_k["bid_depth_usd"],
            ask_depth_usd=book_k["ask_depth_usd"],
            tick_size=book_k["tick_size"],
            ofi=book_k["ofi"],
            vpin=book_k["vpin"],
            sigma_bps=book_k["sigma_bps"],
            remaining_ratio=remaining_ratio,
            elapsed_steps=k,
            horizon_steps=horizon_bars,
            urgency=urgency,
            queue_ahead_usd=curr_queue_ahead,
            is_protective_exit=False,
        )
        action = str(quote.get("action", "JOIN_BBO")).upper()
        post_only = bool(quote.get("post_only", action not in {"CROSS_IOC", "PROTECTIVE_IOC"}))
        _bump_action(acc, action)

        target_clip = min(
            remaining_usd,
            max(slice_notionals[k], cum_targets[k] - acc["filled_usd"]),
        )

        # 3) 跨盘口收敛分支（最后一步防踏空或高紧迫顺向追单）
        if (not post_only) or action in {"CROSS_IOC", "PROTECTIVE_IOC"}:
            if prev_order is not None and prev_order.is_active:
                sim.abort_simulated_order(prev_order.order_id)
                active_order_id = None
            sim.prune_inactive(symbol=symbol)

            exec_usd = remaining_usd if (k == horizon_bars - 1) else max(target_clip, 0.0)
            exec_usd = min(remaining_usd, exec_usd)
            if exec_usd > 1e-9:
                acc["max_submitted_clip_usd"] = max(acc["max_submitted_clip_usd"], exec_usd)
                acc["step_submitted_clips_count"] += 1
                cross_px = book_k["ask"] if side == "BUY" else book_k["bid"]
                impact_bps = _sqrt_impact_bps(exec_usd, book_k["med_qv"])
                _record_fill(
                    acc,
                    notional_usd=exec_usd,
                    exec_price=cross_px,
                    arrival_price=arrival_price,
                    side_sign=side_sign,
                    fee_bps=taker_fee_bps,
                    impact_bps=impact_bps,
                    adverse_bps=0.0,
                    is_maker=False,
                )
            continue

        # 4) Post-Only Maker 分支：强制校验不跨盘口硬不变量
        raw_limit = _safe_float(
            quote.get("limit_price"),
            book_k["bid"] if side == "BUY" else book_k["ask"],
        )
        tick = book_k["tick_size"]
        if side == "BUY":
            limit_px = min(raw_limit, book_k["ask"] - tick)
            limit_px = max(limit_px, 1e-12)
        else:
            limit_px = max(raw_limit, book_k["bid"] + tick)

        # 严格由 Almgren-Chriss 切片轨迹配额约束每步挂单量（彻底移除 0.75 * same_depth 一把梭哈后门）
        if action == "STEP_BACK_DEFENSIVE":
            clip_usd = min(remaining_usd, target_clip * 0.75)
        elif k == horizon_bars - 1:
            clip_usd = remaining_usd
        else:
            clip_usd = min(remaining_usd, target_clip)
        clip_usd = max(0.0, min(remaining_usd, clip_usd))

        # 队列排位保护：挂价几乎未变且在途规模落在当前 AC 配额合理窗口内则保留原排位，否则撤单重挂
        keep_existing = (
            prev_order is not None
            and prev_order.is_active
            and abs(prev_order.limit_price - limit_px) <= 0.5 * tick
            and prev_order.remaining_notional_usd >= clip_usd * 0.85
            and prev_order.remaining_notional_usd <= clip_usd + 1e-6
        )
        if not keep_existing:
            if prev_order is not None and prev_order.is_active:
                sim.abort_simulated_order(prev_order.order_id)
                active_order_id = None
            sim.prune_inactive(symbol=symbol)
            if clip_usd > 1e-9:
                if action == "IMPROVE_TICK":
                    # 价格优先抢占 Price-Time Priority 队首
                    new_queue_ahead = 0.0
                elif action == "STEP_BACK_DEFENSIVE":
                    new_queue_ahead = 0.85 * same_depth
                else:
                    new_queue_ahead = 0.55 * same_depth
                new_order = sim.submit_maker_order(
                    symbol=symbol,
                    side=side,
                    limit_price=limit_px,
                    order_notional_usd=clip_usd,
                    queue_ahead_usd=new_queue_ahead,
                )
                acc["max_submitted_clip_usd"] = max(acc["max_submitted_clip_usd"], clip_usd)
                acc["step_submitted_clips_count"] += 1
                active_order_id = new_order.order_id

        cur_active = sim.get_order(active_order_id) if active_order_id else None
        if cur_active is None or not cur_active.is_active:
            continue

        # 推进 QueueAwarePerpSimulator 撮合（单 bar 可达流直传仿真器，由仿真器统一逐 bar 扣减 queue_ahead）
        eff_buy, eff_sell = _reachable_order_flows(
            bar=bar,
            limit_price=cur_active.limit_price,
            side=side,
            buy_qv=buy_qv,
            sell_qv=sell_qv,
            spread_bps=book_k["spread_bps"],
        )
        shallow_thr_k = max(3.0, 2.5 * float(book_k["spread_bps"]))
        events = sim.on_bar_fill_check(
            symbol=symbol,
            high=bar["h"],
            low=bar["l"],
            aggressive_sell_notional_usd=eff_sell,
            aggressive_buy_notional_usd=eff_buy,
            adverse_penalty_bps=base_adverse_bps,
            shallow_breach_bps=shallow_thr_k,
        )
        for ev in events:
            if ev.filled_delta_usd <= 1e-12:
                continue
            adv_bps = _calibrate_adverse_selection_bps(
                sim_adverse_bps=ev.adverse_selection_bps,
                fill_price=ev.fill_price,
                bar=bar,
                side=side,
                buy_qv=buy_qv,
                sell_qv=sell_qv,
                base_adverse_bps=base_adverse_bps,
                spread_bps=book_k["spread_bps"],
            )
            _record_fill(
                acc,
                notional_usd=ev.filled_delta_usd,
                exec_price=ev.fill_price,
                arrival_price=arrival_price,
                side_sign=side_sign,
                fee_bps=maker_fee_bps,
                impact_bps=0.0,
                adverse_bps=adv_bps,
                is_maker=True,
            )

        if active_order_id is not None:
            cur_ord = sim.get_order(active_order_id)
            if cur_ord is None or not cur_ord.is_active:
                active_order_id = None

    if active_order_id is not None:
        sim.abort_simulated_order(active_order_id)

    return _finalize_episode_metrics(
        acc,
        order_notional_usd=order_notional_usd,
        arrival_price=arrival_price,
        end_price=end_price,
        side_sign=side_sign,
    )


def _select_non_overlapping_starts(
    n_bars: int,
    *,
    warmup_bars: int,
    horizon_bars: int,
    n_episodes: int,
) -> list[int]:
    """跳过预热期，均匀抽取最多 `n_episodes` 个严格不重叠窗口起点。"""
    candidates = list(range(warmup_bars, n_bars - horizon_bars + 1, horizon_bars))
    if len(candidates) <= n_episodes:
        return candidates
    if n_episodes <= 1:
        return [candidates[0]]
    span = len(candidates) - 1
    out: list[int] = []
    seen: set[int] = set()
    for i in range(n_episodes):
        pos = int(round(i * span / (n_episodes - 1)))
        start = candidates[pos]
        if start not in seen:
            seen.add(start)
            out.append(start)
    return out


def _aggregate_algo_episodes(
    episodes: Sequence[Mapping[str, Any]],
    *,
    algo_name: str,
) -> dict[str, Any]:
    n = max(1, len(episodes))
    fee = round(sum(float(e["explicit_fee_bps"]) for e in episodes) / n, 6)
    spread_imp = round(sum(float(e["spread_and_impact_bps"]) for e in episodes) / n, 6)
    adverse = round(sum(float(e["adverse_selection_bps"]) for e in episodes) / n, 6)
    opp = round(sum(float(e["opportunity_cost_bps"]) for e in episodes) / n, 6)
    # 独立 Perold 总实现短缺（由逐笔原始成交明细+未成交收盘估值独立复算）与四维拆解交叉核对，杜绝循环自证
    total_is = round(sum(float(e["total_is_bps"]) for e in episodes) / n, 6)
    max_ep_err = max((float(e.get("identity_error_bps", 0.0)) for e in episodes), default=0.0)
    identity_err = round(max(abs(total_is - (fee + spread_imp + adverse + opp)), max_ep_err), 8)

    fill_rate = round(sum(float(e["fill_rate"]) for e in episodes) / n, 4)
    maker_ratio = round(sum(float(e["maker_fill_ratio"]) for e in episodes) / n, 4)
    taker_ratio = round(sum(float(e["taker_fill_ratio"]) for e in episodes) / n, 4)
    unfilled_ratio = round(sum(float(e["unfilled_ratio"]) for e in episodes) / n, 4)
    max_clip_ratio = round(
        sum(float(e.get("max_submitted_clip_ratio", 1.0)) for e in episodes) / n, 4
    )

    action_totals: dict[str, int] = {}
    for ep in episodes:
        for act, cnt in (ep.get("action_counts") or {}).items():
            action_totals[str(act)] = action_totals.get(str(act), 0) + int(cnt)

    return {
        "algo": algo_name,
        "explicit_fee_bps": fee,
        "spread_and_impact_bps": spread_imp,
        "adverse_selection_bps": adverse,
        "opportunity_cost_bps": opp,
        "total_is_bps": total_is,
        "identity_error_bps": identity_err,
        "fill_rate": fill_rate,
        "maker_fill_ratio": maker_ratio,
        "taker_fill_ratio": taker_ratio,
        "unfilled_ratio": unfilled_ratio,
        "avg_max_step_clip_ratio": max_clip_ratio,
        "saved_vs_taker_bps": 0.0,
        "estimated_annual_alpha_gain_pct": 0.0,
        "action_counts": dict(sorted(action_totals.items())),
    }


def _finalize_algo_savings(
    algo_map: dict[str, dict[str, Any]],
    *,
    annual_turnover_one_way: float,
) -> tuple[str, float, float, float, float]:
    naive_is = float(algo_map["NAIVE_TAKER"]["total_is_bps"])
    for name in EXECUTION_ALGO_NAMES:
        row = algo_map[name]
        saved = round(naive_is - float(row["total_is_bps"]), 4)
        row["saved_vs_taker_bps"] = saved
        row["estimated_annual_alpha_gain_pct"] = round(saved * annual_turnover_one_way / 100.0, 2)

    best_algo = min(EXECUTION_ALGO_NAMES, key=lambda n: float(algo_map[n]["total_is_bps"]))
    adaptive = algo_map["ADAPTIVE_AS_OFI_MAKER"]
    static = algo_map["STATIC_POST_ONLY"]
    twap = algo_map["UNIFORM_TWAP"]
    saved_vs_taker = float(adaptive["saved_vs_taker_bps"])
    saved_vs_static = round(float(static["total_is_bps"]) - float(adaptive["total_is_bps"]), 4)
    saved_vs_twap = round(float(twap["total_is_bps"]) - float(adaptive["total_is_bps"]), 4)
    annual_gain_pct = float(adaptive["estimated_annual_alpha_gain_pct"])
    return best_algo, saved_vs_taker, saved_vs_static, saved_vs_twap, annual_gain_pct


def run_execution_alpha_ab_benchmark(
    bars: Sequence[Mapping[str, Any]],
    *,
    symbol: str = "BTCUSDT",
    market: str = "crypto",
    interval: str = "15m",
    order_notional_usd: float = 5_000.0,
    horizon_bars: int = 6,
    urgency: float = 0.5,
    maker_fee_bps: float | None = None,
    taker_fee_bps: float | None = None,
    l2_context: Mapping[str, Any] | None = None,
    n_episodes: int = 40,
    annual_turnover_one_way: float | None = None,
) -> dict[str, Any]:
    """同路径严格因果回放四种执行算法并输出 Perold (1988) 四维 IS 精准拆解。"""
    # 函数内 lazy import：严守 check_module_contracts.py 0 模块级跨包耦合
    from quant_system.prism_core.alpha_x.queue_sim import QueueAwarePerpSimulator
    from quant_system.research_os.adaptive_execution_policy import (
        compute_adaptive_maker_quote,
        compute_almgren_chriss_schedule,
    )

    sym = str(symbol or "BTCUSDT").strip().upper() or "BTCUSDT"
    mkt = _normalize_market(market)
    iv = str(interval or "15m").strip().lower() or "15m"
    notional = max(10.0, _safe_float(order_notional_usd, 5_000.0))
    horizon = _safe_int(horizon_bars, 6, lo=1, hi=48)
    urg = _clamp(_safe_float(urgency, 0.5), 0.0, 1.0)
    max_eps = _safe_int(n_episodes, 40, lo=1, hi=200)
    eff_maker_fee, eff_taker_fee, eff_turnover = _resolve_fees_and_turnover(
        mkt,
        maker_fee_bps,
        taker_fee_bps,
        annual_turnover_one_way,
    )
    base_adverse_bps = _DEFAULT_ADVERSE_BASE_BPS[mkt]

    cleaned = _parse_bars(bars)
    min_required = WARMUP_BARS + horizon
    if len(cleaned) < min_required:
        return {
            "ok": False,
            "reason": "insufficient_bars",
            "symbol": sym,
            "market": mkt,
            "interval": iv,
            "order_notional_usd": round(notional, 2),
            "horizon_bars": horizon,
            "urgency": round(urg, 4),
            "n_bars": len(cleaned),
            "required_min_bars": min_required,
            "n_episodes": 0,
            "paper_only": True,
            "shadow_only": True,
            "live_unlock_allowed": False,
            "algo_order": list(EXECUTION_ALGO_NAMES),
            "algorithms": {},
        }

    starts = _select_non_overlapping_starts(
        len(cleaned),
        warmup_bars=WARMUP_BARS,
        horizon_bars=horizon,
        n_episodes=max_eps,
    )
    l2_overrides = _extract_l2_overrides(l2_context)
    l2_used = any(v is not None for v in l2_overrides.values())

    per_algo_episodes: dict[str, list[dict[str, Any]]] = {name: [] for name in EXECUTION_ALGO_NAMES}
    episode_diagnostics: list[dict[str, Any]] = []

    for ep_idx, t0 in enumerate(starts):
        side = "BUY" if (ep_idx % 2 == 0) else "SELL"
        side_sign = 1.0 if side == "BUY" else -1.0
        end_idx = t0 + horizon - 1
        arrival_px = cleaned[t0]["o"] if cleaned[t0]["o"] > 0.0 else cleaned[t0 - 1]["c"]
        end_px = cleaned[end_idx]["c"]

        # 为本窗口每一步预先构造严格因果盘口估计（仅读 <= t0+k-1 历史与 open[t0+k]）
        step_books = [
            _estimate_causal_book_state(
                cleaned,
                t0 + k,
                market=mkt,
                order_notional_usd=notional,
                l2_overrides=l2_overrides,
            )
            for k in range(horizon)
        ]

        res_naive = _simulate_naive_taker_episode(
            book_0=step_books[0],
            order_notional_usd=notional,
            arrival_price=arrival_px,
            end_price=end_px,
            side=side,
            side_sign=side_sign,
            taker_fee_bps=eff_taker_fee,
        )
        res_static = _simulate_static_post_only_episode(
            bars=cleaned,
            t0=t0,
            horizon_bars=horizon,
            book_0=step_books[0],
            symbol=sym,
            order_notional_usd=notional,
            arrival_price=arrival_px,
            end_price=end_px,
            side=side,
            side_sign=side_sign,
            maker_fee_bps=eff_maker_fee,
            base_adverse_bps=base_adverse_bps,
            sim_cls=QueueAwarePerpSimulator,
        )
        res_twap = _simulate_uniform_twap_episode(
            bars=cleaned,
            t0=t0,
            horizon_bars=horizon,
            step_books=step_books,
            symbol=sym,
            order_notional_usd=notional,
            arrival_price=arrival_px,
            end_price=end_px,
            side=side,
            side_sign=side_sign,
            maker_fee_bps=eff_maker_fee,
            taker_fee_bps=eff_taker_fee,
            base_adverse_bps=base_adverse_bps,
            sim_cls=QueueAwarePerpSimulator,
        )
        res_adaptive = _simulate_adaptive_as_ofi_episode(
            bars=cleaned,
            t0=t0,
            horizon_bars=horizon,
            step_books=step_books,
            symbol=sym,
            order_notional_usd=notional,
            arrival_price=arrival_px,
            end_price=end_px,
            side=side,
            side_sign=side_sign,
            urgency=urg,
            maker_fee_bps=eff_maker_fee,
            taker_fee_bps=eff_taker_fee,
            base_adverse_bps=base_adverse_bps,
            sim_cls=QueueAwarePerpSimulator,
            compute_ac_fn=compute_almgren_chriss_schedule,
            compute_quote_fn=compute_adaptive_maker_quote,
        )

        per_algo_episodes["NAIVE_TAKER"].append(res_naive)
        per_algo_episodes["STATIC_POST_ONLY"].append(res_static)
        per_algo_episodes["UNIFORM_TWAP"].append(res_twap)
        per_algo_episodes["ADAPTIVE_AS_OFI_MAKER"].append(res_adaptive)

        episode_diagnostics.append(
            {
                "episode_idx": ep_idx,
                "start_idx": t0,
                "end_idx": end_idx,
                "side": side,
                "arrival_price": round(arrival_px, 6),
                "end_price": round(end_px, 6),
                "total_is_bps": {
                    "NAIVE_TAKER": round(res_naive["total_is_bps"], 4),
                    "STATIC_POST_ONLY": round(res_static["total_is_bps"], 4),
                    "UNIFORM_TWAP": round(res_twap["total_is_bps"], 4),
                    "ADAPTIVE_AS_OFI_MAKER": round(res_adaptive["total_is_bps"], 4),
                },
            }
        )

    algo_summary = {
        name: _aggregate_algo_episodes(per_algo_episodes[name], algo_name=name)
        for name in EXECUTION_ALGO_NAMES
    }
    best_algo, saved_vs_taker, saved_vs_static, saved_vs_twap, annual_gain_pct = _finalize_algo_savings(
        algo_summary,
        annual_turnover_one_way=eff_turnover,
    )

    return {
        "ok": True,
        "symbol": sym,
        "market": mkt,
        "interval": iv,
        "order_notional_usd": round(notional, 2),
        "horizon_bars": horizon,
        "urgency": round(urg, 4),
        "maker_fee_bps": round(eff_maker_fee, 4),
        "taker_fee_bps": round(eff_taker_fee, 4),
        "annual_turnover_one_way": round(eff_turnover, 2),
        "n_bars": len(cleaned),
        "warmup_bars": WARMUP_BARS,
        "n_episodes": len(starts),
        "l2_context_used": l2_used,
        "paper_only": True,
        "shadow_only": True,
        "live_unlock_allowed": False,
        "algo_order": list(EXECUTION_ALGO_NAMES),
        "algorithms": algo_summary,
        "best_algo": best_algo,
        "adaptive_vs_taker_saved_bps": saved_vs_taker,
        "adaptive_vs_static_saved_bps": saved_vs_static,
        "adaptive_vs_twap_saved_bps": saved_vs_twap,
        "estimated_annual_alpha_gain_pct": annual_gain_pct,
        "episode_diagnostics": episode_diagnostics,
    }


def _aggregate_domain_reports(
    reports: Sequence[Mapping[str, Any]],
    *,
    domain_name: str,
    turnover_override: float | None = None,
) -> dict[str, Any]:
    valid = [r for r in reports if r.get("ok") and isinstance(r.get("algorithms"), Mapping)]
    if not valid:
        return {
            "domain": domain_name,
            "n_symbols": 0,
            "symbols": [],
            "algorithms": {},
            "best_algo": None,
            "adaptive_vs_taker_saved_bps": 0.0,
            "adaptive_vs_static_saved_bps": 0.0,
            "adaptive_vs_twap_saved_bps": 0.0,
            "estimated_annual_alpha_gain_pct": 0.0,
        }

    n = len(valid)
    algo_agg: dict[str, dict[str, Any]] = {}
    for name in EXECUTION_ALGO_NAMES:
        rows = [r["algorithms"][name] for r in valid if name in r["algorithms"]]
        m = max(1, len(rows))
        fee = round(sum(float(x["explicit_fee_bps"]) for x in rows) / m, 6)
        spread_imp = round(sum(float(x["spread_and_impact_bps"]) for x in rows) / m, 6)
        adverse = round(sum(float(x["adverse_selection_bps"]) for x in rows) / m, 6)
        opp = round(sum(float(x["opportunity_cost_bps"]) for x in rows) / m, 6)
        total_is = round(sum(float(x["total_is_bps"]) for x in rows) / m, 6)
        max_row_err = max((float(x.get("identity_error_bps", 0.0)) for x in rows), default=0.0)
        fill_rate = round(sum(float(x["fill_rate"]) for x in rows) / m, 4)
        maker_ratio = round(sum(float(x["maker_fill_ratio"]) for x in rows) / m, 4)
        taker_ratio = round(sum(float(x["taker_fill_ratio"]) for x in rows) / m, 4)
        unfilled_ratio = round(sum(float(x["unfilled_ratio"]) for x in rows) / m, 4)
        algo_agg[name] = {
            "algo": name,
            "explicit_fee_bps": fee,
            "spread_and_impact_bps": spread_imp,
            "adverse_selection_bps": adverse,
            "opportunity_cost_bps": opp,
            "total_is_bps": total_is,
            "identity_error_bps": round(
                max(abs(total_is - (fee + spread_imp + adverse + opp)), max_row_err), 8
            ),
            "fill_rate": fill_rate,
            "maker_fill_ratio": maker_ratio,
            "taker_fill_ratio": taker_ratio,
            "unfilled_ratio": unfilled_ratio,
            "saved_vs_taker_bps": 0.0,
            "estimated_annual_alpha_gain_pct": 0.0,
        }

    naive_is = float(algo_agg["NAIVE_TAKER"]["total_is_bps"])
    for name in EXECUTION_ALGO_NAMES:
        row = algo_agg[name]
        saved = round(naive_is - float(row["total_is_bps"]), 4)
        row["saved_vs_taker_bps"] = saved
        if turnover_override is not None:
            row["estimated_annual_alpha_gain_pct"] = round(saved * turnover_override / 100.0, 2)
        else:
            # 跨域 overall 取各标的按其真实市场换手折算的均值，避免混用 60x 与 12x
            gains = [
                float(r["algorithms"][name]["estimated_annual_alpha_gain_pct"])
                for r in valid
                if name in r["algorithms"]
            ]
            row["estimated_annual_alpha_gain_pct"] = round(sum(gains) / max(1, len(gains)), 2)

    best_algo = min(EXECUTION_ALGO_NAMES, key=lambda nm: float(algo_agg[nm]["total_is_bps"]))
    adaptive = algo_agg["ADAPTIVE_AS_OFI_MAKER"]
    static = algo_agg["STATIC_POST_ONLY"]
    twap = algo_agg["UNIFORM_TWAP"]

    return {
        "domain": domain_name,
        "n_symbols": n,
        "symbols": [str(r["symbol"]) for r in valid],
        "algorithms": algo_agg,
        "best_algo": best_algo,
        "adaptive_vs_taker_saved_bps": float(adaptive["saved_vs_taker_bps"]),
        "adaptive_vs_static_saved_bps": round(
            float(static["total_is_bps"]) - float(adaptive["total_is_bps"]), 4
        ),
        "adaptive_vs_twap_saved_bps": round(
            float(twap["total_is_bps"]) - float(adaptive["total_is_bps"]), 4
        ),
        "estimated_annual_alpha_gain_pct": float(adaptive["estimated_annual_alpha_gain_pct"]),
    }


def _compact_symbol_result(res: Mapping[str, Any]) -> dict[str, Any]:
    """裁剪单标的报告用于全仓多标的汇总（剥离逐窗口明细，绝不含重型数组）。"""
    return {
        "ok": bool(res.get("ok")),
        "symbol": res.get("symbol"),
        "market": res.get("market"),
        "interval": res.get("interval"),
        "n_bars": int(res.get("n_bars", 0)),
        "n_episodes": int(res.get("n_episodes", 0)),
        "l2_context_used": bool(res.get("l2_context_used", False)),
        "best_algo": res.get("best_algo"),
        "adaptive_vs_taker_saved_bps": res.get("adaptive_vs_taker_saved_bps", 0.0),
        "adaptive_vs_static_saved_bps": res.get("adaptive_vs_static_saved_bps", 0.0),
        "adaptive_vs_twap_saved_bps": res.get("adaptive_vs_twap_saved_bps", 0.0),
        "estimated_annual_alpha_gain_pct": res.get("estimated_annual_alpha_gain_pct", 0.0),
        "algorithms": res.get("algorithms", {}),
    }


def _load_domain_bars_with_fallback(
    *,
    market: str,
    symbols: Sequence[str],
    min_bars: int,
    db_path: Path,
    load_many_fn: Any,
) -> dict[str, tuple[str, list[dict[str, Any]]]]:
    """一次连接批量加载同域 15m 富数据，对样本不足标的自动单次批量回退至 1h（大幅降低 DuckDB 锁竞争）。"""
    sym_list = list(symbols)
    if not sym_list:
        return {}
    batch_15m = load_many_fn(market, sym_list, "15m", limit=2000, db_path=db_path)
    out: dict[str, tuple[str, list[dict[str, Any]]]] = {}
    fallback_syms: list[str] = []
    for sym in sym_list:
        rows = batch_15m.get(sym) or []
        if len(rows) >= min_bars:
            out[sym] = ("15m", rows)
        else:
            fallback_syms.append(sym)
    if fallback_syms:
        batch_1h = load_many_fn(market, fallback_syms, "1h", limit=2000, db_path=db_path)
        for sym in fallback_syms:
            rows = batch_1h.get(sym) or []
            if len(rows) >= min_bars:
                out[sym] = ("1h", rows)
            else:
                out[sym] = ("15m", [])
    return out


def run_warehouse_execution_alpha_report(
    *,
    db_path: Path | None = None,
    crypto_symbols: Sequence[str] | None = None,
    tradfi_symbols: Sequence[str] | None = None,
    order_notional_usd: float = 5_000.0,
    horizon_bars: int = 6,
    urgency: float = 0.5,
    persist_path: Path | None = None,
    persist: bool = False,
) -> dict[str, Any]:
    """从本地 DuckDB 富数据仓离线回放双域四算法 Execution Alpha 基准并按需原子落盘。"""
    from quant_system.research_os.data_warehouse import (
        DEFAULT_WAREHOUSE_PATH,
        load_rich_bars_many,
        query_tradfi_shadow_perp_snapshots,
    )

    eff_db = Path(db_path) if db_path is not None else DEFAULT_WAREHOUSE_PATH
    eff_persist = (
        Path(persist_path) if persist_path is not None else DEFAULT_EXECUTION_ALPHA_REPORT_PATH
    )
    notional = max(10.0, _safe_float(order_notional_usd, 5_000.0))
    horizon = _safe_int(horizon_bars, 6, lo=1, hi=48)
    urg = _clamp(_safe_float(urgency, 0.5), 0.0, 1.0)
    min_bars = WARMUP_BARS + horizon

    c_syms = tuple(
        str(s).strip().upper()
        for s in (DEFAULT_CRYPTO_BENCH_SYMBOLS if crypto_symbols is None else crypto_symbols)
        if str(s).strip()
    )
    t_syms = tuple(
        str(s).strip().upper()
        for s in (DEFAULT_TRADFI_BENCH_SYMBOLS if tradfi_symbols is None else tradfi_symbols)
        if str(s).strip()
    )

    # 查询最新 tradfi_shadow_perp_snapshots L2 深度作为可选盘口上下文（严格只读、异常降级）
    latest_l2_by_symbol: dict[str, dict[str, Any]] = {}
    if eff_db.is_file() and t_syms:
        try:
            snap_res = query_tradfi_shadow_perp_snapshots(
                us_symbols=t_syms,
                limit=200,
                db_path=eff_db,
            )
            for row in snap_res.get("rows") or []:
                us_sym = str(row.get("us_symbol") or "").strip().upper()
                if not us_sym or us_sym in latest_l2_by_symbol:
                    continue
                bid_d_s = _safe_float(row.get("bid_depth_usd"), -1.0)
                ask_d_s = _safe_float(row.get("ask_depth_usd"), -1.0)
                if bid_d_s > 0.0 and ask_d_s > 0.0:
                    sym_d_s: float | None = 0.5 * (bid_d_s + ask_d_s)
                elif bid_d_s > 0.0:
                    sym_d_s = bid_d_s
                elif ask_d_s > 0.0:
                    sym_d_s = ask_d_s
                else:
                    sym_d_s = None
                latest_l2_by_symbol[us_sym] = {
                    # 仅复用最新 L2 快照的对称结构性标定参数（点差与对称平均深度），彻底斩断当下单边不对称与 OFI 前视泄漏
                    "spread_bps": row.get("spread_bps"),
                    "sym_depth_usd": sym_d_s,
                    "venue": row.get("venue"),
                    "captured_utc": row.get("captured_utc"),
                }
        except Exception:
            latest_l2_by_symbol = {}

    crypto_results: list[dict[str, Any]] = []
    tradfi_results: list[dict[str, Any]] = []
    skipped_symbols: list[dict[str, str]] = []

    if eff_db.is_file():
        crypto_bars_map = _load_domain_bars_with_fallback(
            market="crypto",
            symbols=c_syms,
            min_bars=min_bars,
            db_path=eff_db,
            load_many_fn=load_rich_bars_many,
        )
        for sym in c_syms:
            iv, bars = crypto_bars_map.get(sym, ("15m", []))
            if not bars:
                skipped_symbols.append({"market": "crypto", "symbol": sym, "reason": "insufficient_bars"})
                continue
            res = run_execution_alpha_ab_benchmark(
                bars,
                symbol=sym,
                market="crypto",
                interval=iv,
                order_notional_usd=notional,
                horizon_bars=horizon,
                urgency=urg,
            )
            if res.get("ok"):
                crypto_results.append(res)
            else:
                skipped_symbols.append({"market": "crypto", "symbol": sym, "reason": str(res.get("reason", "failed"))})

        tradfi_bars_map = _load_domain_bars_with_fallback(
            market="tradfi",
            symbols=t_syms,
            min_bars=min_bars,
            db_path=eff_db,
            load_many_fn=load_rich_bars_many,
        )
        for sym in t_syms:
            iv, bars = tradfi_bars_map.get(sym, ("15m", []))
            if not bars:
                skipped_symbols.append({"market": "tradfi", "symbol": sym, "reason": "insufficient_bars"})
                continue
            res = run_execution_alpha_ab_benchmark(
                bars,
                symbol=sym,
                market="tradfi",
                interval=iv,
                order_notional_usd=notional,
                horizon_bars=horizon,
                urgency=urg,
                l2_context=latest_l2_by_symbol.get(sym),
            )
            if res.get("ok"):
                tradfi_results.append(res)
            else:
                skipped_symbols.append({"market": "tradfi", "symbol": sym, "reason": str(res.get("reason", "failed"))})

    all_results = crypto_results + tradfi_results
    crypto_summary = _aggregate_domain_reports(
        crypto_results,
        domain_name="crypto",
        turnover_override=_DEFAULT_TURNOVER_ONE_WAY["crypto"],
    )
    tradfi_summary = _aggregate_domain_reports(
        tradfi_results,
        domain_name="tradfi",
        turnover_override=_DEFAULT_TURNOVER_ONE_WAY["tradfi"],
    )
    overall_summary = _aggregate_domain_reports(
        all_results,
        domain_name="overall",
        turnover_override=None,
    )

    ok = len(all_results) > 0
    report: dict[str, Any] = {
        "ok": ok,
        "reason": None if ok else ("warehouse_not_found" if not eff_db.is_file() else "no_warehouse_bars"),
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "db_path": str(eff_db),
        "order_notional_usd": round(notional, 2),
        "horizon_bars": horizon,
        "urgency": round(urg, 4),
        "paper_only": True,
        "shadow_only": True,
        "live_unlock_allowed": False,
        "algo_order": list(EXECUTION_ALGO_NAMES),
        "algorithms": overall_summary["algorithms"],
        "best_algo": overall_summary["best_algo"],
        "adaptive_vs_taker_saved_bps": overall_summary["adaptive_vs_taker_saved_bps"],
        "adaptive_vs_static_saved_bps": overall_summary["adaptive_vs_static_saved_bps"],
        "adaptive_vs_twap_saved_bps": overall_summary["adaptive_vs_twap_saved_bps"],
        "estimated_annual_alpha_gain_pct": overall_summary["estimated_annual_alpha_gain_pct"],
        "summary": {
            "overall": overall_summary,
            "crypto": crypto_summary,
            "tradfi": tradfi_summary,
        },
        "domains": {
            "crypto": crypto_summary,
            "tradfi": tradfi_summary,
        },
        "per_symbol": [_compact_symbol_result(r) for r in all_results],
        "skipped_symbols": skipped_symbols,
        "shadow_l2_symbols": sorted(latest_l2_by_symbol.keys()),
        "persisted_path": str(eff_persist) if persist else None,
    }

    if persist:
        atomic_write_json(eff_persist, report)

    return report
