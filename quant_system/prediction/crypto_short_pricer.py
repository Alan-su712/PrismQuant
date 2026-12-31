"""5m / 15m 加密超短涨跌预测市场 BSM 二元数字期权微结构定价器与到期自动结算引擎。

核心数学模型：
- 已知当前 5m / 15m 预测窗口起始时刻 `event_start_utc` 对应的币安 1m K 线开盘基准价 S_0，
  当前币安毫秒级现价 S_t，剩余到期秒数 tau = T_end - t，以及近 30 分钟 1m 已实现波动率 sigma_sec；
- 结合币安实时微结构短动量与 15s 主动买卖盘 CVD 失衡构建有界漂移项 mu_micro；
- 由 Black-Scholes 二元数字看涨期权风险中性解析解计算真实上涨胜率：
      P_quant(Up) = Phi((ln(S_t / S_0) + mu_micro * tau) / (sigma_sec * sqrt(tau)))
- 若预测盘口报价滞后导致扣除点差后的净优势 Edge >= min_edge_pct，输出高胜率套利方向，
  并在 5m / 15m 窗口结束后按币安对应结算分钟收盘价自动结算模拟盘持仓与 Brier Score。
"""

from __future__ import annotations

import math
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from quant_system.venues.base import decode_transport_result, make_json_transport, to_float

TransportFn = Callable[[str, str, dict[str, str], bytes | None, float], Any]

COIN_TO_BINANCE_SYMBOL: dict[str, str] = {
    "btc": "BTCUSDT",
    "eth": "ETHUSDT",
    "sol": "SOLUSDT",
    "xrp": "XRPUSDT",
    "bnb": "BNBUSDT",
    "doge": "DOGEUSDT",
}

DEFAULT_BINANCE_FAPI_KLINES = "https://fapi.binance.com/fapi/v1/klines"
DEFAULT_BINANCE_SPOT_KLINES = "https://api.binance.com/api/v3/klines"
DEFAULT_BYBIT_SPOT_KLINES = "https://api.bybit.com/v5/market/kline"
DEFAULT_OKX_SPOT_KLINES = "https://www.okx.com/api/v5/market/candles"
_SPOT_SOURCES = ("BINANCE_SPOT", "BYBIT_SPOT", "OKX_SPOT")


def verified_short_inputs(row: dict[str, Any], cutoff: float) -> bool:
    """事件、分钟线、收包与模型的先后关系必须有原始时间佐证。"""
    observed, decision = row.get("observed_ts"), row.get("decision_ts")
    close, received = row.get("price_close_ms"), row.get("price_received_ms")
    return (
        row.get("event_verified") is True and row.get("price_verified") is True
        and row.get("price_source") in _SPOT_SOURCES
        and all(type(v) in (int, float) for v in (observed, decision, close, received, cutoff))
        and 0 < observed <= decision <= cutoff < math.inf
        and close % 60000 == 59999 and 0 < close < received <= decision * 1000
        and cutoff * 1000 - close <= 60000
    )


def verified_short_entry(row: dict[str, Any], cutoff: float) -> bool:
    """事件窗口和所选盘口必须在生成信号时均已可见，在入账时仍可交易。"""
    from quant_system.engine.paper_validation import evidence_time
    from quant_system.prediction.calibration_engine import DEFAULT_MAX_BOOK_AGE_SEC

    if (not verified_short_inputs(row, cutoff) or row.get("is_crypto_short") is not True
            or row.get("venue") != "polymarket" or row.get("book_source") != "CLOB_L2"
            or row.get("book_verified") is not True or row.get("research_only")
            or row.get("market_baseline_source") == "KLINE_PROXY" or row.get("has_real_orderbook") is False):
        return False
    try:
        start = evidence_time(row.get("event_start_utc")).timestamp()
        end = evidence_time(row.get("end_date")).timestamp()
    except (ValueError, TypeError, OSError, OverflowError):
        return False
    iv = row.get("short_interval_sec")
    stamp, received = row.get("book_ts"), row.get("book_received_ts")
    return (
        type(iv) is int and iv in (300, 900) and end - start == iv and not start % iv
        and 40 <= end - cutoff <= end - row["decision_ts"] <= min(iv - 15, 840)
        and type(stamp) in (int, float) and type(received) in (int, float)
        and 0 < stamp <= received <= row["decision_ts"] and cutoff - stamp <= DEFAULT_MAX_BOOK_AGE_SEC
        and all(isinstance(row.get(k), str) and row[k].strip() and row[k] == row[k].strip()
                for k in ("event_id", "condition_id", "clob_token_yes", "clob_token_no"))
        and row["clob_token_yes"] != row["clob_token_no"]
    )


def _norm_cdf(z: float) -> float:
    """纯标准库高精度标准正态分布累积函数 Phi(z)。"""
    if not math.isfinite(z):
        return 0.5
    zc = max(-8.0, min(8.0, float(z)))
    return 0.5 * math.erfc(-zc / math.sqrt(2.0))


def _betacf(a: float, b: float, x: float) -> float:
    """Modified Lentz 算法求不完全 Beta 函数的连分式（误差 < 1e-11）。"""
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-30
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _reg_inc_beta(x: float, a: float, b: float) -> float:
    """正则化不完全 Beta 函数 I_x(a, b)，纯标准库实现。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_bt = (
        math.lgamma(a + b)
        - math.lgamma(a)
        - math.lgamma(b)
        + a * math.log(x)
        + b * math.log(1.0 - x)
    )
    bt = math.exp(max(-700.0, min(700.0, ln_bt)))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _student_t_cdf(t_val: float, df: float = 5.0) -> float:
    """纯标准库高精度 Student-t 累积分布函数 F_nu(t)（df >= 2.2，大 df 平滑收敛至高斯）。"""
    if not math.isfinite(t_val):
        return 0.5
    nu = max(2.2, float(df))
    if nu >= 120.0:
        return _norm_cdf(t_val)
    tc = max(-25.0, min(25.0, float(t_val)))
    if abs(tc) < 1e-12:
        return 0.5
    x = nu / (nu + tc * tc)
    ib = _reg_inc_beta(x, 0.5 * nu, 0.5)
    p = 1.0 - 0.5 * ib if tc > 0.0 else 0.5 * ib
    return max(0.0, min(1.0, p))


def estimate_ewma_vol_and_jump_regime(closes: list[float]) -> dict[str, Any]:
    """基于近 30–60 根 1m 收盘价计算 EWMA 波动率、跳跃尖刺强度、峰度与自适应 Student-t 自由度 nu。"""
    valid = [float(c) for c in closes if float(c) > 0.0]
    if len(valid) < 6:
        return {
            "sigma_1m": 0.0012,
            "sigma_ewma_1m": 0.0012,
            "sigma_sample_1m": 0.0012,
            "max_jump_sigma": 1.0,
            "excess_kurtosis": 0.0,
            "nu_df": 6.5,
            "jump_regime": "CALM",
        }
    log_rets = [math.log(valid[i] / valid[i - 1]) for i in range(1, len(valid)) if valid[i - 1] > 0.0]
    recent = log_rets[-35:]
    n = len(recent)
    mean_r = sum(recent) / n
    var_s = sum((r - mean_r) ** 2 for r in recent) / max(1, n - 1)
    sigma_s = math.sqrt(max(var_s, 1e-10))

    # RiskMetrics 风格短周期 EWMA 波动率（lambda=0.88，对刚爆发的 1m 放量波动更灵敏）
    lam = 0.88
    ewma_var = var_s
    for r in recent:
        ewma_var = lam * ewma_var + (1.0 - lam) * ((r - mean_r) ** 2)
    sigma_ewma = math.sqrt(max(ewma_var, 1e-10))

    # 识别近 10 分钟内是否存在急涨/急跌跳跃插针与厚尾峰度
    tail10 = recent[-10:]
    max_jump_sigma = max((abs(r - mean_r) / max(sigma_s, 1e-6) for r in tail10), default=0.0)
    m4 = sum((r - mean_r) ** 4 for r in recent) / n
    kurt = (m4 / max(var_s * var_s, 1e-18)) - 3.0 if n >= 8 else 0.0

    sigma_blend = 0.68 * sigma_ewma + 0.32 * sigma_s
    if max_jump_sigma >= 2.5 or kurt >= 4.0:
        regime = "JUMP_FAT_TAIL"
        nu_df = max(3.6, min(4.8, 5.0 - 0.30 * max(0.0, max_jump_sigma - 2.0)))
    elif max_jump_sigma >= 1.8 or sigma_ewma > sigma_s * 1.25 or kurt >= 1.8:
        regime = "ELEVATED_VOL"
        nu_df = 5.6
    else:
        regime = "CALM"
        nu_df = 7.5
    sigma_eff = sigma_blend

    return {
        "sigma_1m": max(0.0003, min(0.0180, sigma_eff)),
        "sigma_ewma_1m": max(0.0003, min(0.0180, sigma_ewma)),
        "sigma_sample_1m": max(0.0003, min(0.0180, sigma_s)),
        "max_jump_sigma": round(max_jump_sigma, 2),
        "excess_kurtosis": round(kurt, 2),
        "nu_df": round(nu_df, 2),
        "jump_regime": regime,
    }


def _closed_klines_only(
    klines: list[dict[str, Any]], now_ms: float | None = None,
) -> list[dict[str, Any]]:
    """先截取决策时可见的完整分钟，再排序去重。同期冲突不能靠输入顺序裁决。"""
    cutoff = now_ms if now_ms is not None else datetime.now(timezone.utc).timestamp() * 1000
    visible = {}
    for bar in klines or []:
        if not isinstance(bar, dict):
            continue
        start, end = bar.get("open_ms"), bar.get("close_ms")
        received = bar.get("received_ms", cutoff)
        if (any(type(t) not in (int, float) for t in (start, end, received))
                or not 0 < start < end or start % 1 or end != start + 59_999
                or not start + 60_000 <= received <= cutoff):
            continue
        values = [bar.get(k) for k in ("open", "high", "low", "close")]
        if any(type(x) not in (int, float) or not 0 < x < math.inf for x in values):
            continue
        op, hi, lo, cl = values
        if lo > min(op, cl) or hi < max(op, cl):
            continue
        if start in visible and visible[start] != bar:
            return []
        visible[start] = bar
    return [visible[t] for t in sorted(visible)]


def _visible_spot(ctx: dict[str, Any], symbol: str, now_ms: float) -> list[dict[str, Any]]:
    """统一现价、波动率及跨币种投票的时间边界。缓存中的末价可能属于更晚的时点。"""
    received = ctx.get("received_ms", now_ms)
    source = ctx.get("price_source")
    if (ctx.get("symbol", symbol) != symbol or (source is not None and source not in _SPOT_SOURCES)
            or type(received) not in (int, float) or not 0 < received <= now_ms):
        return []
    bars = _closed_klines_only(ctx.get("klines") or [], received)
    if not bars or now_ms - bars[-1]["close_ms"] > 60000:
        return []
    if any(b["open_ms"] % 60_000 or b.get("symbol", symbol) != symbol
           or b.get("price_source", source) != source for b in bars):
        return []
    return bars


def _rolling_anchor_return(
    klines: list[dict[str, float]],
    spot: float,
    *,
    now_ms: float | None,
    lookback_ms: float,
    fallback_neg_idx: int,
) -> float:
    """按精确时间锚点计算真实 ~60s / ~180s 滚动收益率，避免整分初秒退化为 1 秒微小噪声。"""
    if spot <= 0.0 or not klines:
        return 0.0
    has_ts = now_ms is not None and any(float(k.get("open_ms") or 0.0) > 0.0 for k in klines)
    if has_ts and now_ms is not None:
        target_ms = now_ms - float(lookback_ms)
        best_px = 0.0
        best_diff = 1e18
        for k in klines:
            o_ms = float(k.get("open_ms") or 0.0)
            c_ms = float(k.get("close_ms") or (o_ms + 59_999.0))
            op = float(k.get("open") or 0.0)
            cl = float(k.get("close") or 0.0)
            if o_ms > 0.0 and op > 0.0:
                d_o = abs(o_ms - target_ms)
                if d_o < best_diff:
                    best_diff = d_o
                    best_px = op
            if c_ms > 0.0 and c_ms <= now_ms and cl > 0.0:
                d_c = abs(c_ms - target_ms)
                if d_c < best_diff:
                    best_diff = d_c
                    best_px = cl
        if best_px > 0.0:
            return (spot / best_px) - 1.0
    closes = [float(k.get("close") or 0.0) for k in klines if float(k.get("close") or 0.0) > 0.0]
    if len(closes) >= abs(fallback_neg_idx) and closes[fallback_neg_idx] > 0.0:
        return (spot / closes[fallback_neg_idx]) - 1.0
    return 0.0


def estimate_parkinson_ewma_vol(klines: list[dict[str, float]]) -> dict[str, Any]:
    """基于严格已闭合 1m K 线的 Parkinson (1980) 高低极差 + 收盘对数双速 EWMA 无偏波动率估计器。"""
    valid = [k for k in (klines or []) if float(k.get("close") or 0.0) > 0.0]
    closes = [float(k["close"]) for k in valid]
    has_hl = len(valid) >= 6 and all(
        float(k.get("high") or 0.0) > 0.0 and float(k.get("low") or 0.0) > 0.0
        for k in valid[-10:]
    )
    if len(valid) < 6 or not has_hl:
        return estimate_ewma_vol_and_jump_regime(closes)

    window = valid[-46:]
    rets: list[float] = []
    pk_vars: list[float] = []
    obs_vars: list[float] = []
    denom_pk = 4.0 * math.log(2.0)
    for i in range(1, len(window)):
        prev_c = float(window[i - 1]["close"])
        cur = window[i]
        cur_c = float(cur["close"])
        if prev_c <= 0.0 or cur_c <= 0.0:
            continue
        r = math.log(cur_c / prev_c)
        op = float(cur.get("open") or prev_c)
        hi = max(float(cur.get("high") or cur_c), cur_c, op)
        lo = min(float(cur.get("low") or cur_c), cur_c, op)
        hl = math.log(max(hi, lo, 1e-9) / max(min(hi, lo), 1e-9))
        oc = math.log(max(cur_c, 1e-9) / max(op, 1e-9))
        pk_v = max(1e-10, (hl * hl) / denom_pk)
        # Garman-Klass (1980) 区间波动率上包络，防平静期低估超短突刺
        gk_v = max(1e-10, 0.5 * (hl * hl) - (2.0 * math.log(2.0) - 1.0) * (oc * oc))
        rets.append(r)
        pk_vars.append(pk_v)
        obs_vars.append(max(0.50 * (r * r) + 0.50 * pk_v, gk_v))

    n = len(rets)
    if n < 5:
        return estimate_ewma_vol_and_jump_regime(closes)

    mean_r = sum(rets) / n
    var_s = sum((r - mean_r) ** 2 for r in rets) / max(1, n - 1)
    sigma_s = math.sqrt(max(var_s, 1e-10))

    v_slow = sum(obs_vars) / n
    v_fast = v_slow
    lam = 0.84
    for ov in obs_vars[-20:]:
        v_fast = lam * v_fast + (1.0 - lam) * ov
    sigma_ewma = math.sqrt(max(v_fast, 1e-10))
    sigma_eff = math.sqrt(max(0.65 * v_fast + 0.35 * v_slow, 1e-10))

    tail10 = rets[-10:]
    max_jump_sigma = max((abs(r - mean_r) / max(sigma_s, 1e-6) for r in tail10), default=0.0)
    m4 = sum((r - mean_r) ** 4 for r in rets) / n
    kurt = (m4 / max(var_s * var_s, 1e-18)) - 3.0 if n >= 8 else 0.0

    if max_jump_sigma >= 2.2 or kurt >= 3.2:
        regime = "JUMP_FAT_TAIL"
        nu_df = max(3.2, min(4.6, 4.8 - 0.32 * max(0.0, max_jump_sigma - 1.8) - 0.08 * max(0.0, kurt - 3.0)))
    elif max_jump_sigma >= 1.6 or sigma_ewma > sigma_s * 1.22 or kurt >= 1.5:
        regime = "ELEVATED_VOL"
        nu_df = 5.2
    else:
        regime = "CALM"
        nu_df = 7.2

    return {
        "sigma_1m": max(0.0003, min(0.0180, sigma_eff)),
        "sigma_ewma_1m": max(0.0003, min(0.0180, sigma_ewma)),
        "sigma_sample_1m": max(0.0003, min(0.0180, sigma_s)),
        "max_jump_sigma": round(max_jump_sigma, 2),
        "excess_kurtosis": round(kurt, 2),
        "nu_df": round(nu_df, 2),
        "jump_regime": regime,
    }


def _parse_utc_iso(raw: str | None) -> datetime | None:
    from quant_system.engine.paper_validation import evidence_time

    try:
        return evidence_time(raw).astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def fetch_binance_1m_klines(
    symbol: str,
    *,
    limit: int = 45,
    start_ms: int | None = None,
    end_ms: int | None = None,
    timeout: float = 6.0,
    transport: TransportFn | None = None,
) -> list[dict[str, Any]]:
    """拉取一分钟现货行情并保留实际来源。永续合约不得充当现货备源。"""
    sym = str(symbol or "BTCUSDT").strip().upper()
    tx = transport or make_json_transport(venue_label="Crypto Spot 1m")
    eff_limit = max(2, min(1000, int(limit)))
    params: dict[str, Any] = {"symbol": sym, "interval": "1m", "limit": eff_limit}
    if start_ms is not None and start_ms > 0:
        params["startTime"] = int(start_ms)
    if end_ms is not None and end_ms > 0:
        params["endTime"] = int(end_ms)
    qs = urllib.parse.urlencode(params)

    try:
        raw = tx("GET", f"{DEFAULT_BINANCE_SPOT_KLINES}?{qs}", {}, None, timeout)
        rows = decode_transport_result(raw, "Binance 1m Micro")
    except Exception:  # noqa: BLE001
        rows = None

    if isinstance(rows, list) and rows:
        out: list[dict[str, Any]] = []
        for item in rows:
            if not isinstance(item, (list, tuple)) or len(item) < 6:
                continue
            o_ms = to_float(item[0], 0.0)
            op = to_float(item[1], 0.0)
            hi = to_float(item[2], 0.0)
            lo = to_float(item[3], 0.0)
            cl = to_float(item[4], 0.0)
            vol = to_float(item[5], 0.0)
            c_ms = to_float(item[6]) if len(item) > 6 else o_ms + 59_999.0
            if op > 0 and cl > 0 and c_ms == o_ms + 59_999:
                out.append({
                    "symbol": sym,
                    "price_source": "BINANCE_SPOT",
                    "open_ms": o_ms,
                    "close_ms": c_ms,
                    "open": op,
                    "high": hi,
                    "low": lo,
                    "close": cl,
                    "volume": vol,
                })
        if out:
            return out

    # 币安现货不可达时只尝试其他现货渠道。
    try:
        bybit_params: dict[str, Any] = {"category": "spot", "symbol": sym, "interval": "1", "limit": min(200, eff_limit)}
        if start_ms is not None and start_ms > 0:
            bybit_params["start"] = int(start_ms)
        if end_ms is not None and end_ms > 0:
            bybit_params["end"] = int(end_ms)
        b_qs = urllib.parse.urlencode(bybit_params)
        raw_b = tx("GET", f"{DEFAULT_BYBIT_SPOT_KLINES}?{b_qs}", {}, None, timeout)
        data_b = decode_transport_result(raw_b, "Bybit Spot 1m")
        result = (data_b.get("result") or {}) if isinstance(data_b, dict) and str(data_b.get("retCode", 0)) == "0" else {}
        b_list = result.get("list") if result.get("symbol", sym) == sym and result.get("category", "spot") == "spot" else None
        if isinstance(b_list, list) and b_list:
            out_b: list[dict[str, Any]] = []
            for item in b_list:
                if not isinstance(item, (list, tuple)) or len(item) < 6:
                    continue
                o_ms = to_float(item[0], 0.0)
                op = to_float(item[1], 0.0)
                hi = to_float(item[2], 0.0)
                lo = to_float(item[3], 0.0)
                cl = to_float(item[4], 0.0)
                vol = to_float(item[5], 0.0)
                if op > 0 and cl > 0:
                    out_b.append({
                        "symbol": sym,
                        "price_source": "BYBIT_SPOT",
                        "open_ms": o_ms,
                        "close_ms": o_ms + 59_999.0,
                        "open": op,
                        "high": hi,
                        "low": lo,
                        "close": cl,
                        "volume": vol,
                    })
            if out_b:
                out_b.sort(key=lambda r: r["open_ms"])
                return out_b
    except Exception:  # noqa: BLE001
        pass

    # 最后回退至 OKX V5 公开现货 1m K 线（instId=BTC-USDT，倒序返回，需升序排列）
    try:
        inst_id = f"{sym[:-4]}-USDT" if sym.endswith("USDT") and len(sym) > 4 else sym
        okx_params: dict[str, Any] = {"instId": inst_id, "bar": "1m", "limit": min(100, eff_limit)}
        if end_ms is not None and end_ms > 0:
            okx_params["after"] = int(end_ms) + 60_000
        if start_ms is not None and start_ms > 0:
            okx_params["before"] = max(0, int(start_ms) - 60_000)
        o_qs = urllib.parse.urlencode(okx_params)
        raw_o = tx("GET", f"{DEFAULT_OKX_SPOT_KLINES}?{o_qs}", {}, None, timeout)
        data_o = decode_transport_result(raw_o, "OKX Spot 1m")
        o_list = data_o.get("data") if isinstance(data_o, dict) and str(data_o.get("code", 0)) == "0" else None
        if isinstance(o_list, list) and o_list:
            out_o: list[dict[str, Any]] = []
            for item in o_list:
                if not isinstance(item, (list, tuple)) or len(item) < 6:
                    continue
                if len(item) >= 9 and str(item[8]) != "1":
                    continue
                o_ms = to_float(item[0], 0.0)
                op = to_float(item[1], 0.0)
                hi = to_float(item[2], 0.0)
                lo = to_float(item[3], 0.0)
                cl = to_float(item[4], 0.0)
                vol = to_float(item[5], 0.0)
                if op > 0 and cl > 0:
                    out_o.append({
                        "symbol": sym,
                        "price_source": "OKX_SPOT",
                        "open_ms": o_ms,
                        "close_ms": o_ms + 59_999.0,
                        "open": op,
                        "high": hi,
                        "low": lo,
                        "close": cl,
                        "volume": vol,
                    })
            if out_o:
                out_o.sort(key=lambda r: r["open_ms"])
                return out_o
    except Exception:  # noqa: BLE001
        pass

    return []


def fetch_crypto_short_context_batch(
    symbols: list[str] | tuple[str, ...],
    *,
    timeout: float = 6.0,
    transport: TransportFn | None = None,
    now: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """先按真实收包时间截取已闭合现货分钟。外部注入的回放只作诊断。"""
    uniq = sorted({str(s).strip().upper() for s in symbols if str(s).strip()})
    if not uniq or (now is not None and now.utcoffset() is None):
        return {}
    fixed_ms = now.timestamp() * 1000 if now is not None else None
    ws_snaps: dict[str, dict[str, Any]] = {}
    if now is None:
        try:
            from quant_system.prism_core.realtime.ws_stream import _FEEDS

            feed = _FEEDS.get("binance")
            if feed is not None:
                ws_snaps = feed.all_snapshots()
        except Exception:  # noqa: BLE001
            pass

    def fetch(sym: str) -> tuple[list[dict[str, Any]], float]:
        # 请求发出时尚未闭合的柱不能因网络延迟而被认作完整收盘价。
        cutoff = fixed_ms if fixed_ms is not None else datetime.now(timezone.utc).timestamp() * 1000
        rows = fetch_binance_1m_klines(sym, limit=45, end_ms=int(cutoff) - 1, timeout=timeout, transport=transport)
        received = cutoff if transport is not None and fixed_ms is not None else datetime.now(timezone.utc).timestamp() * 1000
        if fixed_ms is not None and received > fixed_ms:
            return [], received
        return _closed_klines_only(rows, cutoff), received

    if len(uniq) == 1 or transport is not None:
        snapshots = {sym: fetch(sym) for sym in uniq}
    else:
        with ThreadPoolExecutor(max_workers=min(6, len(uniq))) as pool:
            snapshots = dict(zip(uniq, pool.map(fetch, uniq)))

    out: dict[str, dict[str, Any]] = {}
    for sym, (kl, received) in snapshots.items():
        ws = ws_snaps.get(sym) or {}
        tick = ws.get("last_update_ms")
        if (type(tick) not in (int, float) or not 0 <= received - tick <= 15000
                or ws.get("symbol", sym) != sym):
            ws = {}
        cvd_ratio = to_float(ws.get("cvd_15s_ratio"), 1.0)
        bid_q = to_float(ws.get("bid_qty"), 0.0)
        ask_q = to_float(ws.get("ask_qty"), 0.0)
        obi = ((bid_q - ask_q) / (bid_q + ask_q)) if (bid_q + ask_q) > 0 else 0.0
        src = kl[-1].get("price_source") if kl else "NONE"
        out[sym] = {
            "symbol": sym,
            "spot_price": kl[-1]["close"] if kl else 0.0,
            "price_source": src,
            "price_verified": bool(transport is None and now is None and src in _SPOT_SOURCES),
            "received_ms": received,
            "ws_update_ms": ws.get("last_update_ms"),
            "ws_active": bool(ws),
            "cvd_15s_ratio": cvd_ratio if cvd_ratio > 0 else 1.0,
            "obi_imbalance": round(max(-1.0, min(1.0, obi)), 4),
            "klines": kl,
        }
    return out


def compute_bsm_digital_up_probability(
    *,
    spot_price: float,
    window_open_price: float,
    seconds_remaining: float,
    sigma_1m: float,
    cvd_ratio: float = 1.0,
    ret_3m: float = 0.0,
    window_started: bool = True,
) -> dict[str, float]:
    """Black-Scholes 数字看涨期权 + 有界微结构漂移校准，输出真实上涨概率 [0.02, 0.98]。"""
    s_now = float(spot_price)
    s0 = float(window_open_price)
    tau = max(1.0, float(seconds_remaining))
    # 1 分钟对数波动率钳制在 [0.03%, 1.50%]，换算到每秒波动率 sigma_sec
    sig_1m = max(0.0003, min(0.0150, float(sigma_1m) if math.isfinite(sigma_1m) else 0.0012))
    sig_sec = sig_1m / math.sqrt(60.0)
    denom = max(1e-6, sig_sec * math.sqrt(tau))

    # 微观动量与主动买盘 CVD 漂移（严格有界，最多贡献约 ±0.45 sigma 偏移，避免极端过拟合）
    cvd_skew = max(-0.8, min(0.8, math.log(max(0.25, min(4.0, float(cvd_ratio))))))
    mom_skew = max(-0.006, min(0.006, float(ret_3m)))
    micro_z = max(-0.48, min(0.48, 0.28 * cvd_skew + 45.0 * mom_skew))

    if window_started and s_now > 0 and s0 > 0:
        log_m = math.log(s_now / s0)
        z_price = log_m / denom
        # 随着临近到期，价格偏离权重趋近 100%，微观漂移平滑衰减
        micro_weight = min(1.0, math.sqrt(tau / 300.0))
        z_total = z_price + micro_z * micro_weight
        delta_pct = (s_now / s0 - 1.0) * 100.0
    else:
        # 尚未开盘的下一期窗口：纯由短期微结构动量给出轻度先验偏移
        z_price = 0.0
        z_total = micro_z * 0.65
        delta_pct = 0.0

    prob_up = max(0.02, min(0.98, _norm_cdf(z_total)))
    return {
        "prob_up": round(prob_up, 4),
        "z_score": round(z_total, 3),
        "z_price": round(z_price, 3),
        "z_micro": round(micro_z, 3),
        "sigma_1m_pct": round(sig_1m * 100.0, 4),
        "delta_pct": round(delta_pct, 4),
    }


def _logit(p: float) -> float:
    pc = max(1e-4, min(1.0 - 1e-4, float(p)))
    return math.log(pc / (1.0 - pc))


def _sigmoid(x: float) -> float:
    xc = max(-18.0, min(18.0, float(x)))
    return 1.0 / (1.0 + math.exp(-xc))


def apply_online_bayesian_calibration(
    raw_prob_up: float,
    market_prob_up: float,
    *,
    kappa: float | None = None,
    temperature: float = 1.08,
    pool_weight: float = 0.72,
) -> float:
    """在线一维残差 Log-Odds 贝叶斯校准（唯一可识别标量 kappa 收缩模型相对市场中位价的超额对数几率）。"""
    if kappa is not None:
        eff_k = max(0.35, min(0.95, float(kappa)))
    else:
        t = max(0.50, min(2.00, float(temperature)))
        w = max(0.35, min(0.95, float(pool_weight)))
        eff_k = max(0.35, min(0.95, w / t))
    p_raw = max(0.02, min(0.98, float(raw_prob_up)))
    p_mkt = max(0.02, min(0.98, float(market_prob_up)))
    l_mkt = _logit(p_mkt)
    l_raw = _logit(p_raw)
    delta_l = l_raw - l_mkt
    # 贝叶斯逆向选择锚定：正常分歧 (|delta_l| <= 1.0) 线性响应，极端分歧平滑对数收缩（严格单调、不硬顶截断）
    if abs(delta_l) > 1.0:
        sign = 1.0 if delta_l > 0.0 else -1.0
        delta_l = sign * (1.0 + 0.55 * math.log1p(abs(delta_l) - 1.0))
    cal = _sigmoid(l_mkt + eff_k * delta_l)
    return round(max(0.02, min(0.98, cal)), 4)


def compute_cross_asset_breadth(
    context_map: dict[str, dict[str, Any]] | None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """跨主流加密币种（BTC/ETH/SOL/XRP）同步广度与龙头方向共振计算（严格过滤未闭合 K 线与精确 60s 锚点）。"""
    if not isinstance(context_map, dict) or not context_map or (now is not None and now.utcoffset() is None):
        return {
            "symbols_count": 0,
            "up_1m_count": 0,
            "down_1m_count": 0,
            "breadth_up_ratio": 0.5,
            "breadth_down_ratio": 0.5,
            "btc_ret_1m_pct": 0.0,
            "btc_ret_3m_pct": 0.0,
            "btc_z_1m": 0.0,
            "shock_count": 0,
        }
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_ms = ref_now.timestamp() * 1000.0
    up_cnt = 0
    dn_cnt = 0
    tot = 0
    shock_cnt = 0
    btc_r1 = 0.0
    btc_r3 = 0.0
    btc_z1 = 0.0
    for sym, ctx in context_map.items():
        if not isinstance(ctx, dict):
            continue
        klines = _visible_spot(ctx, sym, now_ms)
        if len(klines) < 2:
            continue
        spot, anchor = klines[-1]["close"], klines[-1]["close_ms"]
        r1_raw = _rolling_anchor_return(klines, spot, now_ms=anchor, lookback_ms=60_000.0, fallback_neg_idx=-2)
        r3_raw = _rolling_anchor_return(klines, spot, now_ms=anchor, lookback_ms=180_000.0, fallback_neg_idx=-4)
        if r3_raw == 0.0 and len(klines) < 4:
            r3_raw = r1_raw
        r1 = r1_raw * 100.0
        r3 = r3_raw * 100.0
        tot += 1
        if r1 > 0.005:
            up_cnt += 1
        elif r1 < -0.005:
            dn_cnt += 1
        vol_info = estimate_parkinson_ewma_vol(klines)
        if str(vol_info.get("jump_regime") or "") == "JUMP_FAT_TAIL":
            shock_cnt += 1
        if str(sym).upper() == "BTCUSDT":
            btc_r1 = r1
            btc_r3 = r3
            sig_btc = max(0.0003, float(vol_info.get("sigma_1m") or 0.0012))
            btc_z1 = max(-3.0, min(3.0, r1_raw / sig_btc))

    denom = max(1, tot)
    return {
        "symbols_count": tot,
        "up_1m_count": up_cnt,
        "down_1m_count": dn_cnt,
        "breadth_up_ratio": round(up_cnt / denom, 3),
        "breadth_down_ratio": round(dn_cnt / denom, 3),
        "btc_ret_1m_pct": round(btc_r1, 4),
        "btc_ret_3m_pct": round(btc_r3, 4),
        "btc_z_1m": round(btc_z1, 3),
        "shock_count": shock_cnt,
    }


def compute_student_t_jump_up_probability(
    *,
    spot_price: float,
    window_open_price: float,
    seconds_remaining: float,
    sigma_1m: float,
    nu_df: float = 5.5,
    jump_regime: str = "CALM",
    cvd_ratio: float = 1.0,
    obi_imbalance: float = 0.0,
    ret_3m: float = 0.0,
    window_started: bool = True,
    interval_sec: float = 300.0,
    btc_lead_z: float = 0.0,
    twap_mode: bool = False,
    realized_final_twap: float | None = None,
) -> dict[str, Any]:
    """Phase 4.0 亚式 60s TWAP / 无膨胀重尾定价：严格对齐 Chainlink 60s TWAP 结算机制（零调参伊藤方差塌缩）。"""
    s_now = float(spot_price)
    s0 = float(window_open_price)
    tau = max(1.0, float(seconds_remaining))
    _ = interval_sec
    sig_1m = max(0.0003, min(0.0180, float(sigma_1m) if math.isfinite(sigma_1m) else 0.0012))
    sig_sec = sig_1m / math.sqrt(60.0)
    eff_tau = max(1.0, tau - 40.0) if (twap_mode and tau >= 60.0) else tau
    denom = max(1e-6, sig_sec * math.sqrt(eff_tau))
    nu = max(2.5, min(30.0, float(nu_df)))

    # 融合 15s 主动买盘 CVD、1s 盘口挂单失衡 OBI 与温和 BTC 领航项：
    # 窗口开启后严禁将 ret_3m 动量叠加进 z_total（价格比 ln(S_t/S_0) 已完整吸收历史涨跌，消除动量双重计入导致的山寨过自信）
    cvd_skew = max(-0.8, min(0.8, math.log(max(0.25, min(4.0, float(cvd_ratio))))))
    obi_skew = max(-1.0, min(1.0, float(obi_imbalance)))
    mom_skew = max(-0.006, min(0.006, float(ret_3m)))
    lead_z = max(-0.10, min(0.10, 0.035 * max(-3.0, min(3.0, float(btc_lead_z)))))

    if window_started and s_now > 0 and s0 > 0:
        micro_z = max(-0.16, min(0.16, 0.10 * cvd_skew + 0.08 * obi_skew))
        if twap_mode and tau < 60.0:
            elapsed = 60.0 - tau
            r_avg = float(realized_final_twap) if (realized_final_twap is not None and float(realized_final_twap) > 0.0) else s_now
            exp_twap = (elapsed / 60.0) * r_avg + (tau / 60.0) * s_now
            std_twap = max(1e-9, s_now * sig_sec * (tau ** 1.5) / (60.0 * math.sqrt(3.0)))
            z_price = (exp_twap - s0) / std_twap
            delta_pct = (exp_twap / s0 - 1.0) * 100.0
        else:
            log_m = math.log(s_now / s0)
            z_price = log_m / denom
            delta_pct = (s_now / s0 - 1.0) * 100.0
        micro_weight = min(1.0, math.sqrt(tau / 300.0))
        z_total = z_price + (micro_z + lead_z) * micro_weight
    else:
        micro_z = max(-0.28, min(0.28, 0.14 * cvd_skew + 0.10 * obi_skew + 14.0 * mom_skew))
        z_price = 0.0
        z_total = (micro_z + lead_z) * 0.55
        delta_pct = 0.0

    prob_gauss = max(0.02, min(0.98, _norm_cdf(z_total)))
    # 无膨胀重尾凸组合：直接融合 Gaussian 与未放大的 Student-t(df=nu)，真正在尾部及中段温和阻尼过度自信
    prob_t_raw = max(0.02, min(0.98, _student_t_cdf(z_total, df=nu)))
    jr = str(jump_regime or "").upper()
    w_tail = 0.42 if jr == "JUMP_FAT_TAIL" else (0.30 if jr == "ELEVATED_VOL" else 0.24)
    prob_t = max(0.02, min(0.98, (1.0 - w_tail) * prob_gauss + w_tail * prob_t_raw))
    tail_damp_pct = (prob_t - prob_gauss) * 100.0
    return {
        "prob_up": round(prob_t, 4),
        "bsm_gaussian_prob_up": round(prob_gauss, 4),
        "tail_dampening_pct": round(tail_damp_pct, 2),
        "nu_df": round(nu, 2),
        "jump_regime": str(jump_regime or "CALM"),
        "z_score": round(z_total, 3),
        "z_price": round(z_price, 3),
        "z_micro": round(micro_z, 3),
        "sigma_1m_pct": round(sig_1m * 100.0, 4),
        "delta_pct": round(delta_pct, 4),
    }


def price_crypto_short_market(
    market: dict[str, Any],
    *,
    context_map: dict[str, dict[str, Any]] | None = None,
    now: datetime | None = None,
    btc_lead_z: float = 0.0,
) -> dict[str, Any] | None:
    """结合严格已闭合 1m K 线 Parkinson-EWMA 波动率与 1s 盘口，对 5m/15m 加密涨跌市场输出无偏重尾定价。"""
    sym = str(market.get("underlying_symbol") or "").strip().upper()
    if not sym:
        return None
    ctx = (context_map or {}).get(sym)
    if not ctx or (now is not None and now.utcoffset() is None):
        return None

    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_ms = ref_now.timestamp() * 1000.0
    if "observed_ts" in market:
        observed = market["observed_ts"]
        if type(observed) not in (int, float) or not 0 < observed <= ref_now.timestamp():
            return None
    start_dt = _parse_utc_iso(market.get("event_start_utc"))
    end_dt = _parse_utc_iso(market.get("end_date"))
    klines = _visible_spot(ctx, sym, now_ms)
    if not klines or not start_dt or not end_dt or end_dt <= ref_now or start_dt >= end_dt:
        return None
    interval_sec = (end_dt - start_dt).total_seconds()
    window_started = start_dt <= ref_now
    sec_rem = (end_dt - ref_now).total_seconds() if window_started else interval_sec
    spot, anchor = klines[-1]["close"], klines[-1]["close_ms"]
    tick = ctx.get("ws_update_ms")
    ws_active = (ctx.get("ws_active") is True and type(tick) in (int, float)
                 and 0 <= now_ms - tick <= 15000 and tick <= ctx.get("received_ms", now_ms))
    cvd_ratio = float(ctx.get("cvd_15s_ratio") or 1.0) if ws_active else 1.0
    obi_imb = float(ctx.get("obi_imbalance") or 0.0) if ws_active else 0.0
    vol_info = estimate_parkinson_ewma_vol(klines)
    sigma_1m = float(vol_info["sigma_1m"])
    jump_regime = str(vol_info["jump_regime"])
    nu_df = float(vol_info["nu_df"])

    ret_1m = _rolling_anchor_return(klines, spot, now_ms=anchor, lookback_ms=60_000.0, fallback_neg_idx=-2)
    ret_3m = _rolling_anchor_return(klines, spot, now_ms=anchor, lookback_ms=180_000.0, fallback_neg_idx=-4)

    # 现货分钟均价只是开盘前的代理。缺少该分钟时不能借用窗口内后来的价格。
    window_open = spot
    if window_started:
        target_ms = start_dt.timestamp() * 1000 - 60000
        pre_bar = next((k for k in klines if k["open_ms"] == target_ms), None)
        if pre_bar is None:
            return None
        window_open = sum(pre_bar[k] for k in ("open", "high", "low", "close")) / 4

    priced = compute_student_t_jump_up_probability(
        spot_price=spot,
        window_open_price=window_open,
        seconds_remaining=sec_rem,
        sigma_1m=sigma_1m,
        nu_df=nu_df,
        jump_regime=jump_regime,
        cvd_ratio=cvd_ratio,
        obi_imbalance=obi_imb,
        ret_3m=ret_3m,
        window_started=window_started,
        interval_sec=float(interval_sec),
        btc_lead_z=(0.0 if sym == "BTCUSDT" else float(btc_lead_z)),
        twap_mode=True,
    )

    coin_lbl = sym.replace("USDT", "")
    win_tag = f"{int(interval_sec // 60)}m"
    px_fmt = ",.4f" if spot < 10.0 else ",.2f"
    spot_s = format(spot, px_fmt)
    open_s = format(window_open, px_fmt)
    regime_cn = {"JUMP_FAT_TAIL": "跳跃肥尾保护", "ELEVATED_VOL": "高波体制", "CALM": "平稳体制"}.get(jump_regime, jump_regime)
    if window_started:
        pro_case = (
            f"Student-t 跳跃模型(ν={nu_df:.1f}·{regime_cn})：{coin_lbl} 现价 ${spot_s} vs {win_tag}开盘 ${open_s} "
            f"({priced['delta_pct']:+.3f}%)，剩 {int(sec_rem)}s，EWMA 1m波动 {priced['sigma_1m_pct']:.2f}% -> "
            f"肥尾胜率 {priced['prob_up']*100:.1f}% (高斯BSM对照 {priced['bsm_gaussian_prob_up']*100:.1f}%)"
        )
    else:
        pro_case = (
            f"下一期 {win_tag} 预开盘(ν={nu_df:.1f})：{coin_lbl} 现价 ${spot_s}，近3m动量 {ret_3m*100:+.2f}%，"
            f"CVD={cvd_ratio:.2f}/OBI={obi_imb:+.2f} -> 量化先验看涨 {priced['prob_up']*100:.1f}%"
        )

    return {
        "prob_up": priced["prob_up"],
        "bsm_gaussian_prob_up": priced["bsm_gaussian_prob_up"],
        "tail_dampening_pct": priced["tail_dampening_pct"],
        "nu_df": priced["nu_df"],
        "jump_regime": jump_regime,
        "max_jump_sigma": vol_info["max_jump_sigma"],
        "spot_price": round(spot, 4),
        "window_open_price": round(window_open, 4),
        "delta_pct": priced["delta_pct"],
        "seconds_to_expiry": int(round(sec_rem)),
        "window_started": window_started,
        "sigma_1m_pct": priced["sigma_1m_pct"],
        "z_score": priced["z_score"],
        "z_price": priced["z_price"],
        "ret_1m_pct": round(ret_1m * 100.0, 4),
        "ret_3m_pct": round(ret_3m * 100.0, 4),
        "cvd_15s_ratio": round(cvd_ratio, 3),
        "obi_imbalance": round(obi_imb, 3),
        "price_source": str(ctx.get("price_source") or "UNKNOWN"),
        "price_verified": ctx.get("price_verified") is True and ctx.get("price_source") in _SPOT_SOURCES
                          and "received_ms" in ctx,
        "price_received_ms": ctx.get("received_ms"),
        "price_close_ms": anchor,
        "ws_active": ws_active,
        "pro_case": pro_case,
        "model_source": "STUDENT_T_JUMP_2.0",
    }


def _resolve_crypto_window_outcome(
    sym: str,
    start_dt: datetime,
    end_dt: datetime,
    *,
    transport: TransportFn | None = None,
    cache: dict[tuple[str, int, int], tuple[float, float, bool] | None] | None = None,
) -> tuple[float, float, bool] | None:
    """按币安 1m K 线精确核对某 5m/15m 窗口的开盘价、收盘价与上涨胜负。"""
    start_ms = int(start_dt.timestamp() * 1000)
    end_ms = int(end_dt.timestamp() * 1000)
    key = (sym, start_ms, end_ms)
    if cache is not None and key in cache:
        return cache[key]

    klines = fetch_binance_1m_klines(
        sym,
        limit=25,
        start_ms=start_ms,
        end_ms=end_ms - 1,
        timeout=6.0,
        transport=transport,
    )
    if not klines:
        if cache is not None:
            cache[key] = None
        return None
    # 严禁跨分钟误匹配：open_bar 必须在窗口起点 ±15s 内，close_bar 必须在最后一分钟 (end_ms - 60_000) ±15s 内
    open_bar = min(klines, key=lambda k: abs(k["open_ms"] - start_ms))
    close_target_ms = end_ms - 60_000
    close_bar = min(klines, key=lambda k: abs(k["open_ms"] - close_target_ms))
    if abs(open_bar["open_ms"] - start_ms) > 15_000 or abs(close_bar["open_ms"] - close_target_ms) > 15_000:
        if cache is not None:
            cache[key] = None
        return None
    open_px = float(open_bar["open"])
    close_px = float(close_bar["close"])
    if open_px <= 0 or close_px <= 0:
        if cache is not None:
            cache[key] = None
        return None
    res = (open_px, close_px, close_px >= open_px)
    if cache is not None:
        cache[key] = res
    return res


def auto_settle_expired_crypto_bets(
    ledger: Any,
    *,
    now: datetime | None = None,
    transport: TransportFn | None = None,
    client: Any = None,
) -> list[dict[str, Any]]:
    """仅按官方裁决结算。分钟线只能用于诊断，待决仓位继续占用资金。"""
    from quant_system.engine.paper_validation import evidence_time

    ref_now = now or datetime.now(timezone.utc)
    if ref_now.utcoffset() is None:
        return []
    if client is None and transport is None:
        from quant_system.prediction.polymarket_client import PolymarketClient

        client = PolymarketClient(timeout=5.0)
    if not callable(getattr(client, "fetch_market_resolution", None)):
        return []

    cache: dict[str, tuple[dict[str, Any], datetime] | None] = {}

    def _official(rec: dict[str, Any]) -> tuple[dict[str, Any], datetime] | None:
        mid = str(rec.get("market_id") or "").strip()
        if not mid or str(rec.get("venue") or "polymarket").strip().lower() != "polymarket":
            return None
        try:
            if ref_now - evidence_time(rec["end_date"]) < timedelta(seconds=12):
                return None
            if mid not in cache:
                cache[mid] = None
                info = client.fetch_market_resolution(mid, timeout=5.0)
                # 截止时间来自扫描开始。裁决实际收到前，不能校准本轮信号。
                observed = datetime.now(timezone.utc)
                if not isinstance(info, dict) or info.get("resolved") is not True:
                    return None
                if "received_utc" in info and evidence_time(info["received_utc"]) > observed:
                    return None
                cache[mid] = (info, max(ref_now, observed))
            return cache[mid]
        except (TypeError, KeyError, ValueError, OverflowError):
            return None

    raw_positions = (ledger.state or {}).get("positions") or []
    positions = raw_positions.values() if isinstance(raw_positions, dict) else raw_positions
    settled: list[dict[str, Any]] = []
    for pos in list(positions):
        result = _official(pos) if isinstance(pos, dict) else None
        if result is None:
            continue
        info, observed = result
        won = info.get("outcome_yes_won")
        if type(won) is not bool and not (won is None and info.get("is_void") is True):
            continue
        mid = str(pos["market_id"])
        res = ledger.settle_market(
            market_id=mid, outcome_yes_won=won, payout_per_share=0.5 if won is None else None,
            now=observed, verdict=info,
        )
        if res.get("ok"):
            settled.append({
                "market_id": mid,
                "symbol": str(pos.get("underlying_symbol") or "").strip().upper(),
                "open_price": 0.0,
                "close_price": 0.0,
                "outcome_up_won": won,
                "settled_utc": observed.astimezone(timezone.utc).isoformat(),
                "resolution_method": "POLYMARKET_GAMMA_OFFICIAL",
                "pnl_usd": res.get("pnl_usd", 0.0),
            })

    # 已离场的记录只回填诊断评分，影子组不使用真实资金。
    for key, method, limit in (
        ("settled", "backfill_early_exit_brier", 25),
        ("shadow_5m_open", "settle_shadow_observation", 30),
    ):
        apply_result = getattr(ledger, method, None)
        if not callable(apply_result):
            continue
        for rec in list((ledger.state or {}).get(key) or []):
            if not isinstance(rec, dict):
                continue
            kwargs = {}
            if key == "settled":
                if rec.get("settlement_type") != "EARLY_EXIT" or not rec.get("pending_brier_backfill", True):
                    continue
                if rec.get("model_brier") is not None and rec.get("market_brier") is not None:
                    continue
                kwargs["settled_utc"] = str(rec.get("settled_utc") or "")
            result = _official(rec)
            if result is None:
                continue
            info, observed = result
            won = info.get("outcome_yes_won")
            if type(won) is not bool and not (won is None and info.get("is_void") is True):
                continue
            if apply_result(market_id=str(rec["market_id"]), outcome_yes_won=won,
                            now=observed, verdict=info, **kwargs).get("ok"):
                limit -= 1
                if limit == 0:
                    break
    return settled
