"""嘉信只读实时期权链采集器、波动率曲面特征提取与限定风险垂直信用价差扫描器。

严格只读（仅调用 get_option_chain，绝不下任何单、绝不读敏感账号）。
每日免费快照保存至 .runtime/quant_system/options_snapshots/YYYY-MM-DD/<SYMBOL>.parquet。
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from quant_system.paths import RUNTIME

# re-exports restored after lint autofix

OPTIONS_SNAPSHOT_DIR = RUNTIME / "options_snapshots"
DEFAULT_OPTION_WATCHLIST: tuple[str, ...] = ("SPY", "QQQ", "IWM", "NVDA", "AAPL", "MSFT", "GOOGL", "AVGO", "MU")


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
    try:
        x = float(val)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def parse_schwab_chain(payload: dict, captured_utc: str | None = None) -> pd.DataFrame:
    """将 Schwab get_option_chain JSON 解析为结构化合约表。"""
    ts = captured_utc or datetime.now(timezone.utc).isoformat(timespec="seconds")
    sym = str(payload.get("symbol") or "").upper()
    spot = _f(payload.get("underlyingPrice"))
    rows: list[dict] = []

    for put_call, map_key in (("CALL", "callExpDateMap"), ("PUT", "putExpDateMap")):
        exp_map = payload.get(map_key) or {}
        if not isinstance(exp_map, dict):
            continue
        for exp_key, strike_map in exp_map.items():
            exp_date = str(exp_key).split(":")[0]
            if not isinstance(strike_map, dict):
                continue
            for strike_key, contracts in strike_map.items():
                if not isinstance(contracts, list):
                    continue
                for c in contracts:
                    bid = _f(c.get("bid"), 0.0)
                    ask = _f(c.get("ask"), 0.0)
                    mid = 0.5 * (bid + ask) if (bid >= 0 and ask > 0) else _f(c.get("mark"), 0.0)
                    iv_raw = _f(c.get("volatility"))
                    # Schwab reports volatility in % (e.g. 22.5 -> 0.225); normalize when > 3.0
                    iv = iv_raw / 100.0 if (math.isfinite(iv_raw) and iv_raw > 3.0) else iv_raw
                    if not (math.isfinite(iv) and 0.01 <= iv <= 5.0):
                        iv = float("nan")
                    rows.append({
                        "captured_utc": ts,
                        "underlying": sym,
                        "underlying_price": spot,
                        "contract_symbol": str(c.get("symbol") or ""),
                        "put_call": put_call,
                        "expiration": exp_date,
                        "dte": int(c.get("daysToExpiration") or 0),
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
                        "volume": int(c.get("totalVolume") or 0),
                        "open_interest": int(c.get("openInterest") or 0),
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
    idx = (slice_d["strike"] - spot).abs().nsmallest(4).index
    val = float(slice_d.loc[idx, "iv"].median())
    return val if math.isfinite(val) else None


def summarize_surface(df: pd.DataFrame) -> SurfaceSummary:
    """计算实时隐含波动率曲面摘要：30D/90D ATM IV、期限结构比、25-Delta 偏度、Put/Call 成交比。"""
    if df.empty:
        return SurfaceSummary("", "", float("nan"), None, None, None, None, None, 0)
    sym = str(df["underlying"].iloc[0])
    ts = str(df["captured_utc"].iloc[0])
    spot = float(df["underlying_price"].iloc[0])
    iv30 = _nearest_atm_iv(df, target_dte=30, min_dte=15, max_dte=50)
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

    put_vol = int(df.loc[df["put_call"] == "PUT", "volume"].sum())
    call_vol = int(df.loc[df["put_call"] == "CALL", "volume"].sum())
    pc_ratio = float(put_vol / call_vol) if call_vol > 0 else None
    return SurfaceSummary(
        symbol=sym, captured_utc=ts, underlying_price=spot,
        iv_30d=iv30, iv_90d=iv90, term_ratio_30_90=term,
        skew_25d=skew_25d, put_call_vol_ratio=pc_ratio, n_contracts=len(df),
    )


def scan_put_credit_spreads(
    df: pd.DataFrame,
    min_dte: int = 25,
    max_dte: int = 50,
    target_short_delta: float = 0.20,
    target_width: float = 5.0,
    max_collateral_usd: float = 1000.0,
) -> list[SpreadCandidate]:
    """扫描限定最大亏损的垂直看跌信用价差候选单（严格零融资，校验最大亏损 <= max_collateral_usd）。"""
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


def collect_live_option_snapshots(
    symbols: list[str] | tuple[str, ...] = DEFAULT_OPTION_WATCHLIST,
    strike_count: int = 24,
    snapshot_dir: Path = OPTIONS_SNAPSHOT_DIR,
) -> list[dict]:
    """只读拉取嘉信实时期权链快照，保存至本地 Parquet，并返回每个标的的波动率曲面摘要。"""
    from quant_system.broker import schwab_oauth

    client = schwab_oauth.client()
    day_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out_dir = snapshot_dir / day_str
    out_dir.mkdir(parents=True, exist_ok=True)

    summaries: list[dict] = []
    for sym in symbols:
        s = str(sym).strip().upper()
        resp = None
        for attempt in range(2):
            try:
                client = schwab_oauth.client()
                resp = client.get_option_chain(s, strike_count=strike_count)
                break
            except Exception as err:  # noqa: BLE001
                if attempt == 0:
                    schwab_oauth.reset_client()
                    continue
                summaries.append({"symbol": s, "error": f"{type(err).__name__}"})
                resp = None
        if resp is None:
            continue
        if int(getattr(resp, "status_code", 0)) != 200:
            summaries.append({"symbol": s, "error": f"HTTP {getattr(resp, 'status_code', '?')}"})
            continue
        df = parse_schwab_chain(resp.json())
        if not df.empty:
            df.to_parquet(out_dir / f"{s}.parquet", index=False)
        surf = summarize_surface(df)
        cands = scan_put_credit_spreads(df, max_collateral_usd=1000.0)
        rec = asdict(surf)
        rec["top_spread"] = asdict(cands[0]) if cands else None
        summaries.append(rec)
    return summaries
