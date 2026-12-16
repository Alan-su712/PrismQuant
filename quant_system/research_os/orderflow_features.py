"""扩展版 Order-Flow Volume Profile 与严格防前视 Method Contract 树模型特征筛查引擎。

核心原则：
1. Volume Profile 不仅按价位统计成交量，还拆分主动买/卖成交额（buy_notional / sell_notional）、
   净 Delta、成交笔数（buy_count / sell_count）、价位停留时长（duration_bars）、POC / VAH / VAL 价值区，
   并自动标注整数关口止损聚集簇（round_level_clusters）。
2. Tree Model Research 严格执行 Method Contract：
   - TimeSeriesSplit with explicit Embargo（训练集与验证集硬隔离，严禁标签窗口重叠泄漏）
   - No shuffle / No random split
   - No full-sample standardization（每折仅用训练集统计量做剪裁/标准化）
   - Permutation Importance（验证折置换重要度）+ 1D PDP 边际曲线
   - 明确声明：Research outputs are not trading signals
"""

from __future__ import annotations

import math
from typing import Any, Sequence

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor

FEATURE_CATALOG: list[dict[str, str]] = [
    {"id": "ret_1", "name_cn": "单期对数收益", "name_en": "1-Bar Log Return", "group": "price"},
    {"id": "ret_5", "name_cn": "5 期动量收益", "name_en": "5-Bar Momentum", "group": "price"},
    {"id": "ret_20", "name_cn": "20 期趋势收益", "name_en": "20-Bar Trend", "group": "price"},
    {"id": "rv_14", "name_cn": "14 期已实现波动率", "name_en": "Realized Vol (14)", "group": "volatility"},
    {"id": "parkinson_vol", "name_cn": "Parkinson 高低振幅波动", "name_en": "Parkinson Vol", "group": "volatility"},
    {"id": "trade_count_z", "name_cn": "活跃成交笔数 Z-Score", "name_en": "Trade Count Z", "group": "orderflow"},
    {"id": "buy_ratio", "name_cn": "主动买单成交占比", "name_en": "Taker Buy Ratio", "group": "orderflow"},
    {"id": "orderflow_imbalance", "name_cn": "订单流净失衡 (OFI)", "name_en": "Order-Flow Imbalance", "group": "orderflow"},
    {"id": "vwap_dist", "name_cn": "相对滚动 VWAP 偏离", "name_en": "Rolling VWAP Dist", "group": "orderflow"},
    {"id": "volume_z", "name_cn": "量能脉冲 Z-Score", "name_en": "Volume Impulse Z", "group": "orderflow"},
    {"id": "np_entropy", "name_cn": "收益分布滚动香农熵", "name_en": "Return Shannon Entropy", "group": "microstructure"},
    {"id": "buy_notional_duration", "name_cn": "主动买额 × 价位驻留强度", "name_en": "Buy Notional Duration", "group": "microstructure"},
    {"id": "kaufman_er", "name_cn": "Kaufman 趋势效率比", "name_en": "Kaufman Efficiency Ratio", "group": "microstructure"},
    {"id": "amihud_illiq", "name_cn": "Amihud 流动性冲击", "name_en": "Amihud Illiquidity", "group": "microstructure"},
    {"id": "oi_change_z", "name_cn": "持仓量 OI 异动脉冲", "name_en": "Open Interest Change Z", "group": "derivatives"},
    {"id": "funding_pressure", "name_cn": "资金费率拥挤度", "name_en": "Funding Rate Crowding", "group": "derivatives"},
    {"id": "taker_ls_z", "name_cn": "主动买卖多空比 Z", "name_en": "Taker Buy/Sell Ratio Z", "group": "derivatives"},
]


def _rolling_mean(x: np.ndarray, w: int) -> np.ndarray:
    """滚动均值（O(n) 前缀和实现，语义与原逐窗口实现逐位一致）。

    原始实现用 Python 循环逐窗口累加；这里改用前缀和一次算完，避免 n*w 级
    解释器开销。NaN 仍按原语义视作 0 参与累加（nan_to_num），分母为窗口长度。
    """
    n = x.size
    out = np.full(n, np.nan, dtype=np.float64)
    if n == 0 or w <= 0:
        return out
    cs = np.cumsum(np.insert(np.nan_to_num(x, nan=0.0), 0, 0.0))
    idx = np.arange(n)
    lo = np.maximum(0, idx - w + 1)
    counts = (idx - lo + 1).astype(np.float64)
    out[:] = (cs[idx + 1] - cs[lo]) / counts
    return out


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return float(default)
    try:
        out = float(val)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(out):
        return float(default)
    return out


def _causal_rolling_positive_median(arr: np.ndarray, window: int = 60, fallback: float = 1.0) -> np.ndarray:
    """严格因果滚动正值中位数（每个位置 i 仅使用 [max(0, i-window+1)..i]，零前视泄漏）。"""
    n = arr.size
    out = np.empty(n, dtype=np.float64)
    w = max(2, int(window))
    last_med = float(fallback)
    for i in range(n):
        lo = max(0, i - w + 1)
        seg = arr[lo : i + 1]
        pos = seg[seg > 0]
        if pos.size > 0:
            last_med = float(np.median(pos))
        out[i] = last_med
    return out


def _parse_clean_ohlcv(candles: Sequence[dict[str, Any]]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """安全解析 OHLCV 序列，过滤 NaN / 非有限值 / 非正价格，防止上游坏点污染特征矩阵。"""
    n = len(candles)
    o = np.empty(n, dtype=np.float64)
    h = np.empty(n, dtype=np.float64)
    l = np.empty(n, dtype=np.float64)
    c = np.empty(n, dtype=np.float64)
    v = np.empty(n, dtype=np.float64)
    last_close = 1.0
    for i, bar in enumerate(candles):
        c_raw = _safe_float(bar.get("c"), last_close)
        c_val = c_raw if c_raw > 0.0 else last_close
        o_raw = _safe_float(bar.get("o"), c_val)
        o_val = o_raw if o_raw > 0.0 else c_val
        h_raw = _safe_float(bar.get("h"), c_val)
        h_val = h_raw if h_raw > 0.0 else c_val
        l_raw = _safe_float(bar.get("l"), c_val)
        l_val = l_raw if l_raw > 0.0 else c_val
        v_raw = _safe_float(bar.get("v"), 0.0)
        c[i] = max(c_val, 1e-12)
        o[i] = max(o_val, 1e-12)
        h[i] = max(h_val, o_val, c_val, 1e-12)
        l[i] = max(min(l_val, o_val, c_val), 1e-12)
        v[i] = max(v_raw, 0.0)
        last_close = c_val
    return o, h, l, c, v


def _rolling_std(x: np.ndarray, w: int) -> np.ndarray:
    """滚动总体标准差（滑动窗口视图 + 向量化归约，NaN 统一 nan_to_num 清洗）。"""
    clean = np.nan_to_num(np.asarray(x, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    n = clean.size
    out = np.zeros(n, dtype=np.float64)
    w = max(2, int(w))
    if n == 0:
        return out
    head = min(n, w - 1)  # 头部不足窗口长度，逐元素精确计算（最多 w-1 个）
    for i in range(head):
        seg = clean[: i + 1]
        out[i] = float(np.std(seg)) if seg.size > 1 else 0.0
    if n >= w:
        windows = np.lib.stride_tricks.sliding_window_view(clean, w)
        out[w - 1 :] = np.std(windows, axis=1)
    return out


def _rolling_z(x: np.ndarray, w: int = 20) -> np.ndarray:
    mu = _rolling_mean(x, w)
    sd = _rolling_std(x, w)
    z = np.zeros_like(x, dtype=np.float64)
    np.divide(x - mu, sd, out=z, where=sd > 1e-12)
    return np.clip(np.nan_to_num(z, nan=0.0, posinf=0.0, neginf=0.0), -5.0, 5.0)


def _rolling_shannon_entropy(ret: np.ndarray, w: int = 20, bins: int = 6) -> np.ndarray:
    """滚动香农熵（归一化到 [0,1]）。

    逐窗口直方图改为：先清洗非有限值，再取每窗最小/最大值把值映射到桶索引，用
    np.add.at 一次性累加，得到与 np.histogram 相同的计数（首 3 个样本始终返回 1.0，
    即使 w <= 3 也不覆盖 out[:3]；退化窗口——全等值——熵为 0）。
    """
    clean = np.nan_to_num(np.asarray(ret, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    n = clean.size
    out = np.zeros(n, dtype=np.float64)
    w = max(1, int(w))
    bins = max(1, int(bins))
    max_ent = math.log(bins) if bins > 1 else 1.0
    out[: min(n, 3)] = 1.0
    head = min(n, w - 1)
    for i in range(3, head):  # 头部不足窗口长度，逐窗口精确计算
        seg = clean[: i + 1]
        if float(np.max(seg) - np.min(seg)) <= 1e-12:
            out[i] = 0.0
            continue
        hist, _ = np.histogram(seg, bins=bins)
        probs = hist / float(np.sum(hist))
        probs = probs[probs > 0]
        out[i] = -float(np.sum(probs * np.log(probs))) / max_ent
    start = max(3, w - 1)
    if n >= w and n > start:
        windows = np.lib.stride_tricks.sliding_window_view(clean, w)
        offset = start - (w - 1)
        windows = windows[offset:]
        m = windows.shape[0]
        mn = windows.min(axis=1)
        mx = windows.max(axis=1)
        span = mx - mn
        degenerate = span <= 1e-12
        safe_span = np.where(degenerate, 1.0, span)
        x = (windows - mn[:, None]) / safe_span[:, None]
        idx = np.floor(x * bins).astype(np.int64)
        np.clip(idx, 0, bins - 1, out=idx)
        counts = np.zeros((m, bins), dtype=np.float64)
        row_idx = np.arange(m)[:, None]
        np.add.at(counts, (row_idx, idx), 1.0)
        probs = counts / float(w)
        with np.errstate(divide="ignore", invalid="ignore"):
            ent = -np.sum(np.where(probs > 0, probs * np.log(probs), 0.0), axis=1) / max_ent
        ent[degenerate] = 0.0
        out[start:] = ent
    return out


def _estimate_taker_split(candles: Sequence[dict[str, Any]]) -> tuple[np.ndarray, np.ndarray, np.ndarray, str]:
    """拆分每根 K 线的主动买量/主动卖量与成交笔数；逐 bar 严格因果判定，零全局前视泄漏。"""
    o, h, l, c, vol = _parse_clean_ohlcv(candles)
    n_bars = len(candles)

    # 先预计算纯因果 BVC/CLV 拆分作为无真实 tbv 时的逐 bar 兜底
    hl = np.maximum(h - l, 1e-12)
    clv = np.clip((c - l) / hl, 0.05, 0.95)
    body = np.clip(0.5 + 0.45 * np.tanh((c - o) / hl * 2.2), 0.05, 0.95)
    buy_frac = 0.6 * clv + 0.4 * body
    buy_vol_bvc = vol * buy_frac

    buy_vol = np.empty(n_bars, dtype=np.float64)
    exact_cnt = 0
    pos_vol_cnt = 0
    for i, x in enumerate(candles):
        if vol[i] > 0.0:
            pos_vol_cnt += 1
        raw_tbv = x.get("tbv") if x.get("tbv") is not None else x.get("taker_buy_vol")
        tbv_val = _safe_float(raw_tbv, -1.0) if raw_tbv is not None else -1.0
        if tbv_val > 0.0:
            buy_vol[i] = max(0.0, min(vol[i], tbv_val))
            exact_cnt += 1
        else:
            buy_vol[i] = buy_vol_bvc[i]

    if exact_cnt == 0:
        mode = "bvc_ohlcv"
    elif pos_vol_cnt > 0 and exact_cnt >= pos_vol_cnt:
        mode = "taker_exact"
    else:
        mode = "hybrid_taker_bvc"

    sell_vol = np.maximum(0.0, vol - buy_vol)

    # 成交笔数同样逐 bar 严格因果判定：当期有真实 n/trades > 0 用真实值，否则用因果滚动代理，杜绝 OOS 出现 trades 回溯改变 IS
    med_v = _causal_rolling_positive_median(vol, window=60, fallback=1.0)
    hl_pct = (h - l) / np.maximum(c, 1e-12)
    med_hl = _causal_rolling_positive_median(hl_pct, window=60, fallback=1e-3)
    trade_cnt_proxy = np.maximum(
        1.0,
        np.round(
            40.0
            * np.sqrt(np.maximum(vol / np.maximum(med_v, 1e-12), 0.05))
            * (0.6 + 0.4 * hl_pct / np.maximum(med_hl, 1e-12))
        ),
    )
    trade_cnt = np.empty(n_bars, dtype=np.float64)
    for i, x in enumerate(candles):
        raw_n = x.get("n") if x.get("n") is not None else x.get("trades")
        n_val = _safe_float(raw_n, 0.0) if raw_n is not None else 0.0
        if n_val > 0.0:
            trade_cnt[i] = max(1.0, n_val)
        else:
            trade_cnt[i] = trade_cnt_proxy[i]

    return buy_vol, sell_vol, trade_cnt, mode


def extract_microstructure_features(candles: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """提取全套基础字段与 14 维微观结构/订单流特征矩阵（完全因果，零前视泄漏）。"""
    n = len(candles)
    ts = np.array([int(_safe_float(bar.get("t"), 0.0)) for bar in candles], dtype=np.int64)
    o, h, l, c, v = _parse_clean_ohlcv(candles)
    tp = (h + l + c) / 3.0

    buy_vol, sell_vol, trade_cnt, split_mode = _estimate_taker_split(candles)
    buy_notional = buy_vol * tp
    sell_notional = sell_vol * tp
    total_notional = np.maximum(buy_notional + sell_notional, 1e-9)

    ret_1 = np.zeros(n, dtype=np.float64)
    if n > 1:
        ret_1[1:] = np.log(c[1:] / c[:-1])
    ret_5 = np.zeros(n, dtype=np.float64)
    if n > 5:
        ret_5[5:] = np.log(c[5:] / c[:-5])
    ret_20 = np.zeros(n, dtype=np.float64)
    if n > 20:
        ret_20[20:] = np.log(c[20:] / c[:-20])

    rv_14 = _rolling_std(ret_1, 14)
    hl_log = np.log(np.maximum(h, l) / np.maximum(np.minimum(h, l), 1e-12))
    parkinson_vol = np.sqrt(np.maximum(_rolling_mean(hl_log * hl_log, 14), 0.0) / (4.0 * math.log(2.0)))

    # 滚动 20 期 VWAP
    pv = tp * np.maximum(v, 1e-9)
    roll_pv = _rolling_mean(pv, 20) * 20.0
    roll_v = np.maximum(_rolling_mean(np.maximum(v, 1e-9), 20) * 20.0, 1e-9)
    vwap = roll_pv / roll_v
    vwap_dist = (c - vwap) / np.maximum(vwap, 1e-12)

    buy_ratio = buy_vol / np.maximum(v, 1e-9)
    orderflow_imbalance = (buy_notional - sell_notional) / total_notional
    volume_z = _rolling_z(np.log1p(v), 20)
    trade_count_z = _rolling_z(np.log1p(trade_cnt), 20)
    np_entropy = _rolling_shannon_entropy(ret_1, w=20, bins=6)

    # 价格驻留 × 主动买额强度：价位贴近滚动均值且主动买额抬升时读数走高
    price_stay = np.exp(-np.abs(_rolling_z(c, 20)))
    buy_notional_duration = _rolling_z(np.log1p(buy_notional) * price_stay, 20)

    # Kaufman Efficiency Ratio (10)
    kaufman_er = np.zeros(n, dtype=np.float64)
    abs_dc = np.abs(np.diff(c, prepend=c[0]))
    for i in range(n):
        lo = max(0, i - 10)
        denom = float(np.sum(abs_dc[lo + 1 : i + 1]))
        kaufman_er[i] = abs(c[i] - c[lo]) / denom if denom > 1e-12 else 0.0

    # Amihud Illiquidity (log scaled)
    amihud_raw = np.abs(ret_1) / np.maximum(total_notional, 1.0)
    amihud_illiq = _rolling_z(np.log1p(amihud_raw * 1e9), 20)

    # 真实衍生品微结构字段（持仓量 OI 变化、资金费率拥挤度、主动买卖多空比）
    oi_arr = np.array([max(0.0, _safe_float(x.get("oi"), 0.0)) for x in candles], dtype=np.float64)
    oi_chg = np.zeros(n, dtype=np.float64)
    if n > 1:
        prev_oi = oi_arr[:-1]
        cur_oi = oi_arr[1:]
        mask_oi = (prev_oi > 1e-9) & (cur_oi > 1e-9)
        np.divide(cur_oi - prev_oi, prev_oi, out=oi_chg[1:], where=mask_oi)
    oi_change_z = _rolling_z(oi_chg, 20)

    funding_arr = np.array([_safe_float(x.get("funding_rate"), 0.0) for x in candles], dtype=np.float64)
    funding_pressure = np.clip(funding_arr * 1e4, -30.0, 30.0)  # bps

    ls_arr = np.array([max(0.05, _safe_float(x.get("taker_ls_ratio"), 1.0)) for x in candles], dtype=np.float64)
    taker_ls_z = _rolling_z(np.log(ls_arr), 20)

    quote_vol = np.array(
        [max(0.0, _safe_float(x.get("qv"), v[i] * c[i])) for i, x in enumerate(candles)],
        dtype=np.float64,
    )

    fields: dict[str, np.ndarray] = {
        "open": o,
        "high": h,
        "low": l,
        "close": c,
        "volume": v,
        "quote_vol": quote_vol,
        "vwap": vwap,
        "trade_count": trade_cnt,
        "buy_vol": buy_vol,
        "sell_vol": sell_vol,
        "buy_notional": buy_notional,
        "sell_notional": sell_notional,
        "oi": oi_arr,
        "oi_change": oi_chg,
        "oi_change_z": oi_change_z,
        "funding_rate": funding_arr,
        "funding_pressure": funding_pressure,
        "taker_ls_ratio": ls_arr,
        "taker_ls_z": taker_ls_z,
        "ret_1": ret_1,
        "ret_5": ret_5,
        "ret_20": ret_20,
        "rv_14": rv_14,
        "parkinson_vol": parkinson_vol,
        "trade_count_z": trade_count_z,
        "buy_ratio": buy_ratio,
        "orderflow_imbalance": orderflow_imbalance,
        "vwap_dist": vwap_dist,
        "volume_z": volume_z,
        "np_entropy": np_entropy,
        "buy_notional_duration": buy_notional_duration,
        "kaufman_er": kaufman_er,
        "amihud_illiq": amihud_illiq,
    }
    return {
        "ts": ts,
        "count": n,
        "orderflow_mode": split_mode,
        "fields": fields,
    }


def _detect_round_step(price: float) -> float:
    if price >= 10000:
        return 500.0
    if price >= 1000:
        return 50.0
    if price >= 100:
        return 5.0
    if price >= 10:
        return 1.0
    if price >= 1:
        return 0.1
    return 0.01


def compute_extended_volume_profile(
    candles: Sequence[dict[str, Any]],
    *,
    num_bins: int = 28,
    value_area_pct: float = 0.70,
) -> dict[str, Any]:
    """计算扩展版 Order-Flow Volume Profile：按价格分桶统计主动买卖额、净 Delta、笔数、停留根数、POC/VAH/VAL 与整数止损簇。"""
    n = len(candles)
    if n < 5:
        return {"ok": False, "error": "K 线数量不足，无法构造扩展 Volume Profile", "bins": []}

    extracted = extract_microstructure_features(candles)
    f = extracted["fields"]
    highs = f["high"]
    lows = f["low"]
    closes = f["close"]
    buy_vol = f["buy_vol"]
    sell_vol = f["sell_vol"]
    buy_notional = f["buy_notional"]
    sell_notional = f["sell_notional"]
    trade_cnt = f["trade_count"]

    p_min = float(np.min(lows))
    p_max = float(np.max(highs))
    if p_max <= p_min:
        p_max = p_min * 1.01 + 1e-6

    k_bins = max(12, min(48, int(num_bins)))
    edges = np.linspace(p_min, p_max, k_bins + 1)
    bin_buy_not = np.zeros(k_bins, dtype=np.float64)
    bin_sell_not = np.zeros(k_bins, dtype=np.float64)
    bin_vol = np.zeros(k_bins, dtype=np.float64)
    bin_buy_cnt = np.zeros(k_bins, dtype=np.float64)
    bin_sell_cnt = np.zeros(k_bins, dtype=np.float64)
    bin_dur = np.zeros(k_bins, dtype=np.int32)

    for i in range(n):
        lo_i = float(lows[i])
        hi_i = float(highs[i])
        b_start = max(0, min(k_bins - 1, int(np.searchsorted(edges, lo_i, side="right") - 1)))
        b_end = max(0, min(k_bins - 1, int(np.searchsorted(edges, hi_i, side="right") - 1)))
        span_bins = max(1, b_end - b_start + 1)
        tot_v_i = float(buy_vol[i] + sell_vol[i])
        bf = float(buy_vol[i] / tot_v_i) if tot_v_i > 1e-12 else 0.5
        b_cnt_i = float(trade_cnt[i]) * bf
        s_cnt_i = float(trade_cnt[i]) * (1.0 - bf)

        # 按每桶与该根 K 线区间重合权重分配（若单桶则 100% 落入）
        if span_bins == 1:
            bin_buy_not[b_start] += float(buy_notional[i])
            bin_sell_not[b_start] += float(sell_notional[i])
            bin_vol[b_start] += tot_v_i
            bin_buy_cnt[b_start] += b_cnt_i
            bin_sell_cnt[b_start] += s_cnt_i
            bin_dur[b_start] += 1
        else:
            # 靠近收盘价的桶权重稍高，反映真实成交重心
            mids = 0.5 * (edges[b_start : b_end + 1] + edges[b_start + 1 : b_end + 2])
            dist = np.abs(mids - float(closes[i]))
            w = 1.0 / (1.0 + dist / max(hi_i - lo_i, 1e-9))
            w /= np.sum(w)
            for offset, wi in enumerate(w):
                bi = b_start + offset
                bin_buy_not[bi] += float(buy_notional[i]) * float(wi)
                bin_sell_not[bi] += float(sell_notional[i]) * float(wi)
                bin_vol[bi] += tot_v_i * float(wi)
                bin_buy_cnt[bi] += b_cnt_i * float(wi)
                bin_sell_cnt[bi] += s_cnt_i * float(wi)
                bin_dur[bi] += 1

    total_not = bin_buy_not + bin_sell_not
    grand_not = float(np.sum(total_not))
    if grand_not <= 1e-12:
        grand_not = 1.0

    poc_idx = int(np.argmax(total_not))
    poc_price = float(0.5 * (edges[poc_idx] + edges[poc_idx + 1]))

    # 70% Value Area 扩展（从 POC 向成交额更高的一侧逐格扩张）
    va_set = {poc_idx}
    va_acc = float(total_not[poc_idx])
    lo_ptr = poc_idx - 1
    hi_ptr = poc_idx + 1
    target_va = grand_not * float(value_area_pct)
    while va_acc < target_va and (lo_ptr >= 0 or hi_ptr < k_bins):
        left_val = float(total_not[lo_ptr]) if lo_ptr >= 0 else -1.0
        right_val = float(total_not[hi_ptr]) if hi_ptr < k_bins else -1.0
        if right_val >= left_val and hi_ptr < k_bins:
            va_set.add(hi_ptr)
            va_acc += right_val
            hi_ptr += 1
        elif lo_ptr >= 0:
            va_set.add(lo_ptr)
            va_acc += left_val
            lo_ptr -= 1
        else:
            break

    val_price = float(edges[min(va_set)])
    vah_price = float(edges[max(va_set) + 1])

    # 整数关口成交尖峰探测（识别类似 BTC 68500/69000 主观止损聚集区）
    mean_bin_not = float(np.mean(total_not))
    std_bin_not = float(np.std(total_not))
    step_round = _detect_round_step(float(closes[-1]))
    round_clusters: list[dict[str, Any]] = []
    bins_payload: list[dict[str, Any]] = []

    for b in range(k_bins):
        p_lo = float(edges[b])
        p_hi = float(edges[b + 1])
        p_mid = 0.5 * (p_lo + p_hi)
        bn = float(bin_buy_not[b])
        sn = float(bin_sell_not[b])
        tn = bn + sn
        delta = bn - sn
        z_spike = (tn - mean_bin_not) / max(std_bin_not, 1e-9)
        nearest_round = round(p_mid / step_round) * step_round
        near_round = abs(p_mid - nearest_round) <= max((p_hi - p_lo) * 0.65, step_round * 0.12)
        if z_spike >= 1.15 and near_round:
            round_clusters.append({
                "price": round(nearest_round, 4),
                "bin_mid": round(p_mid, 4),
                "notional": round(tn, 2),
                "delta_notional": round(delta, 2),
                "z_spike": round(z_spike, 2),
                "duration_bars": int(bin_dur[b]),
            })
        bins_payload.append({
            "bin_idx": b,
            "price_low": round(p_lo, 4),
            "price_high": round(p_hi, 4),
            "price_mid": round(p_mid, 4),
            "buy_notional": round(bn, 2),
            "sell_notional": round(sn, 2),
            "total_notional": round(tn, 2),
            "delta_notional": round(delta, 2),
            "total_volume": round(float(bin_vol[b]), 4),
            "buy_count": round(float(bin_buy_cnt[b]), 1),
            "sell_count": round(float(bin_sell_cnt[b]), 1),
            "duration_bars": int(bin_dur[b]),
            "pct_of_total": round(tn / grand_not * 100.0, 2),
            "is_poc": b == poc_idx,
            "in_value_area": b in va_set,
        })

    # 按价格从高到低排好，便于前端和 K 线价格轴一致地画横向柱图
    bins_desc = list(reversed(bins_payload))
    return {
        "ok": True,
        "orderflow_mode": extracted["orderflow_mode"],
        "orderflow_mode_note": (
            "交易所逐笔主动买卖精确拆分"
            if extracted["orderflow_mode"] == "taker_exact"
            else (
                "逐 bar 混合模式（有真实主动买量区间用精确拆分，缺失区间用因果 BVC/CLV）"
                if extracted["orderflow_mode"] == "hybrid_taker_bvc"
                else "基于 OHLCV 柱体结构 BVC/CLV 统计拆分（非逐笔成交）"
            )
        ),
        "price_min": round(p_min, 4),
        "price_max": round(p_max, 4),
        "last_price": round(float(closes[-1]), 4),
        "poc_price": round(poc_price, 4),
        "vah_price": round(vah_price, 4),
        "val_price": round(val_price, 4),
        "total_buy_notional": round(float(np.sum(bin_buy_not)), 2),
        "total_sell_notional": round(float(np.sum(bin_sell_not)), 2),
        "net_delta_notional": round(float(np.sum(bin_buy_not) - np.sum(bin_sell_not)), 2),
        "round_level_clusters": sorted(round_clusters, key=lambda x: x["z_spike"], reverse=True)[:5],
        "bins": bins_desc,
    }


def run_tree_feature_research(
    candles: Sequence[dict[str, Any]],
    *,
    forward_horizon: int = 4,
    n_splits: int = 5,
    embargo_bars: int | None = None,
    n_perm_repeats: int = 6,
) -> dict[str, Any]:
    """严格遵守 Method Contract（TimeSeriesSplit + Embargo + No Shuffle + 折内标准化）的树模型特征筛查。"""
    n = len(candles)
    horizon = max(1, min(48, int(forward_horizon)))
    embargo = max(horizon, int(embargo_bars)) if embargo_bars is not None else max(horizon, 5)

    contract = {
        "model": "HistGradientBoostingRegressor (shallow, regularized)",
        "cv_scheme": "Expanding TimeSeriesSplit with Embargo",
        "n_splits": int(n_splits),
        "forward_horizon": horizon,
        "embargo_bars": embargo,
        "no_shuffle": True,
        "no_random_split": True,
        "no_full_sample_standardization": True,
        "disclaimer": "Research outputs are not trading signals",
    }

    min_needed = 80 + horizon + embargo
    if n < min_needed:
        return {
            "ok": False,
            "error": f"树模型特征研究至少需要 {min_needed} 根 K 线，当前仅 {n} 根",
            "contract": contract,
            "importances": [],
            "folds": [],
            "pdp": [],
        }

    extracted = extract_microstructure_features(candles)
    fields = extracted["fields"]
    closes = fields["close"]

    # 严格前瞻标签：仅用未来 horizon 根收益做监督目标 y，并在切分处隔离 embargo 根
    y_full = np.full(n, np.nan, dtype=np.float64)
    y_full[:-horizon] = np.log(closes[horizon:] / closes[:-horizon])

    feat_ids = [item["id"] for item in FEATURE_CATALOG]
    X_full = np.column_stack([fields[fid] for fid in feat_ids])

    warmup = 22
    valid_end = n - horizon
    X = np.nan_to_num(X_full[warmup:valid_end], nan=0.0, posinf=0.0, neginf=0.0)
    y = y_full[warmup:valid_end]
    m = X.shape[0]
    n_feat = X.shape[1]

    # 手动构造严格带 Embargo 的扩展窗口时间序列切分（绝不随机、绝不打乱）
    splits = max(3, min(6, int(n_splits)))
    val_size = max(16, int((m - embargo * splits) // (splits + 2)))
    fold_bounds: list[tuple[int, int, int]] = []
    for s in range(splits):
        val_end = m - (splits - 1 - s) * val_size
        val_start = val_end - val_size
        train_end = val_start - embargo
        if train_end >= 32 and val_end > val_start + 8:
            fold_bounds.append((train_end, val_start, val_end))

    if not fold_bounds:
        return {
            "ok": False,
            "error": "样本长度不足以完成带 Embargo 隔离的多折时间序列交叉验证",
            "contract": contract,
            "importances": [],
            "folds": [],
            "pdp": [],
        }

    rng = np.random.default_rng(20260401)
    perm_deltas = np.zeros((len(fold_bounds), n_feat), dtype=np.float64)
    fold_summaries: list[dict[str, Any]] = []
    last_model: HistGradientBoostingRegressor | None = None
    last_X_val_std: np.ndarray | None = None
    last_med: np.ndarray | None = None
    last_scale: np.ndarray | None = None

    for f_idx, (tr_end, va_start, va_end) in enumerate(fold_bounds):
        X_tr_raw, y_tr = X[:tr_end], y[:tr_end]
        X_va_raw, y_va = X[va_start:va_end], y[va_start:va_end]

        # 严格折内标准化：仅用训练集统计量 fit，再 transform 验证集
        med = np.median(X_tr_raw, axis=0)
        mad = np.median(np.abs(X_tr_raw - med), axis=0) * 1.4826
        sd = np.std(X_tr_raw, axis=0)
        scale = np.where(mad > 1e-8, mad, np.where(sd > 1e-8, sd, 1.0))

        X_tr = np.clip((X_tr_raw - med) / scale, -5.0, 5.0)
        X_va = np.clip((X_va_raw - med) / scale, -5.0, 5.0)

        # 浅树 + 强 L2 正则，避免对金融噪声过拟合
        model = HistGradientBoostingRegressor(
            max_iter=45,
            max_depth=3,
            min_samples_leaf=max(10, int(tr_end * 0.06)),
            learning_rate=0.06,
            l2_regularization=2.5,
            random_state=42 + f_idx,
        )
        model.fit(X_tr, y_tr)
        pred_va = model.predict(X_va)

        base_ic = _safe_spearman(pred_va, y_va)
        base_mse = float(np.mean((y_va - pred_va) ** 2))
        var_y = float(np.var(y_va))
        oos_r2 = 1.0 - (base_mse / max(var_y, 1e-12))

        # 验证折 Permutation Importance（以 OOS RankIC 降幅为主，兼顾 MSE 增幅）
        for j in range(n_feat):
            drops: list[float] = []
            for _ in range(max(3, int(n_perm_repeats))):
                X_perm = X_va.copy()
                X_perm[:, j] = rng.permutation(X_perm[:, j])
                p_perm = model.predict(X_perm)
                ic_perm = _safe_spearman(p_perm, y_va)
                mse_perm = float(np.mean((y_va - p_perm) ** 2))
                ic_drop = base_ic - ic_perm
                mse_gain = (mse_perm - base_mse) / max(var_y, 1e-12)
                drops.append(0.65 * ic_drop + 0.35 * mse_gain)
            perm_deltas[f_idx, j] = float(np.mean(drops))

        fold_summaries.append({
            "fold": f_idx + 1,
            "train_bars": int(tr_end),
            "embargo_bars": int(va_start - tr_end),
            "val_bars": int(va_end - va_start),
            "oos_rank_ic": round(base_ic, 4),
            "oos_r2": round(max(-1.0, min(1.0, oos_r2)), 4),
        })
        last_model = model
        last_X_val_std = X_va
        last_med = med
        last_scale = scale

    # 聚合跨折特征重要度与直接单变量 RankIC
    importances: list[dict[str, Any]] = []
    for j, meta in enumerate(FEATURE_CATALOG):
        fold_vals = perm_deltas[:, j]
        mean_imp = float(np.mean(fold_vals))
        std_imp = float(np.std(fold_vals))
        uni_ic = _safe_spearman(X[:, j], y)
        sign_folds = int(np.sum(fold_vals > 0))
        importances.append({
            "id": meta["id"],
            "name_cn": meta["name_cn"],
            "name_en": meta["name_en"],
            "group": meta["group"],
            "perm_importance": round(mean_imp, 5),
            "perm_std": round(std_imp, 5),
            "univariate_rank_ic": round(uni_ic, 4),
            "positive_folds": sign_folds,
            "total_folds": len(fold_bounds),
        })

    importances.sort(key=lambda r: r["perm_importance"], reverse=True)

    # 为排名 Top 3 特征计算最新折 1D Partial Dependence Curve (PDP)
    pdp_list: list[dict[str, Any]] = []
    if last_model is not None and last_X_val_std is not None and last_med is not None and last_scale is not None:
        id_to_idx = {fid: idx for idx, fid in enumerate(feat_ids)}
        for top_item in importances[:3]:
            j = id_to_idx[top_item["id"]]
            col = last_X_val_std[:, j]
            qs = np.linspace(0.08, 0.92, 9)
            grid_std = np.quantile(col, qs)
            pts: list[dict[str, float]] = []
            for g in grid_std:
                X_tmp = last_X_val_std.copy()
                X_tmp[:, j] = float(g)
                pred_bps = float(np.mean(last_model.predict(X_tmp)) * 1e4)
                raw_val = float(g * last_scale[j] + last_med[j])
                pts.append({"x_z": round(float(g), 3), "x_raw": round(raw_val, 5), "pred_bps": round(pred_bps, 2)})
            pdp_list.append({
                "id": top_item["id"],
                "name_cn": top_item["name_cn"],
                "name_en": top_item["name_en"],
                "points": pts,
            })

    mean_oos_ic = float(np.mean([f["oos_rank_ic"] for f in fold_summaries]))
    return {
        "ok": True,
        "orderflow_mode": extracted["orderflow_mode"],
        "contract": contract,
        "mean_oos_rank_ic": round(mean_oos_ic, 4),
        "folds": fold_summaries,
        "importances": importances,
        "pdp": pdp_list,
    }


def _safe_spearman(a: np.ndarray, b: np.ndarray) -> float:
    mask = np.isfinite(a) & np.isfinite(b)
    if int(np.sum(mask)) < 6:
        return 0.0
    x = a[mask]
    y = b[mask]
    if float(np.std(x)) <= 1e-12 or float(np.std(y)) <= 1e-12:
        return 0.0
    rx = _rankdata(x)
    ry = _rankdata(y)
    sx = float(np.std(rx))
    sy = float(np.std(ry))
    if sx <= 1e-12 or sy <= 1e-12:
        return 0.0
    return float(np.corrcoef(rx, ry)[0, 1])


def _rankdata(arr: np.ndarray) -> np.ndarray:
    """标准平局中位秩（average/midrank，1-based），避免相等/全零值按索引顺位伪造排序。"""
    a = np.asarray(arr, dtype=np.float64)
    n = a.size
    if n == 0:
        return np.empty(0, dtype=np.float64)
    order = np.argsort(a, kind="mergesort")
    sorted_a = a[order]
    diff = np.empty(n + 1, dtype=bool)
    diff[0] = True
    diff[1:n] = sorted_a[1:] != sorted_a[:-1]
    diff[n] = True
    idx = np.flatnonzero(diff)
    ranks_sorted = np.empty(n, dtype=np.float64)
    for k in range(idx.size - 1):
        s, e = int(idx[k]), int(idx[k + 1])
        ranks_sorted[s:e] = 0.5 * (s + 1 + e)
    ranks = np.empty(n, dtype=np.float64)
    ranks[order] = ranks_sorted
    return ranks
