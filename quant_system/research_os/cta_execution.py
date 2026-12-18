"""PrismQuant CTA 组合聚类风控与确定性执行优化原语（Layer 2 纯数学模块）。

涵盖机构级 CTA 四大支柱中的两大确定性模块（零历史行情调参、零过拟合风险）：
1. 组合与风控层进化：
   - 跨品种相关性聚类降权（Correlation Cluster De-Crowding）：防止同时重仓多只高相关
     （|rho| >= threshold）的同涨同跌币种/股票，输出有效独立押注数 N_eff；
   - 极端波动率与相关性危机坍缩动态去杠杆（Extreme-Vol & Correlation Crisis De-Leveraging）。
2. 执行层进化：
   - 整点插针/资金费率结算/美股竞价流动性枯竭时段规避器（保护性止损/熔断单 0 延迟直通）；
   - 智能 Maker / Post-Only 限价偏移与大单 TWAP / VWAP 切片拆分器 + 确定性省磨损 bps 归因。
"""

from __future__ import annotations

import math
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np

from quant_system.research_os.adaptive_execution_policy import (
    _price_decimals as _adaptive_price_decimals,
    _round_positive as _adaptive_round_positive,
    _round_post_only_safe as _adaptive_round_post_only_safe,
    compute_adaptive_maker_quote,
    compute_almgren_chriss_schedule,
)


def _to_utc_datetime(ts: datetime | int | float | None) -> datetime:
    if ts is None:
        return datetime.now(timezone.utc)
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=timezone.utc)
        return ts.astimezone(timezone.utc)
    raw = float(ts)
    # 兼容秒级与毫秒级 Unix 时间戳
    if abs(raw) > 1e11:
        raw /= 1000.0
    return datetime.fromtimestamp(raw, tz=timezone.utc)


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> int:
    first = datetime(year, month, 1, tzinfo=timezone.utc)
    delta = (weekday - first.weekday()) % 7
    return 1 + delta + (n - 1) * 7


def _to_eastern_datetime(dt_utc: datetime) -> datetime:
    try:
        return dt_utc.astimezone(ZoneInfo("America/New_York"))
    except (ZoneInfoNotFoundError, KeyError):
        # Windows 未安装 tzdata 时使用美东夏令时规则（3月第2个周日 07:00 UTC 至 11月第1个周日 06:00 UTC）
        y = dt_utc.year
        dst_start_day = _nth_weekday_of_month(y, 3, 6, 2)
        dst_end_day = _nth_weekday_of_month(y, 11, 6, 1)
        dst_start = datetime(y, 3, dst_start_day, 7, 0, tzinfo=timezone.utc)
        dst_end = datetime(y, 11, dst_end_day, 6, 0, tzinfo=timezone.utc)
        offset = timedelta(hours=-4 if dst_start <= dt_utc < dst_end else -5)
        return dt_utc.astimezone(timezone(offset))


def _safe_abs_corr_matrix(sub_ret: np.ndarray) -> np.ndarray:
    """稳健计算零方差保护的相关系数矩阵，避免除零 RuntimeWarning。"""
    w, m = sub_ret.shape
    if m <= 1 or w < 4:
        return np.eye(m, dtype=np.float64)
    centered = sub_ret - np.mean(sub_ret, axis=0, keepdims=True)
    stds = np.sqrt(np.mean(centered * centered, axis=0))
    valid = stds > 1e-10
    normed = np.zeros_like(centered, dtype=np.float64)
    normed[:, valid] = centered[:, valid] / stds[valid]
    corr = (normed.T @ normed) / float(max(w, 1))
    corr = np.nan_to_num(corr, nan=0.0, posinf=0.0, neginf=0.0)
    corr = np.clip(corr, -1.0, 1.0)
    np.fill_diagonal(corr, 1.0)
    return corr


def compute_correlation_cluster_weights(
    ret_window: np.ndarray,
    raw_weights: np.ndarray,
    *,
    corr_threshold: float = 0.70,
    max_cluster_gross: float = 0.60,
) -> dict[str, Any]:
    """跨品种相关性聚类降权（Correlation Cluster De-Crowding）。

    核心逻辑：
    1) 仅在活跃仓位 |w_i| > 1e-6 上基于近期因果收益率计算相关矩阵；
    2) 以 |rho_{ij}| >= corr_threshold 建立无向图并划分连通相关性簇 C；
    3) 簇大小 k >= 2 时，按簇有效独立自由度 k_eff = 1 + (k - 1)*(1 - mean_abs_rho_C)
       计算降权乘数 sqrt(k_eff / k)，并对单簇总敞口施加 max_cluster_gross 上限，
       防止看似分散持有 4~5 只标的实则同涨同跌叠满高倍同源 Beta。
    """
    w = np.nan_to_num(np.asarray(raw_weights, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0).copy()
    n = w.size
    active_idx = [i for i in range(n) if abs(w[i]) > 1e-6]
    m = len(active_idx)
    if m == 0:
        return {
            "weights": np.zeros(n, dtype=np.float64),
            "cluster_count": 0,
            "max_cluster_size": 0,
            "effective_n_bets": 0.0,
            "mean_abs_corr": 0.0,
            "crowding_haircut_pct": 0.0,
            "clusters": [],
        }

    gross_before = float(np.sum(np.abs(w)))
    if m == 1 or ret_window.ndim != 2 or ret_window.shape[0] < 12 or ret_window.shape[1] < n:
        return {
            "weights": w,
            "cluster_count": m,
            "max_cluster_size": 1,
            "effective_n_bets": float(m),
            "mean_abs_corr": 0.0,
            "crowding_haircut_pct": 0.0,
            "clusters": [[i] for i in active_idx],
        }

    sub_ret = np.nan_to_num(ret_window[:, active_idx], nan=0.0, posinf=0.0, neginf=0.0)
    corr = _safe_abs_corr_matrix(sub_ret)
    abs_corr = np.abs(corr)
    # 带符号敞口相关性矩阵：s_i * s_j * corr[i, j]，仅同向正相关叠加风险才归为一簇，绝不错杀完美对冲多空配对
    signs = np.where(w[active_idx] >= 0.0, 1.0, -1.0)
    signed_corr = corr * np.outer(signs, signs)
    thr = max(0.35, min(0.98, float(corr_threshold)))

    # 连通分量划分同向风险叠加相关性簇
    visited = [False] * m
    clusters_local: list[list[int]] = []
    for start in range(m):
        if visited[start]:
            continue
        comp: list[int] = []
        q = deque([start])
        visited[start] = True
        while q:
            u = q.popleft()
            comp.append(u)
            for v in range(m):
                if not visited[v] and signed_corr[u, v] >= thr:
                    visited[v] = True
                    q.append(v)
        clusters_local.append(sorted(comp))

    # 簇内相关性去拥挤缩放
    for comp in clusters_local:
        k = len(comp)
        if k <= 1:
            continue
        pair_vals = [
            max(0.0, float(signed_corr[comp[a], comp[b]]))
            for a in range(k)
            for b in range(a + 1, k)
        ]
        mean_rho = float(sum(pair_vals) / max(len(pair_vals), 1))
        k_eff = 1.0 + float(k - 1) * max(0.0, 1.0 - mean_rho)
        de_crowd_scale = math.sqrt(min(1.0, k_eff / float(k)))
        for loc_i in comp:
            w[active_idx[loc_i]] *= de_crowd_scale
        # 簇总敞口预算上限（防止高相关大簇吞噬全部风险预算）
        c_gross = sum(abs(float(w[active_idx[loc_i]])) for loc_i in comp)
        cap = max(0.15, float(max_cluster_gross))
        if c_gross > cap:
            cap_scale = cap / c_gross
            for loc_i in comp:
                w[active_idx[loc_i]] *= cap_scale

    w_sub = w[active_idx]
    abs_w_sub = np.abs(w_sub)
    gross_after = float(np.sum(abs_w_sub))
    # 组合方差分母采用真实 w^T * rho * w（等价于 |w|^T * signed_corr * |w|），对冲配对风险抵消不再被错杀
    denom = float(w_sub @ corr @ w_sub)
    n_eff = (gross_after * gross_after) / max(denom, 1e-12) if gross_after > 1e-9 else 0.0

    off_diag = [abs_corr[a, b] for a in range(m) for b in range(a + 1, m)]
    mean_pair_corr = float(sum(off_diag) / len(off_diag)) if off_diag else 0.0
    haircut_pct = max(0.0, (1.0 - gross_after / max(gross_before, 1e-12)) * 100.0) if gross_before > 1e-9 else 0.0

    return {
        "weights": w,
        "cluster_count": len(clusters_local),
        "max_cluster_size": max((len(c) for c in clusters_local), default=0),
        "effective_n_bets": round(min(float(m), n_eff), 2),
        "mean_abs_corr": round(mean_pair_corr, 3),
        "crowding_haircut_pct": round(haircut_pct, 2),
        "clusters": [[active_idx[loc_i] for loc_i in comp] for comp in clusters_local],
    }


def compute_extreme_vol_deleverage_scale(
    port_ann_vol: float,
    target_vol_ann: float,
    *,
    short_long_vol_ratio: float = 1.0,
    mean_abs_corr: float = 0.0,
) -> dict[str, Any]:
    """极端波动率爆发 & 全市场相关性坍缩危机态动态减仓乘数。"""
    t_vol = max(0.05, float(target_vol_ann))
    p_vol = max(0.0, float(port_ann_vol))
    ratio = max(0.1, float(short_long_vol_ratio))
    corr_avg = max(0.0, min(1.0, float(mean_abs_corr)))

    scale = 1.0
    tail_triggered = False
    corr_crisis_triggered = False

    if ratio >= 1.75:
        tail_triggered = True
        scale *= max(0.42, 1.0 - (ratio - 1.50) * 0.45)
    elif p_vol >= t_vol * 2.1:
        tail_triggered = True
        scale *= max(0.45, (t_vol * 2.1) / max(p_vol, 1e-6))

    if corr_avg >= 0.78:
        corr_crisis_triggered = True
        scale *= max(0.70, 1.0 - (corr_avg - 0.75) * 1.1)

    return {
        "tail_scale": round(max(0.32, min(1.0, scale)), 4),
        "tail_triggered": tail_triggered,
        "corr_crisis_triggered": corr_crisis_triggered,
    }


def evaluate_execution_timing_window(
    ts: datetime | int | float | None,
    *,
    market: str = "crypto",
    is_protective_exit: bool = False,
    funding_window_minutes: int = 5,
    top_of_hour_minutes: int = 2,
) -> dict[str, Any]:
    """整点流动性枯竭插针与资金费率结算时段护栏。

    铁律：任何保护性止损、回撤熔断或强平减仓单（is_protective_exit=True）永远零延迟直通。
    """
    if is_protective_exit:
        return {
            "allow_immediate": True,
            "window_state": "PROTECTIVE_BYPASS",
            "action": "EXECUTE_IMMEDIATELY",
            "maker_offset_mult": 1.0,
            "reason_cn": "保护性平仓/止损零延迟直通，不受时段过滤限制",
            "reason_en": "Protective exit/stop executes immediately without timing deferral",
        }

    dt_utc = _to_utc_datetime(ts)
    mkt = str(market or "crypto").strip().lower()

    if mkt == "crypto":
        # 1) 永续资金费率结算插针窗口（UTC 00:00, 08:00, 16:00 ± N 分钟）
        minute_of_day = dt_utc.hour * 60 + dt_utc.minute
        funding_marks = (0, 480, 960, 1440)
        min_dist = min(abs(minute_of_day - mk) for mk in funding_marks)
        if min_dist <= max(1, int(funding_window_minutes)):
            return {
                "allow_immediate": False,
                "window_state": "CRYPTO_FUNDING_PIN_WINDOW",
                "action": "DEFER_OR_PASSIVE_MAKER",
                "maker_offset_mult": 2.2,
                "reason_cn": f"处于 UTC 资金费率结算插针高危窗（距整点 {min_dist} 分钟），避开主动吃单并加宽被动 Maker 挂单",
                "reason_en": f"Inside UTC funding settlement pin window ({min_dist}m from 00/08/16 UTC); defer aggressive entry or widen passive Maker",
            }
        # 2) 每小时整点换手流动性真空与扫损插针窗口（:58–:02，闭区间含 :02）
        tow = max(1, int(top_of_hour_minutes))
        if dt_utc.minute >= 60 - tow or dt_utc.minute <= tow:
            return {
                "allow_immediate": False,
                "window_state": "TOP_OF_HOUR_ILLIQUIDITY",
                "action": "PASSIVE_MAKER_WIDENED",
                "maker_offset_mult": 1.6,
                "reason_cn": "处于整点流动性枯竭插针窗（:58–:02），切为加宽被动 Post-Only 挂单接针",
                "reason_en": "Top-of-hour illiquidity window (:58-:02); switch to widened passive Post-Only limit",
            }
    else:
        # TradFi 美股开盘前 5 分钟（09:30–09:35 ET）及收盘竞价前 5 分钟（15:55–16:00 ET）剧烈点差震荡窗
        dt_et = _to_eastern_datetime(dt_utc)
        if dt_et.weekday() < 5:
            et_min = dt_et.hour * 60 + dt_et.minute
            if (9 * 60 + 30 <= et_min <= 9 * 60 + 35) or (15 * 60 + 55 <= et_min <= 16 * 60):
                return {
                    "allow_immediate": False,
                    "window_state": "TRADFI_AUCTION_VOL_WINDOW",
                    "action": "PASSIVE_MAKER_WIDENED",
                    "maker_offset_mult": 1.75,
                    "reason_cn": "处于美股开收盘竞价剧震窗口，非紧急单切为加宽被动限价防止滑点穿刺",
                    "reason_en": "Inside US open/close auction volatility window; route via widened passive limit",
                }

    return {
        "allow_immediate": True,
        "window_state": "NORMAL_LIQUIDITY",
        "action": "MAKER_POST_ONLY",
        "maker_offset_mult": 1.0,
        "reason_cn": "盘口流动性正常，优先使用 Post-Only 被动限价降磨损",
        "reason_en": "Normal liquidity window; prefer Post-Only passive Maker quotes",
    }


def _opt_micro_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        x = float(val)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def plan_cta_execution_slices(
    *,
    symbol: str,
    side: str,
    order_notional_usd: float,
    ref_price: float,
    bid: float | None = None,
    ask: float | None = None,
    bar_dollar_volume: float = 0.0,
    recent_vol_profile: Sequence[float] | None = None,
    market: str = "crypto",
    is_protective_exit: bool = False,
    taker_fee_bps: float = 5.0,
    maker_fee_bps: float = 2.0,
    base_maker_offset_bps: float = 1.8,
    max_participation_rate: float = 0.02,
    ts: datetime | int | float | None = None,
    microstructure_context: Mapping[str, Any] | None = None,
    execution_style: str = "standard",
    urgency: float = 0.5,
) -> dict[str, Any]:
    """智能 Maker / Post-Only 限价 + TWAP / VWAP / Almgren-Chriss 大单拆分 + L3 微结构择时与磨损节省计算器。"""
    notional_raw = _opt_micro_float(order_notional_usd)
    notional = max(0.0, notional_raw if notional_raw is not None else 0.0)
    px_raw = _opt_micro_float(ref_price)
    px = max(1e-12, px_raw if (px_raw is not None and px_raw > 0.0) else 1.0)
    side_u = "BUY" if str(side).strip().upper() in {"BUY", "LONG"} else "SELL"
    timing = evaluate_execution_timing_window(ts, market=market, is_protective_exit=is_protective_exit)

    bid_in = _opt_micro_float(bid)
    ask_in = _opt_micro_float(ask)
    eff_bid = bid_in if (bid_in is not None and bid_in > 0.0) else px * 0.9998
    eff_ask = ask_in if (ask_in is not None and ask_in > 0.0) else px * 1.0002
    if eff_ask < eff_bid:
        eff_bid, eff_ask = eff_ask, eff_bid
    mid = 0.5 * (eff_bid + eff_ask)
    half_spread_bps = max(0.5, ((eff_ask - eff_bid) / max(mid, 1e-12)) * 0.5 * 1e4)

    micro_ctx_any = microstructure_context if isinstance(microstructure_context, Mapping) else None
    explicit_tick_raw = _opt_micro_float(micro_ctx_any.get("tick_size")) if micro_ctx_any is not None else None
    explicit_tick = explicit_tick_raw if (explicit_tick_raw is not None and explicit_tick_raw > 0.0) else None
    rel_tick = explicit_tick if explicit_tick is not None else max(1e-12, px * 1e-5)
    px_decimals = _adaptive_price_decimals(explicit_tick if explicit_tick is not None else max(1e-12, px * 1e-4), ref_price=px)

    taker_fee_val = _opt_micro_float(taker_fee_bps)
    taker_fee_f = max(0.0, taker_fee_val if taker_fee_val is not None else 5.0)
    maker_fee_val = _opt_micro_float(maker_fee_bps)
    maker_fee_f = maker_fee_val if maker_fee_val is not None else 2.0

    if is_protective_exit:
        # 止损/熔断保护单不拆单、不延迟，绝不受 L3 微结构过滤影响，优先保证第一时间成交离场（微价币绝不归零）
        raw_exec_px = eff_bid * 0.9995 if side_u == "SELL" else eff_ask * 1.0005
        exec_px = _adaptive_round_positive(raw_exec_px, px_decimals)
        return {
            "symbol": str(symbol).upper(),
            "side": side_u,
            "order_mode": "PROTECTIVE_LIMIT_IOC",
            "post_only": False,
            "limit_price": exec_px,
            "slice_count": 1,
            "slices": [{"slice_idx": 1, "notional_usd": round(notional, 2), "weight": 1.0, "delay_sec": 0}],
            "timing_guard": timing,
            "microstructure_adjustment": {
                "applied": False,
                "bypassed_protective": True,
                "micro_offset_mult": 1.0,
                "micro_anchor_applied": False,
                "anchor_price": None,
                "toxic_flow_detected": False,
                "reasons": ["protective_exit_bypass"],
            },
            "expected_cost_bps": round(taker_fee_f + half_spread_bps, 2),
            "taker_baseline_cost_bps": round(taker_fee_f + half_spread_bps, 2),
            "saved_friction_bps": 0.0,
        }

    style_norm = str(execution_style or "standard").strip().lower()
    if style_norm == "adaptive_as_ofi":
        micro_ctx_a = microstructure_context if isinstance(microstructure_context, Mapping) else {}
        vpin_val = _opt_micro_float(micro_ctx_a.get("vpin_toxicity"))
        if vpin_val is None:
            vpin_val = _opt_micro_float(micro_ctx_a.get("vpin")) or 0.0
        ofi_val = _opt_micro_float(micro_ctx_a.get("ofi"))
        if ofi_val is None:
            ofi_z_val = _opt_micro_float(micro_ctx_a.get("ofi_z"))
            if ofi_z_val is None:
                ofi_z_val = _opt_micro_float(micro_ctx_a.get("ofi_zscore"))
            ofi_val = math.tanh(ofi_z_val / 2.0) if ofi_z_val is not None else 0.0

        bid_depth_val = _opt_micro_float(micro_ctx_a.get("bid_depth_usd")) or 50_000.0
        ask_depth_val = _opt_micro_float(micro_ctx_a.get("ask_depth_usd")) or 50_000.0
        tick_size_val = explicit_tick
        sigma_bps_val = _opt_micro_float(micro_ctx_a.get("sigma_bps")) or 15.0
        sigma_bar_val = _opt_micro_float(micro_ctx_a.get("sigma_bar")) or max(1e-4, sigma_bps_val * 1e-4)
        rem_ratio_val = _opt_micro_float(micro_ctx_a.get("remaining_ratio"))
        if rem_ratio_val is None:
            rem_ratio_val = 1.0
        elapsed_raw = _opt_micro_float(micro_ctx_a.get("elapsed_steps"))
        elapsed_val = max(0, int(elapsed_raw)) if elapsed_raw is not None else 0
        queue_ahead_val = _opt_micro_float(micro_ctx_a.get("queue_ahead_usd"))
        explicit_horizon_val = _opt_micro_float(micro_ctx_a.get("horizon_steps"))

        bar_dv_raw = _opt_micro_float(bar_dollar_volume)
        bar_dv_a = max(0.0, bar_dv_raw if bar_dv_raw is not None else 0.0)
        part_rate_raw = _opt_micro_float(max_participation_rate)
        part_rate_f = max(1e-4, part_rate_raw if part_rate_raw is not None else 0.02)
        max_slice_usd_a = max(250.0, bar_dv_a * part_rate_f) if bar_dv_a > 0.0 else 2500.0
        k_init_a = (
            1
            if notional <= max_slice_usd_a
            else min(12, max(2, int(math.ceil(notional / max(max_slice_usd_a, 1.0)))))
        )
        urg_val = _opt_micro_float(urgency)
        urg_f = min(1.0, max(0.0, urg_val if urg_val is not None else 0.5))
        ac_sched = compute_almgren_chriss_schedule(
            notional,
            k_init_a,
            sigma_bar=sigma_bar_val,
            urgency=urg_f,
            max_slice_notional_usd=max_slice_usd_a,
        )
        k_slices_a = int(ac_sched["n_slices"])
        ac_notionals = list(ac_sched["slice_notionals"])
        ac_weights = list(ac_sched["slice_weights"])

        step_delay = 45 if str(market or "crypto").strip().lower() == "crypto" else 60
        slices_a: list[dict[str, Any]] = [
            {
                "slice_idx": idx_s + 1,
                "notional_usd": float(ac_notionals[idx_s]),
                "weight": round(float(ac_weights[idx_s]), 4),
                "delay_sec": idx_s * step_delay,
            }
            for idx_s in range(k_slices_a)
        ]

        quote_horizon = (
            max(1, int(explicit_horizon_val))
            if (explicit_horizon_val is not None and explicit_horizon_val >= 1.0)
            else max(6, k_slices_a)
        )
        quote = compute_adaptive_maker_quote(
            side=side_u,
            bid=eff_bid,
            ask=eff_ask,
            bid_depth_usd=bid_depth_val,
            ask_depth_usd=ask_depth_val,
            tick_size=tick_size_val,
            ofi=ofi_val,
            vpin=vpin_val,
            sigma_bps=sigma_bps_val,
            remaining_ratio=rem_ratio_val,
            elapsed_steps=elapsed_val,
            horizon_steps=quote_horizon,
            urgency=urg_f,
            queue_ahead_usd=queue_ahead_val,
            is_protective_exit=False,
        )
        quote = dict(quote)
        quote["reasons"] = list(quote.get("reasons") or [])
        quote_action = str(quote["action"])
        is_cross = quote_action == "CROSS_IOC"
        post_only_flag = (not is_cross) and bool(quote["post_only"])
        adaptive_limit_px = float(quote["limit_price"])
        adaptive_offset_mult = 1.0

        # 消费时段护栏：高危资金费率结算/整点插针/美股竞价窗内禁止 CROSS_IOC 与 IMPROVE_TICK，强制退守被动挂单
        timing_restricted = not bool(timing.get("allow_immediate", True))
        if timing_restricted:
            adaptive_offset_mult = max(1.0, float(timing.get("maker_offset_mult") or 1.6))
            eff_guard_bps = max(0.6, float(base_maker_offset_bps) * adaptive_offset_mult)
            guard_step = tick_size_val if tick_size_val is not None else max(1e-12, px * 1e-4)
            is_cross = False
            post_only_flag = True
            quote_action = "STEP_BACK_DEFENSIVE"
            quote["action"] = "STEP_BACK_DEFENSIVE"
            quote["post_only"] = True
            win_tag = str(timing.get("window_state") or "RESTRICTED_WINDOW")
            guard_reason = f"timing_window_guard:{win_tag}"
            if guard_reason not in quote["reasons"]:
                quote["reasons"].append(guard_reason)
            if side_u == "BUY":
                defensive_raw = min(eff_bid - guard_step, px * (1.0 - eff_guard_bps * 1e-4))
                if defensive_raw <= 0.0:
                    defensive_raw = eff_bid * (1.0 - min(0.02, eff_guard_bps * 1e-4))
                cand_px = min(adaptive_limit_px, defensive_raw) if adaptive_limit_px < eff_bid else defensive_raw
            else:
                defensive_raw = max(eff_ask + guard_step, px * (1.0 + eff_guard_bps * 1e-4))
                cand_px = max(adaptive_limit_px, defensive_raw) if adaptive_limit_px > eff_ask else defensive_raw
            adaptive_limit_px = _adaptive_round_post_only_safe(
                cand_px,
                side_u=side_u,
                bid_f=eff_bid,
                ask_f=eff_ask,
                decimals=px_decimals,
                explicit_tick=tick_size_val,
            )
            quote["limit_price"] = adaptive_limit_px

        # 非 CROSS_IOC 强制二次校验 Post-Only 绝不跨盘口铁律（自适应微价精度与显式 tick 网格）
        if post_only_flag:
            if (side_u == "BUY" and (adaptive_limit_px >= eff_ask or adaptive_limit_px <= 0.0)) or (
                side_u == "SELL" and adaptive_limit_px <= eff_bid
            ):
                fallback_raw = (
                    min(eff_bid, eff_ask - rel_tick)
                    if side_u == "BUY"
                    else max(eff_ask, eff_bid + rel_tick)
                )
                adaptive_limit_px = _adaptive_round_post_only_safe(
                    fallback_raw,
                    side_u=side_u,
                    bid_f=eff_bid,
                    ask_f=eff_ask,
                    decimals=px_decimals,
                    explicit_tick=tick_size_val,
                )
                quote["limit_price"] = adaptive_limit_px

        if is_cross:
            order_mode_a = "ADAPTIVE_CROSS_IOC"
        elif k_slices_a > 1:
            order_mode_a = "ADAPTIVE_AS_OFI_SLICED"
        else:
            order_mode_a = "ADAPTIVE_AS_OFI_MAKER"

        part_ratio_a = (notional / max(bar_dv_a, notional, 5000.0)) if bar_dv_a > 0.0 else min(1.0, notional / 25_000.0)
        full_impact_a = 8.0 * math.sqrt(max(0.0, part_ratio_a))
        weight_hhi = sum(float(w) * float(w) for w in ac_weights) if ac_weights else 1.0
        sliced_impact_a = full_impact_a * math.sqrt(max(1e-6, weight_hhi))
        taker_cost_a = taker_fee_f + half_spread_bps + full_impact_a
        if is_cross:
            expected_cost_a = taker_fee_f + half_spread_bps + sliced_impact_a
        else:
            expected_cost_a = maker_fee_f - 0.40 * half_spread_bps + sliced_impact_a
        # 真实带符号省磨损（绝不谎报保底 0.5 bps）
        saved_bps_a = taker_cost_a - expected_cost_a

        return {
            "symbol": str(symbol).upper(),
            "side": side_u,
            "order_mode": order_mode_a,
            "post_only": post_only_flag,
            "limit_price": adaptive_limit_px,
            "slice_count": k_slices_a,
            "slices": slices_a,
            "timing_guard": timing,
            "microstructure_adjustment": {
                "applied": True,
                "bypassed_protective": False,
                "micro_offset_mult": round(adaptive_offset_mult, 4),
                "micro_anchor_applied": False,
                "anchor_price": None,
                "toxic_flow_detected": bool(quote["toxic_flow_detected"]),
                "reasons": list(quote["reasons"]),
            },
            "adaptive_policy": {
                "execution_style": "adaptive_as_ofi",
                "urgency": round(urg_f, 4),
                "quote": quote,
                "schedule": ac_sched,
            },
            "expected_cost_bps": round(expected_cost_a, 2),
            "taker_baseline_cost_bps": round(taker_cost_a, 2),
            "saved_friction_bps": round(saved_bps_a, 2),
        }

    # 非紧急单：结合时段护栏与 L3 快微结构上下文生成绝不跨盘口的 Post-Only Maker 被动挂单价
    micro_offset_mult = 1.0
    micro_anchor_applied = False
    anchor_used: float | None = None
    micro_reasons: list[str] = []
    micro_ctx = micro_ctx_any

    if micro_ctx is not None:
        vpin = _opt_micro_float(micro_ctx.get("vpin_toxicity")) or 0.0
        ofi_z = _opt_micro_float(micro_ctx.get("ofi_z"))
        if ofi_z is None:
            ofi_z = _opt_micro_float(micro_ctx.get("ofi_zscore")) or 0.0
        sweep_detected = bool(micro_ctx.get("sweep_detected", False))

        if vpin >= 0.65:
            micro_offset_mult += min(0.80, 0.35 + (vpin - 0.65) * 1.5)
            micro_reasons.append("high_vpin_toxicity")
        if (side_u == "BUY" and ofi_z <= -1.5) or (side_u == "SELL" and ofi_z >= 1.5):
            micro_offset_mult += min(0.70, 0.30 + (abs(ofi_z) - 1.5) * 0.25)
            micro_reasons.append("adverse_ofi_imbalance")
        if sweep_detected:
            micro_offset_mult += 0.45
            micro_reasons.append("stop_sweep_detected")
        micro_offset_mult = round(min(2.5, max(1.0, micro_offset_mult)), 4)

    offset_mult = float(timing.get("maker_offset_mult") or 1.0)
    eff_offset_bps = max(0.6, float(base_maker_offset_bps) * offset_mult * micro_offset_mult)
    # 按显式 tick_size 或相对步长（绝不用 1e-6 硬下限把微价币算出负数买价）
    tick_guard = explicit_tick if (explicit_tick is not None and eff_ask > explicit_tick) else max(1e-12, px * 1e-5)
    buy_cap = min(eff_bid, eff_ask - tick_guard)
    if buy_cap <= 0.0:
        buy_cap = max(1e-12, eff_ask * 0.9999)
    sell_floor = max(eff_ask, eff_bid + tick_guard)
    if side_u == "BUY":
        raw_lim = px * (1.0 - eff_offset_bps * 1e-4)
        limit_price = min(buy_cap, raw_lim)
    else:
        raw_lim = px * (1.0 + eff_offset_bps * 1e-4)
        limit_price = max(sell_floor, raw_lim)

    # Footprint 价值区支撑/阻力锚定（<= 45 bps 内向价值区靠拢，严守 Post-Only 绝不跨盘口）
    if micro_ctx is not None:
        fp_val = _opt_micro_float(micro_ctx.get("footprint_val"))
        fp_vah = _opt_micro_float(micro_ctx.get("footprint_vah"))
        fp_poc = _opt_micro_float(micro_ctx.get("footprint_poc"))
        if side_u == "BUY":
            cands = [
                lvl
                for lvl in (fp_val, fp_poc)
                if lvl is not None and 0.0 < lvl < px and ((px - lvl) / px) * 1e4 <= 45.0
            ]
            if cands:
                best_anchor = max(cands)
                if best_anchor < limit_price:
                    limit_price = min(buy_cap, best_anchor)
                    micro_anchor_applied = True
                    anchor_used = _adaptive_round_positive(best_anchor, px_decimals)
                    micro_reasons.append("footprint_support_anchor")
        else:
            cands = [
                lvl
                for lvl in (fp_vah, fp_poc)
                if lvl is not None and lvl > px and ((lvl - px) / px) * 1e4 <= 45.0
            ]
            if cands:
                best_anchor = min(cands)
                if best_anchor > limit_price:
                    limit_price = max(sell_floor, best_anchor)
                    micro_anchor_applied = True
                    anchor_used = _adaptive_round_positive(best_anchor, px_decimals)
                    micro_reasons.append("footprint_resistance_anchor")

    # 最终二次校验 Post-Only 铁律与自适应微价精度（严格 > 0 且不跨盘口）
    if side_u == "BUY":
        limit_price = _adaptive_round_post_only_safe(
            min(buy_cap, limit_price),
            side_u="BUY",
            bid_f=eff_bid,
            ask_f=eff_ask,
            decimals=px_decimals,
            explicit_tick=explicit_tick,
        )
    else:
        limit_price = _adaptive_round_post_only_safe(
            max(sell_floor, limit_price),
            side_u="SELL",
            bid_f=eff_bid,
            ask_f=eff_ask,
            decimals=px_decimals,
            explicit_tick=explicit_tick,
        )

    micro_diag = {
        "applied": bool(micro_ctx is not None and (micro_offset_mult > 1.0 or micro_anchor_applied)),
        "bypassed_protective": False,
        "micro_offset_mult": micro_offset_mult,
        "micro_anchor_applied": micro_anchor_applied,
        "anchor_price": anchor_used,
        "toxic_flow_detected": micro_offset_mult > 1.0,
        "reasons": micro_reasons,
    }

    # TWAP / VWAP 大单拆分逻辑（参与度上限约束）
    bar_dv_raw2 = _opt_micro_float(bar_dollar_volume)
    bar_dv = max(0.0, bar_dv_raw2 if bar_dv_raw2 is not None else 0.0)
    part_rate_raw2 = _opt_micro_float(max_participation_rate)
    part_rate_f2 = max(1e-4, part_rate_raw2 if part_rate_raw2 is not None else 0.02)
    max_slice_usd = max(250.0, bar_dv * part_rate_f2) if bar_dv > 0.0 else 2500.0
    k_slices = 1 if notional <= max_slice_usd else min(12, max(2, int(math.ceil(notional / max(max_slice_usd, 1.0)))))

    profile_clean = [max(1e-6, float(v)) for v in (recent_vol_profile or []) if (_opt_micro_float(v) or 0.0) > 0.0]
    if k_slices == 1:
        order_mode = "MAKER_POST_ONLY"
        slice_weights = [1.0]
    elif len(profile_clean) >= k_slices:
        order_mode = "VWAP_MAKER_SLICED"
        tail_prof = profile_clean[-k_slices:]
        tot_p = max(1e-9, sum(tail_prof))
        slice_weights = [p / tot_p for p in tail_prof]
    else:
        order_mode = "TWAP_MAKER_SLICED"
        slice_weights = [1.0 / float(k_slices)] * k_slices

    slices: list[dict[str, Any]] = []
    running = 0.0
    for idx_s, w_s in enumerate(slice_weights):
        if idx_s == len(slice_weights) - 1:
            part_usd = round(max(0.0, notional - running), 2)
        else:
            part_usd = round(notional * w_s, 2)
            running += part_usd
        slices.append(
            {
                "slice_idx": idx_s + 1,
                "notional_usd": part_usd,
                "weight": round(w_s, 4),
                "delay_sec": idx_s * (45 if str(market or "crypto").strip().lower() == "crypto" else 60),
            }
        )

    # 确定性执行磨损节省估计（真实带符号 taker - maker，绝不谎报保底 0.5 bps）
    part_ratio = (notional / max(bar_dv, notional, 5000.0)) if bar_dv > 0.0 else min(1.0, notional / 25_000.0)
    full_impact_bps = 8.0 * math.sqrt(max(0.0, part_ratio))
    sliced_impact_bps = full_impact_bps / math.sqrt(float(k_slices))
    taker_cost_bps = taker_fee_f + half_spread_bps + full_impact_bps
    maker_cost_bps = maker_fee_f - 0.40 * half_spread_bps + sliced_impact_bps
    saved_bps = taker_cost_bps - maker_cost_bps

    return {
        "symbol": str(symbol).upper(),
        "side": side_u,
        "order_mode": order_mode,
        "post_only": True,
        "limit_price": limit_price,
        "slice_count": k_slices,
        "slices": slices,
        "timing_guard": timing,
        "microstructure_adjustment": micro_diag,
        "expected_cost_bps": round(maker_cost_bps, 2),
        "taker_baseline_cost_bps": round(taker_cost_bps, 2),
        "saved_friction_bps": round(saved_bps, 2),
    }


__all__ = [
    "compute_correlation_cluster_weights",
    "compute_extreme_vol_deleverage_scale",
    "evaluate_execution_timing_window",
    "plan_cta_execution_slices",
]
