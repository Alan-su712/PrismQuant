"""跨交易所永续资金费率只读套息扫描器（现永 Cash-and-Carry + 跨所永续-永续费率差）。

严格安全约束：
- L2 `prism_core` 纯只读分析层，严禁任何实盘下单、撤单或资金划转逻辑，强制 `shadow_only=True`；
- 未传入自定义 `adapters` 时，在函数内 lazy import `quant_system.venues.perps.registry.get_omni_adapter`，
  严守零模块级架构倒流；
- 单交易所请求失败独立捕获记入 `venue_errors`，绝不中断其余交易所扫描与聚合。
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Any, Mapping, Sequence

from quant_system.prism_core.alpha_x.carry_shadow_ledger import (
    DEFAULT_CAPITAL_MULTIPLIER,
    score_carry_opportunities,
)

DEFAULT_CROSS_VENUE_SCAN_VENUES: tuple[str, ...] = ("binance", "bybit", "okx")
DEFAULT_CROSS_VENUE_CAPITAL_MULTIPLIER: float = 1.5
_VALID_FUNDING_INTERVALS = {3600, 7200, 14400, 28800}

__all__ = [
    "DEFAULT_CROSS_VENUE_CAPITAL_MULTIPLIER",
    "DEFAULT_CROSS_VENUE_SCAN_VENUES",
    "scan_cross_venue_funding_opportunities",
]


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        v = float(val)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


def _normalize_perp_symbol(raw_symbol: Any) -> str:
    """将 Binance / Bybit / OKX 等各交易所合约代码统一归一化为标准大写对（如 BTCUSDT）。"""
    sym = str(raw_symbol or "").strip().upper()
    if not sym:
        return ""
    if sym.endswith("-SWAP"):
        sym = sym[:-5]
    elif sym.endswith("_PERP"):
        sym = sym[:-5]
    sym = sym.replace("/", "").replace("-", "").replace("_", "")
    if not sym:
        return ""
    if not sym.endswith(("USDT", "USDC", "BUSD", "USD")):
        sym = f"{sym}USDT"
    return sym


def _extract_funding_rate_dec(row: Mapping[str, Any]) -> float | None:
    """从各交易所 premium_index 行容错提取单期十进制资金费率（如 0.0001 = 0.01%）。"""
    for key in ("last_funding_rate", "funding_rate", "fundingRate", "lastFundingRate"):
        if key in row and row.get(key) is not None:
            val = _safe_float(row.get(key), math.nan)
            if math.isfinite(val):
                return val
    for pct_key in ("last_funding_pct", "funding_rate_pct"):
        if pct_key in row and row.get(pct_key) is not None:
            val = _safe_float(row.get(pct_key), math.nan)
            if math.isfinite(val):
                return val / 100.0
    return None


def _extract_venue_snapshot(raw_key: Any, row: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """将单条交易所 premium_index 记录规整为标准快照结构。"""
    sym = _normalize_perp_symbol(row.get("symbol") or raw_key)
    if not sym:
        return None

    mark_px = _safe_float(
        row.get("mark_price")
        if row.get("mark_price") is not None
        else (row.get("markPrice") if row.get("markPrice") is not None else row.get("perp_price")),
        0.0,
    )
    if mark_px <= 0.0:
        mark_px = _safe_float(row.get("last_price") or row.get("index_price") or row.get("spot_price"), 0.0)

    spot_px = _safe_float(
        row.get("spot_price")
        if row.get("spot_price") is not None
        else (row.get("index_price") if row.get("index_price") is not None else row.get("indexPrice")),
        mark_px,
    )
    if spot_px <= 0.0:
        spot_px = mark_px
    perp_px = _safe_float(row.get("perp_price"), mark_px)
    if perp_px <= 0.0:
        perp_px = mark_px
    if spot_px <= 0.0 or perp_px <= 0.0:
        return None

    fr_dec = _extract_funding_rate_dec(row)
    if fr_dec is None or not math.isfinite(fr_dec):
        return None

    raw_iv_obj = row.get("funding_interval_sec")
    interval_verified = False
    iv_sec = 28_800
    if raw_iv_obj is not None and not isinstance(raw_iv_obj, bool):
        parsed_iv = _safe_float(raw_iv_obj, math.nan)
        if math.isfinite(parsed_iv):
            iv_int = int(round(parsed_iv))
            if iv_int in _VALID_FUNDING_INTERVALS and abs(parsed_iv - float(iv_int)) <= 1e-6:
                iv_sec = iv_int
                interval_verified = True
    eq_8h_fr = fr_dec * (28_800.0 / float(iv_sec))

    return sym, {
        "symbol": sym,
        "spot_price": spot_px,
        "perp_price": perp_px,
        "mark_price": perp_px,
        "funding_rate": fr_dec,
        "funding_interval_sec": iv_sec,
        "interval_verified": interval_verified,
        "eq_8h_funding_rate": eq_8h_fr,
    }


def _resolve_target_venues(
    venues: Sequence[str],
    adapters: Mapping[str, Any] | None,
) -> tuple[list[str], dict[str, Any] | None]:
    """按调用参数解析待扫描交易所列表，注入 adapters 时绝不越权发起外网请求。"""
    req_venues: list[str] = []
    for v in venues:
        vn = str(v or "").strip().lower()
        if vn and vn not in req_venues:
            req_venues.append(vn)

    if adapters is None:
        return req_venues, None

    norm_adapters: dict[str, Any] = {}
    for k, adp in adapters.items():
        kn = str(k or "").strip().lower()
        if kn:
            norm_adapters[kn] = adp

    using_default_venues = tuple(req_venues) == DEFAULT_CROSS_VENUE_SCAN_VENUES
    if using_default_venues and norm_adapters:
        ordered = [v for v in req_venues if v in norm_adapters]
        for k in norm_adapters:
            if k not in ordered:
                ordered.append(k)
        return ordered, norm_adapters

    return req_venues, norm_adapters


def scan_cross_venue_funding_opportunities(
    *,
    venues: Sequence[str] = ("binance", "bybit", "okx"),
    adapters: Mapping[str, Any] | None = None,
    symbols: Sequence[str] | None = None,
    holding_days: float = 14.0,
    roundtrip_cost_bps: float = 24.0,
    cross_venue_roundtrip_bps: float = 20.0,
    cross_venue_capital_multiplier: float = DEFAULT_CROSS_VENUE_CAPITAL_MULTIPLIER,
    risk_free_apy_pct: float = 4.5,
    safety_margin_pct: float = 2.5,
    top_n: int = 8,
) -> dict[str, Any]:
    """跨交易所扫描现永 Cash-and-Carry 与永续-永续费率差机会（强制 shadow_only=True，绝不下单）。"""
    eff_holding_days = max(1.0, _safe_float(holding_days, 14.0))
    eff_rt_bps = max(0.0, _safe_float(roundtrip_cost_bps, 24.0))
    eff_cross_rt_bps = max(0.0, _safe_float(cross_venue_roundtrip_bps, 20.0))
    raw_cross_cap = _safe_float(cross_venue_capital_multiplier, DEFAULT_CROSS_VENUE_CAPITAL_MULTIPLIER)
    eff_cross_cap_mult = max(DEFAULT_CROSS_VENUE_CAPITAL_MULTIPLIER, raw_cross_cap)
    eff_rf = _safe_float(risk_free_apy_pct, 4.5)
    eff_margin = max(0.0, _safe_float(safety_margin_pct, 2.5))
    hurdle_apy = eff_rf + eff_margin
    eff_top_n = max(1, int(_safe_float(top_n, 8.0)))

    allowed_symbols: set[str] | None = None
    if symbols is not None:
        allowed_symbols = {
            norm
            for s in symbols
            if (norm := _normalize_perp_symbol(s))
        }

    target_venues, norm_adapters = _resolve_target_venues(venues, adapters)
    venues_ok: list[str] = []
    venue_errors: dict[str, str] = {}
    by_symbol: dict[str, dict[str, dict[str, Any]]] = {}

    for venue in target_venues:
        try:
            if norm_adapters is not None:
                if venue not in norm_adapters or norm_adapters[venue] is None:
                    venue_errors[venue] = "adapter_not_provided"
                    continue
                adapter = norm_adapters[venue]
            else:
                from quant_system.venues.perps.registry import get_omni_adapter

                adapter = get_omni_adapter(venue)

            raw_prem = adapter.premium_index()
            entries: list[tuple[Any, Mapping[str, Any]]] = []
            if isinstance(raw_prem, Mapping):
                entries = [
                    (k, v)
                    for k, v in raw_prem.items()
                    if isinstance(v, Mapping)
                ]
            elif isinstance(raw_prem, Sequence) and not isinstance(raw_prem, (str, bytes)):
                entries = [
                    (item.get("symbol"), item)
                    for item in raw_prem
                    if isinstance(item, Mapping)
                ]
            else:
                venue_errors[venue] = f"invalid_premium_index_payload:{type(raw_prem).__name__}"
                continue

            for raw_k, row in entries:
                parsed = _extract_venue_snapshot(raw_k, row)
                if parsed is None:
                    continue
                sym, snap = parsed
                if allowed_symbols is not None and sym not in allowed_symbols:
                    continue
                by_symbol.setdefault(sym, {})[venue] = snap

            venues_ok.append(venue)
        except Exception as err:  # noqa: BLE001
            venue_errors[venue] = str(err) or type(err).__name__

    # 1) 现永 Cash-and-Carry 榜：跨所聚合每个标的最高费率所（优先已校验真实结算周期），复用 score_carry_opportunities()
    best_snapshots: dict[str, dict[str, Any]] = {}
    best_venue_map: dict[str, str] = {}
    for sym, venue_map in by_symbol.items():
        if not venue_map:
            continue
        best_venue, best_snap = max(
            venue_map.items(),
            key=lambda kv: (bool(kv[1]["interval_verified"]), float(kv[1]["eq_8h_funding_rate"]), kv[0]),
        )
        best_venue_map[sym] = best_venue
        best_snapshots[sym] = best_snap

    scored_carry = score_carry_opportunities(
        best_snapshots,
        holding_days=eff_holding_days,
        roundtrip_cost_bps=eff_rt_bps,
        capital_multiplier=DEFAULT_CAPITAL_MULTIPLIER,
        risk_free_apy_pct=eff_rf,
        safety_margin_pct=eff_margin,
    )
    all_cash_and_carry: list[dict[str, Any]] = []
    for row in scored_carry:
        sym = str(row["symbol"])
        snap = best_snapshots.get(sym) or {}
        iv_verified = bool(snap.get("interval_verified", False))
        # 严格校验：缺少或无效 funding_interval_sec 时禁止静默盲当 8h 判 eligible=True
        eff_eligible = bool(row.get("eligible")) and iv_verified
        item: dict[str, Any] = {
            "venue": best_venue_map.get(sym, ""),
            **row,
            "interval_verified": iv_verified,
            "interval_assumed_8h": not iv_verified,
            "eligible": eff_eligible,
        }
        if not iv_verified:
            item["warning"] = "interval_assumed_8h"
        all_cash_and_carry.append(item)

    all_cash_and_carry.sort(
        key=lambda r: (
            -int(bool(r["interval_verified"])),
            -float(r["net_apy_on_capital_pct"]),
            float(r["breakeven_days"]) if r["breakeven_days"] is not None else float("inf"),
            str(r["symbol"]),
        )
    )
    cash_and_carry_top = all_cash_and_carry[:eff_top_n]
    cash_and_carry_eligible_count = sum(1 for r in all_cash_and_carry if bool(r.get("eligible")))

    # 2) 跨所永续-永续费率差榜：至少 2 家交易所上市的标的，低费率所做多 + 高费率所做空
    #    严格要求双腿均校验真实 funding_interval_sec；计入不利开仓价差并按 >= 1.5x 双边保证金资本占用折算净年化
    all_cross_spreads: list[dict[str, Any]] = []
    multi_venue_symbols = 0

    for sym, venue_map in by_symbol.items():
        if len(venue_map) < 2:
            continue
        multi_venue_symbols += 1
        verified_map = {v: s for v, s in venue_map.items() if bool(s.get("interval_verified"))}
        if len(verified_map) >= 2:
            pool_map = verified_map
            pair_interval_verified = True
        else:
            pool_map = venue_map
            pair_interval_verified = False

        short_venue, short_snap = max(
            pool_map.items(),
            key=lambda kv: (float(kv[1]["eq_8h_funding_rate"]), kv[0]),
        )
        long_venue, long_snap = min(
            pool_map.items(),
            key=lambda kv: (float(kv[1]["eq_8h_funding_rate"]), kv[0]),
        )
        if short_venue == long_venue:
            continue

        short_fr_8h = float(short_snap["eq_8h_funding_rate"])
        long_fr_8h = float(long_snap["eq_8h_funding_rate"])
        spread_fr_dec = max(0.0, short_fr_8h - long_fr_8h)
        daily_spread_bps = spread_fr_dec * 3.0 * 10_000.0
        gross_spread_apy_pct = spread_fr_dec * 3.0 * 365.0 * 100.0
        long_px = float(long_snap["perp_price"])
        short_px = float(short_snap["perp_price"])
        price_spread_bps = ((short_px - long_px) / long_px * 10_000.0) if long_px > 1e-12 else 0.0
        adverse_entry_spread_bps = max(0.0, -price_spread_bps)
        total_entry_and_fee_bps = eff_cross_rt_bps + adverse_entry_spread_bps
        amortized_cross_fee_apy_pct = (total_entry_and_fee_bps / 100.0) * (365.0 / eff_holding_days)
        net_spread_apy_pct = (gross_spread_apy_pct - amortized_cross_fee_apy_pct) / eff_cross_cap_mult
        breakeven_days: float | None = (
            round(total_entry_and_fee_bps / daily_spread_bps, 2) if daily_spread_bps > 1e-9 else None
        )
        long_iv_ok = bool(long_snap.get("interval_verified", False))
        short_iv_ok = bool(short_snap.get("interval_verified", False))
        pair_verified = bool(pair_interval_verified and long_iv_ok and short_iv_ok)
        eligible = pair_verified and spread_fr_dec > 0.0 and net_spread_apy_pct >= hurdle_apy

        spread_row: dict[str, Any] = {
            "symbol": sym,
            "long_venue": long_venue,
            "short_venue": short_venue,
            "long_funding_rate_dec": round(float(long_snap["funding_rate"]), 8),
            "short_funding_rate_dec": round(float(short_snap["funding_rate"]), 8),
            "long_funding_interval_sec": int(long_snap["funding_interval_sec"]),
            "short_funding_interval_sec": int(short_snap["funding_interval_sec"]),
            "long_interval_verified": long_iv_ok,
            "short_interval_verified": short_iv_ok,
            "interval_verified": pair_verified,
            "spread_fr_dec": round(spread_fr_dec, 8),
            "daily_spread_bps": round(daily_spread_bps, 3),
            "price_spread_bps": round(price_spread_bps, 2),
            "adverse_entry_spread_bps": round(adverse_entry_spread_bps, 2),
            "capital_multiplier": round(eff_cross_cap_mult, 4),
            "gross_spread_apy_pct": round(gross_spread_apy_pct, 2),
            "amortized_cost_apy_pct": round(amortized_cross_fee_apy_pct, 2),
            "net_spread_apy_pct": round(net_spread_apy_pct, 2),
            "breakeven_days": breakeven_days,
            "hurdle_apy_pct": round(hurdle_apy, 2),
            "eligible": bool(eligible),
        }
        if not pair_verified:
            spread_row["warning"] = "unverified_funding_interval"
        all_cross_spreads.append(spread_row)

    all_cross_spreads.sort(
        key=lambda r: (
            -int(bool(r["interval_verified"])),
            -float(r["net_spread_apy_pct"]),
            float(r["breakeven_days"]) if r["breakeven_days"] is not None else float("inf"),
            str(r["symbol"]),
        )
    )
    cross_venue_spread_top = all_cross_spreads[:eff_top_n]
    cross_venue_spread_eligible_count = sum(1 for r in all_cross_spreads if bool(r.get("eligible")))

    return {
        "ok": len(venues_ok) > 0,
        "shadow_only": True,
        "paper_only": True,
        "scanned_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "venues_requested": target_venues,
        "venues_ok": venues_ok,
        "venue_errors": venue_errors,
        "symbols_scanned": len(by_symbol),
        "multi_venue_symbols": multi_venue_symbols,
        "holding_days": round(eff_holding_days, 2),
        "roundtrip_cost_bps": round(eff_rt_bps, 2),
        "cross_venue_roundtrip_bps": round(eff_cross_rt_bps, 2),
        "cross_venue_capital_multiplier": round(eff_cross_cap_mult, 4),
        "hurdle_apy_pct": round(hurdle_apy, 2),
        "cash_and_carry_top": cash_and_carry_top,
        "cash_and_carry_eligible_count": cash_and_carry_eligible_count,
        "cross_venue_spread_top": cross_venue_spread_top,
        "cross_venue_spread_eligible_count": cross_venue_spread_eligible_count,
    }
