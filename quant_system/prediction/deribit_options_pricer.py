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
   计算盘口成交均价和模拟压力费用后的净优势，按分数凯利计算模拟仓位。
"""

from __future__ import annotations

import math
import re
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from quant_system.engine.paper_validation import evidence_time
from quant_system.io_utils import atomic_write_json
from quant_system.paths import PREDICTION_DERIBIT_SCAN_PATH
from quant_system.prediction.fee_model import buy_from_asks, fee_assumption
from quant_system.prediction.polymarket_client import (
    PolymarketClient,
    _market_identity,
    _parse_json_list,
    simulate_clob_fill,
    snapshot_book,
    visible_book,
)
from quant_system.prediction.prediction_ledger import TOUCH_PAPER_EVENT_CAP
from quant_system.prediction.risk_gates import (
    audit_rule_and_oracle_risk,
    evaluate_risk_free_hurdle,
)
from quant_system.prediction.superforecaster import (
    binary_fractional_kelly,
    compute_polymarket_taker_fee_rate,
)
from quant_system.venues.base import TransportFn, decode_transport_result, make_json_transport, to_float

# re-exports restored after lint autofix

DERIBIT_PUBLIC_API = "https://www.deribit.com/api/v2/public"
BINANCE_KLINES_API = "https://api.binance.com/api/v3/klines"
_DERIBIT_DEFAULT_TX: TransportFn = make_json_transport(venue_label="Deribit Public")
_BINANCE_RV_DEFAULT_TX: TransportFn = make_json_transport(venue_label="Binance RV Klines")

# Broadie-Glasserman-Kou (1997) 离散监控修正系数 beta = -zeta(1/2) / sqrt(2*pi)
BGK_DISCRETE_MONITORING_BETA: float = 0.582597
# Polymarket 加密触碰障碍盘官方按 Binance 1 分钟 K 线高低点判定（1/60 小时）
POLYMARKET_BINANCE_1M_HOURS: float = 1.0 / 60.0
# Vanna-Volga / 跳跃方差去偏折算权重：仅将翅膀高于 ATM 恐慌溢价的 35% 计入连续扩散波动率
BARRIER_SKEW_DIFFUSION_WEIGHT: float = 0.35
# 触价盘保留额外净安全边际（百分点），到期判定盘沿用原仓位上限。
TOUCH_BARRIER_EXTRA_MIN_EDGE_PCT: float = 2.5
SURFACE_PAPER_EVENT_CAP: float = 0.04

_SURFACE_CACHE_LOCK = threading.Lock()
_SURFACE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_RV_CACHE: dict[tuple[str, int], tuple[float, float]] = {}

_CRYPTO_STRIKE_RE = re.compile(
    r"\b(?P<asset>bitcoin|btc|ethereum|eth)\b.*?"
    r"\b(?P<verb>above|below|under|over|reach|hit|touch|dip\s+to|drop\s+to|fall\s+to)\b"
    r".*?\$(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<unit>[kmb])?\b",
    flags=re.IGNORECASE,
)
_RANGE_QUESTION_RE = re.compile(
    r"\bbetween\s+\$?\d[\d,]*(?:\.\d+)?[kmb]?\s+and\s+\$?\d[\d,]*(?:\.\d+)?[kmb]?\b"
    r"|\$\d[\d,]*(?:\.\d+)?[kmb]?\s*(?:-|–|—|to)\s*\$\d[\d,]*(?:\.\d+)?[kmb]?",
    flags=re.IGNORECASE,
)
_RACE_QUESTION_RE = re.compile(
    r"\b(?:reach|hit|touch|dip\s+to|drop\s+to|fall\s+to|above|below)\s+\$\d[\d,]*(?:\.\d+)?[kmb]?\b"
    r".*?\bbefore\b.*?"
    r"(?:\$\d[\d,]*(?:\.\d+)?[kmb]?|\b(?:reaches?|hits?|touches?|dips?|drops?|falls?)\b)"
    r"|\bwhich\s+(?:comes?|happens?|hits?|reaches?)\s+first\b",
    flags=re.IGNORECASE,
)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(float(x) / math.sqrt(2.0)))


def _scaled_norm_cdf(exponent: float, z: float) -> float:
    """数值稳定计算 exp(exponent) * Phi(z)，彻底避免正漂移时 exp(2*mu*b/sigma^2) 上溢。"""
    if z >= -6.0 and exponent <= 30.0:
        return math.exp(max(-700.0, exponent)) * _norm_cdf(z)
    if z < -6.0:
        log_arg = exponent - 0.5 * z * z
        if log_arg < -700.0:
            return 0.0
        # Mills ratio asymptotic expansion for Phi(z) when z << 0
        inv_z2 = 1.0 / (z * z)
        mills = (1.0 - inv_z2 + 3.0 * inv_z2 * inv_z2) / (math.sqrt(2.0 * math.pi) * abs(z))
        return math.exp(min(30.0, log_arg)) * max(0.0, mills)
    return min(1.0, math.exp(min(30.0, exponent)) * _norm_cdf(z))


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
    """解析 Polymarket 加密价格门槛盘：(asset, payoff_type, strike_usd, end_dt)。

    显式拦截：
    - 5m/15m Up or Down 短盘；
    - 区间盘（between $X and $Y / $X-$Y）；
    - 先后竞速盘（hit/reach $X before $Y）。
    """
    q = str(question or "").strip()
    if not q or "up or down" in q.lower():
        return None
    if _RANGE_QUESTION_RE.search(q) or _RACE_QUESTION_RE.search(q):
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


def _is_zombie_option_row(row: dict[str, Any]) -> bool:
    """过滤真正无流动性的僵尸期权合约：
    - 显式给出 best_bid / bid_price 且 <= 0 或非有限数 → 剔除（无做市买盘）
    - 显式给出 mark_iv 且 <= 0 或非有限数 → 剔除
    - 仅当 open_interest 与 volume 同时 <= 0（或仅提供其一且 <= 0）时剔除；
      允许有真实持仓 open_interest > 0 且存在做市买盘 best_bid > 0 的远月/OTM 零 24h 成交合约保留。
    """
    for bid_key in ("best_bid", "bid_price"):
        if bid_key in row and row[bid_key] is not None:
            val = to_float(row.get(bid_key), -1.0)
            if (not math.isfinite(val)) or val <= 0.0:
                return True

    if "mark_iv" in row and row["mark_iv"] is not None:
        iv_v = to_float(row.get("mark_iv"), -1.0)
        if (not math.isfinite(iv_v)) or iv_v <= 0.0:
            return True

    has_oi = "open_interest" in row and row["open_interest"] is not None
    has_vol = "volume" in row and row["volume"] is not None
    if has_oi and has_vol:
        oi_v = to_float(row.get("open_interest"), -1.0)
        vol_v = to_float(row.get("volume"), -1.0)
        oi_ok = math.isfinite(oi_v) and oi_v > 0.0
        vol_ok = math.isfinite(vol_v) and vol_v > 0.0
        if (not oi_ok) and (not vol_ok):
            return True
    elif has_oi:
        oi_v = to_float(row.get("open_interest"), -1.0)
        if (not math.isfinite(oi_v)) or oi_v <= 0.0:
            return True
    elif has_vol:
        vol_v = to_float(row.get("volume"), -1.0)
        if (not math.isfinite(vol_v)) or vol_v <= 0.0:
            return True

    return False


def _filter_monotone_convex_points(
    fwd: float,
    t_yr: float,
    pts: list[tuple[float, float]],
) -> tuple[list[tuple[float, float]], int]:
    """对单到期日微笑节点做轻量单调/凸性无套利核查，返回 (points, violation_count)。"""
    if len(pts) < 2 or fwd <= 0.0 or t_yr <= 0.0:
        return pts, 0
    violations = 0
    calls = [_black76_call_undiscounted(fwd, k, iv, t_yr) for k, iv in pts]
    for i in range(len(pts) - 1):
        dk = pts[i + 1][0] - pts[i][0]
        if dk <= 0.0:
            continue
        slope = (calls[i + 1] - calls[i]) / dk
        if slope > 1e-6 or slope < -1.0 - 1e-6:
            violations += 1
    for i in range(1, len(pts) - 1):
        k0, k1, k2 = pts[i - 1][0], pts[i][0], pts[i + 1][0]
        if k1 <= k0 or k2 <= k1:
            continue
        s_left = (calls[i] - calls[i - 1]) / (k1 - k0)
        s_right = (calls[i + 1] - calls[i]) / (k2 - k1)
        if s_right < s_left - 1e-4:
            violations += 1
    return pts, violations


def build_deribit_surface_from_rows(
    currency: str,
    rows: list[dict[str, Any]],
    *,
    now: datetime | None = None,
    spot_price_override: float | None = None,
) -> dict[str, Any]:
    """将 Deribit 期权摘要原始列表构造成按到期日分组的波动率曲面结构。

    净化规则：
    1. 过滤僵尸合约（显式提供 open_interest / volume / best_bid / bid_price 且 <= 0）；
    2. 优先使用 OTM 期权（K < F 用 Put，K >= F 用 Call），无 OTM 时才回退 ITM；
    3. 现货价 S_0 优先采用 Deribit index_price / spot_price（绝不用远月期货冒充现货）；
    4. 无法提取有效 ATM IV 时显式返回 None（Fail-Closed，绝不静默回退 0.55）。
    """
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ccy = str(currency or "BTC").strip().upper()
    by_expiry: dict[str, dict[str, Any]] = {}
    near_fwd_est = 0.0
    min_fwd_t = 1e9
    index_spots: list[float] = []
    filtered_zombie_count = 0

    for r in rows or []:
        if not isinstance(r, dict):
            continue
        for sp_key in ("index_price", "spot_price"):
            sp_val = to_float(r.get(sp_key), 0.0)
            if math.isfinite(sp_val) and sp_val > 0.0:
                index_spots.append(sp_val)
                break
        if _is_zombie_option_row(r):
            filtered_zombie_count += 1
            continue
        name = str(r.get("instrument_name") or "").strip()
        parts = name.split("-")
        if len(parts) != 4:
            continue
        _, exp_s, k_s, cp = parts
        cp_u = cp.strip().upper()
        if cp_u not in {"C", "P"}:
            continue
        iv_pct = to_float(r.get("mark_iv"), 0.0)
        up = to_float(r.get("underlying_price"), 0.0)
        if (not math.isfinite(iv_pct)) or (not math.isfinite(up)):
            continue
        if iv_pct < 5.0 or iv_pct > 300.0 or up <= 0.0:
            continue
        try:
            exp_dt = datetime.strptime(exp_s, "%d%b%y").replace(hour=8, minute=0, tzinfo=timezone.utc)
            strike = float(k_s)
        except ValueError:
            continue
        if not math.isfinite(strike) or strike <= 0.0:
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
        strike_slot = bucket["strikes"].setdefault(strike, {"otm": [], "itm": []})
        is_otm = (cp_u == "P" and strike < up) or (cp_u == "C" and strike >= up)
        strike_slot["otm" if is_otm else "itm"].append(iv_pct / 100.0)
        if t_yr < min_fwd_t:
            min_fwd_t = t_yr
            near_fwd_est = up

    # 规整每个到期日的行权价数组（优先 OTM 期权，缺 OTM 时再回退 ITM）
    expiries_sorted: list[dict[str, Any]] = []
    arb_violation_count = 0
    for item in sorted(by_expiry.values(), key=lambda x: x["t_yr"]):
        pts_raw: list[tuple[float, float]] = []
        for k, slot in sorted(item["strikes"].items()):
            vals = slot["otm"] if slot["otm"] else slot["itm"]
            if vals:
                pts_raw.append((float(k), sum(vals) / len(vals)))
        if pts_raw:
            pts_checked, v_cnt = _filter_monotone_convex_points(
                float(item["forward_price"]),
                float(item["t_yr"]),
                pts_raw,
            )
            arb_violation_count += v_cnt
            expiries_sorted.append({
                "expiry_utc": item["expiry_utc"],
                "t_yr": float(item["t_yr"]),
                "forward_price": float(item["forward_price"]),
                "points": pts_checked,
                "no_arbitrage_ok": v_cnt == 0,
            })

    # 现货价 S_0 优先级：显式 override > Deribit index_price 中位数 > 近月远期兜底
    spot_source = "MISSING"
    spot_est = 0.0
    if spot_price_override is not None and math.isfinite(float(spot_price_override)) and float(spot_price_override) > 0.0:
        spot_est = float(spot_price_override)
        spot_source = "EXPLICIT_SPOT_OVERRIDE"
    elif index_spots:
        index_spots.sort()
        spot_est = index_spots[len(index_spots) // 2]
        spot_source = "DERIBIT_INDEX_PRICE"
    elif near_fwd_est > 0.0:
        spot_est = near_fwd_est
        spot_source = "NEAR_FORWARD_FALLBACK"

    # 提取 3-14 天最近平值 ATM IV 作为参考基准；缺失时 Fail-Closed 返回 None（严禁静默 0.55）
    atm_iv: float | None = None
    if expiries_sorted and spot_est > 0.0:
        ref_exp = min(expiries_sorted, key=lambda e: abs(e["t_yr"] - (7.0 / 365.0)))
        atm_pt = min(ref_exp["points"], key=lambda kv: abs(kv[0] - ref_exp["forward_price"]))
        atm_iv = round(float(atm_pt[1]), 4)

    return {
        "currency": ccy,
        "as_of_utc": ref_now.isoformat(timespec="seconds"),
        "spot_price": round(spot_est, 4),
        "forward_price": round(near_fwd_est, 4) if near_fwd_est > 0.0 else round(spot_est, 4),
        "spot_source": spot_source,
        "atm_iv": atm_iv,
        "options_count": len(rows or []),
        "filtered_zombie_count": filtered_zombie_count,
        "arbitrage_violation_count": arb_violation_count,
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
    """免费免密钥拉取 Deribit 公共期权全链与现货指数价并构建波动率曲面（带 60s 内存缓存）。"""
    ccy = str(currency or "BTC").strip().upper()
    now_mono = time.monotonic()
    if transport is None and now is None and cache_ttl_sec > 0:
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

        spot_override: float | None = None
        has_row_index = any(
            isinstance(r, dict) and to_float(r.get("index_price") or r.get("spot_price"), 0.0) > 0.0
            for r in rows
        )
        if not has_row_index and transport is None:
            try:
                idx_qs = urllib.parse.urlencode({"index_name": f"{ccy.lower()}_usd"})
                idx_raw = fn("GET", f"{DERIBIT_PUBLIC_API}/get_index_price?{idx_qs}", {}, None, min(float(timeout), 4.0))
                idx_data = decode_transport_result(idx_raw, f"Deribit {ccy} Index")
                idx_res = idx_data.get("result") if isinstance(idx_data, dict) else None
                if isinstance(idx_res, dict):
                    ip = to_float(idx_res.get("index_price"), 0.0)
                    if math.isfinite(ip) and ip > 0.0:
                        spot_override = ip
            except Exception:  # noqa: BLE001
                spot_override = None

        surf = build_deribit_surface_from_rows(ccy, rows, now=now, spot_price_override=spot_override)
        if not surf.get("expiries") or surf.get("atm_iv") is None:
            return None
        if transport is None and now is None:
            with _SURFACE_CACHE_LOCK:
                _SURFACE_CACHE[ccy] = (now_mono, surf)
        return surf
    except Exception:  # noqa: BLE001
        return None


def _select_vrp_window_days(expiry_days: float) -> int:
    """按目标合约到期天数匹配对应 VRP 期限窗口（7d / 14d / 30d）。"""
    d = float(expiry_days)
    if d <= 10.0:
        return 7
    if d <= 21.0:
        return 14
    return 30


def estimate_causal_realized_vol(
    currency: str,
    *,
    window_days: int = 7,
    timeout: float = 6.0,
    cache_ttl_sec: float = 300.0,
    transport: TransportFn | None = None,
    now: datetime | None = None,
) -> float | None:
    """严格因果计算指定期限窗口（7d/14d/30d）已闭合 1h K 线年化已实现波动率（显式传 endTime 支持历史回放）。"""
    ccy = str(currency or "BTC").strip().upper()
    sym = f"{ccy}USDT"
    win_d = max(3, min(60, int(window_days)))
    cache_key = (ccy, win_d)
    now_mono = time.monotonic()
    if transport is None and now is None and cache_ttl_sec > 0:
        with _SURFACE_CACHE_LOCK:
            cached = _RV_CACHE.get(cache_key)
            if cached is not None and (now_mono - cached[0]) <= cache_ttl_sec:
                return cached[1]

    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    end_ms = int(ref_now.timestamp() * 1000)
    limit_bars = min(1000, max(30, win_d * 24 + 2))
    fn = transport or _BINANCE_RV_DEFAULT_TX
    qs = urllib.parse.urlencode({
        "symbol": sym,
        "interval": "1h",
        "limit": limit_bars,
        "endTime": end_ms,
    })
    try:
        raw = fn("GET", f"{BINANCE_KLINES_API}?{qs}", {}, None, float(timeout))
        rows = decode_transport_result(raw, f"Binance 1h Klines {sym}")
        if not isinstance(rows, list) or len(rows) < 24:
            return None
        # 严格过滤已闭合 K 线 (close_ms <= end_ms)
        closes: list[float] = []
        for bar in rows:
            if not isinstance(bar, (list, tuple)) or len(bar) < 7:
                continue
            close_ms = float(bar[6])
            c_px = float(bar[4])
            if close_ms <= float(end_ms) and math.isfinite(c_px) and c_px > 0.0:
                closes.append(c_px)
        if len(closes) < 24:
            return None
        # 严格截取目标窗口内最近 win_d * 24 根闭合 K 线
        max_keep = win_d * 24 + 1
        if len(closes) > max_keep:
            closes = closes[-max_keep:]
        rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes)) if closes[i - 1] > 0]
        if len(rets) < 20:
            return None
        mean_r = sum(rets) / len(rets)
        var_1h = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
        rv_ann = math.sqrt(max(1e-9, var_1h) * 24.0 * 365.0)
        rv_clamped = max(0.15, min(2.20, rv_ann))
        if transport is None and now is None:
            with _SURFACE_CACHE_LOCK:
                _RV_CACHE[cache_key] = (now_mono, rv_clamped)
        return rv_clamped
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
    """严格因果计算近 7 日已闭合 1h K 线年化已实现波动率 RV_7d（兼容包装，内部传 endTime）。"""
    return estimate_causal_realized_vol(
        currency,
        window_days=7,
        timeout=timeout,
        cache_ttl_sec=cache_ttl_sec,
        transport=transport,
        now=now,
    )


def _normalize_deribit_surface(surface: dict[str, Any] | None) -> dict[str, Any]:
    """统一规整 Deribit 期权曲面（缺失 t_yr/atm_iv 一律 Fail-Closed 跳过，严禁静默回退 0.04/0.55）。"""
    if not isinstance(surface, dict):
        return {"spot_price": 0.0, "forward_price": 0.0, "atm_iv": None, "options_count": 0, "expiries": []}

    raw_spot = to_float(surface.get("spot_price"), 0.0)
    raw_fwd = to_float(surface.get("forward_price"), 0.0)
    spot_fb = raw_spot if (math.isfinite(raw_spot) and raw_spot > 0.0) else (raw_fwd if (math.isfinite(raw_fwd) and raw_fwd > 0.0) else 0.0)
    fwd_fb = raw_fwd if (math.isfinite(raw_fwd) and raw_fwd > 0.0) else spot_fb

    raw_exps = surface.get("expiries")
    exps_out: list[dict[str, Any]] = []

    if isinstance(raw_exps, list) and raw_exps:
        for exp in raw_exps:
            if not isinstance(exp, dict):
                continue
            raw_t = exp.get("t_yr")
            if raw_t is None:
                continue
            t_yr = to_float(raw_t, -1.0)
            if (not math.isfinite(t_yr)) or t_yr <= 0.0:
                continue
            fwd_e = to_float(exp.get("forward_price"), fwd_fb)
            if (not math.isfinite(fwd_e)) or fwd_e <= 0.0:
                continue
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
                kf, ivf = to_float(k_v, -1.0), to_float(iv_v, -1.0)
                if math.isfinite(kf) and math.isfinite(ivf) and kf > 0.0 and 0.05 <= ivf <= 3.0:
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
                raw_t = pt.get("t_yr") if pt.get("t_yr") is not None else surface.get("t_yr")
            elif isinstance(pt, (list, tuple)) and len(pt) >= 2:
                k_v, iv_v = pt[0], pt[1]
                raw_t = surface.get("t_yr")
            else:
                continue
            if k_v is None or iv_v is None or raw_t is None:
                continue
            t_v = to_float(raw_t, -1.0)
            kf, ivf = to_float(k_v, -1.0), to_float(iv_v, -1.0)
            if not (math.isfinite(t_v) and t_v > 0.0 and math.isfinite(kf) and kf > 0.0 and math.isfinite(ivf) and 0.05 <= ivf <= 3.0):
                continue
            buckets.setdefault(round(t_v, 6), {}).setdefault(kf, []).append(ivf)
        if fwd_fb > 0.0:
            for t_yr, by_k in sorted(buckets.items(), key=lambda kv: kv[0]):
                pts_sorted = sorted((k, sum(vs) / len(vs)) for k, vs in by_k.items())
                if pts_sorted:
                    exps_out.append({
                        "t_yr": float(t_yr),
                        "forward_price": fwd_fb,
                        "points": pts_sorted,
                    })

    total_pts = sum(len(e.get("points") or []) for e in exps_out)
    raw_atm = surface.get("atm_iv")
    atm_iv: float | None = None
    if raw_atm is not None:
        atm_f = to_float(raw_atm, -1.0)
        if math.isfinite(atm_f) and 0.05 <= atm_f <= 3.0:
            atm_iv = atm_f
    if atm_iv is None and exps_out and fwd_fb > 0.0:
        ref_e = min(exps_out, key=lambda e: abs(float(e["t_yr"]) - 7.0 / 365.0))
        atm_pt = min(ref_e["points"], key=lambda kv: abs(kv[0] - float(ref_e.get("forward_price") or fwd_fb)))
        atm_iv = float(atm_pt[1])

    return {
        **surface,
        "spot_price": spot_fb,
        "forward_price": fwd_fb,
        "atm_iv": atm_iv,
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

    def _scale_fwd(exp_item: dict[str, Any]) -> float:
        fwd_0 = float(exp_item["forward_price"])
        t_0 = float(exp_item["t_yr"])
        if spot_fb > 0.0 and fwd_0 > 0.0:
            carry_rate = max(-0.35, min(0.35, math.log(fwd_0 / spot_fb) / max(t_0, 1e-4)))
            return spot_fb * math.exp(carry_rate * target_t_yr)
        return fwd_0

    if target_t_yr <= exps[0]["t_yr"]:
        return _iv_at_exp(exps[0], strike), _scale_fwd(exps[0])
    if target_t_yr >= exps[-1]["t_yr"]:
        return _iv_at_exp(exps[-1], strike), _scale_fwd(exps[-1])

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
    spot_price: float | None = None,
    monitoring_interval_hours: float = POLYMARKET_BINANCE_1M_HOURS,
) -> dict[str, Any] | None:
    """按 Breeden-Litzenberger 数字价差（欧式）或真实现货+漂移+去跳跃扩散波动率+BGK离散修正 GBM 反射（美式单触及）计算 P 测度公允概率。"""
    norm_surf = _normalize_deribit_surface(surface)
    if not norm_surf.get("expiries") or norm_surf.get("atm_iv") is None:
        return None
    if not (math.isfinite(float(strike_usd)) and math.isfinite(float(target_t_yr)) and math.isfinite(float(vrp_ratio))):
        return None
    iv_q, fwd = interpolate_surface_iv_and_forward(norm_surf, strike_usd, target_t_yr)
    if iv_q is None or (not math.isfinite(iv_q)) or fwd <= 0.0 or strike_usd <= 0.0 or target_t_yr <= 0.0:
        return None

    vrp = max(0.78, min(1.02, float(vrp_ratio)))
    iv_p = max(0.05, min(3.0, iv_q * vrp))
    atm_iv_q_raw, _ = interpolate_surface_iv_and_forward(norm_surf, fwd, target_t_yr)
    atm_iv_q = (
        float(atm_iv_q_raw)
        if (atm_iv_q_raw is not None and math.isfinite(float(atm_iv_q_raw)) and float(atm_iv_q_raw) > 0.0)
        else float(norm_surf.get("atm_iv") or iv_q)
    )
    atm_iv_p = max(0.05, min(3.0, atm_iv_q * vrp))
    iv_diff = iv_p
    pt = str(payoff_type or "EURO_ABOVE").strip().upper()

    spot = float(spot_price) if (spot_price is not None and math.isfinite(float(spot_price)) and float(spot_price) > 0.0) else float(norm_surf.get("spot_price") or 0.0)
    if not (math.isfinite(spot) and spot > 0.0):
        return None

    r_minus_q = max(-0.35, min(0.35, math.log(fwd / spot) / max(1e-6, target_t_yr)))
    bgk_eff_strike: float | None = None
    prob_no_override: float | None = None

    if pt in {"EURO_ABOVE", "EURO_BELOW"}:
        # Breeden-Litzenberger 精确数字看涨价差：自动包含波动率微笑斜率，并强制校验单调与凸性（防负密度）
        dk = max(1.0, strike_usd * 0.005)
        k_lo = max(1.0, strike_usd - dk)
        k_hi = strike_usd + dk
        iv_lo_q, _ = interpolate_surface_iv_and_forward(norm_surf, k_lo, target_t_yr)
        iv_hi_q, _ = interpolate_surface_iv_and_forward(norm_surf, k_hi, target_t_yr)
        iv_lo_p = max(0.05, min(3.0, (iv_lo_q if iv_lo_q is not None else iv_q) * vrp))
        iv_hi_p = max(0.05, min(3.0, (iv_hi_q if iv_hi_q is not None else iv_q) * vrp))
        c_lo = _black76_call_undiscounted(fwd, k_lo, iv_lo_p, target_t_yr)
        c_mid = _black76_call_undiscounted(fwd, strike_usd, iv_p, target_t_yr)
        c_hi = _black76_call_undiscounted(fwd, k_hi, iv_hi_p, target_t_yr)

        # 单调性 & 蝶式凸性（Breeden-Litzenberger 非负概率密度）Fail-Closed 护栏
        if c_lo < c_mid - 1e-9 or c_mid < c_hi - 1e-9:
            return None
        butterfly = c_lo - 2.0 * c_mid + c_hi
        if butterfly < -1e-4 * max(1.0, dk):
            return None
        raw_p_above = (c_lo - c_hi) / max(1e-9, k_hi - k_lo)
        if raw_p_above < -1e-6 or raw_p_above > 1.0 + 1e-6:
            return None
        p_above = max(0.005, min(0.995, raw_p_above))
        prob_yes = p_above if pt == "EURO_ABOVE" else (1.0 - p_above)
        method = "BREEDEN_LITZENBERGER_SMILE"
    else:
        # 美式单触及障碍期权：对翅膀高于 ATM 的恐慌偏度做跳跃方差去偏折算，避免把左尾 Skew 误当连续扩散高估触碰概率
        if iv_p > atm_iv_p:
            iv_diff = max(0.05, min(3.0, atm_iv_p + BARRIER_SKEW_DIFFUSION_WEIGHT * (iv_p - atm_iv_p)))
        else:
            iv_diff = iv_p
        is_up = pt == "TOUCH_UP"
        if (is_up and spot >= strike_usd) or ((not is_up) and spot <= strike_usd):
            prob_yes = 0.995
            prob_no_override = 0.005
            bgk_eff_strike = strike_usd
        else:
            mon_h = (
                max(0.0, float(monitoring_interval_hours))
                if math.isfinite(float(monitoring_interval_hours))
                else POLYMARKET_BINANCE_1M_HOURS
            )
            dt_yr = mon_h / (24.0 * 365.0)

            def _touch_prob(sigma: float) -> tuple[float, float]:
                bgk_shift = BGK_DISCRETE_MONITORING_BETA * sigma * math.sqrt(dt_yr)
                h_eff = strike_usd * math.exp(bgk_shift if is_up else -bgk_shift)
                s = sigma * math.sqrt(target_t_yr)
                mu = r_minus_q - 0.5 * sigma * sigma
                b = math.log(h_eff / spot)
                if is_up:
                    d1 = (-b + mu * target_t_yr) / max(1e-9, s)
                    d2 = (-b - mu * target_t_yr) / max(1e-9, s)
                else:
                    d1 = (b - mu * target_t_yr) / max(1e-9, s)
                    d2 = (b + mu * target_t_yr) / max(1e-9, s)
                exponent = 2.0 * mu * b / max(1e-9, sigma * sigma)
                raw_p = _norm_cdf(d1) + _scaled_norm_cdf(exponent, d2)
                return max(0.005, min(0.995, raw_p)), h_eff

            # YES 侧使用去偏扩散波动率防追高；NO 侧上限保留原始翼部含跳跃波动率，严禁单概率双向复用裸卖尾险
            prob_yes, bgk_eff_strike = _touch_prob(iv_diff)
            if iv_p > iv_diff:
                prob_yes_raw, _ = _touch_prob(iv_p)
                prob_no_override = max(0.005, min(0.995, 1.0 - prob_yes_raw))
        method = "GBM_REFLECTION_ONE_TOUCH"

    prob_no = (1.0 - prob_yes) if prob_no_override is None else prob_no_override
    return {
        "prob_yes": round(prob_yes, 4),
        "prob_no": round(prob_no, 4),
        "iv_q_pct": round(iv_q * 100.0, 2),
        "iv_p_pct": round(iv_p * 100.0, 2),
        "iv_diffusion_p_pct": round(iv_diff * 100.0, 2),
        "atm_iv_p_pct": round(atm_iv_p * 100.0, 2),
        "vrp_ratio": round(vrp, 3),
        "spot_price": round(spot, 2),
        "forward_price": round(fwd, 2),
        "r_minus_q": round(r_minus_q, 4),
        "bgk_effective_strike": round(bgk_eff_strike, 2) if bgk_eff_strike is not None else None,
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
    if not exps or norm_surf.get("atm_iv") is None:
        return {
            "shadow_only": True,
            "available": False,
            "reason": "MISSING_DERIBIT_SURFACE",
            "settlement_basis_risk": "UNKNOWN_SURFACE",
            "poly_notional_usd": round(float(stake_usd), 2),
        }
    k_lo_near = strike_usd - default_step
    k_hi_near = strike_usd + default_step
    ref_exp = min(exps, key=lambda e: abs(float(e.get("t_yr") or 0.0) - max(1e-4, float(target_t_yr))))
    pts_k = sorted({float(k) for k, _ in (ref_exp.get("points") or [])})
    below_ks = [k for k in pts_k if k < strike_usd]
    above_ks = [k for k in pts_k if k > strike_usd]
    if below_ks:
        k_lo_near = below_ks[-1]
    if above_ks:
        k_hi_near = above_ks[0]

    atm_fb = float(norm_surf["atm_iv"])

    def _call_px(k_val: float) -> tuple[float, float]:
        iv_q, fwd = interpolate_surface_iv_and_forward(norm_surf, max(1.0, k_val), max(1e-4, float(target_t_yr)))
        eff_iv = max(0.05, min(3.0, float(iv_q if iv_q is not None else atm_fb)))
        c_val = _black76_call_undiscounted(max(1.0, fwd), max(1.0, k_val), eff_iv, max(1e-4, float(target_t_yr)))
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
    hedge_prob_for_side = tight_prob if side_u == "YES" else (1.0 - tight_prob)
    super_prob_for_side = super_prob if side_u == "YES" else (1.0 - super_prob)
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

    # 1) 构建 BTC / ETH 期权曲面与期限匹配因果 VRP 校准比（缺失 expiries/atm_iv 一律 Fail-Closed 跳过）
    surfaces: dict[str, dict[str, Any]] = {}
    vrp_ratios: dict[str, float] = {}
    vrp_tenor_cache: dict[tuple[str, int], float] = {}

    def _get_tenor_vrp(ccy_code: str, win_days: int) -> float:
        key = (ccy_code, win_days)
        if key in vrp_tenor_cache:
            return vrp_tenor_cache[key]
        surf_c = surfaces[ccy_code]
        t_win = float(win_days) / 365.0
        spot_c = float(surf_c.get("spot_price") or surf_c.get("forward_price") or 0.0)
        iv_tenor, _ = interpolate_surface_iv_and_forward(surf_c, max(1.0, spot_c), t_win)
        ref_iv = iv_tenor if (iv_tenor is not None and iv_tenor > 0.05) else surf_c.get("atm_iv")
        rv_val = estimate_causal_realized_vol(ccy_code, window_days=win_days, transport=kline_transport, now=ref_now)
        if rv_val is not None and ref_iv is not None and float(ref_iv) > 0.05:
            ratio = round(max(0.78, min(1.02, rv_val / float(ref_iv))), 3)
        else:
            ratio = 0.90
        vrp_tenor_cache[key] = ratio
        return ratio

    for ccy in ("BTC", "ETH"):
        if surfaces_override is not None:
            surf = surfaces_override.get(ccy)
        else:
            surf = fetch_deribit_option_surface(ccy, transport=deribit_transport, now=ref_now)
        if not surf:
            errors.append(f"Deribit {ccy} 期权曲面暂不可用")
            continue
        surf = _normalize_deribit_surface(surf)
        if not surf.get("expiries") or surf.get("atm_iv") is None or float(surf.get("spot_price") or 0.0) <= 0.0:
            errors.append(f"Deribit {ccy} 期权曲面缺少有效期限/ATM IV（Fail-Closed 已跳过）")
            continue
        surfaces[ccy] = surf
        vrp_ratios[ccy] = _get_tenor_vrp(ccy, 7)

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

    # 4) 逐场定价、模拟成交均价与费用扣减、分数凯利定容
    if now is None:
        ref_now = datetime.now(timezone.utc)
    probe_stake = max(10.0, min(40.0, float(bankroll_usd) * 0.03))
    rows: list[dict[str, Any]] = []
    for mk, sem, rem_days in parsed_candidates[:30]:
        mid = str(mk.get("id") or mk.get("conditionId") or "").strip()
        identity = _market_identity(mk)
        outcomes = [str(x).strip().lower() for x in _parse_json_list(mk.get("outcomes"))]
        if not mid or identity is None or (outcomes and outcomes != ["yes", "no"]):
            continue
        prices = [to_float(x, -1.0) for x in _parse_json_list(mk.get("outcomePrices"))]
        if len(prices) != 2 or not (0.03 <= prices[0] <= 0.97 and 0 < prices[1] < 1):
            continue
        toks = [str(x) for x in _parse_json_list(mk.get("clobTokenIds"))]
        tok_y = toks[0] if len(toks) >= 1 else ""
        tok_n = toks[1] if len(toks) >= 2 else ""
        rem_days = (sem["end_dt"] - ref_now).total_seconds() / 86400.0
        if rem_days <= 0.08:
            continue
        bk_y = visible_book(clob_books.get(tok_y), tok_y, identity["condition_id"], ref_now)
        bk_n = visible_book(clob_books.get(tok_n), tok_n, identity["condition_id"], ref_now)

        m_yes = float(prices[0])
        book_source_y = "GAMMA_FALLBACK"
        book_source_n = "GAMMA_FALLBACK"
        vwap_y = to_float(mk.get("bestAsk"), min(0.98, m_yes + 0.01))
        bid_y = to_float(mk.get("bestBid"), max(0.02, m_yes - 0.01))
        vwap_n = max(0.02, min(0.98, round(1.0 - bid_y, 4)))
        depth_ok_y = False
        depth_ok_n = False
        slip_y = 0.0
        slip_n = 0.0

        if isinstance(bk_y, dict) and ((bk_y.get("asks") or []) or (bk_y.get("bids") or [])):
            fy = simulate_clob_fill(bk_y, side="BUY", stake_usd=probe_stake)
            if fy.get("ok") and bk_y.get("bids") and 0 < fy["best_bid"] < fy["best_ask"] < 1:
                book_source_y = "CLOB_L2"
                m_yes = round(0.5 * (fy["best_bid"] + fy["best_ask"]), 4)
                vwap_y = float(fy["vwap_price"])
                slip_y = float(fy["slippage_bps"])
                depth_ok_y = bool(fy["depth_ok"] and slip_y <= 250.0 and 0.05 <= vwap_y <= 0.95)

        m_no = 1.0 - m_yes
        if isinstance(bk_n, dict) and ((bk_n.get("asks") or []) or (bk_n.get("bids") or [])):
            fn_fill = simulate_clob_fill(bk_n, side="BUY", stake_usd=probe_stake)
            if fn_fill.get("ok") and bk_n.get("bids") and 0 < fn_fill["best_bid"] < fn_fill["best_ask"] < 1:
                book_source_n = "CLOB_L2"
                m_no = round(0.5 * (fn_fill["best_bid"] + fn_fill["best_ask"]), 4)
                if book_source_y != "CLOB_L2":
                    m_yes = 1.0 - m_no
                vwap_n = float(fn_fill["vwap_price"])
                slip_n = float(fn_fill["slippage_bps"])
                depth_ok_n = bool(fn_fill["depth_ok"] and slip_n <= 250.0 and 0.05 <= vwap_n <= 0.95)

        ccy = sem["asset"]
        vrp_win_days = _select_vrp_window_days(rem_days)
        vrp_eff = _get_tenor_vrp(ccy, vrp_win_days)
        priced = price_crypto_strike_from_surface(
            surface=surfaces[ccy],
            strike_usd=sem["strike_usd"],
            payoff_type=sem["payoff_type"],
            target_t_yr=rem_days / 365.0,
            vrp_ratio=vrp_eff,
            monitoring_interval_hours=POLYMARKET_BINANCE_1M_HOURS,
        )
        if priced is None:
            continue

        # 温和贝叶斯收缩（78% Deribit P-测度 + 22% 盘口共识），避免极端翼部模型噪声
        p_deribit_yes = float(priced["prob_yes"])
        p_deribit_no = float(priced["prob_no"])
        cal_yes = round(max(0.02, min(0.98, 0.78 * p_deribit_yes + 0.22 * m_yes)), 4)
        cal_no = round(max(0.02, min(0.98, 0.78 * p_deribit_no + 0.22 * m_no)), 4)

        is_touch_barrier = sem["payoff_type"] in {"TOUCH_UP", "TOUCH_DOWN"}
        spot_now = max(1e-9, float(priced["spot_price"]))
        barrier_dist_pct = abs(math.log(max(1e-9, float(sem["strike_usd"])) / spot_now)) * 100.0
        eff_iv_pct = float(priced.get("iv_diffusion_p_pct") or priced["iv_p_pct"])
        daily_sigma_pct = eff_iv_pct / math.sqrt(365.0)
        min_no_touch_dist_pct = max(2.2, 0.75 * daily_sigma_pct)
        wick_guard_blocked_no = bool(is_touch_barrier and barrier_dist_pct < min_no_touch_dist_pct)

        fees_enabled = mk.get("feesEnabled") is not False
        fee_y = compute_polymarket_taker_fee_rate(vwap_y) if fees_enabled else 0.0
        fee_n = compute_polymarket_taker_fee_rate(vwap_n) if fees_enabled else 0.0

        edge_y = (cal_yes - vwap_y - fee_y) * 100.0 if depth_ok_y else -99.0
        edge_n = -99.0 if wick_guard_blocked_no else ((cal_no - vwap_n - fee_n) * 100.0 if depth_ok_n else -99.0)
        eff_min_edge = float(min_edge_pct) + (TOUCH_BARRIER_EXTRA_MIN_EDGE_PCT if is_touch_barrier else 0.0)

        if edge_y >= edge_n and edge_y >= eff_min_edge:
            action = "BET_YES"
            chosen_edge = round(edge_y, 2)
            entry_p = round(vwap_y, 4)
            chosen_cal = cal_yes
            chosen_fee = fee_y
            chosen_slip = slip_y
            chosen_depth_ok = depth_ok_y
            chosen_book_source = book_source_y
        elif edge_n > edge_y and edge_n >= eff_min_edge:
            action = "BET_NO"
            chosen_edge = round(edge_n, 2)
            entry_p = round(vwap_n, 4)
            chosen_cal = cal_no
            chosen_fee = fee_n
            chosen_slip = slip_n
            chosen_depth_ok = depth_ok_n
            chosen_book_source = book_source_n
        else:
            action = "PASS"
            chosen_edge = round(max(edge_y, edge_n), 2)
            entry_p = round(vwap_y if edge_y >= edge_n else vwap_n, 4)
            chosen_cal = cal_yes if edge_y >= edge_n else cal_no
            chosen_fee = fee_y if edge_y >= edge_n else fee_n
            chosen_slip = slip_y if edge_y >= edge_n else slip_n
            chosen_depth_ok = depth_ok_y if edge_y >= edge_n else depth_ok_n
            chosen_book_source = book_source_y if edge_y >= edge_n else book_source_n

        # 触价模拟盘按含费价格重算，使用两倍基础系数，至多半凯利。
        sizing_fraction = min(0.5, 2 * kelly_fraction) if is_touch_barrier else kelly_fraction
        event_cap = TOUCH_PAPER_EVENT_CAP if is_touch_barrier else SURFACE_PAPER_EVENT_CAP
        kelly_w = (
            binary_fractional_kelly(
                calibrated_prob=chosen_cal,
                market_price=min(0.98, entry_p + chosen_fee),
                kelly_fraction=sizing_fraction,
                max_event_cap=event_cap,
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

        chosen_book = {"BET_YES": bk_y, "BET_NO": bk_n}.get(action) or {}
        proven_inputs = (outcomes and chosen_depth_ok and now is None and tok_y != tok_n and clob_books_override is None
                         and raw_markets_override is None and surfaces_override is None
                         and deribit_transport is None and kline_transport is None)
        rows.append({
            "market_id": mid,
            **identity,
            "book_verified": bool(proven_inputs and chosen_book.get("book_verified") is True),
            "clob_book_yes": snapshot_book(bk_y),
            "clob_book_no": snapshot_book(bk_n),
            "book_token_id": chosen_book.get("token_id"),
            "book_market": chosen_book.get("market"),
            "book_ts": chosen_book.get("book_ts"),
            "book_received_ts": chosen_book.get("book_received_ts"),
            "risk_free_apy_pct": risk_free_apy_pct,
            "venue": "polymarket",
            "outcome_yes": "Yes" if outcomes else "",
            "outcome_no": "No" if outcomes else "",
            "question": str(mk.get("question") or "").strip(),
            "asset": ccy,
            "underlying_symbol": f"{ccy}USDT",
            "payoff_type": sem["payoff_type"],
            "strike_usd": sem["strike_usd"],
            "end_date": sem["end_dt"].isoformat(),
            "expiry_days": round(rem_days, 2),
            "spot_price": priced["spot_price"],
            "forward_price": priced["forward_price"],
            "deribit_iv_q_pct": priced["iv_q_pct"],
            "deribit_iv_p_pct": priced["iv_p_pct"],
            "deribit_iv_diffusion_p_pct": priced.get("iv_diffusion_p_pct"),
            "atm_iv_p_pct": priced.get("atm_iv_p_pct"),
            "vrp_ratio": priced["vrp_ratio"],
            "vrp_window_days": vrp_win_days,
            "pricing_method": priced["pricing_method"],
            "barrier_dist_pct": round(barrier_dist_pct, 3),
            "wick_guard_blocked_no": wick_guard_blocked_no,
            "effective_min_edge_pct": round(eff_min_edge, 2),
            "deribit_prob_yes": p_deribit_yes,
            "deribit_prob_no": p_deribit_no,
            "market_prob_yes": round(m_yes, 4),
            "market_prob_no": round(m_no, 4),
            "calibrated_prob_yes": cal_yes,
            "calibrated_prob_no": cal_no,
            "action": action,
            "entry_price_prob": entry_p,
            "net_edge_pct": chosen_edge,
            **fee_assumption(fees_enabled),
            "fee_per_share_usd": chosen_fee,
            "taker_fee_pct": round(chosen_fee / entry_p * 100, 4) if entry_p > 0 else None,
            "paper_event_cap": event_cap,
            "paper_kelly_weight": kelly_w,
            "suggested_stake_usd": stake_usd,
            "book_source": chosen_book_source,
            "clob_depth_ok": chosen_depth_ok,
            "entry_slippage_bps": round(chosen_slip, 1),
            "liquidity_usd": round(to_float(mk.get("liquidityNum", mk.get("liquidity")), 0.0), 2),
            "clob_token_yes": tok_y,
            "clob_token_no": tok_n,
            "clob_bids_yes": list((bk_y or {}).get("bids") or [])[:5] if isinstance(bk_y, dict) else [],
            "clob_asks_yes": list((bk_y or {}).get("asks") or [])[:5] if isinstance(bk_y, dict) else [],
            "clob_bids_no": list((bk_n or {}).get("bids") or [])[:5] if isinstance(bk_n, dict) else [],
            "clob_asks_no": list((bk_n or {}).get("asks") or [])[:5] if isinstance(bk_n, dict) else [],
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
        "generated_utc": ref_now.isoformat(),
        "surfaces": {
            ccy: {
                "spot_price": float(s.get("spot_price") or 0.0),
                "forward_price": float(s.get("forward_price") or 0.0),
                "spot_source": str(s.get("spot_source") or ""),
                "atm_iv_pct": round(float(s["atm_iv"]) * 100.0, 2),
                "vrp_ratio": vrp_ratios.get(ccy, 0.90),
                "options_count": int(s.get("options_count") or 0),
                "expiries_count": len(s.get("expiries") or []),
            }
            for ccy, s in surfaces.items()
        },
        "vrp_ratios": vrp_ratios,
        "vrp_ratios_by_tenor": {
            ccy: {f"{w}d": vrp_tenor_cache[(ccy, w)] for (c, w) in sorted(vrp_tenor_cache) if c == ccy}
            for ccy in surfaces
        },
        "matched_count": len(rows),
        "actionable_count": len(actionable),
        "rows": rows,
        "errors": errors,
    }
    if persist and save_path is not None:
        atomic_write_json(save_path, out)
    return out


def _execution_fill(row: dict, side: str, stake: float, scanned: datetime, now: datetime) -> dict | None:
    """按最终付款额复核选中方向的原始盘口。不能以试算金额或四舍五入后的深度代替足额成交。"""
    from quant_system.prediction.calibration_engine import DEFAULT_MAX_BOOK_AGE_SEC

    token = row.get("clob_token_" + side)
    condition = row.get("condition_id")
    received, stamp = row.get("book_received_ts"), row.get("book_ts")
    if (not token or not condition or row.get("clob_token_yes") == row.get("clob_token_no")
            or token != row.get("book_token_id") or condition != row.get("book_market")
            or type(stamp) not in (float, int) or type(received) not in (float, int)
            or not 0 < stamp <= received <= scanned.timestamp() <= now.timestamp()
            or now.timestamp() - stamp > DEFAULT_MAX_BOOK_AGE_SEC):
        return None
    book = {"bids": row.get("clob_bids_" + side), "asks": row.get("clob_asks_" + side)}
    depth = Decimal(0)
    for name, levels in book.items():
        if not isinstance(levels, list) or not levels:
            return None
        seen = set()
        for level in levels:
            if not isinstance(level, dict):
                return None
            px, size = to_float(level.get("price")), to_float(level.get("size"))
            if not 0.005 <= px <= 0.995 or size <= 0 or px in seen:
                return None
            seen.add(px)
            if name == "asks":
                depth += Decimal(str(px)) * Decimal(str(size))
    if depth < Decimal(str(stake)):
        return None
    from quant_system.prediction.prediction_ledger import DEFAULT_POLYGON_GAS_USD

    checked = snapshot_book({**book, "token_id": token, "market": condition,
                             "book_verified": row.get("book_verified") is True,
                             "book_ts": stamp, "book_received_ts": received})
    if not checked:
        return None
    fill = buy_from_asks(stake, checked["asks"], DEFAULT_POLYGON_GAS_USD)
    if not fill or fill["slippage_bps"] > 250.:
        return None
    return {**fill, "best_bid": checked["best_bid"], "best_ask": checked["best_ask"], "book": checked}


def execute_deribit_surface_paper_entries(
    scan_res: dict[str, Any],
    ledger: Any,
    *,
    max_deribit_open: int = 3,
    max_single_stake_usd: float = 200.0,
    require_clob_l2: bool = True,
    brier_kelly_mult: float = 1.0,
    max_entry_prob: float = 0.72,
    high_price_threshold: float = 0.65,
    high_price_min_edge_pct: float = 7.5,
    now: datetime | None = None,
    commit_guard: Callable[[], None] | None = None,
) -> list[dict[str, Any]]:
    """将 Deribit 期权曲面筛选出的高确信度加密门槛机会按跨支柱相关性封顶与赔率走廊自动写入预测模拟盘。"""
    from quant_system.prediction.prediction_ledger import (
        DEFAULT_POLYGON_GAS_USD, budget_cents, check_correlated_exposure_cap, infer_underlying_symbol,
    )

    if now is not None and now.utcoffset() is None:
        return []
    try:
        scanned = evidence_time(scan_res.get("generated_utc"))
    except (ValueError, TypeError, OverflowError):
        return []
    state = ledger.state or {}
    positions = list(state.get("positions") or [])
    settled = list(state.get("settled") or [])
    blocked_ids = {str(p.get("market_id") or "") for p in positions} | {str(s.get("market_id") or "") for s in settled}

    deribit_open = [p for p in positions if str(p.get("strategy_pillar") or "") == "DERIBIT_SURFACE"]
    if len(deribit_open) >= int(max_deribit_open):
        return []

    init_cap = max(50.0, float(state.get("initial_capital_usd") or 1000.0))
    if (type(brier_kelly_mult) not in (float, int) or not math.isfinite(brier_kelly_mult)
            or brier_kelly_mult <= 0):
        return []
    eff_brier_mult = min(1.0, brier_kelly_mult)

    # 同资产同方向同周最多一笔，所有支柱的在途资金共同占用组合额度。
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
        if (require_clob_l2 or now is None) and r.get("book_source") != "CLOB_L2":
            continue
        if not bool(r.get("clob_depth_ok", False)):
            continue
        if now is None and (r.get("book_verified") is not True or not r.get("event_id")):
            continue
        side_s = "YES" if act == "BET_YES" else "NO"
        payoff_t = str(r.get("payoff_type") or "").strip().upper()
        is_touch_barrier = payoff_t in {"TOUCH_UP", "TOUCH_DOWN"}
        if is_touch_barrier and side_s == "NO":
            if bool(r.get("wick_guard_blocked_no")):
                continue
            sp_val = to_float(r.get("spot_price"), 0.0)
            st_val = to_float(r.get("strike_usd"), 0.0)
            eff_iv_r = to_float(r.get("deribit_iv_diffusion_p_pct", r.get("deribit_iv_p_pct")), 55.0)
            min_no_dist_r = max(2.2, 0.75 * (eff_iv_r / math.sqrt(365.0)))
            if sp_val > 0.0 and st_val > 0.0 and (abs(math.log(st_val / sp_val)) * 100.0) < min_no_dist_r:
                continue
        sym = infer_underlying_symbol(str(r.get("question") or ""), str(r.get("underlying_symbol") or ""))
        if sym and (sym, side_s) in held_asset_side:
            continue

        entry_p = float(r.get("entry_price_prob") or 0.5)
        # 严守正凸性赔率走廊：拒买 >72¢ 负偏度“捡钢镚”单
        if not (0.12 <= entry_p <= float(max_entry_prob)):
            continue
        net_edge_pct = float(r.get("net_edge_pct") or 0.0)
        eff_req_edge = to_float(r.get("effective_min_edge_pct"), 0.0)
        if eff_req_edge > 0.0 and net_edge_pct < eff_req_edge:
            continue
        odds_mult = 1.0
        if entry_p > float(high_price_threshold):
            if net_edge_pct < float(high_price_min_edge_pct):
                continue
            odds_mult = 0.55

        raw_s = float(
            r.get("deribit_prob_yes")
            if side_s == "YES"
            else (r.get("deribit_prob_no") if r.get("deribit_prob_no") is not None else (1.0 - float(r.get("deribit_prob_yes") or 0.5)))
        )
        stake_cap = float(max_single_stake_usd)
        suggested = to_float(r.get("suggested_stake_usd"))
        if is_touch_barrier and "paper_kelly_weight" in r:
            weight = to_float(r["paper_kelly_weight"])
            if not 0 < weight <= TOUCH_PAPER_EVENT_CAP:
                continue
            # 亏损后按净值缩仓。先用十进制计算权重与折扣，最后向下取到分。
            capital = min(init_cap, to_float(ledger.state.get("equity_usd")))
            target = min(Decimal(str(suggested)), Decimal(str(capital)) * Decimal(str(weight)))
            scaled = float(target * Decimal(str(eff_brier_mult)) * Decimal(str(odds_mult)))
        else:
            # 到期判定盘和缺少权重的旧扫描沿用原额度。
            stake_cap = min(stake_cap, max(10.0, round(init_cap * SURFACE_PAPER_EVENT_CAP, 2)))
            if is_touch_barrier:
                stake_cap *= 0.60
            scaled = suggested * eff_brier_mult * odds_mult
        raw_stake = budget_cents(min(stake_cap, scaled))
        raw_stake = min(raw_stake, to_float(ledger.state.get("cash_usd")))
        if not math.isfinite(raw_stake) or raw_stake < 2.0:
            continue

        corr = check_correlated_exposure_cap(
            tracked_positions,
            entry_mode="DERIBIT_SURFACE",
            underlying_symbol=sym,
            question=str(r.get("question") or ""),
            payoff_type=str(r.get("payoff_type") or ""),
            end_date=r.get("end_date"),
            side=side_s,
            stake_usd=raw_stake,
            initial_capital=init_cap,
            equity_usd=to_float(ledger.state.get("equity_usd"), init_cap),
            min_stake_usd=2.0,
        )
        if not corr.get("ok"):
            continue
        stake = float(corr["adjusted_stake_usd"])
        ref_now = now or datetime.now(timezone.utc)
        fill = _execution_fill(r, side_s.lower(), stake, scanned, ref_now)
        if not fill:
            continue
        entry_p = fill["vwap_price"]
        if not (0.12 <= entry_p <= float(max_entry_prob) and 0 < raw_s < 1):
            continue
        mkt_s = round((fill["best_bid"] + fill["best_ask"]) / 2, 4)
        cal_s = round(max(0.02, min(0.98, 0.78 * raw_s + 0.22 * mkt_s)), 4)
        # 和模拟账本保持同一扣费口径，不能用试算时的价格通过收益门槛。
        fee = (fill["fee_usd"] + DEFAULT_POLYGON_GAS_USD) / fill["shares"]
        net_edge_pct = (cal_s - entry_p - fee) * 100.
        if net_edge_pct < eff_req_edge or (entry_p > high_price_threshold and (
                odds_mult == 1.0 or net_edge_pct < high_price_min_edge_pct)):
            continue
        try:
            remaining = (evidence_time(r.get("end_date")) - ref_now).total_seconds() / 86400.
        except (ValueError, TypeError, OverflowError):
            continue
        hurdle = evaluate_risk_free_hurdle(
            net_profit_usd=net_edge_pct / 100., capital_locked_usd=entry_p + fee, holding_days=remaining,
            risk_free_apy_pct=r.get("risk_free_apy_pct", 4.5), safety_margin_pct=2.0,
        )
        if remaining <= 0.08 or not hurdle.get("passed"):
            continue

        res = ledger.place_paper_bet(
            market_id=mid,
            **({"commit_guard": commit_guard} if commit_guard else {}),
            question=f"[Deribit期权] {r.get('question', mid)}",
            side=side_s,
            entry_prob=entry_p,
            calibrated_prob_side=cal_s,
            stake_usd=stake,
            execution_book=fill["book"],
            extra_meta={
                "is_crypto_short": False,
                "strategy_pillar": "DERIBIT_SURFACE",
                "entry_mode": "DERIBIT_SURFACE",
                "book_verified": now is None and r.get("book_verified") is True,
                "book_received_ts": r.get("book_received_ts"),
                "book_ts": r.get("book_ts"),
                "event_id": r.get("event_id"),
                "condition_id": r.get("condition_id"),
                "outcome_yes": r.get("outcome_yes"),
                "outcome_no": r.get("outcome_no"),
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
                "entry_slippage_bps": fill["slippage_bps"],
                "shadow_hedge": r.get("shadow_hedge"),
                "rule_risk_tier": r.get("rule_risk_tier"),
                "net_apy_pct": hurdle["net_apy_pct"],
                "excess_apy_pct": hurdle["excess_apy_pct"],
                "settlement_basis_risk": r.get("settlement_basis_risk"),
            },
            now=now,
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
                "net_edge_pct": round(net_edge_pct, 2),
                "payoff_type": r.get("payoff_type"),
            })
    return placed
