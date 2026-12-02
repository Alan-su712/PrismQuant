"""PrismPulse-Crypto V2 三所跨市场资金费率与基差套利引擎。"""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from typing import Any, Mapping, Sequence

from quant_system.prism_core.exchanges.registry import get_exchange_profile, get_omni_adapter

DEFAULT_ARB_VENUES: tuple[str, ...] = ("binance", "bybit", "okx")
DEFAULT_ARB_SYMBOLS: tuple[str, ...] = (
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "DOGEUSDT",
    "XRPUSDT",
    "SUIUSDT",
)

# 离线确定性高保真三所快照：(mark_price, funding_rate_8h_pct, spread_bps)
_SYNTHETIC_SNAPSHOT_TABLE: dict[str, dict[str, tuple[float, float, float]]] = {
    "BTCUSDT": {
        "binance": (94250.0, 0.0100, 0.8),
        "bybit": (94272.0, 0.0245, 1.2),
        "okx": (94240.0, 0.0040, 1.0),
    },
    "ETHUSDT": {
        "binance": (3320.0, 0.0085, 1.0),
        "bybit": (3322.8, 0.0270, 1.5),
        "okx": (3319.2, 0.0015, 1.2),
    },
    "SOLUSDT": {
        "binance": (188.40, -0.0060, 1.6),
        "bybit": (188.55, 0.0290, 2.0),
        "okx": (188.44, 0.0110, 1.8),
    },
    "DOGEUSDT": {
        "binance": (0.3420, 0.0120, 2.2),
        "bybit": (0.3426, 0.0360, 2.6),
        "okx": (0.3418, -0.0045, 2.4),
    },
    "XRPUSDT": {
        "binance": (1.4250, 0.0090, 1.8),
        "bybit": (1.4265, 0.0210, 2.2),
        "okx": (1.4245, 0.0030, 2.0),
    },
    "SUIUSDT": {
        "binance": (3.1800, -0.0110, 2.0),
        "bybit": (3.1845, 0.0265, 2.5),
        "okx": (3.1810, 0.0075, 2.2),
    },
}


@dataclass(frozen=True)
class VenuePerpQuote:
    """单交易所永续合约资金费率与盘口报价快照。"""

    venue_id: str
    symbol: str
    mark_price: float
    funding_rate_8h_pct: float
    spread_bps: float = 2.0
    maker_fee_bps: float = 2.0
    taker_fee_bps: float = 5.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CrossVenueArbOpportunity:
    """跨所 Delta-Neutral 资金费率/基差套利机会评估结果。"""

    symbol: str
    long_venue: str
    short_venue: str
    long_funding_8h_pct: float
    short_funding_8h_pct: float
    funding_diff_8h_pct: float
    gross_funding_apr_pct: float
    basis_bps: float
    roundtrip_cost_bps: float
    net_apr_pct: float
    breakeven_hours: float
    actionable: bool
    rationale: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class CrossExchangeOmniArbEngine:
    """三所跨市场资金费率差与基差套利扫描与评估引擎。"""

    def __init__(self, venues: Sequence[str] = DEFAULT_ARB_VENUES) -> None:
        cleaned = tuple(str(v).strip().lower() for v in venues if str(v).strip())
        self.venues: tuple[str, ...] = cleaned or DEFAULT_ARB_VENUES

    def evaluate_quotes_matrix(
        self,
        quotes_by_venue: Mapping[str, Mapping[str, VenuePerpQuote]],
        *,
        holding_days: float = 14.0,
        min_net_apr_pct: float = 8.0,
        use_maker: bool = True,
        best_per_symbol: bool = True,
    ) -> list[CrossVenueArbOpportunity]:
        """遍历共同标的的所有有序交易所对，计算净年化收益与回本周期。"""
        days = max(1e-6, float(holding_days))
        min_apr = float(min_net_apr_pct)

        # 按 symbol 聚合有效报价
        by_symbol: dict[str, list[VenuePerpQuote]] = {}
        for raw_vid, sym_map in quotes_by_venue.items():
            vid = str(raw_vid).strip().lower()
            if not isinstance(sym_map, Mapping):
                continue
            for raw_sym, quote in sym_map.items():
                if not isinstance(quote, VenuePerpQuote):
                    continue
                sym = str(quote.symbol or raw_sym).strip().upper()
                if not sym or quote.mark_price <= 0.0:
                    continue
                normalized_quote = (
                    quote
                    if quote.venue_id.lower() == vid and quote.symbol.upper() == sym
                    else VenuePerpQuote(
                        venue_id=vid or quote.venue_id.lower(),
                        symbol=sym,
                        mark_price=float(quote.mark_price),
                        funding_rate_8h_pct=float(quote.funding_rate_8h_pct),
                        spread_bps=float(quote.spread_bps),
                        maker_fee_bps=float(quote.maker_fee_bps),
                        taker_fee_bps=float(quote.taker_fee_bps),
                    )
                )
                by_symbol.setdefault(sym, []).append(normalized_quote)

        opportunities: list[CrossVenueArbOpportunity] = []
        for sym in sorted(by_symbol):
            venue_quotes = by_symbol[sym]
            if len(venue_quotes) < 2:
                continue

            pair_candidates: list[CrossVenueArbOpportunity] = []
            for q_long in venue_quotes:
                for q_short in venue_quotes:
                    if q_long.venue_id == q_short.venue_id:
                        continue
                    pair_candidates.append(
                        self._evaluate_pair(
                            symbol=sym,
                            q_long=q_long,
                            q_short=q_short,
                            holding_days=days,
                            min_net_apr_pct=min_apr,
                            use_maker=use_maker,
                        )
                    )

            if not pair_candidates:
                continue

            if best_per_symbol:
                pair_candidates.sort(
                    key=lambda op: (op.net_apr_pct, op.funding_diff_8h_pct, op.basis_bps),
                    reverse=True,
                )
                opportunities.append(pair_candidates[0])
            else:
                opportunities.extend(pair_candidates)

        opportunities.sort(
            key=lambda op: (op.net_apr_pct, op.funding_diff_8h_pct, op.basis_bps),
            reverse=True,
        )
        return opportunities

    def scan_live_or_synthetic(
        self,
        symbols: Sequence[str] = DEFAULT_ARB_SYMBOLS,
        *,
        allow_network: bool = True,
        timeout: float = 4.0,
        holding_days: float = 14.0,
        min_net_apr_pct: float = 8.0,
        use_maker: bool = True,
    ) -> dict[str, Any]:
        """并发拉取三所实时费率与标记价；若不足 2 所连通则平滑回退到确定性快照。"""
        norm_symbols = tuple(
            dict.fromkeys(str(s).strip().upper() for s in symbols if str(s).strip())
        ) or DEFAULT_ARB_SYMBOLS

        live_quotes: dict[str, dict[str, VenuePerpQuote]] = {}
        venue_errors: dict[str, str] = {}

        if allow_network:
            max_workers = max(1, min(3, len(self.venues)))
            pool = ThreadPoolExecutor(max_workers=max_workers)
            deadline = time.monotonic() + max(0.5, float(timeout)) + 1.0
            try:
                futures = {
                    vid: pool.submit(self._fetch_venue_quotes, vid, norm_symbols, timeout)
                    for vid in self.venues
                }
                for vid, fut in futures.items():
                    try:
                        rem = max(0.05, deadline - time.monotonic())
                        quotes = fut.result(timeout=rem)
                        if quotes:
                            live_quotes[vid] = quotes
                        else:
                            venue_errors[vid] = "no_matching_quotes"
                    except Exception as exc:  # noqa: BLE001
                        venue_errors[vid] = f"{type(exc).__name__}: {exc}"
            finally:
                # 严禁阻塞等待超时挂起线程（如单所网络抖动），避免拖慢整轮扫描
                pool.shutdown(wait=False, cancel_futures=True)

        connected_venues = sorted(live_quotes.keys())
        has_common_symbol = self._count_common_symbols(live_quotes) > 0

        if allow_network and len(connected_venues) >= 2 and has_common_symbol:
            data_source = "live_multi_exchange"
            quotes_used = live_quotes
        else:
            data_source = "synthetic_fallback"
            quotes_used = self._build_synthetic_quotes(norm_symbols)

        opportunities = self.evaluate_quotes_matrix(
            quotes_used,
            holding_days=holding_days,
            min_net_apr_pct=min_net_apr_pct,
            use_maker=use_maker,
        )

        return {
            "data_source": data_source,
            "venues_queried": list(self.venues),
            "connected_venues": connected_venues,
            "venue_errors": venue_errors,
            "symbols": list(norm_symbols),
            "opportunity_count": len(opportunities),
            "actionable_count": sum(1 for item in opportunities if item.actionable),
            "best_opportunity": opportunities[0].to_dict() if opportunities else None,
            "opportunities": [item.to_dict() for item in opportunities],
            "quotes_by_venue": {
                vid: {sym: quote.to_dict() for sym, quote in sym_map.items()}
                for vid, sym_map in quotes_used.items()
            },
        }

    @staticmethod
    def _evaluate_pair(
        *,
        symbol: str,
        q_long: VenuePerpQuote,
        q_short: VenuePerpQuote,
        holding_days: float,
        min_net_apr_pct: float,
        use_maker: bool,
    ) -> CrossVenueArbOpportunity:
        fee_long = max(0.0, q_long.maker_fee_bps if use_maker else q_long.taker_fee_bps)
        fee_short = max(0.0, q_short.maker_fee_bps if use_maker else q_short.taker_fee_bps)
        spread_long = max(0.0, q_long.spread_bps)
        spread_short = max(0.0, q_short.spread_bps)

        # 做多收 -long_funding，做空收 +short_funding
        funding_diff_8h_pct = q_short.funding_rate_8h_pct - q_long.funding_rate_8h_pct
        gross_funding_apr_pct = funding_diff_8h_pct * 3.0 * 365.0

        mid_mark = 0.5 * (q_long.mark_price + q_short.mark_price)
        basis_bps = (
            ((q_short.mark_price - q_long.mark_price) / mid_mark) * 10_000.0
            if mid_mark > 1e-12
            else 0.0
        )

        roundtrip_cost_bps = 2.0 * (fee_long + fee_short) + 0.5 * (spread_long + spread_short)
        amortized_cost_apr_pct = (roundtrip_cost_bps / 100.0) * (365.0 / holding_days)
        net_apr_pct = gross_funding_apr_pct - amortized_cost_apr_pct

        if funding_diff_8h_pct > 1e-12:
            breakeven_hours = (roundtrip_cost_bps / 100.0) / funding_diff_8h_pct * 8.0
        else:
            breakeven_hours = 9999.0

        actionable = bool(funding_diff_8h_pct > 0.0 and net_apr_pct >= min_net_apr_pct)
        fee_mode = "Maker" if use_maker else "Taker"
        rationale = (
            f"Long {q_long.venue_id} ({q_long.funding_rate_8h_pct:+.4f}%/8h) / "
            f"Short {q_short.venue_id} ({q_short.funding_rate_8h_pct:+.4f}%/8h), "
            f"diff={funding_diff_8h_pct:+.4f}%/8h, gross_apr={gross_funding_apr_pct:.2f}%, "
            f"cost={roundtrip_cost_bps:.2f}bps ({fee_mode}, {holding_days:.0f}d), "
            f"net_apr={net_apr_pct:.2f}%, breakeven={breakeven_hours:.1f}h, "
            f"basis={basis_bps:+.2f}bps"
        )

        return CrossVenueArbOpportunity(
            symbol=symbol,
            long_venue=q_long.venue_id,
            short_venue=q_short.venue_id,
            long_funding_8h_pct=round(q_long.funding_rate_8h_pct, 6),
            short_funding_8h_pct=round(q_short.funding_rate_8h_pct, 6),
            funding_diff_8h_pct=round(funding_diff_8h_pct, 6),
            gross_funding_apr_pct=round(gross_funding_apr_pct, 4),
            basis_bps=round(basis_bps, 4),
            roundtrip_cost_bps=round(roundtrip_cost_bps, 4),
            net_apr_pct=round(net_apr_pct, 4),
            breakeven_hours=round(breakeven_hours, 4),
            actionable=actionable,
            rationale=rationale,
        )

    @staticmethod
    def _fetch_venue_quotes(
        venue_id: str,
        symbols: Sequence[str],
        timeout: float,
    ) -> dict[str, VenuePerpQuote]:
        adapter = get_omni_adapter(venue_id, timeout=timeout)
        raw_index = adapter.premium_index() or {}
        if not isinstance(raw_index, Mapping):
            return {}

        profile = get_exchange_profile(venue_id)
        maker_fee = float(getattr(profile, "maker_fee_bps", 2.0) or 2.0)
        taker_fee = float(getattr(profile, "taker_fee_bps", 5.0) or 5.0)

        normalized_rows: dict[str, Mapping[str, Any]] = {
            str(k).strip().upper(): v
            for k, v in raw_index.items()
            if isinstance(v, Mapping)
        }

        # 对部分交易所（如 OKX 批量默认截断前 20 个标的）补充单标的查询
        for sym in symbols:
            if sym in normalized_rows:
                continue
            try:
                single = adapter.premium_index(sym)
                if isinstance(single, Mapping):
                    for k, v in single.items():
                        if isinstance(v, Mapping):
                            normalized_rows[str(k).strip().upper()] = v
            except (TypeError, Exception):  # noqa: BLE001
                continue

        quotes: dict[str, VenuePerpQuote] = {}
        for sym in symbols:
            row = normalized_rows.get(sym)
            if row is None:
                continue
            mark_price = float(row.get("mark_price") or row.get("last_price") or 0.0)
            if mark_price <= 0.0:
                continue

            if "last_funding_pct" in row and row.get("last_funding_pct") is not None:
                funding_8h_pct = float(row["last_funding_pct"])
            else:
                funding_8h_pct = float(row.get("last_funding_rate") or 0.0) * 100.0

            spread_bps = float(row.get("spread_bps") or 2.0)
            quotes[sym] = VenuePerpQuote(
                venue_id=venue_id,
                symbol=sym,
                mark_price=mark_price,
                funding_rate_8h_pct=funding_8h_pct,
                spread_bps=max(0.0, spread_bps),
                maker_fee_bps=maker_fee,
                taker_fee_bps=taker_fee,
            )
        return quotes

    @staticmethod
    def _count_common_symbols(quotes_by_venue: Mapping[str, Mapping[str, VenuePerpQuote]]) -> int:
        counts: dict[str, int] = {}
        for sym_map in quotes_by_venue.values():
            for sym in sym_map:
                counts[sym] = counts.get(sym, 0) + 1
        return sum(1 for c in counts.values() if c >= 2)

    def _build_synthetic_quotes(
        self,
        symbols: Sequence[str],
    ) -> dict[str, dict[str, VenuePerpQuote]]:
        """构造确定性、高保真三所资金费率与标记价快照（用于离线/断网平滑回退）。"""
        out: dict[str, dict[str, VenuePerpQuote]] = {vid: {} for vid in self.venues}
        for idx, sym in enumerate(symbols):
            preset = _SYNTHETIC_SNAPSHOT_TABLE.get(sym)
            for v_idx, vid in enumerate(self.venues):
                profile = get_exchange_profile(vid)
                maker_fee = float(getattr(profile, "maker_fee_bps", 2.0) or 2.0)
                taker_fee = float(getattr(profile, "taker_fee_bps", 5.0) or 5.0)
                if preset is not None and vid in preset:
                    mark, fr_pct, spread = preset[vid]
                else:
                    # 针对任意自定义标的，基于字符确定性生成三所分化报价
                    seed = sum((pos + 1) * ord(ch) for pos, ch in enumerate(sym)) + idx * 17
                    base_px = 10.0 + float(seed % 400)
                    mark = base_px * (1.0 + (v_idx - 1) * 0.0004)
                    fr_pct = 0.005 + (v_idx - 1) * 0.012 + ((seed % 7) - 3) * 0.001
                    spread = 1.5 + 0.4 * v_idx

                out[vid][sym] = VenuePerpQuote(
                    venue_id=vid,
                    symbol=sym,
                    mark_price=round(mark, 6),
                    funding_rate_8h_pct=round(fr_pct, 6),
                    spread_bps=spread,
                    maker_fee_bps=maker_fee,
                    taker_fee_bps=taker_fee,
                )
        return out
