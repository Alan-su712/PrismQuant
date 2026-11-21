"""Company-level market cap for one symbol on one date.

legacy repeats the two-tag, 180-day rule and does not split classes.
v1 applies M1, M2, and M3. Missing caps are not filled.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .calendar_util import filed_older_than_15_months
from .plausibility import (
    MCAP_MIN_DOLLARS,
    class_partner,
    share_ratio_jumps,
    split_recorded,
)
from .prices import company_cap_from_parts, normalize_symbol, suffix_product_after
from .shares import SHARE_TAGS, class_labels, iter_tag_rows, shares_asof, v1_rows_asof
from .status import (
    CIK_GAP,
    MCAP_IMPLAUSIBLE,
    MULTICLASS_PRICE_MISSING,
    OK,
    SHARES_JUMP,
    SHARES_MISSING,
    STALE,
    UNRESOLVED,
)
from .store import Store, closes_on, quotes_on, siblings_on, symbol_cik_spans, vendor_cik_on
from .version import resolve

LEGACY_MAX_END_AGE = 180


@dataclass
class CapResult:
    symbol: str
    day: date
    version: str
    vendor_cik: str | None
    siblings: tuple[str, ...]
    n_prices: int
    cik: str | None = None
    status: str = ""
    unresolved: bool = False
    shares: float | None = None
    share_end: str | None = None
    share_filed: str | None = None
    share_tag: str | None = None
    market_cap: float | None = None
    detail: str = ""
    raw_cap: float | None = None
    shadow_cap: float | None = None
    unadjusted_close: float | None = None
    multiclass: bool = False


def _handoff_predecessor(store: Store, vendor_cik: str) -> str | None:
    """Alphabet/Google only, and only when the local names and filing dates meet.

    Successor first-filed day equals predecessor last-filed day. Finsaber never
    contains the predecessor, so the same-symbol rule cannot see it. No other
    pair is inferred from a shared calendar day.
    """
    if vendor_cik != "0001652044":
        return None
    successor_first, _ = store.filing_bounds("0001652044")
    predecessor_first, predecessor_last = store.filing_bounds("0001288776")
    if successor_first is None or predecessor_last is None or predecessor_first is None:
        return None
    if successor_first != predecessor_last:
        return None
    successor_name = store.entity_name("0001652044").upper()
    predecessor_name = store.entity_name("0001288776").upper()
    if "ALPHABET" not in successor_name or "GOOGLE" not in predecessor_name:
        return None
    return "0001288776"


def resolve_cik(store: Store, symbol: str, day: date, vendor_cik: str | None) -> tuple[str | None, str]:
    if vendor_cik is None:
        return None, "finsaber 当天没有唯一 CIK"
    first, _last = store.filing_bounds(vendor_cik)
    if first is not None and first < day:
        return vendor_cik, "当天映射的 CIK 已有更早申报"
    spans = symbol_cik_spans().get(normalize_symbol(symbol), [])
    earlier = []
    for cik, _first_day, last_day in spans:
        if cik == vendor_cik or last_day >= day:
            continue
        pred_first, _pred_last = store.filing_bounds(cik)
        if pred_first is not None and pred_first < day:
            earlier.append((last_day, cik))
    if earlier:
        earlier.sort()
        return earlier[-1][1], "同一代码更早的 CIK，且当时已有申报"
    handoff = _handoff_predecessor(store, vendor_cik)
    if handoff is not None:
        pred_first, _pred_last = store.filing_bounds(handoff)
        if pred_first is not None and pred_first < day:
            return handoff, "前身 CIK：继任 CIK 的首份申报日等于前身末份申报日"
    return None, "映射到的 CIK 在当天之前没有申报，也没有可用前身"


# FB/META and FI/FISV have p90 relative gap 0 through 2024-12-31.
# GOOG/GOOGL, FOX/FOXA, NWS/NWSA, UA/UAA and DISCA/DISCK almost never sit inside 1bp.
CLASS_GAP = 1e-4


def _prices_differ(prices: dict[str, float]) -> bool:
    """Two listed prices are different classes unless the closes match.

    A renamed ticker copied onto the same history has the same close.
    A one-percent band is too wide: GOOGL and GOOG often trade inside it,
    and that is still two classes.
    """
    if len(prices) < 2:
        return False
    values = list(prices.values())
    high = max(values)
    low = min(values)
    return high > 0 and (high - low) / high > CLASS_GAP


def evaluate(symbol: str, day: date, version: str | None = None, store: Store | None = None,
             vendor_cik: str | None = None, siblings: tuple[str, ...] | None = None,
             prices: dict[str, float] | None = None,
             sibling_quotes: dict[str, float] | None = None,
             is_member: bool | None = None) -> CapResult:
    chosen = resolve(version)
    if day > date(2024, 12, 31):
        raise ValueError("evaluate does not read dates after 2024-12-31")
    symbol = normalize_symbol(symbol)
    owned = store is None
    store = store or Store(chosen)
    try:
        vendor = vendor_cik if vendor_cik is not None or siblings is not None else vendor_cik_on(symbol, day)
        if vendor_cik is not None:
            vendor = vendor_cik
        if siblings is None:
            siblings = tuple(siblings_on(vendor, day)) if vendor else tuple()
            if symbol not in siblings and vendor:
                siblings = tuple(sorted({*siblings, symbol}))
        if prices is None:
            prices = closes_on(list(siblings) or [symbol], day)
        if sibling_quotes is None and siblings:
            sibling_quotes = quotes_on(list(siblings), day)
        base = dict(
            symbol=symbol, day=day, version=chosen, vendor_cik=vendor, siblings=tuple(siblings),
            n_prices=len(prices),
        )
        if chosen == "legacy":
            return _evaluate_legacy(store, base, vendor, prices)
        result = _evaluate_v1(store, base, vendor, prices, sibling_quotes or {})
        if chosen == "v1":
            return result
        return _apply_v2(store, result, prices, is_member)
    finally:
        if owned:
            store.close()


def _evaluate_legacy(store: Store, base: dict, vendor: str | None, prices: dict[str, float]) -> CapResult:
    if vendor is None:
        return CapResult(**base, status=CIK_GAP, detail="legacy 没有 CIK")
    rows, tag = store.share_rows(vendor)
    chosen_rows = shares_asof(rows, base["day"], LEGACY_MAX_END_AGE)
    if not chosen_rows or base["symbol"] not in prices:
        status = SHARES_MISSING if not chosen_rows else SHARES_MISSING
        detail = "legacy 180 日内没有合格股数" if not chosen_rows else "legacy 当天没有收盘价"
        if not chosen_rows:
            status = SHARES_MISSING
        return CapResult(
            **base, cik=vendor, status=SHARES_MISSING, share_tag=tag, detail=detail,
        )
    row = max(chosen_rows, key=lambda item: (item["end"], item["filed"]))
    cap = company_cap_from_parts(
        prices[base["symbol"]], row["value"], store.suffix(), base["symbol"], row["end"]
    )
    return CapResult(
        **base, cik=vendor, status=OK, shares=row["value"], share_end=row["end"].isoformat(),
        share_filed=row["filed"].isoformat(), share_tag=tag, market_cap=cap,
        detail="legacy 单一标签乘该代码价格",
    )


def _evaluate_v1(store: Store, base: dict, vendor: str | None, prices: dict[str, float],
                 sibling_quotes: dict[str, float]) -> CapResult:
    cik, how = resolve_cik(store, base["symbol"], base["day"], vendor)
    if cik is None:
        return CapResult(**base, status=CIK_GAP, detail=how)
    payload = store.payload(cik) or {}
    chosen_rows, tag = v1_rows_asof(payload, base["day"])
    classes = class_labels(chosen_rows)
    quoted = {
        symbol: value for symbol, value in sibling_quotes.items() if symbol in base["siblings"]
    }
    multiclass = len(quoted) >= 2 and _prices_differ(quoted)
    priced_classes = [symbol for symbol in quoted if symbol in prices]
    if multiclass and len(priced_classes) < 2:
        return CapResult(
            **base, cik=cik, status=MULTICLASS_PRICE_MISSING, share_tag=tag,
            unresolved=True, detail="多类别但类别价格不齐，不做近似",
        )
    if classes:
        # A dimension is present, and this file has no map from that dimension to a ticker.
        # Do not add the classes, and do not price one of them.
        return CapResult(
            **base, cik=cik, status=SHARES_MISSING, share_tag=tag, unresolved=True,
            detail="申报带类别维度，本地没有类别到代码的映射，标为 UNRESOLVED",
        )
    if multiclass:
        share = chosen_rows[0] if chosen_rows else None
        return CapResult(
            **base, cik=cik, status=SHARES_MISSING, share_tag=tag, unresolved=True,
            shares=None if share is None else share["value"],
            share_end=None if share is None else share["end"].isoformat(),
            share_filed=None if share is None else share["filed"].isoformat(),
            detail="多类别但本地申报没有类别股数，标为 UNRESOLVED",
        )
    if not chosen_rows:
        return CapResult(
            **base, cik=cik, status=SHARES_MISSING, share_tag=tag,
            detail="点时股数读不到",
        )
    row = max(chosen_rows, key=lambda item: (item["end"], item["filed"]))
    if filed_older_than_15_months(row["filed"], base["day"]):
        return CapResult(
            **base, cik=cik, status=STALE, share_tag=tag, shares=row["value"],
            share_end=row["end"].isoformat(), share_filed=row["filed"].isoformat(),
            detail="股数申报距 t 超过 15 个月",
        )
    if base["symbol"] not in prices:
        return CapResult(
            **base, cik=cik, status=SHARES_MISSING, share_tag=tag, shares=row["value"],
            share_end=row["end"].isoformat(), share_filed=row["filed"].isoformat(),
            detail="单类别但当天没有该代码的未复权价格，市值不做填充",
        )
    cap = company_cap_from_parts(
        prices[base["symbol"]], row["value"], store.suffix(), base["symbol"], row["end"]
    )
    return CapResult(
        **base, cik=cik, status=OK, share_tag=tag, shares=row["value"],
        share_end=row["end"].isoformat(), share_filed=row["filed"].isoformat(),
        market_cap=cap, detail=how,
    )


def _prior_share(payload: dict, day: date, current_end: date) -> dict | None:
    best = None
    best_key = None
    for namespace, tag in SHARE_TAGS:
        for row in iter_tag_rows(payload, namespace, tag):
            if row["end"] >= current_end or row["filed"] >= day or row["value"] <= 0:
                continue
            key = (row["end"], row["filed"])
            if best_key is None or key > best_key:
                best, best_key = row, key
    return best


def _remember_price(store: Store, result: CapResult, prices: dict[str, float]) -> None:
    adjusted = prices.get(result.symbol)
    if adjusted is None or adjusted <= 0:
        return
    factor = suffix_product_after(store.suffix(), result.symbol, result.day)
    if factor <= 0:
        return
    result.unadjusted_close = float(adjusted) / factor


def _refuse_cap(result: CapResult, status: str, detail: str) -> CapResult:
    if result.shadow_cap is None:
        result.shadow_cap = result.market_cap
    result.market_cap = None
    result.status = status
    result.detail = detail
    return result


def _apply_v2(store: Store, result: CapResult, prices: dict[str, float],
              is_member: bool | None) -> CapResult:
    """v1 result plus the frozen v2 checks. v1 itself is not modified."""
    if result.status == MULTICLASS_PRICE_MISSING or "多类别" in result.detail:
        result.multiclass = True
    _remember_price(store, result, prices)
    partner = class_partner(result.symbol)
    if result.status != CIK_GAP and partner is not None:
        if partner not in prices:
            found = closes_on([partner], result.day)
            if partner in found:
                prices = dict(prices)
                prices[partner] = found[partner]
        if partner not in prices:
            result.multiclass = True
            result.unresolved = True
            result.raw_cap = None
            return _refuse_cap(result, MULTICLASS_PRICE_MISSING, "配对类别没有价格，不做近似")
        result.multiclass = True
        if result.status == OK:
            result.unresolved = True
            result.raw_cap = None
            return _refuse_cap(
                result, SHARES_MISSING,
                "两类都有价格，但本地申报没有类别股数，标为 UNRESOLVED",
            )
    if result.status != OK or result.market_cap is None:
        return result
    result.raw_cap = result.market_cap
    if result.share_end and result.shares is not None and result.cik:
        current_end = date.fromisoformat(result.share_end)
        payload = store.payload(result.cik) or {}
        prior = _prior_share(payload, result.day, current_end)
        if prior is not None and share_ratio_jumps(float(prior["value"]), float(result.shares)):
            dates = store.suffix().get(result.symbol, ([], []))[0]
            if not split_recorded(dates, prior["end"], current_end):
                return _refuse_cap(
                    result, SHARES_JUMP,
                    "相邻申报期股数比超过 3 倍，且期间没有拆股或股票股利记录",
                )
    if is_member and result.market_cap < MCAP_MIN_DOLLARS:
        return _refuse_cap(
            result, MCAP_IMPLAUSIBLE,
            "历史标普 500 成分的公司市值低于 10 亿美元",
        )
    return result


def n_prices_incomplete(siblings: tuple[str, ...], prices: dict[str, float]) -> bool:
    return any(symbol not in prices for symbol in siblings)


def result_public(result: CapResult) -> dict:
    """JSON-safe fields. Market cap is included only through 2024."""
    return {
        "symbol": result.symbol,
        "day": result.day.isoformat(),
        "version": result.version,
        "vendor_cik": result.vendor_cik,
        "cik": result.cik,
        "status": result.status,
        "unresolved": result.unresolved or result.detail.endswith("UNRESOLVED"),
        "shares": result.shares,
        "share_end": result.share_end,
        "share_filed": result.share_filed,
        "share_tag": result.share_tag,
        "market_cap": result.market_cap,
        "siblings": list(result.siblings),
        "n_prices": result.n_prices,
        "detail": result.detail,
        "reason": None if result.status == OK else result.status,
        "unresolved_flag": UNRESOLVED if result.unresolved or "UNRESOLVED" in result.detail else "",
    }
