"""Route A 支柱一：Deribit 实时期权曲面定价引擎（Breeden-Litzenberger 数字价差 + 单触及反射 + 因果 VRP 校准）。

核心金融工程原理（零样本内刷分、严格零未来函数）：
1. 免费免密钥直连 Deribit 公共期权全链 (`get_book_summary_by_currency`)，按到期日与行权价构建无套利总方差曲面 sigma^2(K, T) * T；
2. 因果 Q -> P 方差风险溢价 (VRP) 校准：利用决策时刻之前严格闭合的币安 1h K 线计算近 7 日年化已实现波动率 RV_7d，
   与 Deribit 近月平值隐含波动率 IV_ATM 求比值 vrp_ratio = clamp(RV_7d / IV_ATM, 0.78, 1.02)，
   消除机构看跌期权崩盘险溢价导致的 Q 测度虚高；
3. 严格区分两类合约支付结构：
   - 欧式门槛盘 (`above / below $K on date`)：使用 Breeden-Litzenberger 数字看涨价差法
     -(C(K + dK) - C(K - dK)) / (2 * dK)，自动吸收波动率微笑斜率 d(sigma)/dK * Vega；
   - 美式单触及障碍盘 (`reach / hit / dip to $K by date`)：应用 GBM 反射原理闭式单触及概率公式；
4. 实盘 CLOB L2 吃单扣费核算：拉取 Polymarket Crypto 活跃门槛盘（剔除 5m/15m Up/Down 绞肉机），
   计算真实 CLOB VWAP 与 Polymarket 2026 动态费率后的净优势与 1/4 凯利定容，支持全自动写入模拟盘执行。
"""

from __future__ import annotations

import math
import re
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import atomic_write_json
from quant_system.paths import PREDICTION_DERIBIT_SCAN_PATH
from quant_system.prediction.logit_market_maker import polymarket_dynamic_taker_fee
from quant_system.prediction.polymarket_client import (
    PolymarketClient,
    _parse_json_list,
    simulate_clob_fill,
)
from quant_system.prediction.risk_gates import (
    audit_rule_and_oracle_risk,
    evaluate_risk_free_hurdle,
)
from quant_system.prediction.superforecaster import binary_fractional_kelly
from quant_system.venues.base import TransportFn, decode_transport_result, make_json_transport, to_float

# re-exports restored after lint autofix

DERIBIT_PUBLIC_API = "https://www.deribit.com/api/v2/public"
BINANCE_KLINES_API = "https://api.binance.com/api/v3/klines"
_DERIBIT_DEFAULT_TX: TransportFn = make_json_transport(venue_label="Deribit Public")
_BINANCE_RV_DEFAULT_TX: TransportFn = make_json_transport(venue_label="Binance RV Klines")

_SURFACE_CACHE_LOCK = threading.Lock()
_SURFACE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_RV_CACHE: dict[str, tuple[float, float]] = {}

_CRYPTO_STRIKE_RE = re.compile(
    r"\b(?P<asset>bitcoin|btc|ethereum|eth)\b.*?"
    r"\b(?P<verb>above|below|under|over|reach|hit|touch|dip\s+to|drop\s+to|fall\s+to)\b"
    r".*?\$(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<unit>[kmb])?\b",
    flags=re.IGNORECASE,
)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(float(x) / math.sqrt(2.0)))


def _parse_iso_utc(raw: str | None) -> datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _black76_call_undiscounted(F: float, K: float, iv: float, T: float) -> float:
    """无贴现 Black-76 看涨期权价格（用于 Breeden-Litzenberger 数字看涨价差数值偏导）。"""
    if F <= 0.0 or K <= 0.0:
        return 0.0
    if T <= 1e-8 or iv <= 1e-6:
        return max(0.0, F - K)
    s = iv * math.sqrt(T)
    d1 = (math.log(F / K) + 0.5 * iv * iv * T) / s
    d2 = d1 - s
    return max(0.0, F * _norm_cdf(d1) - K * _norm_cdf(d2))


def parse_crypto_strike_question(question: str, end_date: str) -> dict[str, Any] | None:
    """解析 Polymarket 加密价格门槛盘：(asset, payoff_type, strike_usd, end_dt)。严禁匹配 5m/15m Up/Down 盘。"""
    q = str(question or "").strip()
    if not q or "up or down" in q.lower():
        return None
    m = _CRYPTO_STRIKE_RE.search(q)
    if not m:
        return None
    raw_asset = m.group("asset").strip().lower()
    asset = "BTC" if raw_asset in {"bitcoin", "btc"} else "ETH"
    verb = re.sub(r"\s+", " ", m.group("verb").strip().lower())
    try:
        strike = float(m.group("num").replace(",", ""))
    except ValueError:
        return None
    unit = (m.group("unit") or "").lower()
    if unit == "k":
        strike *= 1_000.0
    elif unit == "m":
        strike *= 1_000_000.0
    elif unit == "b":
        strike *= 1_000_000_000.0
    if strike <= 0.0:
        return None

    end_dt = _parse_iso_utc(end_date)
    if end_dt is None:
        return None

    if verb in {"reach", "hit", "touch"}:
        payoff_type = "TOUCH_UP"
    elif verb in {"dip to", "drop to", "fall to"}:
        payoff_type = "TOUCH_DOWN"
    elif verb in {"below", "under"}:
        payoff_type = "EURO_BELOW"
    else:
        payoff_type = "EURO_ABOVE"

    return {
        "asset": asset,
        "payoff_type": payoff_type,
        "strike_usd": round(strike, 2),
        "end_dt": end_dt,
    }


def build_deribit_surface_from_rows(
    currency: str,
    rows: list[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """将 Deribit 期权摘要原始列表构造成按到期日分组的波动率曲面结构。"""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ccy = str(currency or "BTC").strip().upper()
    by_expiry: dict[str, dict[str, Any]] = {}
    spot_est = 0.0
    min_spot_t = 1e9

    for r in rows or []:
        if not isinstance(r, dict):
            continue
        name = str(r.get("instrument_name") or "").strip()
        parts = name.split("-")
        if len(parts) != 4:
            continue
        _, exp_s, k_s, cp = parts
        iv_pct = to_float(r.get("mark_iv"), 0.0)
        up = to_float(r.get("underlying_price"), 0.0)
        if iv_pct <= 5.0 or iv_pct >= 400.0 or up <= 0.0:
            continue
        try:
            exp_dt = datetime.strptime(exp_s, "%d%b%y").replace(hour=8, minute=0, tzinfo=timezone.utc)
            strike = float(k_s)
        except ValueError:
            continue
        t_yr = (exp_dt - ref_now).total_seconds() / (365.0 * 86400.0)
        if t_yr <= 0.0002:
            continue
        exp_key = exp_dt.isoformat(timespec="seconds")
        bucket = by_expiry.setdefault(
            exp_key,
            {
                "expiry_utc": exp_key,
                "t_yr": t_yr,
                "forward_price": up,
                "strikes": {},
            },
        )
        bucket["forward_price"] = up
        st_list = bucket["strikes"].setdefault(strike, [])
        st_list.append(iv_pct / 100.0)
        if t_yr < min_spot_t:
            min_spot_t = t_yr
            spot_est = up

    # 规整每个到期日的行权价数组（去重求均）
    expiries_sorted: list[dict[str, Any]] = []
    for item in sorted(by_expiry.values(), key=lambda x: x["t_yr"]):
        pts = sorted(
            (float(k), sum(vals) / len(vals))
            for k, vals in item["strikes"].items()
            if vals
        )
        if pts:
            expiries_sorted.append({
                "expiry_utc": item["expiry_utc"],
                "t_yr": float(item["t_yr"]),
                "forward_price": float(item["forward_price"]),
                "points": pts,
            })

    # 提取 3-14 天最近平值 ATM IV 作为 VRP 参考基准
    atm_iv = 0.55
    if expiries_sorted and spot_est > 0.0:
        ref_exp = min(expiries_sorted, key=lambda e: abs(e["t_yr"] - (7.0 / 365.0)))
        atm_pt = min(ref_exp["points"], key=lambda kv: abs(kv[0] - ref_exp["forward_price"]))
        atm_iv = float(atm_pt[1])

    return {
        "currency": ccy,
        "as_of_utc": ref_now.isoformat(timespec="seconds"),
        "spot_price": round(spot_est, 4),
        "atm_iv": round(atm_iv, 4),
        "options_count": len(rows or []),
        "expiries": expiries_sorted,
    }


def fetch_deribit_option_surface(
    currency: str,
    *,
    timeout: float = 8.0,
    cache_ttl_sec: float = 60.0,
    transport: TransportFn | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """免费免密钥拉取 Deribit 公共期权全链并构建波动率曲面（带 60s 内存缓存）。"""
    ccy = str(currency or "BTC").strip().upper()
    now_mono = time.monotonic()
    if transport is None and cache_ttl_sec > 0:
        with _SURFACE_CACHE_LOCK:
            cached = _SURFACE_CACHE.get(ccy)
            if cached is not None and (now_mono - cached[0]) <= cache_ttl_sec:
                return cached[1]

    fn = transport or _DERIBIT_DEFAULT_TX
    qs = urllib.parse.urlencode({"currency": ccy, "kind": "option"})
    try:
        raw = fn("GET", f"{DERIBIT_PUBLIC_API}/get_book_summary_by_currency?{qs}", {}, None, float(timeout))
        data = decode_transport_result(raw, f"Deribit {ccy} Options")
        rows = data.get("result") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not rows:
            return None
        surf = build_deribit_surface_from_rows(ccy, rows, now=now)
        if not surf.get("expiries"):
            return None
        if transport is None:
            with _SURFACE_CACHE_LOCK:
                _SURFACE_CACHE[ccy] = (now_mono, surf)
        return surf
    except Exception:  # noqa: BLE001
        return None


def estimate_causal_realized_vol_7d(
    currency: str,
    *,
    timeout: float = 6.0,
    cache_ttl_sec: float = 300.0,
    transport: TransportFn | None = None,
    now: datetime | None = None,
) -> float | None:
    """严格因果计算近 7 日已闭合 1h K 线年化已实现波动率 RV_7d（绝不包含当前未收盘残缺 K 线）。"""
    ccy = str(currency or "BTC").strip().upper()
    sym = f"{ccy}USDT"
    now_mono = time.monotonic()
    if transport is None and cache_ttl_sec > 0:
        with _SURFACE_CACHE_LOCK:
            cached = _RV_CACHE.get(ccy)
            if cached is not None and (now_mono - cached[0]) <= cache_ttl_sec:
                return cached[1]

    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_ms = ref_now.timestamp() * 1000.0
    fn = transport or _BINANCE_RV_DEFAULT_TX
    qs = urllib.parse.urlencode({"symbol": sym, "interval": "1h", "limit": 170})
    try:
        raw = fn("GET", f"{BINANCE_KLINES_API}?{qs}", {}, None, float(timeout))
        rows = decode_transport_result(raw, f"Binance 1h Klines {sym}")
        if not isinstance(rows, list) or len(rows) < 24:
            return None
        # 严格过滤已闭合 K 线 (close_ms <= now_ms)
        closes: list[float] = []
        for bar in rows:
            if not isinstance(bar, (list, tuple)) or len(bar) < 7:
                continue
            close_ms = float(bar[6])
            c_px = float(bar[4])
            if close_ms <= now_ms and c_px > 0.0:
                closes.append(c_px)
        if len(closes) < 24:
            return None
        rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes)) if closes[i - 1] > 0]
        if len(rets) < 20:
            return None
        mean_r = sum(rets) / len(rets)
        var_1h = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
        rv_ann = math.sqrt(max(1e-9, var_1h) * 24.0 * 365.0)
        rv_clamped = max(0.15, min(2.20, rv_ann))
        if transport is None:
            with _SURFACE_CACHE_LOCK:
                _RV_CACHE[ccy] = (now_mono, rv_clamped)
        return rv_clamped
    except Exception:  # noqa: BLE001
        return None


def _normalize_deribit_surface(surface: dict[str, Any] | None) -> dict[str, Any]:
    """统一规整 Deribit 期权曲面（兼容标准 expiries 列表或测试/外部扁平 points 列表，补齐缺失元字段）。"""
    if not isinstance(surface, dict):
        return {"spot_price": 0.0, "atm_iv": 0.55, "options_count": 0, "expiries": []}

    spot_fb = float(surface.get("spot_price") or surface.get("forward_price") or 0.0)
    fwd_fb = float(surface.get("forward_price") or spot_fb or 0.0)
    raw_exps = surface.get("expiries")
    exps_out: list[dict[str, Any]] = []

    if isinstance(raw_exps, list) and raw_exps:
        for exp in raw_exps:
            if not isinstance(exp, dict):
                continue
            t_yr = max(1e-4, float(exp.get("t_yr") or 0.04))
            fwd_e = float(exp.get("forward_price") or fwd_fb)
            by_k: dict[float, list[float]] = {}
            for pt in exp.get("points") or []:
                if isinstance(pt, dict):
                    k_v = pt.get("strike")
                    iv_v = pt.get("iv")
                elif isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    k_v, iv_v = pt[0], pt[1]
                else:
                    continue
                if k_v is None or iv_v is None:
                    continue
                kf, ivf = float(k_v), float(iv_v)
                if kf > 0.0 and ivf > 0.0:
                    by_k.setdefault(kf, []).append(ivf)
            pts_sorted = sorted((k, sum(vs) / len(vs)) for k, vs in by_k.items())
            if pts_sorted:
                exps_out.append({
                    **exp,
                    "t_yr": t_yr,
                    "forward_price": fwd_e,
                    "points": pts_sorted,
                })
        exps_out.sort(key=lambda e: float(e["t_yr"]))
    elif isinstance(surface.get("points"), list) and surface["points"]:
        buckets: dict[float, dict[float, list[float]]] = {}
        for pt in surface["points"]:
            if isinstance(pt, dict):
                k_v = pt.get("strike")
                iv_v = pt.get("iv")
                t_v = max(1e-4, float(pt.get("t_yr") or surface.get("t_yr") or 0.04))
            elif isinstance(pt, (list, tuple)) and len(pt) >= 2:
                k_v, iv_v = pt[0], pt[1]
                t_v = max(1e-4, float(surface.get("t_yr") or 0.04))
            else:
                continue
            if k_v is None or iv_v is None:
                continue
            kf, ivf = float(k_v), float(iv_v)
            if kf > 0.0 and ivf > 0.0:
                buckets.setdefault(round(t_v, 6), {}).setdefault(kf, []).append(ivf)
        for t_yr, by_k in sorted(buckets.items(), key=lambda kv: kv[0]):
            pts_sorted = sorted((k, sum(vs) / len(vs)) for k, vs in by_k.items())
            if pts_sorted:
                exps_out.append({
                    "t_yr": float(t_yr),
                    "forward_price": fwd_fb,
                    "points": pts_sorted,
                })

    total_pts = sum(len(e.get("points") or []) for e in exps_out)
    atm_iv = surface.get("atm_iv")
    if atm_iv is None:
        if exps_out and fwd_fb > 0.0:
            ref_e = min(exps_out, key=lambda e: abs(float(e["t_yr"]) - 7.0 / 365.0))
            atm_pt = min(ref_e["points"], key=lambda kv: abs(kv[0] - float(ref_e.get("forward_price") or fwd_fb)))
            atm_iv = float(atm_pt[1])
        else:
            atm_iv = 0.55

    return {
        **surface,
        "spot_price": spot_fb,
        "forward_price": fwd_fb,
        "atm_iv": float(atm_iv),
        "options_count": int(surface.get("options_count") if surface.get("options_count") is not None else total_pts),
        "expiries": exps_out,
    }


def interpolate_surface_iv_and_forward(
    surface: dict[str, Any],
    strike: float,
    target_t_yr: float,
) -> tuple[float | None, float]:
    """在 (K, T) 曲面做无套利总方差 (sigma^2 * T) 期限插值与行权价微笑线性插值。"""
    norm_surf = _normalize_deribit_surface(surface)
    exps = list(norm_surf.get("expiries") or [])
    spot_fb = float(norm_surf.get("spot_price") or 0.0)
    if not exps or strike <= 0.0 or target_t_yr <= 0.0:
        return None, spot_fb

    def _iv_at_exp(exp_item: dict[str, Any], k_val: float) -> float:
        pts: list[tuple[float, float]] = exp_item["points"]
        if k_val <= pts[0][0]:
            return float(pts[0][1])
        if k_val >= pts[-1][0]:
            return float(pts[-1][1])
        for i in range(len(pts) - 1):
            k0, iv0 = pts[i]
            k1, iv1 = pts[i + 1]
            if k0 <= k_val <= k1:
                w = (k_val - k0) / max(1e-9, k1 - k0)
                return float(iv0 * (1.0 - w) + iv1 * w)
        return float(pts[0][1])

    if target_t_yr <= exps[0]["t_yr"]:
        return _iv_at_exp(exps[0], strike), float(exps[0]["forward_price"])
    if target_t_yr >= exps[-1]["t_yr"]:
        return _iv_at_exp(exps[-1], strike), float(exps[-1]["forward_price"])

    for i in range(len(exps) - 1):
        e0 = exps[i]
        e1 = exps[i + 1]
        t0, t1 = float(e0["t_yr"]), float(e1["t_yr"])
        if t0 <= target_t_yr <= t1:
            iv0 = _iv_at_exp(e0, strike)
            iv1 = _iv_at_exp(e1, strike)
            v0 = (iv0 * iv0) * t0
            v1 = (iv1 * iv1) * t1
            w = (target_t_yr - t0) / max(1e-9, t1 - t0)
            tot_var = max(1e-9, v0 * (1.0 - w) + v1 * w)
            iv_out = math.sqrt(tot_var / target_t_yr)
            fwd_out = float(e0["forward_price"]) * (1.0 - w) + float(e1["forward_price"]) * w
            return iv_out, fwd_out

    return _iv_at_exp(exps[0], strike), float(exps[0]["forward_price"])


def price_crypto_strike_from_surface(
    *,
    surface: dict[str, Any],
    strike_usd: float,
    payoff_type: str,
    target_t_yr: float,
    vrp_ratio: float = 0.90,
) -> dict[str, Any] | None:
    """按 Breeden-Litzenberger 数字价差（欧式）或 GBM 反射原理（美式单触及）计算 P 测度公允概率。"""
    iv_q, fwd = interpolate_surface_iv_and_forward(surface, strike_usd, target_t_yr)
    if iv_q is None or fwd <= 0.0 or strike_usd <= 0.0 or target_t_yr <= 0.0:
        return None

    vrp = max(0.78, min(1.02, float(vrp_ratio)))
    iv_p = max(0.10, min(3.0, iv_q * vrp))
    pt = str(payoff_type or "EURO_ABOVE").strip().upper()

    if pt in {"EURO_ABOVE", "EURO_BELOW"}:
        # Breeden-Litzenberger 精确数字看涨价差：自动包含波动率微笑斜率 d(sigma)/dK * Vega
        dk = max(1.0, strike_usd * 0.005)
        k_lo = max(1.0, strike_usd - dk)
        k_hi = strike_usd + dk
        iv_lo_q, _ = interpolate_surface_iv_and_forward(surface, k_lo, target_t_yr)
        iv_hi_q, _ = interpolate_surface_iv_and_forward(surface, k_hi, target_t_yr)
        iv_lo_p = max(0.10, (iv_lo_q or iv_q) * vrp)
        iv_hi_p = max(0.10, (iv_hi_q or iv_q) * vrp)
        c_lo = _black76_call_undiscounted(fwd, k_lo, iv_lo_p, target_t_yr)
        c_hi = _black76_call_undiscounted(fwd, k_hi, iv_hi_p, target_t_yr)
        p_above = max(0.005, min(0.995, (c_lo - c_hi) / max(1e-9, k_hi - k_lo)))
        prob_yes = p_above if pt == "EURO_ABOVE" else (1.0 - p_above)
        method = "BREEDEN_LITZENBERGER_SMILE"
    else:
        # 美式单触及障碍期权：GBM 反射原理闭式公式
        is_up = pt == "TOUCH_UP"
        if (is_up and fwd >= strike_usd) or ((not is_up) and fwd <= strike_usd):
            prob_yes = 0.995
        else:
            s = iv_p * math.sqrt(target_t_yr)
            mu = -0.5 * iv_p * iv_p
            b = math.log(strike_usd / fwd)
            if is_up:
                d1 = (-b + mu * target_t_yr) / max(1e-9, s)
                d2 = (-b - mu * target_t_yr) / max(1e-9, s)
            else:
                d1 = (b - mu * target_t_yr) / max(1e-9, s)
                d2 = (b + mu * target_t_yr) / max(1e-9, s)
            exponent = max(-40.0, min(40.0, 2.0 * mu * b / max(1e-9, iv_p * iv_p)))
            raw_p = _norm_cdf(d1) + math.exp(exponent) * _norm_cdf(d2)
            prob_yes = max(0.005, min(0.995, raw_p))
        method = "GBM_REFLECTION_ONE_TOUCH"

    return {
        "prob_yes": round(prob_yes, 4),
        "prob_no": round(1.0 - prob_yes, 4),
        "iv_q_pct": round(iv_q * 100.0, 2),
        "iv_p_pct": round(iv_p * 100.0, 2),
        "vrp_ratio": round(vrp, 3),
        "forward_price": round(fwd, 2),
        "pricing_method": method,
    }


def build_deribit_shadow_hedge(
    *,
    surface: dict[str, Any],
    strike_usd: float,
    side: str,
    payoff_type: str,
    target_t_yr: float,
    entry_prob: float,
    stake_usd: float,
    resolution_source: str = "",
) -> dict[str, Any]:
    """构建仅记账的 Deribit 垂直价差 & 超级复制影子对冲，量化基差风险与净锁定边际（绝不向 Deribit 发单）。"""
    norm_surf = _normalize_deribit_surface(surface)
    ccy = str(norm_surf.get("currency") or "BTC").strip().upper()
    default_step = 1000.0 if ccy == "BTC" else 50.0
    exps = list(norm_surf.get("expiries") or [])
    k_lo_near = strike_usd - default_step
    k_hi_near = strike_usd + default_step
    if exps:
        ref_exp = min(exps, key=lambda e: abs(float(e.get("t_yr") or 0.0) - max(1e-4, float(target_t_yr))))
        pts_k = sorted({float(k) for k, _ in (ref_exp.get("points") or [])})
        below_ks = [k for k in pts_k if k < strike_usd]
        above_ks = [k for k in pts_k if k > strike_usd]
        if below_ks:
            k_lo_near = below_ks[-1]
        if above_ks:
            k_hi_near = above_ks[0]

    def _call_px(k_val: float) -> tuple[float, float]:
        iv_q, fwd = interpolate_surface_iv_and_forward(norm_surf, max(1.0, k_val), max(1e-4, float(target_t_yr)))
        c_val = _black76_call_undiscounted(max(1.0, fwd), max(1.0, k_val), max(0.10, float(iv_q or 0.55)), max(1e-4, float(target_t_yr)))
        return c_val, max(1.0, fwd)

    c_lo, fwd_px = _call_px(k_lo_near)
    c_mid, _ = _call_px(strike_usd)
    c_hi, _ = _call_px(k_hi_near)

    tight_width = max(1.0, k_hi_near - k_lo_near)
    tight_prob = max(0.01, min(0.99, (c_lo - c_hi) / tight_width))
    super_width = max(1.0, k_hi_near - strike_usd)
    super_prob = max(0.01, min(0.99, (c_mid - c_hi) / super_width))
    pt = str(payoff_type or "EURO_ABOVE").strip().upper()
    side_u = str(side or "YES").strip().upper()
    if pt == "EURO_BELOW":
        tight_prob = round(1.0 - tight_prob, 4)
        super_prob = round(1.0 - max(0.01, min(0.99, (c_lo - c_mid) / max(1.0, strike_usd - k_lo_near))), 4)

    poly_side_prob = float(entry_prob)
    hedge_prob_for_side = tight_prob if ((side_u == "YES") == (pt != "EURO_BELOW")) else (1.0 - tight_prob)
    super_prob_for_side = super_prob if ((side_u == "YES") == (pt != "EURO_BELOW")) else (1.0 - super_prob)
    super_rep_edge_pct = round((super_prob_for_side - poly_side_prob) * 100.0, 2)
    pin_zone_width = round(abs(k_hi_near - k_lo_near), 2)
    basis_risk = "HIGH_TOUCH_BARRIER" if pt.startswith("TOUCH") else "MEDIUM_TWAP_VS_SPOT"

    return {
        "shadow_only": True,
        "tight_spread": {
            "k_low": round(k_lo_near, 2),
            "k_high": round(k_hi_near, 2),
            "implied_prob": round(hedge_prob_for_side, 4),
            "lock_edge_pct": round((hedge_prob_for_side - poly_side_prob) * 100.0, 2),
            "pin_zone_width_usd": pin_zone_width,
        },
        "super_replication": {
            "k_anchor": round(strike_usd, 2),
            "k_cap": round(k_hi_near if pt != "EURO_BELOW" else k_lo_near, 2),
            "implied_prob": round(super_prob_for_side, 4),
            "net_edge_pct": super_rep_edge_pct,
            "pinned_zero_loss": bool(not pt.startswith("TOUCH")),
        },
        "settlement_basis_risk": basis_risk,
        "quanto_note": f"Deribit {ccy} 币本位 08:00 UTC 30m TWAP vs Polymarket ({resolution_source or 'Chainlink/Gamma'})",
        "forward_price": round(fwd_px, 2),
        "poly_notional_usd": round(float(stake_usd), 2),
    }


def scan_deribit_crypto_strike_opportunities(
    *,
    bankroll_usd: float = 1000.0,
    min_edge_pct: float = 4.0,
    kelly_fraction: float = 0.25,
    max_days_to_expiry: float = 45.0,
    min_liquidity_usd: float = 5000.0,
    fetch_clob_depth: bool = True,
    client: PolymarketClient | None = None,
    deribit_transport: TransportFn | None = None,
    kline_transport: TransportFn | None = None,
    surfaces_override: dict[str, dict[str, Any]] | None = None,
    raw_markets_override: list[dict[str, Any]] | None = None,
    clob_books_override: dict[str, dict[str, Any]] | None = None,
    save_path: Path | None = PREDICTION_DERIBIT_SCAN_PATH,
    persist: bool = True,
    risk_free_apy_pct: float = 4.5,
    now: datetime | None = None,
) -> dict[str, Any]:
    """扫描 Polymarket 加密价格门槛盘并基于 Deribit 期权曲面做 Breeden-Litzenberger + 因果 VRP 定价。"""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    pclient = client or PolymarketClient(timeout=10.0)
    errors: list[str] = []

    # 1) 构建 BTC / ETH 期权曲面与因果 VRP 校准比
    surfaces: dict[str, dict[str, Any]] = {}
    vrp_ratios: dict[str, float] = {}
    for ccy in ("BTC", "ETH"):
        if surfaces_override is not None:
            surf = surfaces_override.get(ccy)
        else:
            surf = fetch_deribit_option_surface(ccy, transport=deribit_transport, now=ref_now)
        if not surf:
            errors.append(f"Deribit {ccy} 期权曲面暂不可用")
            continue
        surf = _normalize_deribit_surface(surf)
        surfaces[ccy] = surf
        rv_7d = estimate_causal_realized_vol_7d(ccy, transport=kline_transport, now=ref_now)
        atm_iv = float(surf.get("atm_iv") or 0.55)
        if rv_7d is not None and atm_iv > 0.05:
            vrp_ratios[ccy] = round(max(0.78, min(1.02, rv_7d / atm_iv)), 3)
        else:
            vrp_ratios[ccy] = 0.90

    if not surfaces:
        out_empty = {
            "ok": False,
            "generated_utc": ref_now.isoformat(timespec="seconds"),
            "surfaces": {},
            "vrp_ratios": {},
            "matched_count": 0,
            "actionable_count": 0,
            "rows": [],
            "errors": errors,
        }
        return out_empty

    # 2) 拉取 Polymarket Crypto 标签活跃市场（tag_id=21）并解析门槛结构
    raw_markets: list[dict[str, Any]] = []
    if raw_markets_override is not None:
        raw_markets = list(raw_markets_override)
    else:
        qs = urllib.parse.urlencode({
            "active": "true",
            "closed": "false",
            "tag_id": "21",
            "order": "volume24hr",
            "ascending": "false",
            "limit": 100,
        })
        try:
            raw_res = pclient._transport("GET", f"{pclient.gamma_url}/markets?{qs}", {}, None, min(pclient.timeout, 10.0))
            decoded = decode_transport_result(raw_res, "Polymarket Crypto Tag Markets")
            if isinstance(decoded, list):
                raw_markets = decoded
        except Exception as exc:  # noqa: BLE001
            errors.append(f"Gamma Crypto 市场拉取失败: {exc}")

    parsed_candidates: list[tuple[dict[str, Any], dict[str, Any], float]] = []
    for mk in raw_markets:
        if not isinstance(mk, dict) or mk.get("closed") or mk.get("archived"):
            continue
        liq = to_float(mk.get("liquidityNum", mk.get("liquidity")), 0.0)
        if liq < float(min_liquidity_usd):
            continue
        sem = parse_crypto_strike_question(str(mk.get("question") or ""), str(mk.get("endDate") or ""))
        if sem is None or sem["asset"] not in surfaces:
            continue
        rem_days = (sem["end_dt"] - ref_now).total_seconds() / 86400.0
        if not (0.08 <= rem_days <= float(max_days_to_expiry)):
            continue
        parsed_candidates.append((mk, sem, rem_days))

    # 3) 批量拉取 CLOB L2 真实盘口
    clob_books: dict[str, dict[str, Any]] = dict(clob_books_override or {})
    if fetch_clob_depth and clob_books_override is None and parsed_candidates:
        toks: list[str] = []
        for mk, _, _ in parsed_candidates[:30]:
            ids = [str(x) for x in _parse_json_list(mk.get("clobTokenIds"))]
            for tid in ids[:2]:
                if tid:
                    toks.append(tid)
        if toks:
            try:
                clob_books = pclient.fetch_clob_books_batch(toks, max_workers=6, per_req_timeout=2.5)
            except Exception:  # noqa: BLE001
                clob_books = {}

    # 4) 逐场定价 + 真实 CLOB VWAP & 费率扣减 + 1/4 凯利定容
    probe_stake = max(10.0, min(40.0, float(bankroll_usd) * 0.03))
    rows: list[dict[str, Any]] = []
    for mk, sem, rem_days in parsed_candidates[:30]:
        mid = str(mk.get("id") or mk.get("conditionId") or "").strip()
        if not mid:
            continue
        prices = [to_float(x, -1.0) for x in _parse_json_list(mk.get("outcomePrices"))]
        if len(prices) < 2 or not (0.03 <= prices[0] <= 0.97):
            continue
        toks = [str(x) for x in _parse_json_list(mk.get("clobTokenIds"))]
        tok_y = toks[0] if len(toks) >= 1 else ""
        tok_n = toks[1] if len(toks) >= 2 else ""
        bk_y = clob_books.get(tok_y) if tok_y else None
        bk_n = clob_books.get(tok_n) if tok_n else None

        m_yes = float(prices[0])
        book_source = "GAMMA_FALLBACK"
        vwap_y = to_float(mk.get("bestAsk"), min(0.98, m_yes + 0.01))
        bid_y = to_float(mk.get("bestBid"), max(0.02, m_yes - 0.01))
        vwap_n = max(0.02, min(0.98, round(1.0 - bid_y, 4)))
        depth_ok_y = True
        depth_ok_n = True
        slip_y = 0.0
        slip_n = 0.0

        if isinstance(bk_y, dict) and ((bk_y.get("asks") or []) or (bk_y.get("bids") or [])):
            book_source = "CLOB_L2"
            bb = to_float(bk_y.get("best_bid"), 0.0)
            ba = to_float(bk_y.get("best_ask"), 1.0)
            if bb > 0.0 and ba < 1.0 and ba >= bb - 0.005:
                m_yes = round(0.5 * (bb + ba), 4)
            fy = simulate_clob_fill(bk_y, side="BUY", stake_usd=probe_stake)
            if fy.get("ok"):
                vwap_y = float(fy["vwap_price"])
                slip_y = float(fy["slippage_bps"])
                depth_ok_y = bool(fy["depth_ok"] and slip_y <= 250.0 and 0.05 <= vwap_y <= 0.95)
            else:
                depth_ok_y = False

        if isinstance(bk_n, dict) and ((bk_n.get("asks") or []) or (bk_n.get("bids") or [])):
            book_source = "CLOB_L2"
            fn_fill = simulate_clob_fill(bk_n, side="BUY", stake_usd=probe_stake)
            if fn_fill.get("ok"):
                vwap_n = float(fn_fill["vwap_price"])
                slip_n = float(fn_fill["slippage_bps"])
                depth_ok_n = bool(fn_fill["depth_ok"] and slip_n <= 250.0 and 0.05 <= vwap_n <= 0.95)
            else:
                depth_ok_n = False

        ccy = sem["asset"]
        priced = price_crypto_strike_from_surface(
            surface=surfaces[ccy],
            strike_usd=sem["strike_usd"],
            payoff_type=sem["payoff_type"],
            target_t_yr=rem_days / 365.0,
            vrp_ratio=vrp_ratios.get(ccy, 0.90),
        )
        if priced is None:
            continue

        # 温和贝叶斯收缩（78% Deribit P-测度 + 22% 盘口共识），避免极端翼部模型噪声
        p_deribit_yes = float(priced["prob_yes"])
        cal_yes = round(max(0.02, min(0.98, 0.78 * p_deribit_yes + 0.22 * m_yes)), 4)
        cal_no = round(1.0 - cal_yes, 4)

        fees_enabled = bool(mk.get("feesEnabled", True))
        fee_y = polymarket_dynamic_taker_fee(vwap_y) if fees_enabled else 0.0
        fee_n = polymarket_dynamic_taker_fee(vwap_n) if fees_enabled else 0.0

        edge_y = (cal_yes - vwap_y - fee_y) * 100.0 if depth_ok_y else -99.0
        edge_n = (cal_no - vwap_n - fee_n) * 100.0 if depth_ok_n else -99.0

        if edge_y >= edge_n and edge_y >= float(min_edge_pct):
            action = "BET_YES"
            chosen_edge = round(edge_y, 2)
            entry_p = round(vwap_y, 4)
            chosen_cal = cal_yes
            chosen_fee = fee_y
            chosen_slip = slip_y
            chosen_depth_ok = depth_ok_y
        elif edge_n > edge_y and edge_n >= float(min_edge_pct):
            action = "BET_NO"
            chosen_edge = round(edge_n, 2)
            entry_p = round(vwap_n, 4)
            chosen_cal = cal_no
            chosen_fee = fee_n
            chosen_slip = slip_n
            chosen_depth_ok = depth_ok_n
        else:
            action = "PASS"
            chosen_edge = round(max(edge_y, edge_n), 2)
            entry_p = round(vwap_y if edge_y >= edge_n else vwap_n, 4)
            chosen_cal = cal_yes if edge_y >= edge_n else cal_no
            chosen_fee = fee_y if edge_y >= edge_n else fee_n
            chosen_slip = slip_y if edge_y >= edge_n else slip_n
            chosen_depth_ok = depth_ok_y if edge_y >= edge_n else depth_ok_n

        kelly_w = (
            binary_fractional_kelly(
                calibrated_prob=chosen_cal,
                market_price=min(0.98, entry_p + chosen_fee),
                kelly_fraction=kelly_fraction,
                max_event_cap=0.04,
            )
            if action != "PASS"
            else 0.0
        )
        stake_usd = round(max(0.0, float(bankroll_usd)) * kelly_w, 2)
        side_dir = "NO" if action == "BET_NO" else "YES"
        rule_audit = audit_rule_and_oracle_risk(mk)
        exp_profit_unit = max(0.0, (chosen_cal - entry_p - chosen_fee))
        hurdle = evaluate_risk_free_hurdle(
            net_profit_usd=exp_profit_unit,
            capital_locked_usd=entry_p,
            holding_days=float(rem_days),
            risk_free_apy_pct=float(risk_free_apy_pct),
            safety_margin_pct=2.0,
        )
        if action != "PASS" and ((not rule_audit.get("passed", True)) or (not hurdle.get("passed", True))):
            action = "PASS"
            kelly_w = 0.0
            stake_usd = 0.0
        shadow_hedge = build_deribit_shadow_hedge(
            surface=surfaces[ccy],
            strike_usd=sem["strike_usd"],
            side=side_dir,
            payoff_type=sem["payoff_type"],
            target_t_yr=rem_days / 365.0,
            entry_prob=entry_p,
            stake_usd=stake_usd,
            resolution_source=str(mk.get("resolutionSource") or mk.get("resolution_source") or ""),
        )

        rows.append({
            "market_id": mid,
            "question": str(mk.get("question") or "").strip(),
            "asset": ccy,
            "underlying_symbol": f"{ccy}USDT",
            "payoff_type": sem["payoff_type"],
            "strike_usd": sem["strike_usd"],
            "end_date": sem["end_dt"].isoformat(timespec="seconds"),
            "expiry_days": round(rem_days, 2),
            "forward_price": priced["forward_price"],
            "deribit_iv_q_pct": priced["iv_q_pct"],
            "deribit_iv_p_pct": priced["iv_p_pct"],
            "vrp_ratio": priced["vrp_ratio"],
            "pricing_method": priced["pricing_method"],
            "deribit_prob_yes": p_deribit_yes,
            "market_prob_yes": round(m_yes, 4),
            "calibrated_prob_yes": cal_yes,
            "calibrated_prob_no": cal_no,
            "action": action,
            "entry_price_prob": entry_p,
            "net_edge_pct": chosen_edge,
            "taker_fee_pct": round(chosen_fee * 100.0, 2),
            "suggested_stake_usd": stake_usd,
            "book_source": book_source,
            "clob_depth_ok": chosen_depth_ok,
            "entry_slippage_bps": round(chosen_slip, 1),
            "liquidity_usd": round(to_float(mk.get("liquidityNum", mk.get("liquidity")), 0.0), 2),
            "clob_token_yes": tok_y,
            "clob_token_no": tok_n,
            "rule_risk_tier": rule_audit["tier"],
            "net_apy_pct": hurdle["net_apy_pct"],
            "excess_apy_pct": hurdle["excess_apy_pct"],
            "shadow_hedge": shadow_hedge,
            "settlement_basis_risk": shadow_hedge["settlement_basis_risk"],
        })

    rows.sort(key=lambda r: (0 if r["action"] != "PASS" else 1, -float(r["net_edge_pct"]), float(r["expiry_days"])))
    actionable = [r for r in rows if r["action"] != "PASS"]

    out = {
        "ok": True,
        "generated_utc": ref_now.isoformat(timespec="seconds"),
        "surfaces": {
            ccy: {
                "spot_price": float(s.get("spot_price") or 0.0),
                "atm_iv_pct": round(float(s.get("atm_iv") or 0.55) * 100.0, 2),
                "vrp_ratio": vrp_ratios.get(ccy, 0.90),
                "options_count": int(s.get("options_count") or 0),
                "expiries_count": len(s.get("expiries") or []),
            }
            for ccy, s in surfaces.items()
        },
        "vrp_ratios": vrp_ratios,
        "matched_count": len(rows),
        "actionable_count": len(actionable),
        "rows": rows,
        "errors": errors,
    }
    if persist and save_path is not None:
        atomic_write_json(save_path, out)
    return out


def execute_deribit_surface_paper_entries(
    scan_res: dict[str, Any],
    ledger: Any,
    *,
    max_deribit_open: int = 3,
    max_single_stake_usd: float = 40.0,
    require_clob_l2: bool = True,
    brier_kelly_mult: float = 1.0,
    max_entry_prob: float = 0.72,
    high_price_threshold: float = 0.65,
    high_price_min_edge_pct: float = 7.5,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """将 Deribit 期权曲面筛选出的高确信度加密门槛机会按跨支柱相关性封顶与赔率走廊自动写入预测模拟盘。"""
    from quant_system.prediction.prediction_ledger import check_correlated_exposure_cap, infer_underlying_symbol

    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    state = ledger.state or {}
    positions = list(state.get("positions") or [])
    settled = list(state.get("settled") or [])
    blocked_ids = {str(p.get("market_id") or "") for p in positions} | {str(s.get("market_id") or "") for s in settled}

    deribit_open = [p for p in positions if str(p.get("strategy_pillar") or "") == "DERIBIT_SURFACE"]
    if len(deribit_open) >= int(max_deribit_open):
        return []

    init_cap = max(50.0, float(state.get("initial_capital_usd") or 1000.0))
    eff_brier_mult = max(0.25, min(1.0, float(brier_kelly_mult or 1.0)))

    # 相关性聚类护栏：跨全盘定向持仓共享（同资产同方向同周最多 1 笔，且单资产总在途 <= 6% 本金）
    held_asset_side: set[tuple[str, str]] = {
        (infer_underlying_symbol(str(p.get("question") or ""), str(p.get("underlying_symbol") or "")), str(p.get("side") or "").upper())
        for p in deribit_open
    }
    tracked_positions: list[dict[str, Any]] = list(positions)

    placed: list[dict[str, Any]] = []
    for r in scan_res.get("rows") or []:
        if len(deribit_open) + len(placed) >= int(max_deribit_open):
            break
        act = str(r.get("action") or "PASS")
        if act not in {"BET_YES", "BET_NO"}:
            continue
        mid = str(r.get("market_id") or "").strip()
        if not mid or mid in blocked_ids:
            continue
        if require_clob_l2 and str(r.get("book_source") or "") != "CLOB_L2":
            continue
        if not bool(r.get("clob_depth_ok", False)):
            continue
        side_s = "YES" if act == "BET_YES" else "NO"
        sym = infer_underlying_symbol(str(r.get("question") or ""), str(r.get("underlying_symbol") or ""))
        if sym and (sym, side_s) in held_asset_side:
            continue

        entry_p = float(r.get("entry_price_prob") or 0.5)
        # 严守正凸性赔率走廊：拒买 >72¢ 负偏度“捡钢镚”单
        if not (0.12 <= entry_p <= float(max_entry_prob)):
            continue
        net_edge_pct = float(r.get("net_edge_pct") or 0.0)
        odds_mult = 1.0
        if entry_p > float(high_price_threshold):
            if net_edge_pct < float(high_price_min_edge_pct):
                continue
            odds_mult = 0.55

        cal_s = float(r.get("calibrated_prob_yes") if side_s == "YES" else r.get("calibrated_prob_no"))
        raw_s = float(r.get("deribit_prob_yes") if side_s == "YES" else (1.0 - float(r.get("deribit_prob_yes") or 0.5)))
        mkt_s = float(r.get("market_prob_yes") if side_s == "YES" else (1.0 - float(r.get("market_prob_yes") or 0.5)))
        raw_stake = round(min(float(max_single_stake_usd), float(r.get("suggested_stake_usd") or 0.0) * eff_brier_mult * odds_mult), 2)
        if raw_stake < 2.0:
            continue

        corr = check_correlated_exposure_cap(
            tracked_positions,
            underlying_symbol=sym,
            end_date=r.get("end_date"),
            side=side_s,
            stake_usd=raw_stake,
            initial_capital=init_cap,
            max_symbol_pct=0.06,
            min_stake_usd=2.0,
        )
        if not corr.get("ok"):
            continue
        stake = float(corr["adjusted_stake_usd"])

        res = ledger.place_paper_bet(
            market_id=mid,
            question=f"[Deribit期权] {r.get('question', mid)}",
            side=side_s,
            entry_prob=entry_p,
            calibrated_prob_side=cal_s,
            stake_usd=stake,
            extra_meta={
                "is_crypto_short": False,
                "strategy_pillar": "DERIBIT_SURFACE",
                "entry_mode": "DERIBIT_SURFACE",
                "payoff_type": r.get("payoff_type"),
                "deribit_iv_pct": r.get("deribit_iv_p_pct"),
                "vrp_ratio": r.get("vrp_ratio"),
                "expiry_days": r.get("expiry_days"),
                "raw_model_prob_side": round(max(0.01, min(0.99, raw_s)), 4),
                "mid_market_prob_side": round(max(0.01, min(0.99, mkt_s)), 4),
                "end_date": r.get("end_date"),
                "underlying_symbol": sym,
                "venue": "polymarket",
                "clob_token_yes": r.get("clob_token_yes"),
                "clob_token_no": r.get("clob_token_no"),
                "clob_token_id": r.get("clob_token_yes" if side_s == "YES" else "clob_token_no"),
                "book_source": r.get("book_source"),
                "entry_slippage_bps": r.get("entry_slippage_bps"),
                "resolution_source": "POLYMARKET_GAMMA_OFFICIAL",
                "shadow_hedge": r.get("shadow_hedge"),
                "rule_risk_tier": r.get("rule_risk_tier"),
                "net_apy_pct": r.get("net_apy_pct"),
                "excess_apy_pct": r.get("excess_apy_pct"),
                "settlement_basis_risk": r.get("settlement_basis_risk"),
            },
            now=ref_now,
        )
        if res.get("ok"):
            blocked_ids.add(mid)
            if sym:
                held_asset_side.add((sym, side_s))
            tracked_positions.append(dict(res["position"]))
            placed.append({
                "market_id": mid,
                "asset": r.get("asset"),
                "side": side_s,
                "entry_prob": entry_p,
                "stake_usd": float(res["position"]["stake_usd"]),
                "net_edge_pct": net_edge_pct,
                "payoff_type": r.get("payoff_type"),
            })
    return placed
