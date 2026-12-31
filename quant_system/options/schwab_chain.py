"""嘉信只读实时期权链采集器、波动率曲面特征提取与限定风险垂直信用价差扫描器。

只读期权链及已完成的标的日线，不读取账户或下单。行情权限以券商实际返回为准。
期权快照保存在运行目录下的 options_snapshots，重采不覆盖原件。
"""

from __future__ import annotations

import hashlib
import io
import math
import os
import re
import stat
import tempfile
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from quant_system.calendar import session_bounds, to_et
from quant_system.options.opra import (
    MAX_AGE_MS, close_window, complete_surface, eligible_snapshot, gamma_regime_for, is_realtime_quote,
    observation_key, quote_milliseconds, research_rows, valid_quotes,
)
from quant_system.research_os.availability import capture_key, iso_day, snapshot_available_ts
from quant_system.io_utils import atomic_write_json, safe_read_json
from quant_system.paths import RUNTIME

# re-exports restored after lint autofix

OPTIONS_SNAPSHOT_DIR = RUNTIME / "options_snapshots"
DEFAULT_OPTION_WATCHLIST: tuple[str, ...] = ("SPY", "QQQ", "IWM", "NVDA", "AAPL", "MSFT", "GOOGL", "AVGO", "MU")
_SNAPSHOT_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(frozen=True)
class SurfaceSummary:
    symbol: str
    captured_utc: str
    underlying_price: float
    iv_30d: float | None
    iv_90d: float | None
    term_ratio_30_90: float | None
    skew_25d: float | None  # 25d put IV - 25d call IV (around 30 DTE)
    put_call_vol_ratio: float | None
    n_contracts: int


@dataclass(frozen=True)
class SpreadCandidate:
    symbol: str
    expiration: str
    dte: int
    short_strike: float
    long_strike: float
    width: float
    short_delta: float
    net_credit_mid: float
    net_credit_nat: float  # natural fill: short bid - long ask
    max_loss_usd: float  # per 1 contract = (width - net_credit_nat) * 100
    credit_to_width: float
    est_pop: float  # ~ 1 - |short_delta|


def _f(val, default: float = float("nan")) -> float:
    if isinstance(val, bool):
        return default
    try:
        x = float(val)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _count(value: Any) -> int:
    count = _f(value)
    return int(count) if count.is_integer() and 0 <= count <= 2**53 else -1


def parse_schwab_chain(payload: dict, captured_utc: str | None = None) -> pd.DataFrame:
    """将 Schwab get_option_chain JSON 解析为结构化合约表。"""
    ts = captured_utc or datetime.now(timezone.utc).isoformat()
    underlying = payload.get("underlying") or {}
    if not isinstance(underlying, dict):
        return pd.DataFrame()
    sym = str(payload.get("symbol") or "").upper()
    spot = _f(payload.get("underlyingPrice"))
    rows: list[dict] = []
    spot_ms = quote_milliseconds(underlying)
    realtime = (payload.get("isDelayed") is False and is_realtime_quote(ts, payload, underlying)
                and underlying.get("symbol") == sym and payload.get("status", "SUCCESS") == "SUCCESS")

    for put_call, map_key in (("CALL", "callExpDateMap"), ("PUT", "putExpDateMap")):
        exp_map = payload.get(map_key) or {}
        if not isinstance(exp_map, dict):
            continue
        for exp_key, strike_map in exp_map.items():
            exp_date, _, exp_days = str(exp_key).partition(":")
            if not isinstance(strike_map, dict):
                continue
            for strike_key, contracts in strike_map.items():
                if not isinstance(contracts, list):
                    continue
                for c in contracts:
                    if not isinstance(c, dict):
                        continue
                    bid = _f(c.get("bid"), 0.0)
                    ask = _f(c.get("ask"), 0.0)
                    mid = 0.5 * (bid + ask) if (bid >= 0 and ask > 0) else _f(c.get("mark"), 0.0)
                    iv_raw = _f(c.get("volatility"))
                    # 嘉信此字段按百分数传输，低波动率也要按同一单位换算。
                    iv = iv_raw / 100.0
                    if not (math.isfinite(iv) and 0.01 <= iv <= 5.0):
                        iv = float("nan")
                    rows.append({
                        "captured_utc": ts,
                        "quote_ms": quote_milliseconds(c),
                        "spot_quote_ms": spot_ms,
                        "realtime": realtime and is_realtime_quote(ts, payload, c),
                        "standard": (c.get("putCall") == put_call and c.get("nonStandard") is False
                                     and "quoteTimeInLong" in c and c.get("mini", False) is False
                                     and str(c.get("expirationDate", exp_date)).split("T")[0] == exp_date
                                     and exp_days == str(_count(c.get("daysToExpiration")))
                                     and _f(c.get("multiplier")) == 100
                                     and _f(c.get("strikePrice")) == _f(strike_key)),
                        "underlying": sym,
                        "underlying_price": spot,
                        "contract_symbol": str(c.get("symbol") or ""),
                        "put_call": put_call,
                        "expiration": exp_date,
                        "dte": _count(c.get("daysToExpiration")),
                        "strike": _f(c.get("strikePrice", strike_key)),
                        "bid": bid,
                        "ask": ask,
                        "mid": mid,
                        "last": _f(c.get("last"), 0.0),
                        "iv": iv,
                        "delta": _f(c.get("delta")),
                        "gamma": _f(c.get("gamma")),
                        "theta": _f(c.get("theta")),
                        "vega": _f(c.get("vega")),
                        "volume": _count(c.get("totalVolume")),
                        "open_interest": _count(c.get("openInterest")),
                        "in_the_money": bool(c.get("inTheMoney")),
                    })

    return pd.DataFrame(rows)


def _nearest_atm_iv(df: pd.DataFrame, target_dte: int, min_dte: int, max_dte: int) -> float | None:
    sub = df[(df["dte"] >= min_dte) & (df["dte"] <= max_dte) & df["iv"].notna() & (df["ask"] > 0)]
    if sub.empty:
        return None
    best_dte = int(sub.iloc[(sub["dte"] - target_dte).abs().argmin()]["dte"])
    slice_d = sub[sub["dte"] == best_dte]
    spot = float(slice_d["underlying_price"].iloc[0])
    if not (math.isfinite(spot) and spot > 0):
        return None
    # 与完整性检查使用同一平值范围。两侧各取最近两档，不能由档数多的一边主导。
    near = slice_d[(slice_d["strike"] / spot).between(0.95, 1.05)]
    if near.empty:
        return None
    near = near.assign(distance=(near["strike"] - spot).abs()).sort_values(["distance", "strike"])
    legs = near.groupby("put_call").head(2)
    val = float(legs.groupby("put_call")["iv"].median().mean())
    return val if math.isfinite(val) else None


def summarize_surface(df: pd.DataFrame) -> SurfaceSummary:
    """计算实时隐含波动率曲面摘要：30D/90D ATM IV、期限结构比、25-Delta 偏度、Put/Call 成交比。"""
    df = valid_quotes(df)
    if df.empty:
        return SurfaceSummary("", "", float("nan"), None, None, None, None, None, 0)
    sym = str(df["underlying"].iloc[0])
    ts = str(df["captured_utc"].iloc[0])
    spot = float(df["underlying_price"].iloc[0])
    iv30 = _nearest_atm_iv(df, target_dte=30, min_dte=20, max_dte=45)
    iv90 = _nearest_atm_iv(df, target_dte=90, min_dte=60, max_dte=140)
    term = (iv30 / iv90) if (iv30 and iv90 and iv90 > 0) else None

    skew_25d: float | None = None
    sub30 = df[(df["dte"] >= 20) & (df["dte"] <= 45) & df["iv"].notna() & df["delta"].notna()]
    if not sub30.empty:
        best_dte = int(sub30.iloc[(sub30["dte"] - 30).abs().argmin()]["dte"])
        s = sub30[sub30["dte"] == best_dte]
        puts = s[s["put_call"] == "PUT"]
        calls = s[s["put_call"] == "CALL"]
        if not puts.empty and not calls.empty:
            p25 = float(puts.iloc[(puts["delta"].abs() - 0.25).abs().argmin()]["iv"])
            c25 = float(calls.iloc[(calls["delta"].abs() - 0.25).abs().argmin()]["iv"])
            if math.isfinite(p25) and math.isfinite(c25):
                skew_25d = p25 - c25

    put_vol = int(df.loc[df["put_call"] == "PUT", "volume"].clip(lower=0).sum())
    call_vol = int(df.loc[df["put_call"] == "CALL", "volume"].clip(lower=0).sum())
    pc_ratio = float(put_vol / call_vol) if call_vol > 0 else None
    return SurfaceSummary(
        symbol=sym, captured_utc=ts, underlying_price=spot,
        iv_30d=iv30, iv_90d=iv90, term_ratio_30_90=term,
        skew_25d=skew_25d, put_call_vol_ratio=pc_ratio, n_contracts=len(df),
    )


def compute_chain_gex_and_tail(df: pd.DataFrame) -> dict[str, Any]:
    """基于嘉信 OPRA 期权链计算做市商净 Gamma (GEX)、Zero-Gamma Flip、Put/Call OI 比与 30D 左尾概率。

    所有计算 100% 确定性且严格只读：
    - 单合约 GEX ($M / 1% 现货变动) = sign * gamma * OI * 100 * spot^2 * 0.01 / 1e6（Call 为正，Put 为负）；
    - Zero-Gamma Flip：按行权价升序累计净 GEX 的最近过零线性插值点；
    - 30D 左尾概率 (跌幅 >= 10%)：基于 30D ATM IV 与 25D Skew 校准的对数正态风险中性尾概率估计。
    """
    if df is not None:
        df = valid_quotes(df)
    if df is None or df.empty:
        return {
            "spot": 0.0,
            "total_net_gex_m": 0.0,
            "zero_gamma_flip": None,
            "gamma_regime": "TRANSITION_ZONE",
            "put_call_oi_ratio": None,
            "gex_contract_count": 0,
            "rnd": {
                "left_tail_prob": 0.0,
                "crash_prob_10pct": 0.0,
                "method": "unavailable",
            },
        }

    spot = _f(df["underlying_price"].iloc[0], 0.0)
    if not (math.isfinite(spot) and spot > 0.0):
        return {
            "spot": 0.0,
            "total_net_gex_m": 0.0,
            "zero_gamma_flip": None,
            "gamma_regime": "TRANSITION_ZONE",
            "put_call_oi_ratio": None,
            "gex_contract_count": 0,
            "rnd": {
                "left_tail_prob": 0.0,
                "crash_prob_10pct": 0.0,
                "method": "unavailable",
            },
        }

    put_oi = int(df.loc[df["put_call"] == "PUT", "open_interest"].fillna(0).clip(lower=0).sum())
    call_oi = int(df.loc[df["put_call"] == "CALL", "open_interest"].fillna(0).clip(lower=0).sum())
    put_call_oi_ratio = round(float(put_oi) / float(call_oi), 4) if call_oi > 0 else None

    valid = df[
        df["gamma"].notna()
        & df["strike"].notna()
        & (df["strike"] > 0)
        & (df["open_interest"] > 0)
        & df["put_call"].isin(["CALL", "PUT"])
    ].copy()

    total_net_gex_m = 0.0
    zero_gamma_flip: float | None = None
    gamma_regime = "TRANSITION_ZONE"
    gex_contract_count = int(len(valid))

    if not valid.empty:
        signs = valid["put_call"].map({"CALL": 1.0, "PUT": -1.0}).astype(float)
        gex_m = signs * valid["gamma"].astype(float) * valid["open_interest"].astype(float) * (spot * spot) * 1e-6
        valid = valid.assign(_gex_m=gex_m)
        valid = valid[valid["_gex_m"].map(lambda x: math.isfinite(float(x)))]
        gex_contract_count = int(len(valid))

    if not valid.empty:
        total_net_gex_m = float(valid["_gex_m"].sum())
        gamma_regime = gamma_regime_for(total_net_gex_m)

        by_strike = valid.groupby("strike", sort=True)["_gex_m"].sum()
        strikes = [float(k) for k in by_strike.index.tolist()]
        cum_vals = by_strike.cumsum().tolist()
        flips: list[float] = []
        for idx in range(len(strikes) - 1):
            v0 = float(cum_vals[idx])
            v1 = float(cum_vals[idx + 1])
            if v0 == 0.0:
                flips.append(strikes[idx])
            elif (v0 < 0.0 <= v1) or (v0 > 0.0 >= v1):
                denom = v1 - v0
                frac = (0.0 - v0) / denom if abs(denom) > 1e-12 else 0.5
                flips.append(strikes[idx] + frac * (strikes[idx + 1] - strikes[idx]))
        if strikes and float(cum_vals[-1]) == 0.0:
            flips.append(strikes[-1])

        if flips:
            zero_gamma_flip = round(min(flips, key=lambda k: abs(k - spot)), 4)
        else:
            # 全链累计 GEX 同号：退化为距现货最近的绝对累计 GEX 最小行权价
            min_idx = min(range(len(strikes)), key=lambda i: (abs(float(cum_vals[i])), abs(strikes[i] - spot)))
            zero_gamma_flip = round(strikes[min_idx], 4)

    surf = summarize_surface(df)
    left_tail_prob = 0.0
    rnd_method = "unavailable"
    if surf.iv_30d is not None and math.isfinite(surf.iv_30d) and surf.iv_30d > 0.0:
        t_30d = 30.0 / 365.0
        skew_adj = max(0.0, float(surf.skew_25d or 0.0)) * 1.25
        sigma_left = max(0.05, min(3.5, float(surf.iv_30d) + skew_adj))
        denom = sigma_left * math.sqrt(t_30d)
        z = (math.log(0.90) + 0.5 * sigma_left * sigma_left * t_30d) / max(denom, 1e-9)
        left_tail_prob = max(0.0, min(1.0, 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))))
        rnd_method = "lognormal_skew_adjusted"

    return {
        "spot": round(spot, 4),
        "total_net_gex_m": round(total_net_gex_m, 4),
        "zero_gamma_flip": zero_gamma_flip,
        "gamma_regime": gamma_regime,
        "put_call_oi_ratio": put_call_oi_ratio,
        "gex_contract_count": gex_contract_count,
        "rnd": {
            "left_tail_prob": round(left_tail_prob, 6),
            "crash_prob_10pct": round(left_tail_prob, 6),
            "method": rnd_method,
        },
    }


def scan_put_credit_spreads(
    df: pd.DataFrame,
    min_dte: int = 25,
    max_dte: int = 50,
    target_short_delta: float = 0.20,
    target_width: float = 5.0,
    max_collateral_usd: float = 1000.0,
) -> list[SpreadCandidate]:
    """扫描限定最大亏损的垂直看跌信用价差候选单（严格零融资，校验最大亏损 <= max_collateral_usd）。"""
    df = valid_quotes(df)
    if df.empty:
        return []
    sym = str(df["underlying"].iloc[0])
    puts = df[
        (df["put_call"] == "PUT")
        & (df["dte"] >= min_dte)
        & (df["dte"] <= max_dte)
        & df["delta"].notna()
        & (df["bid"] > 0)
        & (df["ask"] > 0)
    ]
    out: list[SpreadCandidate] = []
    for exp, grp in puts.groupby("expiration"):
        dte = int(grp["dte"].iloc[0])
        g = grp.sort_values("strike")
        short_row = g.iloc[(g["delta"].abs() - target_short_delta).abs().argmin()]
        sk = float(short_row["strike"])
        sd = float(short_row["delta"])
        if not (0.10 <= abs(sd) <= 0.35):
            continue
        lower = g[g["strike"] < sk]
        if lower.empty:
            continue
        long_row = lower.iloc[(lower["strike"] - (sk - target_width)).abs().argmin()]
        lk = float(long_row["strike"])
        width = sk - lk
        if width <= 0:
            continue
        net_mid = float(short_row["mid"]) - float(long_row["mid"])
        net_nat = float(short_row["bid"]) - float(long_row["ask"])
        if net_mid <= 0.05 or net_nat <= 0.0:
            continue
        max_loss_usd = (width - net_nat) * 100.0
        if max_loss_usd > max_collateral_usd:
            continue
        out.append(SpreadCandidate(
            symbol=sym, expiration=str(exp), dte=dte,
            short_strike=sk, long_strike=lk, width=width, short_delta=sd,
            net_credit_mid=net_mid, net_credit_nat=net_nat,
            max_loss_usd=max_loss_usd, credit_to_width=net_nat / width,
            est_pop=1.0 - abs(sd),
        ))
    return sorted(out, key=lambda c: (-c.credit_to_width, abs(c.dte - 35)))


@dataclass(frozen=True)
class LeapsCandidate:
    symbol: str
    contract_symbol: str
    expiration: str
    dte: int
    strike: float
    delta: float
    bid: float
    ask: float
    mid: float
    extrinsic_usd: float
    ann_extrinsic_cost_pct: float
    effective_leverage: float
    max_loss_usd: float  # = ask * 100 (100% cash-backed, zero margin)


def scan_leaps_calls(
    df: pd.DataFrame,
    min_dte: int = 120,
    max_dte: int = 365,
    target_delta: float = 0.80,
) -> list[LeapsCandidate]:
    """扫描深度实值 LEAPS 看涨期权替代合约（0.70–0.90 Delta，纯现金最大亏损锁死、零融资）。"""
    df = valid_quotes(df)
    if df.empty:
        return []
    sym = str(df["underlying"].iloc[0])
    spot = float(df["underlying_price"].iloc[0])
    if not (math.isfinite(spot) and spot > 0):
        return []
    calls = df[
        (df["put_call"] == "CALL")
        & (df["dte"] >= min_dte)
        & (df["dte"] <= max_dte)
        & df["delta"].notna()
        & (df["ask"] > 0)
        & (df["bid"] > 0)
    ]
    out: list[LeapsCandidate] = []
    for exp, grp in calls.groupby("expiration"):
        dte = int(grp["dte"].iloc[0])
        row = grp.iloc[(grp["delta"] - target_delta).abs().argmin()]
        delta = float(row["delta"])
        if not (0.68 <= delta <= 0.92):
            continue
        strike = float(row["strike"])
        bid, ask, mid = float(row["bid"]), float(row["ask"]), float(row["mid"])
        intrinsic = max(0.0, spot - strike)
        extrinsic = max(0.0, mid - intrinsic)
        ann_ext = (extrinsic / spot) * (365.0 / max(dte, 1))
        eff_lev = (delta * spot) / max(ask, 0.01)
        out.append(LeapsCandidate(
            symbol=sym,
            contract_symbol=str(row["contract_symbol"]),
            expiration=str(exp),
            dte=dte,
            strike=strike,
            delta=delta,
            bid=bid,
            ask=ask,
            mid=mid,
            extrinsic_usd=extrinsic * 100.0,
            ann_extrinsic_cost_pct=ann_ext,
            effective_leverage=eff_lev,
            max_loss_usd=ask * 100.0,
        ))
    return sorted(out, key=lambda c: (abs(c.dte - 180), c.ann_extrinsic_cost_pct))


class _PageError(ValueError):
    """只传本地固定文案和状态码，禁止保留券商原文。"""


def _too_big(resp) -> bool:
    if getattr(resp, "status_code", None) != 502:
        return False
    try:
        return resp.json()["fault"]["detail"]["errorcode"] == "protocol.http.TooBigBody"
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def _paged_chain(client, symbol, in_window) -> tuple[pd.DataFrame, datetime]:
    """仅在网关明确报超限时按到期日拆分，远期先到，最后一页的收件时间决定可用时间。"""
    def check_clock():
        stamp = datetime.now(timezone.utc)
        if not in_window(stamp):
            raise _PageError("分段已离开收盘窗口")
        return stamp

    check_clock()
    resp = client.get_option_expiration_chain(symbol)
    if resp.status_code != 200:
        raise _PageError(f"到期日 HTTP {int(resp.status_code)}")
    calendar = resp.json()
    dates = sorted({date.fromisoformat(item["expirationDate"]) for item in calendar["expirationList"]})
    if calendar.get("symbol", symbol) != symbol or len(dates) < 2:
        raise _PageError("到期日清单无效")
    middle = len(dates) // 2
    pending = [dates[:middle], dates[middle:]]
    pages = []
    while pending:
        if len(pages) + len(pending) > 8:
            raise _PageError("超出分段请求上限")
        group = pending.pop()
        check_clock()
        resp = client.get_option_chain(symbol, strike_range=client.Options.StrikeRange.ALL,
                                       include_underlying_quote=True, from_date=group[0], to_date=group[-1])
        if len(group) > 1 and _too_big(resp):
            middle = len(group) // 2
            pending.extend([group[:middle], group[middle:]])
            continue
        if resp.status_code != 200:
            raise _PageError(f"分段 HTTP {int(resp.status_code)}")
        data = resp.json()
        received = check_clock()
        if (data.get("symbol") != symbol or data.get("status") != "SUCCESS"
                or data.get("isDelayed") is not False or data["underlying"]["symbol"] != symbol
                or not is_realtime_quote(received.isoformat(), data, data["underlying"])):
            raise _PageError("分段标的或状态无效")
        part = parse_schwab_chain(data, received.isoformat())
        if (part.empty or type(data.get("numberOfContracts")) is not int or len(part) != data["numberOfContracts"]
                or any(set(part.loc[part.put_call == side, "expiration"]) != {d.isoformat() for d in group}
                       for side in ("PUT", "CALL"))):
            raise _PageError("分段合约不全")
        part["page_received_utc"] = received.isoformat()
        if pages and part.page_received_utc.iloc[0] <= pages[-1].page_received_utc.iloc[0]:
            raise _PageError("分段收件时间倒退")
        pages.append(part)
    frame = pd.concat(pages, ignore_index=True)
    if frame.contract_symbol.str.replace(" ", "", regex=False).duplicated().any():
        raise _PageError("分段合约重复")
    frame["page_total_rows"] = len(frame)
    frame["captured_utc"] = received.isoformat()
    return frame, received


def _page_reference(frame: pd.DataFrame, stamp: datetime) -> pd.DataFrame:
    """原件保留每页的现价和收件时钟。计算敞口时统一按末页现价重估。"""
    times = frame["page_received_utc"].drop_duplicates().tolist()
    if (not 2 <= len(times) <= 8 or times[-1] != stamp.isoformat()
            or not frame.page_received_utc.is_monotonic_increasing or not frame.index.is_unique
            or not frame["page_total_rows"].eq(len(frame)).all()
            or frame.contract_symbol.str.replace(" ", "", regex=False).duplicated().any()):
        raise _PageError("分段收件不完整")
    view = frame.copy()
    for ts, rows in frame.groupby("page_received_utc", sort=False, dropna=False):
        received = datetime.fromisoformat(ts)
        if (not close_window(received) or not 0 <= (stamp - received).total_seconds() * 1000 <= MAX_AGE_MS
                or not 0 < rows.underlying_price.iloc[0] < math.inf
                or rows.underlying_price.nunique(dropna=False) != 1 or rows.spot_quote_ms.nunique(dropna=False) != 1
                or not (stamp.timestamp() * 1000 - MAX_AGE_MS <= rows.spot_quote_ms.iloc[0] <= received.timestamp() * 1000)):
            raise _PageError("分段现价或时钟无效")
        view.loc[rows.index, "realtime"] = rows.realtime.map(lambda x: x is True) & rows.quote_ms.le(received.timestamp() * 1000)
    last = frame.loc[frame.page_received_utc == times[-1]].iloc[0]
    view["underlying_price"] = last.underlying_price
    view["spot_quote_ms"] = last.spot_quote_ms
    return view


def _snapshot_record(frame: pd.DataFrame, symbol: str, day: str, source: str, now: datetime) -> dict[str, Any]:
    """原始快照保留，研究记录要求所有入选合约都能证明身份和时间。"""
    error = {"symbol": symbol, "quality": "unverified", "error": "快照身份或时间无效"}
    if frame.empty or not {"captured_utc", "underlying", "underlying_price"}.issubset(frame):
        return error
    if "page_received_utc" in frame or "page_total_rows" in frame:
        try:
            frame = _page_reference(frame, datetime.fromisoformat(frame["captured_utc"].iloc[0]))
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError):
            return error
    if (not frame["underlying"].eq(symbol).all() or frame["underlying_price"].nunique(dropna=False) != 1
            or frame["captured_utc"].nunique(dropna=False) != 1):
        return error
    clocks = [k for k in ("captured_utc", "as_of_date", "received_ts", "available_date", "available_ts") if k in frame]
    bounds = [snapshot_available_ts(row) for row in frame[clocks].drop_duplicates().to_dict("records")]
    if not bounds or None in bounds or max(bounds) > math.ceil(now.timestamp()):
        return error
    stamp = datetime.fromisoformat(str(frame["captured_utc"].iloc[0]).replace("Z", "+00:00"))
    if stamp > now or to_et(stamp).date().isoformat() != day:
        return error
    quotes = valid_quotes(frame)
    if quotes.empty:
        return {**error, "error": "无有效双边报价"}
    verified = research_rows(quotes, symbol, stamp, max(bounds))
    use = verified if not verified.empty else quotes
    surf = summarize_surface(use)
    gex = compute_chain_gex_and_tail(use)
    spreads = scan_put_credit_spreads(use, max_collateral_usd=1000.0)
    record = {
        **asdict(surf), **gex, "symbol": symbol, "as_of_date": day,
        "data_source": source, "available_ts": max(bounds), "quality": "preview",
        "left_tail_prob": gex["rnd"]["left_tail_prob"],
        "raw_count": len(frame), "rejected_count": len(frame) - len(use),
        "top_spread": asdict(spreads[0]) if spreads else None,
    }
    bounds_et = session_bounds(to_et(stamp).date())
    if (complete_surface(verified) and bounds_et and max(bounds) <= bounds_et[1].timestamp()
            and surf.term_ratio_30_90 is not None and surf.skew_25d is not None
            and gex["gex_contract_count"] > 0):
        record["opra_proof"] = {
            "version": 1, "realtime": True, "observed": observation_key(frame),
            "min_quote_ms": int(use["quote_ms"].min()), "max_quote_ms": int(use["quote_ms"].max()),
            "spot_quote_ms": int(use["spot_quote_ms"].iloc[0]), "contracts": len(use),
        }
        if eligible_snapshot(record, symbol, day, datetime.fromtimestamp(math.ceil(now.timestamp()), timezone.utc)):
            record["quality"] = "verified"
            if "page_received_utc" in frame:
                record["opra_proof"]["page_receipts"] = frame.page_received_utc.unique().tolist()
        else:
            record.pop("opra_proof")
    return record


def _attach_archive(rec: dict, frame: pd.DataFrame, name: str, digest: str) -> None:
    """限档及没有请求范围的旧档只可预览，不能占用收盘研究名额。"""
    if not rec.get("opra_proof"):
        return
    if (frame.empty or "full_chain_requested" not in frame
            or not frame["full_chain_requested"].map(lambda value: value is True).all()):
        rec.pop("opra_proof")
        rec["quality"] = "preview"
        return
    rec["opra_proof"].update(full_chain_requested=True, archive_file=name, archive_digest=digest)


def _archive_frame(frame: pd.DataFrame, directory: Path, symbol: str, stamp: datetime) -> tuple[str, str]:
    """完整写好再发布，同一日重复采集也不覆盖任何旧快照。"""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{symbol}.parquet"
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        frame.to_parquet(tmp, index=False)
        try:
            os.link(tmp, target)
        except FileExistsError:
            extra = directory / "captures" / stamp.strftime("%H%M%S%f")
            extra.mkdir(parents=True, exist_ok=True)
            target = extra / target.name
            os.link(tmp, target)
        return target.relative_to(directory).as_posix(), hashlib.sha256(tmp.read_bytes()).hexdigest()
    finally:
        tmp.unlink(missing_ok=True)


def _bind_archive(db_path: Path, day: str, digests: dict[str, str]) -> set[str]:
    """首次入库绑定原件内容。改写时间或报价后，不能借另一个时间键重新取得证明。"""
    from quant_system.research_os.data_warehouse import warehouse_connection

    if not digests:
        return set()
    with warehouse_connection(db_path) as con:
        con.executemany("INSERT OR IGNORE INTO opra_archive_files VALUES (?, ?, ?)",
                        [(day, name, digest) for name, digest in digests.items()])
        saved = dict(con.execute("SELECT file_name, digest FROM opra_archive_files WHERE as_of_date=?",
                                 [day]).fetchall())
    return {name for name, digest in digests.items() if saved.get(name) != digest}


def collect_live_option_snapshots(
    symbols: list[str] | tuple[str, ...] = DEFAULT_OPTION_WATCHLIST,
    strike_count: int | None = 24,
    snapshot_dir: Path = OPTIONS_SNAPSHOT_DIR,
    *,
    persist_warehouse: bool = True,
    warehouse_db_path: Path | None = None,
) -> list[dict]:
    """嘉信只读采集。盘外和缺少时点凭据的快照只供诊断。"""
    from quant_system.broker import schwab_oauth

    day_str = to_et(datetime.now(timezone.utc)).date().isoformat()
    out_dir = snapshot_dir / day_str
    summary_path = out_dir / "summary.json"
    summaries: list[dict] = []
    paged = {}
    warehouse_rows: list[dict] = []
    digests = {}
    counts = {}
    daily_candidates = []
    if persist_warehouse:
        from quant_system.research_os.data_warehouse import (
            DEFAULT_WAREHOUSE_PATH, opra_warehouse_nowait, upsert_options_surface_snapshot,
        )
        from quant_system.research_os.opra_defense import SYMBOLS, sync_daily

        db_target = warehouse_db_path if warehouse_db_path is not None else DEFAULT_WAREHOUSE_PATH

    def in_window(stamp):
        return close_window(stamp) and to_et(stamp).date().isoformat() == day_str

    for s in dict.fromkeys(str(sym).strip().upper() for sym in symbols):
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,15}", s):
            summaries.append({"symbol": s, "error": "标的无效"})
            continue
        resp = None
        for attempt in range(2):
            if strike_count is None and not in_window(datetime.now(timezone.utc)):
                summaries.append({"symbol": s, "error": "已离开收盘采集窗口"})
                break
            try:
                client = schwab_oauth.client()
                # 自动收盘批次需要两侧的目标合约。固定档数可能在达到目标前就截断。
                scope = ({"strike_range": client.Options.StrikeRange.ALL} if strike_count is None
                         else {"strike_count": strike_count})
                if strike_count is None and persist_warehouse and s in SYMBOLS and s not in counts:
                    # 每个标的先收一次日线，期权重试不重发日线。争用或失败时仍保留期权原件。
                    counts[s] = 0
                    try:
                        with opra_warehouse_nowait():
                            now = datetime.now(timezone.utc)
                            if not in_window(now):
                                summaries.append({"symbol": s, "error": "已离开收盘采集窗口"})
                                break
                            counts[s] = sync_daily(client, [s], now, db_target).get(s, 0)
                    except Exception:
                        pass
                try:
                    if strike_count is None and not in_window(datetime.now(timezone.utc)):
                        summaries.append({"symbol": s, "error": "已离开收盘采集窗口"})
                        break
                    resp = client.get_option_chain(s, **scope, include_underlying_quote=True)
                except TypeError as err:
                    if "include_underlying_quote" not in str(err):
                        raise
                    if strike_count is None and not in_window(datetime.now(timezone.utc)):
                        summaries.append({"symbol": s, "error": "已离开收盘采集窗口"})
                        break
                    resp = client.get_option_chain(s, **scope)
                break
            except Exception as err:
                if attempt == 0:
                    schwab_oauth.reset_client()
                    continue
                summaries.append({"symbol": s, "error": type(err).__name__})
        if resp is None:
            continue
        if strike_count is None and _too_big(resp):
            paged[s] = 0
            try:
                frame, received = _paged_chain(client, s, in_window)
                paged[s] = int(frame.page_received_utc.nunique())
            except Exception as err:
                reason = str(err) if isinstance(err, _PageError) else type(err).__name__
                summaries.append({"symbol": s, "error": f"超限后分段失败 {reason}"})
                continue
        elif int(getattr(resp, "status_code", 0)) != 200:
            summaries.append({"symbol": s, "error": f"HTTP {int(getattr(resp, 'status_code', 0))}"})
            continue
        try:
            if s not in paged:
                payload = resp.json()
                received = datetime.now(timezone.utc)
                if (not isinstance(payload, dict) or payload.get("symbol") != s
                        or to_et(received).date().isoformat() != day_str):
                    summaries.append({"symbol": s, "error": "返回标的或交易日期不符"})
                    continue
                frame = parse_schwab_chain(payload, received.isoformat())
            name = digest = ""
            if not frame.empty:
                frame["full_chain_requested"] = strike_count is None
                name, digest = _archive_frame(frame, out_dir, s, received)
                digests[name] = digest
            rec = _snapshot_record(frame, s, day_str, "schwab_opra_live", received)
            if persist_warehouse and rec.get("opra_proof") and s in SYMBOLS:
                daily_candidates.append(s)
            _attach_archive(rec, frame, name, digest)
        except (ValueError, TypeError, KeyError, OSError, OverflowError) as err:
            rec = {"symbol": s, "error": type(err).__name__}
        summaries.append(rec)
        if not rec.get("error"):
            warehouse_rows.append(rec)

    if warehouse_rows:
        summary = safe_read_json(summary_path, default={})
        summary = summary if isinstance(summary, dict) else {}
        for rec in warehouse_rows:
            prev = summary.get(rec["symbol"])
            if isinstance(prev, dict) and prev.get("opra_proof") and not rec.get("opra_proof"):
                continue
            summary[rec["symbol"]] = rec
        atomic_write_json(summary_path, summary)

    if persist_warehouse and warehouse_rows:
        try:
            with opra_warehouse_nowait() if strike_count is None else nullcontext():
                if _bind_archive(db_target, day_str, digests):
                    raise ValueError("同名原件已改变")
                n = upsert_options_surface_snapshot(warehouse_rows, as_of_date=day_str, db_path=db_target)
            if n != len(warehouse_rows):
                raise ValueError("落库条数不符")
        except Exception as err:
            for rec in warehouse_rows:
                rec["error"] = f"落库失败 {type(err).__name__}"
        else:
            # 保留手动预览后同步独立日线的行为，日线本身不能给限档期权授信。
            if daily_candidates:
                if strike_count is not None:
                    try:
                        counts = sync_daily(client, daily_candidates, datetime.now(timezone.utc), db_target)
                    except Exception:
                        counts = {}
                for rec in warehouse_rows:
                    if rec["symbol"] in daily_candidates:
                        rec["daily_bars"] = counts.get(rec["symbol"], 0)
    if strike_count is None and summaries:
        # 只留收盘状态和本地错误类别。原始报价、账户和上游报错正文都不写入诊断。
        rows = [{"symbol": r["symbol"], "quality": r.get("quality"), "error": r.get("error"),
                 "pages": paged.get(r["symbol"]), "raw_count": r.get("raw_count")}
                for r in summaries if re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,15}", r["symbol"])]
        try:
            filename = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ.json")
            atomic_write_json(out_dir / "collection" / filename, rows)
        except OSError:
            for rec in summaries:
                rec["diagnostic_error"] = "采集诊断写入失败"
    return summaries


def _reconcile_archive(db_path: Path, day: str, rejected: set, records: list[dict], prior_keys: set) -> None:
    """核对扫描前已有的凭据，包括其后消失的文件，不影响扫描期间新到的报价。"""
    from quant_system.research_os.data_warehouse import _invalidate_research_caches, warehouse_connection

    intact = set()
    for rec in records:
        key = (rec["symbol"], capture_key(rec["captured_utc"]))
        if key in rejected:
            rec.pop("opra_proof", None)
            rec["quality"] = "preview"
        else:
            intact.add(key)
    revoked = [(day, s, k) for s, k in prior_keys if (s, k) not in intact]
    if revoked:
        from quant_system.research_os.opra_defense import freeze_before_change

        with warehouse_connection(db_path) as con:
            freeze_before_change(con)
            con.executemany("""
                UPDATE options_surface_snapshots SET opra_proof = NULL, available_ts = NULL
                WHERE as_of_date = ? AND symbol = ? AND capture_key = ?
            """, revoked)
        _invalidate_research_caches(db_path)


def _archive_children(folder: Path):
    # 通配符枚举会吞掉目录权限错误。确认不存在时才能按缺失处理。
    try:
        return sorted(folder.iterdir())
    except FileNotFoundError:
        return []


def backfill_options_snapshots_to_warehouse(
    snapshot_dir: Path = OPTIONS_SNAPSHOT_DIR,
    warehouse_db_path: Path | None = None,
    force_recompute: bool = False,
    *,
    incremental: bool = False,
    session_day: str | None = None,
) -> dict[str, Any]:
    """幂等离线扫描历史 OPRA .parquet 快照并补全 summary.json 与 DuckDB options_surface_snapshots。

    严格 PIT 守卫：仅处理匹配 ``^\\d{4}-\\d{2}-\\d{2}$`` 的合法日历目录，且拒绝写入大于当前 UTC 日期的未来目录。
    """
    root = Path(snapshot_dir)
    if session_day is not None and (not isinstance(session_day, str) or iso_day(session_day) != session_day):
        raise ValueError("期权归档日期无效")

    from quant_system.research_os.data_warehouse import (
        DEFAULT_WAREHOUSE_PATH,
        upsert_options_surface_snapshot,
    )

    db_target = warehouse_db_path if warehouse_db_path is not None else DEFAULT_WAREHOUSE_PATH
    days_backfilled = 0
    rows_upserted = 0
    latest_date: str | None = None
    rejected_files = 0
    stored = {}
    prior_keys: dict[str, set] = {}
    if db_target.is_file():
        from quant_system.research_os.data_warehouse import warehouse_connection

        with warehouse_connection(db_target) as con:
            # 扫描前冻结既有证明，包含尚未到可用秒的记录，不撤销扫描期间新采集的截面。
            for day, sym, key in con.execute("""
                SELECT as_of_date, symbol, capture_key FROM options_surface_snapshots
                WHERE opra_proof IS NOT NULL AND (? IS NULL OR as_of_date=?)
            """, [session_day, session_day]).fetchall():
                prior_keys.setdefault(day, set()).add((sym, key))
            if incremental and not force_recompute:
                stored = dict(con.execute("""
                    SELECT m.as_of_date, m.digest FROM opra_archive_manifest m
                    JOIN options_surface_snapshots s USING (as_of_date)
                    WHERE (? IS NULL OR m.as_of_date=?) AND EXISTS (
                        SELECT 1 FROM opra_archive_files f WHERE f.as_of_date=m.as_of_date
                    )
                    GROUP BY m.as_of_date, m.digest, m.snapshots HAVING count(*) = m.snapshots
                """, [session_day, session_day]).fetchall())

    # 取得待核凭据后再读时钟、枚举目录，避免误撤排队期间刚收到的首份原件。
    now = datetime.now(timezone.utc)
    today_et = to_et(now).date()

    day_dirs: list[tuple[str, Path]] = []
    future_days_rejected = 0
    candidates = [root / session_day] if session_day else _archive_children(root)
    for child in candidates:
        day_str = child.name
        if not _SNAPSHOT_DATE_DIR_RE.match(day_str):
            continue
        try:
            if not stat.S_ISDIR(child.stat().st_mode):
                continue
            dir_date = datetime.strptime(day_str, "%Y-%m-%d").date()
        except (FileNotFoundError, ValueError):
            continue
        if dir_date > today_et:
            future_days_rejected += 1
            continue
        day_dirs.append((day_str, child))

    days_scanned = len(day_dirs)
    for missing in prior_keys.keys() - {day for day, _ in day_dirs}:
        if missing <= today_et.isoformat():
            _reconcile_archive(db_target, missing, set(), [], prior_keys[missing])

    for day_str, day_dir in day_dirs:
        summary_path = day_dir / "summary.json"
        paths = [p for p in day_dir.iterdir() if p.suffix.lower() == ".parquet"]
        paths.sort()
        for batch in _archive_children(day_dir / "captures"):
            if stat.S_ISDIR(batch.stat().st_mode):
                paths.extend(sorted(p for p in batch.iterdir() if p.suffix.lower() == ".parquet"))
        digest = hashlib.sha256()
        digests = {}
        for path in paths:
            name = path.relative_to(day_dir).as_posix()
            # 读盘失败让本轮退出。不得把未读到的原件判作删除或篡改。
            checksum = hashlib.sha256(path.read_bytes())
            digests[name] = checksum.hexdigest()
            digest.update(name.encode())
            digest.update(checksum.digest())
        if summary_path.is_file() and stored.get(day_str) == digest.hexdigest():
            continue
        changed = _bind_archive(db_target, day_str, digests)
        previous = safe_read_json(summary_path, default={})
        previous = previous if isinstance(previous, dict) else {}
        summary = {}
        day_rows = []
        rejected = set()
        for path in paths:
            sym = path.stem.strip().upper()
            key = None
            data = path.read_bytes()
            try:
                name = path.relative_to(day_dir).as_posix()
                if name in changed or hashlib.sha256(data).hexdigest() != digests.get(name):
                    raise ValueError("归档内容已改变")
                frame = pd.read_parquet(io.BytesIO(data))
                if "captured_utc" in frame and frame["captured_utc"].nunique(dropna=False) == 1:
                    key = capture_key(frame["captured_utc"].iloc[0])
                rec = _snapshot_record(frame, sym, day_str, "schwab_opra_parquet_backfill", now)
                _attach_archive(rec, frame, name, digests[name])
            except (ValueError, TypeError, KeyError, OSError, OverflowError, AttributeError):
                rec = {"error": "原件无法复核"}
            if rec.get("error"):
                rejected_files += 1
                rejected.add((sym, key))
                continue
            # 摘要不能自行证明行情真实或把接收时间提前，只保留原始来源标记。
            prior = previous.get(sym)
            if (not force_recompute and isinstance(prior, dict) and prior.get("captured_utc") == rec["captured_utc"]
                    and prior.get("data_source") == "schwab_opra_live"):
                rec["data_source"] = "schwab_opra_live"
            day_rows.append(rec)
            current = summary.get(sym)
            if current is None or (bool(rec.get("opra_proof")), rec["available_ts"]) > (
                bool(current.get("opra_proof")), current["available_ts"]
            ):
                summary[sym] = rec
        _reconcile_archive(db_target, day_str, rejected, day_rows, prior_keys.get(day_str, set()))
        # 旧摘要缺少原始合约，保留查询和可用时间，但绝不赋予研究资格。
        archived = {path.stem.upper() for path in paths}
        for sym, rec in previous.items():
            if sym in archived or not isinstance(rec, dict) or rec.get("error") or not rec.get("captured_utc"):
                continue
            recorded = iso_day(rec.get("as_of_date", day_str))
            if not recorded or rec.get("symbol", sym) != sym or rec.get("data_source") == "unavailable":
                continue
            row = {**rec, "symbol": sym, "as_of_date": max(recorded, day_str)}
            row.pop("opra_proof", None)
            available = snapshot_available_ts(row)
            if available and available <= now.timestamp():
                day_rows.append(row)
        if not day_rows:
            continue
        if summary and (force_recompute or not previous):
            atomic_write_json(summary_path, summary)
        elif summary.keys() - previous.keys():
            atomic_write_json(summary_path, {**summary, **previous})

        n_up = int(upsert_options_surface_snapshot(day_rows, as_of_date=day_str, db_path=db_target))
        if paths and not rejected and incremental and n_up == len(paths):
            from quant_system.research_os.data_warehouse import warehouse_connection

            with warehouse_connection(db_target) as con:
                con.execute("INSERT OR REPLACE INTO opra_archive_manifest VALUES (?, ?, ?)",
                            [day_str, digest.hexdigest(), n_up])
        if n_up > 0:
            rows_upserted += n_up
            days_backfilled += 1
            latest_date = day_str

    return {
        "ok": True,
        "rejected_files": rejected_files,
        "days_scanned": days_scanned,
        "days_backfilled": days_backfilled,
        "rows_upserted": rows_upserted,
        "latest_date": latest_date,
        "future_days_rejected": future_days_rejected,
    }
